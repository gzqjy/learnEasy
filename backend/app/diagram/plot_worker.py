"""受限沙箱 Matplotlib 绘图子进程工作器与 AST 安全审计共享核心。

本模块顶层仅依赖 Python 标准库，可供主进程复用纯 AST 数学表达式求值与脚本静态审查规则，
同时作为独立子进程入口执行 `resource.setrlimit` 内存/CPU 限额、最小只读安全模块代理、
不可撤销 `sys.addaudithook` 运行时审计与受控 Matplotlib 渲染。
"""

from __future__ import annotations

import argparse
import ast
import builtins
import functools
import io
import json
import math
import operator
import os
import sys
import types
from pathlib import Path
from typing import Any, Callable

try:
    import resource
except ImportError:  # pragma: no cover - 仅在非 POSIX 平台触发
    resource = None  # type: ignore[assignment]


class PlotSandboxError(ValueError):
    """绘图沙箱安全校验失败、表达式非法、脚本违规或子进程渲染超限/异常时抛出。"""


# ==============================================================================
# 1. 声明式函数图像：纯 AST 白名单数学表达式求值器（严禁调用裸 eval/exec）
# ==============================================================================

_MAX_MATH_EXPR_CHARS: int = 500
_MAX_SCRIPT_CHARS: int = 65536
_FUNCTION_SAMPLE_POINTS: int = 500
_MIN_RLIMIT_AS_SAFE_BASELINE_MB: int = 320
_MAX_OUTPUT_FSIZE_BYTES: int = 32 * 1024 * 1024
_MAX_SAFE_POW_EXPONENT_ABS: float = 1e6

_MATH_CONSTANTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}

_MATH_CALLABLES: dict[str, Callable[[float], float]] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "sqrt": math.sqrt,
    "abs": abs,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
}


def _safe_pow(left: float, right: float) -> float:
    """受控幂运算：限制超大指数、统一浮点计算防止整数幂爆炸并拒绝虚数结果。"""
    left_f = float(left)
    right_f = float(right)
    if abs(right_f) > _MAX_SAFE_POW_EXPONENT_ABS and abs(left_f) != 1.0 and left_f != 0.0:
        raise ValueError("幂指数绝对值过大，已阻止数值溢出计算")
    if left_f < 0.0 and not right_f.is_integer():
        raise ValueError("实数域内负底数不支持非整数次幂")
    result = left_f ** right_f
    if isinstance(result, complex):
        raise ValueError("实数域外幂运算结果")
    return float(result)


_BINARY_OPS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: _safe_pow,
    ast.Mod: operator.mod,
    ast.FloorDiv: operator.floordiv,
}

_UNARY_OPS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _validate_math_ast_node(node: ast.AST) -> None:
    """递归按白名单校验数学表达式 AST 节点，严格区分函数调用名与变量名上下文。"""
    if isinstance(node, ast.Constant):
        val = node.value
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise PlotSandboxError(f"数学表达式仅允许实数常量，禁止使用 {type(val).__name__}")
        if not math.isfinite(float(val)):
            raise PlotSandboxError("数学表达式禁止包含 NaN 或无穷大常量")
        return

    if isinstance(node, ast.Name):
        if node.id != "x" and node.id not in _MATH_CONSTANTS:
            raise PlotSandboxError(
                f"数学表达式包含未授权标识符 '{node.id}'，仅允许变量 x 与常量 pi/e"
            )
        return

    if isinstance(node, ast.UnaryOp):
        if type(node.op) not in _UNARY_OPS:
            raise PlotSandboxError(f"数学表达式不支持一元运算符 {type(node.op).__name__}")
        _validate_math_ast_node(node.operand)
        return

    if isinstance(node, ast.BinOp):
        if type(node.op) not in _BINARY_OPS:
            raise PlotSandboxError(f"数学表达式不支持二元运算符 {type(node.op).__name__}")
        _validate_math_ast_node(node.left)
        _validate_math_ast_node(node.right)
        return

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise PlotSandboxError("数学表达式仅允许直接调用白名单函数，禁止属性或链式调用")
        if node.func.id not in _MATH_CALLABLES:
            raise PlotSandboxError(f"数学表达式禁止调用未授权函数 '{node.func.id}'")
        if node.keywords or len(node.args) != 1 or isinstance(node.args[0], ast.Starred):
            raise PlotSandboxError(f"数学函数 '{node.func.id}' 必须且仅接收 1 个位置参数")
        _validate_math_ast_node(node.args[0])
        return

    raise PlotSandboxError(f"数学表达式包含不允许的语法结构: {type(node).__name__}")


def validate_math_expr(expr: str) -> ast.Expression:
    """解析并严格按 AST 白名单校验数学表达式（仅允许 x、数值常量与安全数学函数）。"""
    if not isinstance(expr, str):
        raise PlotSandboxError("数学函数表达式必须为字符串")
    if "\x00" in expr:
        raise PlotSandboxError("数学函数表达式包含非法空字节")
    cleaned = expr.strip()
    if not cleaned:
        raise PlotSandboxError("数学函数表达式不能为空")
    if len(cleaned) > _MAX_MATH_EXPR_CHARS:
        raise PlotSandboxError(f"数学函数表达式长度不能超过 {_MAX_MATH_EXPR_CHARS} 字符")

    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise PlotSandboxError(f"数学函数表达式语法无效: {exc.msg}") from exc

    _validate_math_ast_node(tree.body)
    return tree


def _eval_math_ast_node(node: ast.AST, x_val: float) -> float:
    """递归求值已通过白名单校验的数学表达式 AST 节点。"""
    if isinstance(node, ast.Constant):
        return float(node.value)  # type: ignore[arg-type]
    if isinstance(node, ast.Name):
        if node.id == "x":
            return float(x_val)
        return _MATH_CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp):
        operand = _eval_math_ast_node(node.operand, x_val)
        return float(_UNARY_OPS[type(node.op)](operand))
    if isinstance(node, ast.BinOp):
        left = _eval_math_ast_node(node.left, x_val)
        right = _eval_math_ast_node(node.right, x_val)
        return float(_BINARY_OPS[type(node.op)](left, right))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        arg = _eval_math_ast_node(node.args[0], x_val)
        return float(_MATH_CALLABLES[node.func.id](arg))
    raise PlotSandboxError(f"数学表达式求值遇到未授权节点: {type(node).__name__}")


def eval_math_expr_ast(tree: ast.Expression, x_val: float) -> float:
    """对合法 AST 数学表达式求值；遇到数学定义域奇点或数值溢出返回 NaN。"""
    try:
        result = _eval_math_ast_node(tree.body, x_val)
    except (ZeroDivisionError, ValueError, OverflowError, ArithmeticError):
        return math.nan
    return result if math.isfinite(result) else math.nan


# ==============================================================================
# 2. 受控脚本：安全模块白名单、静态 AST 审计与只读代理定义
# ==============================================================================

_SAFE_MATH_ATTRS: frozenset[str] = frozenset(
    {
        "pi",
        "e",
        "tau",
        "inf",
        "nan",
        "sin",
        "cos",
        "tan",
        "asin",
        "acos",
        "atan",
        "atan2",
        "sinh",
        "cosh",
        "tanh",
        "asinh",
        "acosh",
        "atanh",
        "sqrt",
        "isqrt",
        "pow",
        "exp",
        "expm1",
        "log",
        "log1p",
        "log2",
        "log10",
        "fabs",
        "floor",
        "ceil",
        "trunc",
        "degrees",
        "radians",
        "hypot",
        "dist",
        "fmod",
        "remainder",
        "modf",
        "frexp",
        "ldexp",
        "copysign",
        "isfinite",
        "isinf",
        "isnan",
        "isclose",
        "factorial",
        "comb",
        "perm",
        "gcd",
        "lcm",
        "prod",
        "fsum",
    }
)

_SAFE_PATCHES_ATTRS: frozenset[str] = frozenset(
    {
        "Circle",
        "Ellipse",
        "Rectangle",
        "Polygon",
        "Wedge",
        "Arc",
        "FancyArrow",
        "FancyArrowPatch",
        "Arrow",
        "PathPatch",
        "RegularPolygon",
        "FancyBboxPatch",
        "Annulus",
    }
)

_SAFE_NUMPY_LINALG_ATTRS: frozenset[str] = frozenset(
    {"norm", "det", "inv", "solve", "eig", "eigh", "svd", "qr", "matrix_rank", "lstsq", "cholesky"}
)

_SAFE_NUMPY_FFT_ATTRS: frozenset[str] = frozenset(
    {"fft", "ifft", "rfft", "irfft", "fft2", "ifft2", "fftfreq", "rfftfreq", "fftshift", "ifftshift"}
)

_SAFE_NUMPY_RANDOM_ATTRS: frozenset[str] = frozenset(
    {"seed", "default_rng", "rand", "randn", "randint", "uniform", "normal", "choice", "shuffle", "permutation"}
)

_SAFE_NUMPY_ATTRS: frozenset[str] = frozenset(
    {
        "pi",
        "e",
        "inf",
        "nan",
        "newaxis",
        "int32",
        "int64",
        "float32",
        "float64",
        "bool_",
        "complex128",
        "ndarray",
        "array",
        "asarray",
        "zeros",
        "ones",
        "empty",
        "full",
        "arange",
        "linspace",
        "logspace",
        "geomspace",
        "meshgrid",
        "mgrid",
        "ogrid",
        "eye",
        "identity",
        "diag",
        "tri",
        "zeros_like",
        "ones_like",
        "full_like",
        "empty_like",
        "copy",
        "reshape",
        "ravel",
        "transpose",
        "swapaxes",
        "squeeze",
        "expand_dims",
        "concatenate",
        "stack",
        "vstack",
        "hstack",
        "column_stack",
        "split",
        "hsplit",
        "vsplit",
        "tile",
        "repeat",
        "pad",
        "clip",
        "where",
        "select",
        "nonzero",
        "argwhere",
        "sort",
        "argsort",
        "unique",
        "flip",
        "roll",
        "abs",
        "absolute",
        "fabs",
        "sign",
        "sqrt",
        "cbrt",
        "square",
        "power",
        "exp",
        "exp2",
        "expm1",
        "log",
        "log2",
        "log10",
        "log1p",
        "sin",
        "cos",
        "tan",
        "arcsin",
        "arccos",
        "arctan",
        "arctan2",
        "sinh",
        "cosh",
        "tanh",
        "arcsinh",
        "arccosh",
        "arctanh",
        "degrees",
        "radians",
        "deg2rad",
        "rad2deg",
        "hypot",
        "floor",
        "ceil",
        "trunc",
        "rint",
        "round",
        "around",
        "fix",
        "mod",
        "fmod",
        "remainder",
        "sum",
        "prod",
        "cumsum",
        "cumprod",
        "diff",
        "gradient",
        "trapezoid",
        "mean",
        "average",
        "median",
        "std",
        "var",
        "min",
        "amin",
        "max",
        "amax",
        "argmin",
        "argmax",
        "ptp",
        "percentile",
        "quantile",
        "histogram",
        "bincount",
        "dot",
        "matmul",
        "cross",
        "inner",
        "outer",
        "all",
        "any",
        "allclose",
        "isclose",
        "isfinite",
        "isinf",
        "isnan",
        "nan_to_num",
        "nanmean",
        "nansum",
        "nanmin",
        "nanmax",
        "nanstd",
        "nanmedian",
        "maximum",
        "minimum",
        "fmax",
        "fmin",
        "interp",
        "polyval",
        "polyfit",
        "roots",
        "linalg",
        "fft",
        "random",
    }
)

_SAFE_PYPLOT_ATTRS: frozenset[str] = frozenset(
    {
        "plot",
        "scatter",
        "bar",
        "barh",
        "hist",
        "pie",
        "fill",
        "fill_between",
        "fill_betweenx",
        "axhline",
        "axvline",
        "axline",
        "axhspan",
        "axvspan",
        "annotate",
        "text",
        "figtext",
        "title",
        "suptitle",
        "xlabel",
        "ylabel",
        "xlim",
        "ylim",
        "xticks",
        "yticks",
        "xscale",
        "yscale",
        "grid",
        "legend",
        "axis",
        "gca",
        "gcf",
        "figure",
        "subplots",
        "subplot",
        "subplot2grid",
        "subplots_adjust",
        "tight_layout",
        "colorbar",
        "contour",
        "contourf",
        "quiver",
        "streamplot",
        "errorbar",
        "step",
        "stem",
        "boxplot",
        "violinplot",
        "polar",
        "arrow",
        "hlines",
        "vlines",
        "clabel",
        "margins",
        "minorticks_on",
        "minorticks_off",
        "tick_params",
        "box",
        "cla",
        "clf",
        "close",
        "get_fignums",
        "imshow",
        "matshow",
        "pcolormesh",
        "stackplot",
        "table",
        "show",
    }
)

# 严禁整包 `import matplotlib`，仅允许安全模块与明确受控子模块
_ALLOWED_DIRECT_IMPORT_MODULES: frozenset[str] = frozenset(
    {
        "math",
        "numpy",
        "numpy.linalg",
        "numpy.fft",
        "numpy.random",
        "matplotlib.pyplot",
        "matplotlib.patches",
    }
)

# `from <mod> import <sym>` 允许的模块及对应白名单成员
_ALLOWED_FROM_IMPORT_EXPORTS: dict[str, frozenset[str]] = {
    "math": _SAFE_MATH_ATTRS,
    "numpy": _SAFE_NUMPY_ATTRS,
    "numpy.linalg": _SAFE_NUMPY_LINALG_ATTRS,
    "numpy.fft": _SAFE_NUMPY_FFT_ATTRS,
    "numpy.random": _SAFE_NUMPY_RANDOM_ATTRS,
    "matplotlib": frozenset({"pyplot", "patches"}),
    "matplotlib.pyplot": _SAFE_PYPLOT_ATTRS,
    "matplotlib.patches": _SAFE_PATCHES_ATTRS,
}

_FORBIDDEN_SCRIPT_NAMES: frozenset[str] = frozenset(
    {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "input",
        "breakpoint",
        "exit",
        "quit",
        "help",
        "memoryview",
        "type",
        "object",
        "super",
        "classmethod",
        "staticmethod",
        "property",
        "__builtins__",
    }
)

_FORBIDDEN_ATTR_NAMES: frozenset[str] = frozenset(
    set(_FORBIDDEN_SCRIPT_NAMES)
    | {
        # 帧、生成器、协程、回溯与函数内省逃逸属性
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "cr_frame",
        "cr_code",
        "cr_await",
        "ag_frame",
        "ag_code",
        "tb_frame",
        "tb_next",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_back",
        "f_code",
        "func_globals",
        "func_code",
        "func_closure",
        "func_defaults",
        "mro",
        "subclasses",
        # str.format 属性/下标内省逃逸
        "format",
        "format_map",
        # 文件 I/O、后端切换与进程调用方法
        "savefig",
        "imsave",
        "imread",
        "loadtxt",
        "genfromtxt",
        "fromfile",
        "tofile",
        "fromregex",
        "recfromtxt",
        "recfromcsv",
        "DataSource",
        "load",
        "save",
        "savez",
        "savez_compressed",
        "memmap",
        "dump",
        "dumps",
        "system",
        "popen",
        "spawn",
        "fork",
        "execv",
        "execl",
        "switch_backend",
        "read_text",
        "write_text",
        "read_bytes",
        "write_bytes",
        "unlink",
        "rmdir",
        "mkdir",
        # Matplotlib Canvas / Print / 配置与样式加载入口
        "canvas",
        "print_png",
        "print_svg",
        "print_svgz",
        "print_jpg",
        "print_jpeg",
        "print_rgba",
        "print_raw",
        "print_pdf",
        "print_ps",
        "print_eps",
        "print_tif",
        "print_tiff",
        "print_webp",
        "print_figure",
        "print_to_buffer",
        "style",
        "rc_file",
        "rc_params",
        "rc_params_from_file",
        "rc_context",
        "rcParams",
        "rcParamsDefault",
        "rc",
        "rcdefaults",
        "matplotlib_fname",
        "get_cachedir",
        "get_configdir",
        # 传递暴露的标准库与危险子模块（Critical #1 审查覆盖）
        "bltns",
        "attrgetter",
        "itemgetter",
        "methodcaller",
        "load_module",
        "create_module",
        "exec_module",
        "find_spec",
        "urlopen",
        "urlretrieve",
        "Image",
        "PIL",
        "time",
        "operator",
        "enum",
        "urllib",
        "widgets",
        "artist",
        "textpath",
        "colors",
        "image",
        "rcsetup",
        "os",
        "sys",
        "subprocess",
        "io",
        "builtins",
        "importlib",
        "pathlib",
        "ctypes",
        "shutil",
        "socket",
        "tempfile",
        "glob",
        "pickle",
        "marshal",
        "inspect",
        "gc",
        "code",
        "threading",
        "multiprocessing",
        "atexit",
        "functools",
        "contextlib",
        "logging",
        "warnings",
        "weakref",
        "re",
        "locale",
        "pprint",
        "ctypeslib",
        "distutils",
        "f2py",
        "testing",
        "texmanager",
        "dviread",
        "backends",
        "backend_bases",
        "backend_managers",
        "backend_tools",
        "cbook",
        "font_manager",
        "ft2font",
        "matplotlib",
        # 延迟回调注册与格式化器模板内省入口（New Important #2 & #3）
        "callbacks",
        "connect",
        "mpl_connect",
        "mpl_disconnect",
        "set_major_formatter",
        "set_minor_formatter",
        "set_formatter",
        "FormatStrFormatter",
        "StrMethodFormatter",
        "FuncFormatter",
        "formatter",
        "update_from",
        "add_callback",
        "add_axobserver",
        "update",
        "pie_label",
        "secondary_xaxis",
        "secondary_yaxis",
    }
)

_FORBIDDEN_SCRIPT_AST_NODES: tuple[type[ast.AST], ...] = tuple(
    node_cls
    for node_cls in (
        ast.ClassDef,
        ast.AsyncFunctionDef,
        ast.AsyncFor,
        ast.AsyncWith,
        ast.Await,
        ast.Yield,
        ast.YieldFrom,
        ast.GeneratorExp,
        ast.Try,
        ast.ExceptHandler,
        getattr(ast, "TryStar", None),
        ast.Global,
        ast.Nonlocal,
        ast.Delete,
        ast.With,
        getattr(ast, "Match", None),
        getattr(ast, "MatchValue", None),
        getattr(ast, "MatchSingleton", None),
        getattr(ast, "MatchSequence", None),
        getattr(ast, "MatchMapping", None),
        getattr(ast, "MatchClass", None),
        getattr(ast, "MatchStar", None),
        getattr(ast, "MatchAs", None),
        getattr(ast, "MatchOr", None),
    )
    if node_cls is not None
)


def _validate_direct_import(module_name: str) -> None:
    """严格白名单校验 `import <module>`，禁止整包 `import matplotlib` 与未授权模块。"""
    clean_mod = (module_name or "").strip()
    if clean_mod not in _ALLOWED_DIRECT_IMPORT_MODULES:
        raise PlotSandboxError(
            f"受控脚本禁止直接导入模块 '{clean_mod}'，仅允许 math / numpy / matplotlib.pyplot / matplotlib.patches"
        )


def _validate_from_import(module_name: str, imported_symbols: list[str]) -> None:
    """严格白名单校验 `from <module> import <symbols>`。"""
    clean_mod = (module_name or "").strip()
    allowed_syms = _ALLOWED_FROM_IMPORT_EXPORTS.get(clean_mod)
    if allowed_syms is None:
        raise PlotSandboxError(
            f"受控脚本禁止从模块 '{clean_mod}' 导入任何成员"
        )
    for sym in imported_symbols:
        if sym == "*":
            raise PlotSandboxError("受控脚本禁止使用通配符导入 'from ... import *'")
        if sym.startswith("_") or sym in _FORBIDDEN_ATTR_NAMES or sym not in allowed_syms:
            raise PlotSandboxError(f"受控脚本禁止从 '{clean_mod}' 导入未授权成员 '{sym}'")


def _is_safe_literal_coord_expr(node: ast.AST) -> bool:
    """判断 annotate 的 xycoords/textcoords AST 参数是否为纯常量字符串或二元数字元组。"""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, int, float)) and not isinstance(node.value, bool)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return isinstance(node.operand, ast.Constant) and isinstance(
            node.operand.value, (int, float)
        ) and not isinstance(node.operand.value, bool)
    if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
        return all(_is_safe_literal_coord_expr(item) for item in node.elts)
    return False


def validate_safe_plot_script(code: str) -> None:
    """静态 AST 白名单审查受控绘图脚本，全面拦截危险导入、内建调用与沙箱逃逸向量。"""
    if not isinstance(code, str):
        raise PlotSandboxError("受控绘图脚本必须为字符串")
    if "\x00" in code:
        raise PlotSandboxError("受控绘图脚本包含非法空字节")
    stripped = code.strip()
    if not stripped:
        raise PlotSandboxError("受控绘图脚本内容不能为空")
    if len(code) > _MAX_SCRIPT_CHARS:
        raise PlotSandboxError(f"受控绘图脚本长度超出安全限制（最大 {_MAX_SCRIPT_CHARS} 字符）")

    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise PlotSandboxError(f"受控绘图脚本存在语法错误（第 {exc.lineno} 行）: {exc.msg}") from exc

    for node in ast.walk(tree):
        if isinstance(node, _FORBIDDEN_SCRIPT_AST_NODES):
            raise PlotSandboxError(
                f"受控绘图脚本禁止使用语法结构 '{type(node).__name__}'（存在沙箱逃逸风险）"
            )

        if isinstance(node, ast.Import):
            for alias in node.names:
                _validate_direct_import(alias.name)
                if alias.asname and (alias.asname.startswith("_") or alias.asname in _FORBIDDEN_SCRIPT_NAMES):
                    raise PlotSandboxError(f"受控脚本禁止使用受限导入别名 '{alias.asname}'")
            continue

        if isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                raise PlotSandboxError("受控脚本禁止使用相对路径导入")
            symbols = [alias.name for alias in node.names]
            _validate_from_import(node.module, symbols)
            for alias in node.names:
                if alias.asname and (alias.asname.startswith("_") or alias.asname in _FORBIDDEN_SCRIPT_NAMES):
                    raise PlotSandboxError(f"受控脚本禁止使用受限导入别名 '{alias.asname}'")
            continue

        if isinstance(node, ast.Attribute):
            attr = node.attr
            if attr.startswith("__") or attr.endswith("__"):
                raise PlotSandboxError(f"受控脚本禁止访问双下划线属性 '{attr}'（防沙箱逃逸）")
            if attr.startswith("_") or attr in _FORBIDDEN_ATTR_NAMES:
                raise PlotSandboxError(f"受控脚本禁止访问受限内部属性或敏感方法 '{attr}'")
            continue

        if isinstance(node, ast.Name):
            ident = node.id
            if ident.startswith("__") or ident.endswith("__") or ident in _FORBIDDEN_SCRIPT_NAMES:
                raise PlotSandboxError(f"受控脚本禁止使用危险内建或双下划线名称 '{ident}'")
            continue

        if isinstance(node, ast.FunctionDef):
            if node.name.startswith("_") or node.name in _FORBIDDEN_SCRIPT_NAMES:
                raise PlotSandboxError(f"受控脚本禁止定义受限函数名 '{node.name}'")
            continue

        if isinstance(node, ast.arg):
            if node.arg.startswith("_") or node.arg in _FORBIDDEN_SCRIPT_NAMES:
                raise PlotSandboxError(f"受控脚本禁止使用受限参数名 '{node.arg}'")
            continue

        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_SCRIPT_NAMES:
                raise PlotSandboxError(f"受控脚本禁止调用危险函数 '{node.func.id}'")
            if isinstance(node.func, ast.Attribute) and node.func.attr in _FORBIDDEN_ATTR_NAMES:
                raise PlotSandboxError(f"受控脚本禁止调用受限方法 '{node.func.attr}'")
            for kw in node.keywords:
                if kw.arg is None:
                    raise PlotSandboxError("受控脚本禁止使用 '**kwargs' 动态关键字参数解包")
                if kw.arg in ("major_formatter", "minor_formatter", "format", "formatter"):
                    raise PlotSandboxError(
                        f"受控脚本禁止传入 '{kw.arg}' 关键字参数（防延迟回调或隐式模板内省旁路）"
                    )
                if kw.arg == "functions":
                    raise PlotSandboxError(
                        "受控脚本禁止传入 'functions' 关键字参数（防延迟坐标缩放回调）"
                    )
                if kw.arg in ("xycoords", "textcoords") and not _is_safe_literal_coord_expr(kw.value):
                    raise PlotSandboxError(
                        f"受控脚本的 '{kw.arg}' 仅允许纯常量字符串或二元常量坐标"
                    )
                if kw.arg == "fmt":
                    if (
                        not isinstance(kw.value, ast.Constant)
                        or not isinstance(kw.value.value, str)
                        or "{" in kw.value.value
                    ):
                        raise PlotSandboxError(
                            "受控脚本的 'fmt' 仅允许不含花括号的纯常量格式字符串"
                        )


class _SafeModuleProxy:
    """不可变最小只读安全命名空间代理，彻底隔离原始模块隐藏子模块与危险属性。"""

    __slots__ = ("_proxy_name", "_exports")

    def __init__(self, proxy_name: str, exports: dict[str, Any]) -> None:
        object.__setattr__(self, "_proxy_name", proxy_name)
        object.__setattr__(self, "_exports", dict(exports))

    def __getattr__(self, item: str) -> Any:
        exports: dict[str, Any] = object.__getattribute__(self, "_exports")
        proxy_name: str = object.__getattribute__(self, "_proxy_name")
        if item.startswith("_") or item not in exports:
            raise PlotSandboxError(
                f"受控脚本禁止访问安全代理 '{proxy_name}' 的未授权属性 '{item}'"
            )
        return exports[item]

    def __setattr__(self, name: str, value: Any) -> None:
        proxy_name: str = object.__getattribute__(self, "_proxy_name")
        raise PlotSandboxError(f"受控脚本禁止修改只读安全代理 '{proxy_name}' 属性 '{name}'")

    def __delattr__(self, name: str) -> None:
        proxy_name: str = object.__getattribute__(self, "_proxy_name")
        raise PlotSandboxError(f"受控脚本禁止删除只读安全代理 '{proxy_name}' 属性 '{name}'")

    def __dir__(self) -> list[str]:
        exports: dict[str, Any] = object.__getattribute__(self, "_exports")
        return sorted(exports.keys())

    def __repr__(self) -> str:
        proxy_name: str = object.__getattribute__(self, "_proxy_name")
        return f"<SafeModuleProxy '{proxy_name}'>"


def _noop_show(*_args: Any, **_kwargs: Any) -> None:
    """在非交互式 Agg 沙箱中静默忽略 plt.show() 调用，防止触发告警。"""
    return None


def _pick_exports(source: Any, allowed_names: frozenset[str], overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """按白名单名称列表从模块提取安全公开成员字典。"""
    exports: dict[str, Any] = {}
    for name in allowed_names:
        if overrides and name in overrides:
            exports[name] = overrides[name]
        elif hasattr(source, name):
            exports[name] = getattr(source, name)
    return exports


def _build_safe_module_proxies(
    plt_mod: Any,
    np_mod: Any,
    math_mod: Any,
    patches_mod: Any,
) -> dict[str, _SafeModuleProxy]:
    """构造 math / numpy / matplotlib.pyplot / matplotlib.patches 最小只读安全代理树。"""
    safe_math = _SafeModuleProxy("math", _pick_exports(math_mod, _SAFE_MATH_ATTRS))
    safe_patches = _SafeModuleProxy("matplotlib.patches", _pick_exports(patches_mod, _SAFE_PATCHES_ATTRS))
    safe_plt = _SafeModuleProxy(
        "matplotlib.pyplot",
        _pick_exports(plt_mod, _SAFE_PYPLOT_ATTRS, overrides={"show": _noop_show}),
    )

    safe_np_linalg = _SafeModuleProxy(
        "numpy.linalg", _pick_exports(np_mod.linalg, _SAFE_NUMPY_LINALG_ATTRS)
    )
    safe_np_fft = _SafeModuleProxy("numpy.fft", _pick_exports(np_mod.fft, _SAFE_NUMPY_FFT_ATTRS))
    safe_np_random = _SafeModuleProxy(
        "numpy.random", _pick_exports(np_mod.random, _SAFE_NUMPY_RANDOM_ATTRS)
    )
    safe_np = _SafeModuleProxy(
        "numpy",
        _pick_exports(
            np_mod,
            _SAFE_NUMPY_ATTRS,
            overrides={
                "linalg": safe_np_linalg,
                "fft": safe_np_fft,
                "random": safe_np_random,
            },
        ),
    )

    # 顶层 matplotlib 虚拟包代理：仅挂载 pyplot 与 patches，严禁暴露任何其他子模块
    safe_mpl_root = _SafeModuleProxy(
        "matplotlib",
        {"pyplot": safe_plt, "patches": safe_patches},
    )

    return {
        "math": safe_math,
        "numpy": safe_np,
        "numpy.linalg": safe_np_linalg,
        "numpy.fft": safe_np_fft,
        "numpy.random": safe_np_random,
        "matplotlib": safe_mpl_root,
        "matplotlib.pyplot": safe_plt,
        "matplotlib.patches": safe_patches,
    }


# ==============================================================================
# 3. 不可撤销运行时 sys.addaudithook 纵深防线
# ==============================================================================

_AUDIT_BLOCKED_EVENT_PREFIXES: tuple[str, ...] = (
    "subprocess.",
    "socket.",
    "urllib.",
    "http.client.",
    "ftplib.",
    "smtplib.",
    "ctypes.",
    "shutil.",
    "webbrowser.",
)

_AUDIT_BLOCKED_EXACT_EVENTS: frozenset[str] = frozenset(
    {
        "os.system",
        "os.posix_spawn",
        "os.posix_spawnp",
        "os.fork",
        "os.forkpty",
        "os.exec",
        "os.spawn",
        "os.remove",
        "os.unlink",
        "os.rename",
        "os.replace",
        "os.mkdir",
        "os.makedirs",
        "os.rmdir",
        "os.chmod",
        "os.chown",
        "os.symlink",
        "os.link",
        "os.kill",
        "os.listdir",
        "os.scandir",
        "os.walk",
        "code.__new__",
        "sys.addaudithook",
        "sys._getframe",
        "builtins.input",
        "compile",
    }
)

_AUDIT_FORBIDDEN_GETATTR_NAMES: frozenset[str] = frozenset(
    {
        "__subclasses__",
        "__bases__",
        "__mro__",
        "__builtins__",
        "__globals__",
        "__closure__",
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "cr_frame",
        "cr_code",
        "cr_await",
        "ag_frame",
        "ag_code",
        "tb_frame",
        "tb_next",
        "f_back",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_code",
        "bltns",
        "attrgetter",
        "itemgetter",
        "methodcaller",
        "load_module",
        "create_module",
        "exec_module",
        "find_spec",
    }
)

_AUDIT_ALLOWED_IMPORT_EXACT: frozenset[str] = frozenset(
    {
        "math",
        "numpy",
        "numpy.linalg",
        "numpy.fft",
        "numpy.random",
        "matplotlib",
        "matplotlib.pyplot",
        "matplotlib.patches",
        "contourpy",
    }
)


def _is_path_within(candidate: Path, allowed_dirs: tuple[Path, ...]) -> bool:
    """判断解析后的真实路径是否位于允许的只读目录集合之内。"""
    for base in allowed_dirs:
        if candidate == base or candidate.is_relative_to(base):
            return True
    return False


def _install_sandbox_audit_hook(
    *,
    allowed_output_path: Path,
    allowed_readonly_dirs: tuple[Path, ...],
) -> Callable[[str, Any], None]:
    """安装不可撤销的 sys.addaudithook 审计钩子，返回闭包的内部阶段控制回调。"""
    resolved_output = allowed_output_path.resolve()
    state: dict[str, Any] = {
        "phase": "idle",
        "allowed_code_obj": None,
        "exec_consumed": False,
    }

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        phase = state["phase"]
        if phase == "idle":
            return

        if event in _AUDIT_BLOCKED_EXACT_EVENTS or any(
            event.startswith(prefix) for prefix in _AUDIT_BLOCKED_EVENT_PREFIXES
        ):
            raise PlotSandboxError(f"运行时安全审计拦截高危系统操作: {event}")

        if event == "exec":
            code_obj = args[0] if args else None
            if (
                phase == "script"
                and not state["exec_consumed"]
                and state["allowed_code_obj"] is not None
                and code_obj is state["allowed_code_obj"]
            ):
                state["exec_consumed"] = True
                return
            raise PlotSandboxError("运行时安全审计禁止受控脚本动态执行未审计代码块")

        if event == "object.__getattr__":
            attr_name = args[1] if len(args) > 1 else None
            if (
                phase in ("script", "save")
                and isinstance(attr_name, str)
                and attr_name in _AUDIT_FORBIDDEN_GETATTR_NAMES
            ):
                raise PlotSandboxError(f"运行时安全审计禁止访问敏感内省属性 '{attr_name}'")
            return

        if event == "object.__setattr__":
            attr_name = args[1] if len(args) > 1 else None
            if (
                phase in ("script", "save")
                and isinstance(attr_name, str)
                and (attr_name.startswith("__") or attr_name in _AUDIT_FORBIDDEN_GETATTR_NAMES)
            ):
                raise PlotSandboxError(f"运行时安全审计禁止篡改敏感属性 '{attr_name}'")
            return

        if event == "import":
            mod_name = str(args[0]) if args else ""
            if phase == "save":
                raise PlotSandboxError(f"运行时安全审计禁止保存阶段动态导入模块 '{mod_name}'")
            if phase == "script":
                if mod_name in _AUDIT_ALLOWED_IMPORT_EXACT:
                    return
                if mod_name.startswith("PIL.") or mod_name.startswith("contourpy."):
                    return
                raise PlotSandboxError(f"运行时安全审计禁止受控脚本动态导入模块 '{mod_name}'")
            return

        if event == "open":
            raw_path = args[0] if args else None
            raw_mode = args[1] if len(args) > 1 else "r"
            if not isinstance(raw_path, (str, bytes, os.PathLike)):
                raise PlotSandboxError("运行时安全审计禁止通过整数文件描述符直接打开文件")

            path_str = os.fsdecode(raw_path)
            try:
                resolved_path = Path(path_str).resolve()
            except OSError as exc:
                raise PlotSandboxError(f"运行时安全审计拒绝无效文件路径访问: {path_str}") from exc

            mode_str = str(raw_mode or "r")
            is_write_mode = any(flag in mode_str for flag in ("w", "a", "x", "+"))
            if is_write_mode:
                if phase == "save" and resolved_path == resolved_output:
                    return
                raise PlotSandboxError(f"运行时安全审计禁止向非授权路径写入文件: {path_str}")

            if phase == "save" and resolved_path == resolved_output:
                return
            if _is_path_within(resolved_path, allowed_readonly_dirs):
                return
            raise PlotSandboxError(f"运行时安全审计禁止读取非白名单路径文件: {path_str}")

    sys.addaudithook(_audit_hook)

    def _set_phase(next_phase: str, allowed_code_obj: Any = None) -> None:
        state["phase"] = next_phase
        state["allowed_code_obj"] = allowed_code_obj
        state["exec_consumed"] = False

    return _set_phase


# ==============================================================================
# 4. 子进程资源隔离、声明式边界裁剪与 Matplotlib 图形渲染
# ==============================================================================

def _set_rlimit_clamped(limit_kind: int, soft: int, hard: int | None = None) -> None:
    """在系统当前 hard limit 允许范围内安全下调资源上限，防止容器预设上限导致 ValueError。"""
    if resource is None:
        return
    try:
        _, cur_hard = resource.getrlimit(limit_kind)
        target_hard = soft if hard is None else hard
        if cur_hard != resource.RLIM_INFINITY:
            target_hard = min(target_hard, cur_hard)
            soft = min(soft, target_hard)
        resource.setrlimit(limit_kind, (soft, target_hard))
    except (ValueError, OSError):
        pass


def _read_current_proc_mem_bytes() -> tuple[int, int]:
    """从 Linux /proc/self/status 读取当前进程 (VmSize, VmData) 字节数。"""
    status_path = Path("/proc/self/status")
    if not status_path.is_file():
        return 0, 0
    vm_size_bytes = 0
    vm_data_bytes = 0
    try:
        for line in status_path.read_text(encoding="ascii").splitlines():
            if line.startswith("VmSize:"):
                parts = line.split()
                if len(parts) >= 2:
                    vm_size_bytes = int(parts[1]) * 1024
            elif line.startswith("VmData:"):
                parts = line.split()
                if len(parts) >= 2:
                    vm_data_bytes = int(parts[1]) * 1024
    except (OSError, ValueError):
        return 0, 0
    return vm_size_bytes, vm_data_bytes


def _apply_pre_import_limits(timeout_seconds: float, max_memory_mb: int) -> None:
    """在导入 numpy/matplotlib 前应用 CPU、CoreDump、文件大小及高阈值 RLIMIT_AS 上限。"""
    cpu_seconds = max(1, math.ceil(timeout_seconds))
    if resource is None:
        return
    _set_rlimit_clamped(resource.RLIMIT_CPU, cpu_seconds, cpu_seconds)
    _set_rlimit_clamped(resource.RLIMIT_CORE, 0, 0)
    _set_rlimit_clamped(resource.RLIMIT_FSIZE, _MAX_OUTPUT_FSIZE_BYTES, _MAX_OUTPUT_FSIZE_BYTES)

    max_bytes = int(max_memory_mb) * 1024 * 1024
    if max_memory_mb >= _MIN_RLIMIT_AS_SAFE_BASELINE_MB:
        _set_rlimit_clamped(resource.RLIMIT_AS, max_bytes, max_bytes)


def _apply_post_import_memory_limit(max_memory_mb: int) -> None:
    """对于低于共享库映射基线的低内存阈值，按 基线 + 配额 锁定 RLIMIT_AS 与 RLIMIT_DATA。"""
    if resource is None or max_memory_mb >= _MIN_RLIMIT_AS_SAFE_BASELINE_MB:
        return
    max_bytes = int(max_memory_mb) * 1024 * 1024
    current_vm, current_data = _read_current_proc_mem_bytes()
    if current_vm > 0:
        target_as = current_vm + max_bytes
        _set_rlimit_clamped(resource.RLIMIT_AS, target_as, target_as)
    if current_data > 0:
        target_data = current_data + max_bytes
        _set_rlimit_clamped(resource.RLIMIT_DATA, target_data, target_data)


def _coerce_finite_float(value: Any, label: str) -> float:
    """校验并转换为有限浮点数。"""
    if isinstance(value, bool) or value is None:
        raise PlotSandboxError(f"{label} 必须为有限数值")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise PlotSandboxError(f"{label} 数值格式无效: {value!r}") from exc
    if not math.isfinite(num):
        raise PlotSandboxError(f"{label} 不能为 NaN 或无穷大")
    return num


def _clip_segment_to_y_interval(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    low: float,
    high: float,
) -> tuple[float, float, float, float, bool] | None:
    """使用 1D 参数方程对线段 [(x0, y0), (x1, y1)] 进行 [low, high] 纵轴区间裁剪。"""
    dy = y1 - y0
    t0 = 0.0
    t1 = 1.0

    for p, q in ((-dy, y0 - low), (dy, high - y0)):
        if p == 0.0:
            if q < 0.0:
                return None
        else:
            ratio = q / p
            if p < 0.0:
                if ratio > t1:
                    return None
                if ratio > t0:
                    t0 = ratio
            else:
                if ratio < t0:
                    return None
                if ratio < t1:
                    t1 = ratio

    cx0 = x0 + t0 * (x1 - x0)
    cy0 = y0 + t0 * dy
    cx1 = x0 + t1 * (x1 - x0)
    cy1 = y0 + t1 * dy
    if math.isfinite(low):
        cy0 = max(low, cy0)
        cy1 = max(low, cy1)
    if math.isfinite(high):
        cy0 = min(high, cy0)
        cy1 = min(high, cy1)
    return cx0, cy0, cx1, cy1, (t1 < 1.0)


def _clip_curve_to_y_bounds(
    xs: list[float],
    ys: list[float],
    y_min: float | None,
    y_max: float | None,
) -> tuple[list[float], list[float]]:
    """当显式设置 y_min/y_max 时裁剪曲线采样序列，插入精确边界交点并断开越界线段。"""
    if y_min is None and y_max is None:
        return xs, ys

    low = float(y_min) if y_min is not None else -math.inf
    high = float(y_max) if y_max is not None else math.inf

    out_x: list[float] = []
    out_y: list[float] = []
    segment_open = False

    def _push_break() -> None:
        nonlocal segment_open
        if segment_open:
            out_x.append(math.nan)
            out_y.append(math.nan)
            segment_open = False

    for idx in range(len(xs) - 1):
        x0, y0 = xs[idx], ys[idx]
        x1, y1 = xs[idx + 1], ys[idx + 1]
        if not (math.isfinite(y0) and math.isfinite(y1)):
            if math.isfinite(y0) and low <= y0 <= high:
                if not segment_open:
                    out_x.append(x0)
                    out_y.append(y0)
                    segment_open = True
            _push_break()
            continue

        clipped = _clip_segment_to_y_interval(x0, y0, x1, y1, low, high)
        if clipped is None:
            _push_break()
            continue

        cx0, cy0, cx1, cy1, exited_at_end = clipped
        if not segment_open:
            out_x.append(cx0)
            out_y.append(cy0)
            segment_open = True
        elif abs(out_x[-1] - cx0) > 1e-12 or abs(out_y[-1] - cy0) > 1e-12:
            _push_break()
            out_x.append(cx0)
            out_y.append(cy0)
            segment_open = True

        out_x.append(cx1)
        out_y.append(cy1)
        if exited_at_end:
            _push_break()

    if len(xs) == 1 and math.isfinite(ys[0]) and low <= ys[0] <= high:
        out_x.append(xs[0])
        out_y.append(ys[0])

    return out_x, out_y


def _render_function_spec(payload: dict[str, Any], plt: Any, np: Any) -> Any:
    """渲染声明式函数图像规格（仅使用纯 AST 白名单求值器逐点计算并精准裁剪越界曲线）。"""
    x_min = _coerce_finite_float(payload["x_min"], "x_min")
    x_max = _coerce_finite_float(payload["x_max"], "x_max")
    if x_min >= x_max:
        raise PlotSandboxError("函数绘图区间非法：x_min 必须严格小于 x_max")

    y_min = payload.get("y_min")
    y_max = payload.get("y_max")
    if y_min is not None:
        y_min = _coerce_finite_float(y_min, "y_min")
    if y_max is not None:
        y_max = _coerce_finite_float(y_max, "y_max")
    if y_min is not None and y_max is not None and y_min >= y_max:
        raise PlotSandboxError("函数绘图纵轴范围非法：y_min 必须严格小于 y_max")

    curves = payload.get("curves") or []
    if not curves:
        raise PlotSandboxError("函数绘图至少需要提供一条曲线")

    fig, ax = plt.subplots(figsize=(6.4, 4.4))
    xs = [float(val) for val in np.linspace(x_min, x_max, _FUNCTION_SAMPLE_POINTS)]
    has_legend = False

    for curve in curves:
        expr_str = str(curve.get("expr") or "")
        tree = validate_math_expr(expr_str)
        ys = [eval_math_expr_ast(tree, x_val) for x_val in xs]
        if not any(math.isfinite(y_val) for y_val in ys):
            raise PlotSandboxError(f"函数表达式 '{expr_str}' 在区间 [{x_min}, {x_max}] 内无有效实数点")

        plot_xs, plot_ys = _clip_curve_to_y_bounds(xs, ys, y_min, y_max)
        if not any(math.isfinite(y_val) for y_val in plot_ys):
            plot_xs, plot_ys = [math.nan], [math.nan]

        raw_label = str(curve.get("label") or "").strip()
        color = str(curve.get("color") or "#2563eb").strip() or "#2563eb"
        if raw_label:
            ax.plot(plot_xs, plot_ys, label=raw_label, color=color, linewidth=2.0)
            has_legend = True
        else:
            ax.plot(plot_xs, plot_ys, color=color, linewidth=2.0)

    # 绘制参考坐标零轴线
    ax.axhline(0.0, color="#64748b", linewidth=0.9, zorder=1)
    ax.axvline(0.0, color="#64748b", linewidth=0.9, zorder=1)

    for pt in payload.get("points") or []:
        if not isinstance(pt, dict):
            continue
        if "coords" in pt and isinstance(pt["coords"], (list, tuple)) and len(pt["coords"]) == 2:
            px = _coerce_finite_float(pt["coords"][0], "标注点 x")
            py = _coerce_finite_float(pt["coords"][1], "标注点 y")
        else:
            px = _coerce_finite_float(pt.get("x"), "标注点 x")
            py = _coerce_finite_float(pt.get("y"), "标注点 y")
        p_color = str(pt.get("color") or "#dc2626").strip() or "#dc2626"
        p_label = str(pt.get("label") or pt.get("name") or "").strip()
        ax.scatter([px], [py], color=p_color, s=36, zorder=5)
        if p_label:
            ax.annotate(
                p_label,
                (px, py),
                xytext=(6, 6),
                textcoords="offset points",
                fontsize=9,
            )

    ax.set_xlim(x_min, x_max)
    if y_min is not None or y_max is not None:
        ax.set_ylim(bottom=y_min, top=y_max)
    if bool(payload.get("grid", True)):
        ax.grid(True, linestyle="--", alpha=0.45)
    if has_legend:
        ax.legend(framealpha=0.9)

    title = str(payload.get("title") or "").strip()
    if title:
        ax.set_title(title, pad=12)
    fig.tight_layout()
    return fig


def _render_stat_spec(payload: dict[str, Any], plt: Any, np: Any) -> Any:
    """渲染声明式统计图表规格（bar / line / pie / hist）。"""
    chart_type = str(payload.get("chart_type") or "bar").strip().lower()
    raw_values = payload.get("values") or []
    if not raw_values:
        raise PlotSandboxError("统计图 values 列表不能为空")
    values = [_coerce_finite_float(v, "统计数值") for v in raw_values]
    raw_labels = [str(item) for item in (payload.get("labels") or [])]

    fig, ax = plt.subplots(figsize=(6.4, 4.4))

    if chart_type in ("bar", "line"):
        labels = raw_labels if raw_labels else [str(i + 1) for i in range(len(values))]
        if len(labels) != len(values):
            raise PlotSandboxError("统计图 labels 与 values 长度必须一致")
        x_pos = np.arange(len(values))
        if chart_type == "bar":
            ax.bar(x_pos, values, color="#3b82f6", width=0.58, edgecolor="#1d4ed8")
            ax.grid(True, axis="y", linestyle="--", alpha=0.4)
        else:
            ax.plot(x_pos, values, marker="o", color="#2563eb", linewidth=2.0)
            ax.grid(True, linestyle="--", alpha=0.4)
        ax.set_xticks(x_pos)
        ax.set_xticklabels(labels)
    elif chart_type == "pie":
        if any(v < 0.0 for v in values) or sum(values) <= 0.0:
            raise PlotSandboxError("饼图数据必须全部为非负数且总和大于 0")
        labels = raw_labels if raw_labels else [str(i + 1) for i in range(len(values))]
        if len(labels) != len(values):
            raise PlotSandboxError("饼图 labels 与 values 长度必须一致")
        ax.pie(values, labels=labels, autopct="%1.1f%%", startangle=90)
        ax.axis("equal")
    elif chart_type == "hist":
        bins = "auto" if len(set(values)) > 1 else 1
        ax.hist(values, bins=bins, color="#3b82f6", edgecolor="#ffffff", alpha=0.88)
        ax.grid(True, axis="y", linestyle="--", alpha=0.4)
    else:
        raise PlotSandboxError(f"不支持的统计图表类型: {chart_type}")

    x_label = str(payload.get("x_label") or "").strip()
    y_label = str(payload.get("y_label") or "").strip()
    if chart_type != "pie":
        if x_label:
            ax.set_xlabel(x_label)
        if y_label:
            ax.set_ylabel(y_label)

    title = str(payload.get("title") or "").strip()
    if title:
        ax.set_title(title, pad=12)
    fig.tight_layout()
    return fig


def _resolve_circle_center_and_radius(
    circle: dict[str, Any],
    points_map: dict[str, tuple[float, float]],
) -> tuple[float, float, float]:
    """解析几何圆规格的圆心坐标与半径。"""
    if "center" in circle:
        center = circle["center"]
        if isinstance(center, str):
            key = center.strip()
            if key not in points_map:
                raise PlotSandboxError(f"几何圆圆心引用了不存在的点 '{key}'")
            cx, cy = points_map[key]
        elif isinstance(center, (list, tuple)) and len(center) == 2:
            cx = _coerce_finite_float(center[0], "圆心 x")
            cy = _coerce_finite_float(center[1], "圆心 y")
        else:
            raise PlotSandboxError(f"几何圆圆心格式无效: {center!r}")
    elif "cx" in circle and "cy" in circle:
        cx = _coerce_finite_float(circle["cx"], "圆心 cx")
        cy = _coerce_finite_float(circle["cy"], "圆心 cy")
    else:
        raise PlotSandboxError("几何圆必须提供 center 或 cx/cy 字段")

    raw_radius = circle.get("radius", circle.get("r"))
    radius = _coerce_finite_float(raw_radius, "几何圆半径")
    if radius <= 0.0:
        raise PlotSandboxError("几何圆半径必须大于 0")
    return cx, cy, radius


def _render_geometry_spec(payload: dict[str, Any], plt: Any, patches: Any) -> Any:
    """渲染声明式平面几何图形（点、线段、多边形与圆）。"""
    raw_points = payload.get("points") or {}
    points_map: dict[str, tuple[float, float]] = {}
    for name, coords in raw_points.items():
        if not isinstance(coords, (list, tuple)) or len(coords) != 2:
            raise PlotSandboxError(f"几何顶点 '{name}' 坐标格式无效")
        px = _coerce_finite_float(coords[0], f"顶点 {name} x")
        py = _coerce_finite_float(coords[1], f"顶点 {name} y")
        points_map[str(name)] = (px, py)

    segments = payload.get("segments") or []
    polygons = payload.get("polygons") or []
    circles = payload.get("circles") or []
    if not (points_map or segments or polygons or circles):
        raise PlotSandboxError("平面几何绘图至少需要包含点、线段、多边形或圆")

    fig, ax = plt.subplots(figsize=(5.6, 5.6))

    bounds_x: list[float] = [coords[0] for coords in points_map.values()]
    bounds_y: list[float] = [coords[1] for coords in points_map.values()]

    for poly_names in polygons:
        if len(poly_names) < 3:
            raise PlotSandboxError("多边形至少需要 3 个顶点")
        poly_coords: list[tuple[float, float]] = []
        for pname in poly_names:
            key = str(pname)
            if key not in points_map:
                raise PlotSandboxError(f"多边形引用了未定义顶点 '{key}'")
            poly_coords.append(points_map[key])
        fill_patch = patches.Polygon(
            poly_coords,
            closed=True,
            facecolor="#dbeafe",
            edgecolor="none",
            alpha=0.35,
            zorder=2,
        )
        edge_patch = patches.Polygon(
            poly_coords,
            closed=True,
            fill=False,
            edgecolor="#0f172a",
            linewidth=1.8,
            zorder=3,
        )
        ax.add_patch(fill_patch)
        ax.add_patch(edge_patch)

    for seg in segments:
        if not isinstance(seg, (list, tuple)) or len(seg) != 2:
            raise PlotSandboxError("几何线段必须包含两个顶点名称")
        p1, p2 = str(seg[0]), str(seg[1])
        if p1 not in points_map or p2 not in points_map:
            raise PlotSandboxError(f"几何线段引用了未定义顶点: ({p1}, {p2})")
        x1, y1 = points_map[p1]
        x2, y2 = points_map[p2]
        ax.plot([x1, x2], [y1, y2], color="#0f172a", linewidth=1.8, zorder=3)

    for circle in circles:
        if not isinstance(circle, dict):
            raise PlotSandboxError("几何圆定义必须为字典对象")
        cx, cy, radius = _resolve_circle_center_and_radius(circle, points_map)
        color = str(circle.get("color") or "#2563eb").strip() or "#2563eb"
        linestyle = str(circle.get("linestyle") or "-").strip() or "-"
        fill = bool(circle.get("fill", False))
        alpha = _coerce_finite_float(circle.get("alpha", 1.0), "几何圆透明度")
        patch = patches.Circle(
            (cx, cy),
            radius,
            fill=fill,
            facecolor=color if fill else "none",
            edgecolor=color,
            linestyle=linestyle,
            linewidth=1.6,
            alpha=alpha,
            zorder=2,
        )
        ax.add_patch(patch)
        bounds_x.extend([cx - radius, cx + radius])
        bounds_y.extend([cy - radius, cy + radius])

    for name, (px, py) in points_map.items():
        ax.scatter([px], [py], color="#0f172a", s=28, zorder=5)
        ax.annotate(
            name,
            (px, py),
            xytext=(6, 6),
            textcoords="offset points",
            fontsize=11,
            fontweight="bold",
            zorder=6,
        )

    ax.set_aspect("equal", adjustable="datalim")
    if bounds_x and bounds_y:
        min_x, max_x = min(bounds_x), max(bounds_x)
        min_y, max_y = min(bounds_y), max(bounds_y)
        span = max(max_x - min_x, max_y - min_y, 1.0)
        pad = span * 0.16
        ax.set_xlim(min_x - pad, max_x + pad)
        ax.set_ylim(min_y - pad, max_y + pad)

    if bool(payload.get("show_axes", True)):
        ax.grid(True, linestyle="--", alpha=0.35)
    else:
        ax.axis("off")

    title = str(payload.get("title") or "").strip()
    if title:
        ax.set_title(title, pad=12)
    fig.tight_layout()
    return fig


def _build_safe_builtins(proxies: dict[str, _SafeModuleProxy]) -> dict[str, Any]:
    """构造受控脚本执行期最小安全内建命名空间，且 __import__ 仅返回安全代理。"""

    def _safe_import(
        name: str,
        _globals_dict: dict[str, Any] | None = None,
        _locals_dict: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] | list[str] = (),
        level: int = 0,
    ) -> Any:
        if level != 0:
            raise PlotSandboxError("受控脚本禁止相对路径导入")
        if fromlist:
            symbols = [str(sym) for sym in fromlist]
            _validate_from_import(name, symbols)
            target_proxy = proxies.get(name)
            if target_proxy is None:
                raise PlotSandboxError(f"受控脚本禁止导入未授权模块 '{name}'")
            return target_proxy

        _validate_direct_import(name)
        top_name = name.split(".", 1)[0]
        target_proxy = proxies.get(top_name)
        if target_proxy is None:
            raise PlotSandboxError(f"受控脚本禁止导入未授权模块 '{name}'")
        return target_proxy

    return {
        "__import__": _safe_import,
        "abs": abs,
        "all": all,
        "any": any,
        "bool": bool,
        "dict": dict,
        "enumerate": enumerate,
        "float": float,
        "int": int,
        "len": len,
        "list": list,
        "map": map,
        "max": max,
        "min": min,
        "pow": pow,
        "range": range,
        "round": round,
        "set": set,
        "sorted": sorted,
        "str": str,
        "sum": sum,
        "tuple": tuple,
        "zip": zip,
        "ValueError": ValueError,
        "TypeError": TypeError,
        "ZeroDivisionError": ZeroDivisionError,
        "True": True,
        "False": False,
        "None": None,
    }


def _render_controlled_script(
    payload: dict[str, Any],
    plt: Any,
    np: Any,
    math_mod: Any,
    patches: Any,
    *,
    set_audit_phase: Callable[[str, Any], None] | None = None,
) -> Any:
    """在完成双重 AST 审计后，于只读模块代理与运行时审计钩子护航下执行绘图脚本。"""
    code = str(payload.get("script") or "")
    validate_safe_plot_script(code)
    compiled = compile(code, "<sandbox_plot>", "exec")

    proxies = _build_safe_module_proxies(plt, np, math_mod, patches)
    safe_globals: dict[str, Any] = {
        "__builtins__": _build_safe_builtins(proxies),
        "plt": proxies["matplotlib.pyplot"],
        "np": proxies["numpy"],
        "math": proxies["math"],
        "patches": proxies["matplotlib.patches"],
    }

    if set_audit_phase is not None:
        set_audit_phase("script", compiled)
    try:
        exec(compiled, safe_globals, safe_globals)
    finally:
        if set_audit_phase is not None:
            set_audit_phase("idle", None)

    fignums = plt.get_fignums()
    if not fignums:
        raise PlotSandboxError("受控绘图脚本未创建任何图形画布")
    return plt.figure(fignums[-1])


def _collect_allowed_readonly_dirs(
    matplotlib_mod: Any,
    font_manager_mod: Any,
    font_families: list[str],
    extra_packages: list[Any],
) -> tuple[Path, ...]:
    """收集合法渲染所需的只读目录白名单（系统字体目录、mpl-data 与绘图库包目录）。"""
    dirs: set[Path] = set()
    for sys_font_dir in ("/usr/share/fonts", "/usr/local/share/fonts"):
        candidate = Path(sys_font_dir)
        if candidate.exists():
            dirs.add(candidate.resolve())

    try:
        dirs.add(Path(matplotlib_mod.get_data_path()).resolve())
    except Exception:
        pass

    for family in font_families:
        try:
            font_file = font_manager_mod.findfont(
                font_manager_mod.FontProperties(family=family),
                fallback_to_default=True,
            )
            if font_file:
                dirs.add(Path(font_file).resolve().parent)
        except Exception:
            pass

    for pkg in extra_packages:
        pkg_file = getattr(pkg, "__file__", None)
        if pkg_file:
            dirs.add(Path(pkg_file).resolve().parent)

    mpl_cfg = os.environ.get("MPLCONFIGDIR")
    if mpl_cfg:
        dirs.add(Path(mpl_cfg).resolve())

    return tuple(sorted(dirs))


def _apply_safe_rcparams(plt: Any, font_families: list[str]) -> None:
    """在绘图前与保存前强制锁定安全绘图参数，严禁启用 text.usetex 调起外部进程。"""
    plt.rcParams["text.usetex"] = False
    plt.rcParams["font.sans-serif"] = list(font_families)
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["svg.fonttype"] = "none"


def _is_code_in_mpl_pkg(code_obj: Any, mpl_pkg_dir: Path) -> bool:
    """判断代码对象是否位于受信任的 Matplotlib 包目录内，而非受控脚本动态生成。"""
    if code_obj is None:
        return False
    co_filename = getattr(code_obj, "co_filename", None)
    if not isinstance(co_filename, str) or not co_filename:
        return False
    if co_filename in ("<sandbox_plot>", "<controlled_plot_script>") or co_filename.startswith("<"):
        return False
    try:
        resolved = Path(co_filename).resolve()
    except OSError:
        return False
    return resolved.is_relative_to(mpl_pkg_dir)


def _is_matplotlib_internal_callable(fn: Any, mpl_pkg_dir: Path) -> bool:
    """严格校验可调用对象是否为 Matplotlib 内部受信任回调，严防外部伪造。"""
    if isinstance(fn, functools.partial):
        if fn.keywords or len(fn.args) != 1 or type(fn.args[0]) is not dict:
            return False
        axis_mod = sys.modules.get("matplotlib.axis")
        axis_cls = getattr(axis_mod, "Axis", None) if axis_mod is not None else None
        format_with_dict = (
            getattr(axis_cls, "_format_with_dict", None) if axis_cls is not None else None
        )
        if format_with_dict is None:
            return False
        target = fn.func
        # 兼容 @staticmethod（直接函数对象）与绑定方法（MethodType.__func__）
        is_exact_target = (target is format_with_dict) or (
            isinstance(target, types.MethodType) and target.__func__ is format_with_dict
        )
        if not is_exact_target:
            return False
        return _is_code_in_mpl_pkg(getattr(format_with_dict, "__code__", None), mpl_pkg_dir)

    if not isinstance(fn, types.FunctionType):
        return False
    return _is_code_in_mpl_pkg(getattr(fn, "__code__", None), mpl_pkg_dir)


def _has_callable_coord(coord: Any, mpl_pkg_dir: Path | None = None) -> bool:
    """递归检查 Annotation 坐标规格是否包含非 Matplotlib 内部的受限可调用回调。"""
    if callable(coord):
        if (
            mpl_pkg_dir is not None
            and not isinstance(coord, functools.partial)
            and _is_matplotlib_internal_callable(coord, mpl_pkg_dir)
        ):
            return False
        return True
    if isinstance(coord, (tuple, list)):
        return any(_has_callable_coord(item, mpl_pkg_dir) for item in coord)
    return False


def _install_matplotlib_runtime_breakers(
    *,
    ticker_mod: Any,
    artist_mod: Any,
    figure_mod: Any,
    text_mod: Any,
    cbook_mod: Any,
    axes_mod: Any,
    scale_mod: Any = None,
) -> Callable[[bool], None]:
    """对 Matplotlib 底层回调注册与隐式 str.format 入口安装运行时熔断器，返回激活开关。"""
    breaker_state = {"active": False}
    mpl_pkg_dir = Path(figure_mod.__file__).resolve().parent

    orig_func_formatter_init = ticker_mod.FuncFormatter.__init__
    orig_str_formatter_init = ticker_mod.StrMethodFormatter.__init__
    orig_str_formatter_call = ticker_mod.StrMethodFormatter.__call__
    orig_add_callback = artist_mod.Artist.add_callback
    orig_ann_init = text_mod.Annotation.__init__
    orig_ann_get_xy_transform = text_mod.Annotation._get_xy_transform
    orig_ann_set_anncoords = getattr(text_mod.Annotation, "set_anncoords", None)
    orig_auto_format_str = getattr(cbook_mod, "_auto_format_str", None)
    orig_bar_label = getattr(axes_mod.Axes, "bar_label", None)
    orig_pie_label = getattr(axes_mod.Axes, "pie_label", None)

    def _guarded_func_formatter_init(self: Any, *args: Any, **kwargs: Any) -> None:
        if breaker_state["active"]:
            func_arg = args[0] if args else kwargs.get("func")
            if not (
                isinstance(func_arg, functools.partial)
                and _is_matplotlib_internal_callable(func_arg, mpl_pkg_dir)
            ):
                raise PlotSandboxError("受控脚本禁止注册自定义 FuncFormatter 回调")
        orig_func_formatter_init(self, *args, **kwargs)

    def _guarded_str_formatter_init(self: Any, *args: Any, **kwargs: Any) -> None:
        if breaker_state["active"]:
            raise PlotSandboxError("受控脚本禁止使用 StrMethodFormatter 模板格式化器")
        orig_str_formatter_init(self, *args, **kwargs)

    def _guarded_str_formatter_call(self: Any, *args: Any, **kwargs: Any) -> Any:
        if breaker_state["active"]:
            fmt_str = getattr(self, "fmt", "")
            if isinstance(fmt_str, str) and "{" in fmt_str:
                raise PlotSandboxError("受控脚本禁止触发 StrMethodFormatter 花括号模板内省")
        return orig_str_formatter_call(self, *args, **kwargs)

    def _guarded_add_callback(self: Any, *args: Any, **kwargs: Any) -> Any:
        if breaker_state["active"]:
            raise PlotSandboxError("受控脚本禁止注册 Artist.add_callback 回调")
        return orig_add_callback(self, *args, **kwargs)

    def _guarded_ann_init(self: Any, *args: Any, **kwargs: Any) -> None:
        if breaker_state["active"]:
            xycoords_val = args[3] if len(args) > 3 else kwargs.get("xycoords", "data")
            textcoords_val = args[4] if len(args) > 4 else kwargs.get("textcoords")
            if _has_callable_coord(xycoords_val, mpl_pkg_dir) or _has_callable_coord(
                textcoords_val, mpl_pkg_dir
            ):
                raise PlotSandboxError("受控脚本禁止在 Annotation 中使用可调用坐标转换回调")
        orig_ann_init(self, *args, **kwargs)

    def _guarded_ann_get_xy_transform(self: Any, renderer: Any, coords: Any) -> Any:
        if breaker_state["active"] and _has_callable_coord(coords, mpl_pkg_dir):
            raise PlotSandboxError("受控脚本禁止通过 Annotation 坐标变换触发可调用回调")
        return orig_ann_get_xy_transform(self, renderer, coords)

    ticker_mod.FuncFormatter.__init__ = _guarded_func_formatter_init
    ticker_mod.StrMethodFormatter.__init__ = _guarded_str_formatter_init
    ticker_mod.StrMethodFormatter.__call__ = _guarded_str_formatter_call
    artist_mod.Artist.add_callback = _guarded_add_callback
    text_mod.Annotation.__init__ = _guarded_ann_init
    text_mod.Annotation._get_xy_transform = _guarded_ann_get_xy_transform

    if orig_ann_set_anncoords is not None:

        def _guarded_ann_set_anncoords(self: Any, coords: Any) -> Any:
            if breaker_state["active"] and _has_callable_coord(coords, mpl_pkg_dir):
                raise PlotSandboxError("受控脚本禁止在 Annotation 中使用可调用坐标转换回调")
            return orig_ann_set_anncoords(self, coords)

        text_mod.Annotation.set_anncoords = _guarded_ann_set_anncoords

    for coord_prop_name in ("xycoords", "anncoords"):
        orig_coord_prop = getattr(text_mod.Annotation, coord_prop_name, None)
        if isinstance(orig_coord_prop, property) and orig_coord_prop.fset is not None:
            orig_coord_fset = orig_coord_prop.fset

            def _make_guarded_coord_fset(orig_fn: Any) -> Any:
                def _guarded_coord_fset(self: Any, coords: Any) -> None:
                    if breaker_state["active"] and _has_callable_coord(coords, mpl_pkg_dir):
                        raise PlotSandboxError("受控脚本禁止在 Annotation 中使用可调用坐标转换回调")
                    orig_fn(self, coords)

                return _guarded_coord_fset

            setattr(
                text_mod.Annotation,
                coord_prop_name,
                orig_coord_prop.setter(_make_guarded_coord_fset(orig_coord_fset)),
            )

    resolved_scale_mod = (
        scale_mod if scale_mod is not None else sys.modules.get("matplotlib.scale")
    )
    if resolved_scale_mod is None:  # pragma: no cover - 兜底按需加载 scale 模块
        import matplotlib.scale as resolved_scale_mod

    for scale_cls_name in ("FuncScale", "FuncScaleLog", "FuncTransform"):
        scale_cls = getattr(resolved_scale_mod, scale_cls_name, None)
        if scale_cls is not None and hasattr(scale_cls, "__init__"):
            orig_scale_init = scale_cls.__init__

            def _make_guarded_scale_init(orig_fn: Any) -> Any:
                def _guarded_scale_init(self: Any, *args: Any, **kwargs: Any) -> None:
                    if breaker_state["active"]:
                        raise PlotSandboxError("受控脚本禁止注册自定义函数坐标缩放回调")
                    orig_fn(self, *args, **kwargs)

                return _guarded_scale_init

            scale_cls.__init__ = _make_guarded_scale_init(orig_scale_init)
    for fig_cls in (
        getattr(figure_mod, "Figure", None),
        getattr(figure_mod, "FigureBase", None),
    ):
        if fig_cls is not None and hasattr(fig_cls, "add_axobserver"):
            orig_add_axobserver = fig_cls.add_axobserver

            def _make_guarded_axobserver(orig_fn: Any) -> Any:
                def _guarded_axobserver(self: Any, func: Any, *args: Any, **kwargs: Any) -> Any:
                    if breaker_state["active"]:
                        code_obj = getattr(func, "__code__", None)
                        is_internal_notify = (
                            code_obj is not None
                            and code_obj.co_name == "notify_axes_change"
                            and Path(code_obj.co_filename).resolve().is_relative_to(mpl_pkg_dir)
                        )
                        if not is_internal_notify:
                            raise PlotSandboxError("受控脚本禁止注册 Figure.add_axobserver 回调")
                    return orig_fn(self, func, *args, **kwargs)

                return _guarded_axobserver

            fig_cls.add_axobserver = _make_guarded_axobserver(orig_add_axobserver)

    if orig_auto_format_str is not None:

        def _guarded_auto_format_str(fmt: Any, value: Any) -> Any:
            if breaker_state["active"] and isinstance(fmt, str) and "{" in fmt:
                raise PlotSandboxError("受控脚本禁止使用花括号 str.format 模板格式化")
            return orig_auto_format_str(fmt, value)

        cbook_mod._auto_format_str = _guarded_auto_format_str

    if orig_bar_label is not None:

        def _guarded_bar_label(self: Any, *args: Any, **kwargs: Any) -> Any:
            if breaker_state["active"]:
                fmt_val = args[2] if len(args) > 2 else kwargs.get("fmt", "%g")
                if callable(fmt_val) or (isinstance(fmt_val, str) and "{" in fmt_val):
                    raise PlotSandboxError("受控脚本禁止在 bar_label 中使用可调用对象或花括号模板")
            return orig_bar_label(self, *args, **kwargs)

        axes_mod.Axes.bar_label = _guarded_bar_label

    if orig_pie_label is not None:

        def _guarded_pie_label(self: Any, *args: Any, **kwargs: Any) -> Any:
            if breaker_state["active"]:
                labels_val = args[1] if len(args) > 1 else kwargs.get("labels")
                if isinstance(labels_val, str) and "{" in labels_val:
                    raise PlotSandboxError("受控脚本禁止在 pie_label 中使用花括号 str.format 模板")
            return orig_pie_label(self, *args, **kwargs)

        axes_mod.Axes.pie_label = _guarded_pie_label

    def _set_breaker(active: bool) -> None:
        breaker_state["active"] = bool(active)

    return _set_breaker


def _execute_worker_request(request_path: Path, output_path: Path) -> None:
    """加载沙箱渲染请求，设置资源限额、预热绘图依赖与审计/熔断钩子并输出 SVG/PNG。"""
    request_data = json.loads(request_path.read_text(encoding="utf-8"))
    mode = str(request_data["mode"])
    payload = request_data["payload"]
    output_format = str(request_data["output_format"])
    dpi = int(request_data["dpi"])
    timeout_seconds = float(request_data["timeout_seconds"])
    max_memory_mb = int(request_data["max_memory_mb"])
    font_families = [str(f) for f in request_data["font_families"] if str(f).strip()]
    if not font_families:
        raise PlotSandboxError("绘图沙箱缺少有效字体回退链配置")

    _apply_pre_import_limits(timeout_seconds, max_memory_mb)

    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.artist as martist
    import matplotlib.axes as maxes
    import matplotlib.backends.backend_agg
    import matplotlib.backends.backend_svg
    import matplotlib.cbook as mcbook
    import matplotlib.figure as mfigure
    import matplotlib.font_manager as fm
    import matplotlib.patches as patches
    import matplotlib.pyplot as plt
    import matplotlib.scale as mscale
    import matplotlib.text as mtext
    import matplotlib.ticker as mticker
    import numpy as np
    import PIL.Image

    PIL.Image.init()
    optional_pkgs: list[Any] = [matplotlib, np, PIL]
    try:
        import contourpy

        optional_pkgs.append(contourpy)
    except ImportError:  # pragma: no cover
        pass

    _apply_safe_rcparams(plt, font_families)

    # 预热首选中文字体、mathtext/pyparsing、对数刻度与 SVG/PNG 内存保存流水线
    for fam in font_families:
        try:
            fm.findfont(fm.FontProperties(family=fam), fallback_to_default=False)
            break
        except Exception:
            continue

    warm_fig, (warm_ax1, warm_ax2) = plt.subplots(1, 2, figsize=(4.0, 2.0))
    try:
        warm_ax1.plot([1.0, 2.0], [1.0, 2.0])
        warm_ax1.set_title(r"预热 $y = \frac{1}{x} + x^2$")
        warm_ax2.plot([1.0, 10.0], [1.0, 10.0])
        warm_ax2.set_xscale("log")
        warm_ax2.set_yscale("log")
        warm_fig.savefig(io.BytesIO(), format="svg", bbox_inches="tight")
        warm_fig.savefig(io.BytesIO(), format="png", dpi=72, bbox_inches="tight")
    finally:
        plt.close(warm_fig)

    _apply_post_import_memory_limit(max_memory_mb)

    readonly_dirs = _collect_allowed_readonly_dirs(
        matplotlib, fm, font_families, optional_pkgs
    )
    set_audit_phase = _install_sandbox_audit_hook(
        allowed_output_path=output_path,
        allowed_readonly_dirs=readonly_dirs,
    )
    set_breaker_active = _install_matplotlib_runtime_breakers(
        ticker_mod=mticker,
        artist_mod=martist,
        figure_mod=mfigure,
        text_mod=mtext,
        cbook_mod=mcbook,
        axes_mod=maxes,
        scale_mod=mscale,
    )

    try:
        if mode == "function":
            fig = _render_function_spec(payload, plt, np)
        elif mode == "stat":
            fig = _render_stat_spec(payload, plt, np)
        elif mode == "geometry":
            fig = _render_geometry_spec(payload, plt, patches)
        elif mode == "script":
            set_breaker_active(True)
            fig = _render_controlled_script(
                payload,
                plt,
                np,
                math,
                patches,
                set_audit_phase=set_audit_phase,
            )
        else:
            raise PlotSandboxError(f"未知绘图模式: {mode}")

        # 保存前强制重置核心 rcParams（防止任何绕过尝试开启 text.usetex 或篡改字体链）
        _apply_safe_rcparams(plt, font_families)
        set_audit_phase("save", None)
        save_kwargs: dict[str, Any] = {"format": output_format, "bbox_inches": "tight"}
        if output_format == "png":
            save_kwargs["dpi"] = dpi
        fig.savefig(str(output_path), **save_kwargs)
    finally:
        set_breaker_active(False)
        set_audit_phase("idle", None)
        plt.close("all")


def main(argv: list[str] | None = None) -> int:
    """受限子进程 CLI 入口。"""
    parser = argparse.ArgumentParser(description="LearnEasy 受限 Matplotlib 绘图工作子进程")
    parser.add_argument("--request", required=True, help="输入渲染请求 JSON 路径")
    parser.add_argument("--output", required=True, help="输出图形文件路径")
    args = parser.parse_args(argv)

    try:
        _execute_worker_request(Path(args.request), Path(args.output))
    except PlotSandboxError as exc:
        sys.stderr.write(f"PLOT_SANDBOX_ERROR: {exc}\n")
        return 2
    except MemoryError:
        sys.stderr.write("PLOT_SANDBOX_ERROR: 绘图内存超出沙箱安全配额限制\n")
        return 3
    except Exception as exc:
        sys.stderr.write(f"PLOT_RUNTIME_ERROR: {type(exc).__name__}: {exc}\n")
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - 子进程直接执行入口
    raise SystemExit(main())
