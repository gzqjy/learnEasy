"""100% 离线可复现的本地 HTTP Mock 服务桩：MockZxxPlatformServer、MockOpenAIServer 与 MockLocalOcrServer。

全部服务均使用标准库 ThreadingHTTPServer 绑定 ("127.0.0.1", 0) 动态分配空闲端口，
支持上下文管理器安全启停与清理，严禁硬编码端口或联网访问公网 API。
"""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


def _read_request_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    """安全读取并解析 HTTP 请求体 JSON。"""
    raw_len = handler.headers.get("Content-Length") or "0"
    length = int(raw_len)
    body_bytes = handler.rfile.read(length) if length > 0 else b"{}"
    parsed = json.loads(body_bytes.decode("utf-8"))
    if isinstance(parsed, dict):
        return parsed
    return {}


def _write_json_response(
    handler: BaseHTTPRequestHandler,
    status_code: int,
    payload: Any,
) -> None:
    """写出 UTF-8 JSON HTTP 响应。"""
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status_code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(encoded)))
    handler.end_headers()
    handler.wfile.write(encoded)


def _write_bytes_response(
    handler: BaseHTTPRequestHandler,
    status_code: int,
    content_type: str,
    data: bytes,
) -> None:
    """写出二进制或 HTML HTTP 响应。"""
    handler.send_response(status_code)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


class MockZxxPlatformServer:
    """本地智慧教育平台 Mock 服务桩：模拟目录分片同步、版本推荐与鉴权 PDF 下载。"""

    def __init__(
        self,
        *,
        pdf_by_content_id: dict[str, bytes] | None = None,
        valid_cookies: set[str] | None = None,
        valid_x_nd_auth_tokens: set[str] | None = None,
        forbidden_ids: set[str] | None = None,
    ) -> None:
        self._pdf_by_content_id = dict(pdf_by_content_id or {})
        self._valid_cookies = set(valid_cookies or {"SESSION=e2e-valid-zxx-cookie"})
        self._valid_x_nd_auth = set(
            valid_x_nd_auth_tokens or {'MAC id="e2e-token",nonce="1:abcd",mac="valid"'}
        )
        self._forbidden_ids = set(forbidden_ids or {"zxx-forbidden-doc"})
        self._lock = threading.Lock()
        self.request_log: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        """返回动态绑定的本地 HTTP 基础地址。"""
        return f"http://127.0.0.1:{self.port}"

    def build_zxx_platform_config(self) -> dict[str, Any]:
        """构造可直接写入 settings.yaml 的 zxx_platform 全套配置模板。"""
        base = self.base_url
        return {
            "version_url": f"{base}/data_version.json",
            "catalog_base_url": base,
            "detail_url_template": f"{base}/detail/{{content_id}}.json",
            "pdf_url_template": f"{base}/pdf/{{content_id}}.pdf",
            "preview_url_template": f"{base}/preview?contentId={{content_id}}",
            "timeout_seconds": 10.0,
            "user_agent": "LearnEasy-E2E-Test/1.0",
        }

    def register_pdf(self, content_id: str, pdf_bytes: bytes) -> None:
        """动态注册指定 content_id 对应的 PDF 字节流。"""
        with self._lock:
            self._pdf_by_content_id[content_id] = pdf_bytes

    def _is_authorized(self, headers: Any) -> bool:
        """严格校验请求是否携带合法的 Cookie 或 X-ND-AUTH 凭据。"""
        cookie_val = str(headers.get("Cookie") or "").strip()
        nd_auth_val = str(headers.get("X-ND-AUTH") or "").strip()
        if cookie_val and cookie_val in self._valid_cookies:
            return True
        if nd_auth_val and (
            nd_auth_val in self._valid_x_nd_auth or nd_auth_val.startswith('MAC id="')
        ):
            return True
        return False

    def _record_request(self, method: str, path: str, has_auth: bool, status_code: int) -> None:
        """记录脱敏后的请求摘要（绝不留存凭据明文）。"""
        with self._lock:
            self.request_log.append(
                {
                    "method": method,
                    "path": path,
                    "has_auth": has_auth,
                    "status_code": status_code,
                }
            )

    def start(self) -> MockZxxPlatformServer:
        """绑定 127.0.0.1:0 并启动后台 HTTP 服务线程。"""
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                has_auth = bool(self.headers.get("Cookie") or self.headers.get("X-ND-AUTH"))

                if path == "/data_version.json":
                    outer._record_request("GET", path, has_auth, 200)
                    _write_json_response(
                        self,
                        200,
                        {
                            "module": "tch_material",
                            "module_version": 20261204,
                            "urls": "part_100.json",
                        },
                    )
                    return

                if path == "/part_100.json":
                    outer._record_request("GET", path, has_auth, 200)
                    _write_json_response(
                        self,
                        200,
                        [
                            {
                                "id": "zxx-primary-math-bsd-3a",
                                "title": "义务教育教科书·数学 三年级上册（北师大版）",
                                "stage": "primary",
                                "grade": "三年级",
                                "term": "上册",
                                "subject": "数学",
                                "publisher_version": "北师大版",
                                "tag_paths": ["小学/数学/北师大版/三年级/上册"],
                            },
                            {
                                "id": "zxx-primary-math-rjb-3a",
                                "title": "义务教育教科书·数学 三年级上册",
                                "stage": "primary",
                                "grade": "三年级",
                                "term": "上册",
                                "subject": "数学",
                                "publisher_version": "人教版",
                                "tag_list": [
                                    {"tag_name": "小学"},
                                    {"tag_name": "数学"},
                                    {"tag_name": "三年级"},
                                    {"tag_name": "上册"},
                                    {"tag_name": "人教版"},
                                    {"tag_name": "人民教育出版社"},
                                ],
                                "tag_paths": ["小学/数学/人教版/三年级/上册"],
                                "custom_properties": {"edition_year": "2024"},
                            },
                            {
                                "id": "zxx-junior-english-wy-8a",
                                "title": "义务教育教科书·英语 八年级上册（外研版）",
                                "stage": "junior",
                                "grade": "八年级",
                                "term": "上册",
                                "subject": "英语",
                                "publisher_version": "外研版",
                                "tag_paths": ["初中/英语/外研版/八年级/上册"],
                            },
                        ],
                    )
                    return

                detail_match = re.fullmatch(r"/detail/([^/]+)\.json", path)
                if detail_match:
                    content_id = detail_match.group(1)
                    if not outer._is_authorized(self.headers):
                        outer._record_request("GET", path, has_auth, 401)
                        _write_json_response(
                            self, 401, {"code": "AUTH_REQUIRED", "message": "需要登录凭据"}
                        )
                        return
                    outer._record_request("GET", path, has_auth, 200)
                    _write_json_response(
                        self,
                        200,
                        {
                            "id": content_id,
                            "title": f"教材资源 {content_id}",
                            "ti_items": [
                                {
                                    "ti_format": "pdf",
                                    "ti_storages": [f"{outer.base_url}/pdf/{content_id}.pdf"],
                                }
                            ],
                        },
                    )
                    return

                pdf_match = re.fullmatch(r"/pdf/([^/]+)\.pdf", path)
                if pdf_match:
                    content_id = pdf_match.group(1)
                    if content_id in outer._forbidden_ids:
                        outer._record_request("GET", path, has_auth, 403)
                        _write_bytes_response(
                            self,
                            403,
                            "text/html; charset=utf-8",
                            b"<html><body>captcha verification required</body></html>",
                        )
                        return
                    if not outer._is_authorized(self.headers):
                        outer._record_request("GET", path, has_auth, 401)
                        _write_json_response(
                            self, 401, {"code": "AUTH_REQUIRED", "message": "未提供有效 Cookie 或 X-ND-AUTH"}
                        )
                        return
                    with outer._lock:
                        pdf_bytes = outer._pdf_by_content_id.get(content_id)
                    if not pdf_bytes:
                        outer._record_request("GET", path, has_auth, 404)
                        _write_json_response(self, 404, {"message": "资源不存在"})
                        return
                    outer._record_request("GET", path, has_auth, 200)
                    _write_bytes_response(self, 200, "application/pdf", pdf_bytes)
                    return

                outer._record_request("GET", path, has_auth, 404)
                _write_json_response(self, 404, {"message": f"未知路径: {path}"})

        class _ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = _ReusableHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"mock-zxx-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        """优雅关闭后台 HTTP 服务并释放 Socket。"""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> MockZxxPlatformServer:
        return self.start()

    def __exit__(self, *_args: object) -> None:
        self.stop()


# ==================== MockOpenAIServer 确定性教研/命题/验算核心 ====================

_SPEC_SECTION_RE = re.compile(
    r'-\s*section_index=(\d+):\s*title="([^"]+)",\s*question_type="([^"]+)",\s*'
    r"count=(\d+),\s*effective_total_score=([\d.]+),\s*is_grouped=(True|False),\s*"
    r"is_listening=(True|False),\s*sub_question_count_per_group=(\d+)"
)
_SPEC_UNIT_RE = re.compile(
    r'-\s*unit_id="([^"]+)",\s*textbook_id="([^"]+)",\s*教材="([^"]+)",\s*单元="([^"]+)"'
)
_SPEC_RATIO_RE = re.compile(r"easy=([\d.]+),\s*medium=([\d.]+),\s*hard=([\d.]+)")
_GEN_SPEC_LINE_RE = re.compile(
    r'\d+\.\s*item_no="([^"]+)"\s*\|\s*结构=([^|]+)\|\s*题型=([^\s|]+)\s*\|\s*'
    r"总分=([\d.]+)\s*\|\s*难度=([^\s|]+)\s*\|\s*考点=([^|]+)\|"
)


def _split_score(total_score: float, count: int) -> list[float]:
    """将总分拆分为正数分值列表，兼容整数及两位小数并确保总和零误差。"""
    if count <= 0:
        return []
    if count == 1:
        return [round(float(total_score), 2)]
    base = round(total_score / count, 2)
    if base <= 0:
        base = round(total_score / count, 4)
    scores = [base for _ in range(count - 1)]
    tail = round(total_score - sum(scores), 4)
    if tail <= 0:
        even = total_score / count
        scores = [even for _ in range(count - 1)]
        tail = total_score - sum(scores)
    scores.append(tail)
    return scores


def _extract_user_and_system_text(messages: list[dict[str, Any]]) -> tuple[str, str, bool]:
    """从 OpenAI messages 列表中抽取 system 文本、user 文本与是否含图片输入。"""
    sys_parts: list[str] = []
    user_parts: list[str] = []
    has_image = False

    for msg in messages:
        role = str(msg.get("role") or "")
        content = msg.get("content")
        text_chunks: list[str] = []
        if isinstance(content, str):
            text_chunks.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "image_url":
                        has_image = True
                    elif part.get("type") == "text" and isinstance(part.get("text"), str):
                        text_chunks.append(part["text"])
        joined = "\n".join(text_chunks)
        if role == "system":
            sys_parts.append(joined)
        elif role == "user":
            user_parts.append(joined)

    return "\n".join(sys_parts), "\n".join(user_parts), has_image


def _build_topic_review_payload(user_text: str) -> dict[str, Any]:
    """依据跨单元/跨册总复习请求构造规范的 TopicReviewSections 六大板块 JSON。"""
    title_m = re.search(r"专题讲义标题：([^\n]+)", user_text)
    review_title = title_m.group(1).strip() if title_m else "期中总复习专题讲义"

    return {
        "mindmap_mermaid": (
            "flowchart TD\n"
            f'    root["{review_title}"] --> A["集合逻辑与不等式"]\n'
            '    root --> B["平面向量与几何转化"]\n'
            '    A --> C["数形结合与分类讨论"]\n'
            '    B --> C'
        ),
        "cross_unit_themes": [
            {
                "title": "数形结合与代数转化专题",
                "summary": "将集合不等式区间分析与平面向量坐标代数运算统一起来，构建高频解题通道。",
                "unit_titles": [
                    "第一章 集合与常用逻辑用语",
                    "第六章 平面向量及其应用",
                ],
                "core_ideas": [
                    "集合运算与区间端点的数轴可视化",
                    "向量垂直充要条件 $x_1x_2 + y_1y_2 = 0$ 的代数转化",
                ],
            }
        ],
        "key_connections": [
            {
                "title": "不等式与向量模长最值联动",
                "from_topic": "基本不等式 $\\frac{a+b}{2} \\ge \\sqrt{ab}$",
                "to_topic": "平面向量数量积与模长求最值",
                "connection": "利用坐标展开向量模长平方后，常可直接配凑基本不等式求解最值问题。",
            }
        ],
        "high_freq_pitfalls": [
            {
                "title": "忽略集合空集与零向量边界",
                "misconception": "含参子集直接按非空区间列式，或对零向量套用共线传递性。",
                "correction": "遇到 $B \\subseteq A$ 先单独检验 $B = \\varnothing$；共线定理务必核实基准向量非零。",
            }
        ],
        "exam_sprint_strategy": [
            {
                "title": "一轮概念清零与二轮压轴突破",
                "phase": "考前两周冲刺",
                "action_plan": "前 7 天梳理集合、不等式与向量公式卡片；后 7 天限时演练天津期中压轴小题。",
            }
        ],
        "tianjin_exam_tips": [
            "天津高中数学期中期末卷常在选填压轴位置融合基本不等式与平面向量数量积最值。"
        ],
    }


def _build_knowledge_payload(user_text: str) -> dict[str, Any]:
    """依据教材学科与单元名称构造规范的六大板块知识点讲义 JSON。"""
    target_m = re.search(r"当前目标：([^\n（(]+)", user_text)
    unit_title = target_m.group(1).strip() if target_m else "默认单元"

    if "小学" in user_text or "时、分、秒" in unit_title or "万以内" in unit_title:
        return {
            "mindmap_mermaid": (
                "flowchart TD\n"
                f'    root["{unit_title}"] --> A["时间单位换算"]\n'
                '    A --> A1["1分 = 60秒"]\n'
                '    root --> B["经过时间计算"]'
            ),
            "core_points": [
                {
                    "title": "时间单位秒与分进率",
                    "summary": "秒针走一小格是 $1$ 秒，走一圈是 $60$ 秒，即 $1\\text{ 分} = 60\\text{ 秒}$。",
                    "detail_md": "时间换算时，大单位化小单位乘以进率 $60$，例如 $2\\text{ 分} = 120\\text{ 秒}$。",
                    "page_refs": [1, 2],
                },
                {
                    "title": "经过时间的求法",
                    "summary": "经过时间等于结束时刻减去开始时刻。",
                    "detail_md": "遇到跨整点时刻，可先凑整点再分段求和，例如 $8:40$ 至 $9:10$ 为 $30$ 分钟。",
                    "page_refs": [3],
                },
            ],
            "key_difficulties": [
                {
                    "title": "跨整点经过时间计算",
                    "difficulty_analysis": "分针跨过 12 时容易按十进制借位出错。",
                    "breakthrough_method": "采用“1时=60分”的六十进制借位或分段凑整点法。",
                    "page_refs": [3],
                }
            ],
            "common_pitfalls": [
                {
                    "title": "把1分误认为100秒",
                    "misconception": "计算 $1\\text{ 分} 30\\text{ 秒}$ 时误写成 $130$ 秒。",
                    "correction": "牢记时间单位进率为 $60$，$1\\text{ 分} 30\\text{ 秒} = 90\\text{ 秒}$。",
                }
            ],
            "worked_examples": [
                {
                    "title": "上学经过时间计算",
                    "problem_md": "小明早上 $7:30$ 出发，$7:45$ 到校，路上用了多少分钟？",
                    "hint_md": "用到达时刻减去出发时刻。",
                    "solution_md": "$45 - 30 = 15$（分钟）。",
                    "variation_md": "若 $7:48$ 出发，$8:05$ 到校，共经过多少分钟？",
                }
            ],
            "tianjin_exam_tips": ["天津小学数学单元考常在填空与解决问题中考查经过时间换算。"],
        }

    if "英语" in user_text or "Module" in unit_title:
        return {
            "mindmap_mermaid": (
                "flowchart TD\n"
                f'    root["{unit_title}"] --> V["核心词汇"]\n'
                '    root --> G["建议句型"]'
            ),
            "core_points": [
                {
                    "title": "提建议常用句型",
                    "summary": "掌握 Why not do...? / How about doing...? / It's a good idea to...",
                    "detail_md": "Why not 后接动词原形，How about 后接动词 -ing 形式。",
                    "page_refs": [1, 2],
                }
            ],
            "key_difficulties": [
                {
                    "title": "非谓语动词搭配差异",
                    "difficulty_analysis": "易混淆 suggest / advise / how about 后动词形式。",
                    "breakthrough_method": "对比记忆介词后用动名词、不定式表目的。",
                    "page_refs": [1],
                }
            ],
            "common_pitfalls": [
                {
                    "title": "Why not 后误加 to",
                    "misconception": "误写为 Why not to write it down。",
                    "correction": "正确用法为 Why not write it down?。",
                }
            ],
            "worked_examples": [
                {
                    "title": "情景交际句型运用",
                    "problem_md": "Why not ____ (listen) to English songs every day?",
                    "hint_md": "Why not 后接动词原形。",
                    "solution_md": "填 listen。",
                    "variation_md": "How about ____ (listen) to English songs?",
                }
            ],
            "tianjin_exam_tips": ["天津初中英语月考与中考单项填空高频考查建议句型及交际用语。"],
        }

    if "平面向量" in unit_title:
        return {
            "mindmap_mermaid": (
                "flowchart TD\n"
                '    root["第六章 平面向量"] --> A["线性运算"]\n'
                '    root --> B["数量积与坐标表示"]'
            ),
            "core_points": [
                {
                    "title": "平面向量的数量积与垂直充要条件",
                    "summary": "$\\vec{a}\\cdot\\vec{b} = x_1x_2 + y_1y_2$，垂直等价于数量积为 $0$。",
                    "detail_md": "已知 $\\vec{a}=(x_1,y_1), \\vec{b}=(x_2,y_2)$，若 $\\vec{a}\\perp\\vec{b}$，则 $x_1x_2+y_1y_2=0$。",
                    "page_refs": [1, 2],
                }
            ],
            "key_difficulties": [
                {
                    "title": "向量垂直与共线坐标公式区分",
                    "difficulty_analysis": "交叉相乘与对应相乘之和容易混淆。",
                    "breakthrough_method": "垂直是“对应相乘求和为零”，共线是“交叉相乘之差为零”。",
                    "page_refs": [2],
                }
            ],
            "common_pitfalls": [
                {
                    "title": "忽略零向量方向任意性",
                    "misconception": "误认为共线传递性对零向量同样无条件成立。",
                    "correction": "运用共线向量基本定理时务必确认基准向量非零。",
                }
            ],
            "worked_examples": [
                {
                    "title": "坐标法判定向量垂直",
                    "problem_md": "已知 $\\vec{a}=(1,2), \\vec{b}=(3,x)$ 且 $\\vec{a}\\perp\\vec{b}$，求 $x$。",
                    "hint_md": "利用坐标数量积为零。",
                    "solution_md": "由 $1\\times 3 + 2x = 0$ 得 $x = -\\frac{3}{2}$。",
                    "variation_md": "若 $\\vec{a}//\\vec{b}$，求 $x$。",
                }
            ],
            "tianjin_exam_tips": ["天津高中数学期末及高考常在第 14 题或解答题结合三角函数考查平面向量坐标运算。"],
        }

    # 高中数学集合 / 一元二次函数与不等式 / 通用兜底
    return {
        "mindmap_mermaid": (
            "flowchart TD\n"
            f'    root["{unit_title}"] --> A["集合运算与逻辑"]\n'
            '    root --> B["基本不等式与分段函数"]'
        ),
        "core_points": [
            {
                "title": "集合交并补与充要条件",
                "summary": "交集取公共元素 $A\\cap B$，并集取全部元素 $A\\cup B$。",
                "detail_md": "求解不等式表示的集合时常借助数轴分析端点空实心。",
                "page_refs": [1, 2],
            },
            {
                "title": "基本不等式与分段函数求值",
                "summary": "当 $a>0, b>0$ 时 $\\frac{a+b}{2} \\ge \\sqrt{ab}$；分段函数需分段代入。",
                "detail_md": "分段函数求复合值 $f(f(x))$ 遵循由内向外逐层判区间代入。",
                "page_refs": [3, 4],
            },
        ],
        "key_difficulties": [
            {
                "title": "基本不等式“一正二定三相等”",
                "difficulty_analysis": "配凑常数后忘记检验等号是否能取到。",
                "breakthrough_method": "严格验证自变量定义域内是否存在相等解。",
                "page_refs": [3],
            }
        ],
        "common_pitfalls": [
            {
                "title": "忽略集合中空集情形",
                "misconception": "讨论 $B \\subseteq A$ 时忘记 $B = \\varnothing$。",
                "correction": "含参子集问题首要单独讨论空集。",
            }
        ],
        "worked_examples": [
            {
                "title": "集合交集基础计算",
                "problem_md": "已知 $A=\\{1,2,3\\}, B=\\{2,3,4\\}$，求 $A\\cap B$。",
                "hint_md": "找出同时属于 $A$ 与 $B$ 的元素。",
                "solution_md": "$A\\cap B = \\{2,3\\}$。",
                "variation_md": "求 $A\\cup B$。",
            }
        ],
        "tianjin_exam_tips": ["天津高考第 1 题固定考查集合交并补运算，第 2 题常考充分必要条件判定。"],
    }


def _build_spec_table_payload(user_text: str) -> dict[str, Any]:
    """根据 Prompt 中的蓝图结构与已选单元清单，精确生成 100% 满足刚性校验的双向细目表。"""
    sections = []
    for m in _SPEC_SECTION_RE.finditer(user_text):
        sections.append(
            {
                "section_index": int(m.group(1)),
                "title": m.group(2),
                "question_type": m.group(3),
                "count": int(m.group(4)),
                "effective_total_score": float(m.group(5)),
                "is_grouped": m.group(6) == "True",
                "is_listening": m.group(7) == "True",
                "sub_question_count": int(m.group(8)),
            }
        )

    units = []
    for m in _SPEC_UNIT_RE.finditer(user_text):
        units.append(
            {
                "unit_id": m.group(1),
                "textbook_id": m.group(2),
                "textbook_title": m.group(3),
                "unit_title": m.group(4),
            }
        )

    ratio_m = _SPEC_RATIO_RE.search(user_text)
    target_ratio = {
        "easy": float(ratio_m.group(1)) if ratio_m else 0.5,
        "medium": float(ratio_m.group(2)) if ratio_m else 0.35,
        "hard": float(ratio_m.group(3)) if ratio_m else 0.15,
    }
    total_exam_score = sum(sec["effective_total_score"] for sec in sections) or 100.0

    # 先按大题展开全部细目表槽位并精确切分分值
    slots: list[dict[str, Any]] = []
    running_qno = 1
    for sec in sections:
        item_scores = _split_score(sec["effective_total_score"], sec["count"])
        for idx, item_score in enumerate(item_scores):
            sub_cnt = sec["sub_question_count"] if sec["is_grouped"] else 1
            if sub_cnt > 1:
                item_no = f"{running_qno}-{running_qno + sub_cnt - 1}"
            else:
                item_no = str(running_qno)
            running_qno += sub_cnt

            unit_meta = units[(len(slots)) % len(units)]
            slots.append(
                {
                    "item_no": item_no,
                    "section_index": sec["section_index"],
                    "section_title": sec["title"],
                    "question_type": sec["question_type"],
                    "is_grouped": sec["is_grouped"],
                    "is_listening": sec["is_listening"],
                    "sub_question_count": sub_cnt,
                    "score": item_score,
                    "textbook_id": unit_meta["textbook_id"],
                    "unit_id": unit_meta["unit_id"],
                    "unit_title": unit_meta["unit_title"],
                    "allow_figure": (sec["question_type"] in {"short_answer", "experiment"} and idx == 1),
                }
            )

    # 基于目标难度分值配额，按分值由大到小贪心分配 difficulty，保证偏差严格在容差内
    target_budget = {k: target_ratio[k] * total_exam_score for k in ("easy", "medium", "hard")}
    assigned_diff: dict[int, str] = {}
    for orig_idx, slot in sorted(enumerate(slots), key=lambda pair: (-pair[1]["score"], pair[0])):
        best_diff = max(("easy", "medium", "hard"), key=lambda d: target_budget[d])
        assigned_diff[orig_idx] = best_diff
        target_budget[best_diff] -= slot["score"]

    items: list[dict[str, Any]] = []
    for idx, slot in enumerate(slots):
        kp = f"{slot['unit_title']}核心考点{idx + 1}"
        if "高中" in user_text and "数学" in user_text:
            if idx == 0:
                kp = "集合的交集与并集运算"
            elif idx == 1:
                kp = "集合与充分必要条件"
            elif slot["question_type"] == "short_answer" and slot["section_index"] == 2:
                kp = "分段函数与不等式综合"
        items.append(
            {
                "item_no": slot["item_no"],
                "section_index": slot["section_index"],
                "section_title": slot["section_title"],
                "question_type": slot["question_type"],
                "is_grouped": slot["is_grouped"],
                "is_listening": slot["is_listening"],
                "sub_question_count": slot["sub_question_count"],
                "score": slot["score"],
                "difficulty": assigned_diff[idx],
                "textbook_id": slot["textbook_id"],
                "unit_id": slot["unit_id"],
                "knowledge_point": kp,
                "ability_level": "理解应用" if assigned_diff[idx] != "hard" else "综合探究",
                "allow_figure": slot["allow_figure"],
            }
        )

    return {"items": items}


def _safe_sample_svg(label: str) -> str:
    """构造干净、可通过 SVGSanitizer 白名单的测试矢量图形。"""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="120" viewBox="0 0 200 120">'
        '<rect x="6" y="6" width="188" height="108" fill="#f8fafc" stroke="#334155" stroke-width="1.5"/>'
        '<line x1="20" y1="95" x2="180" y2="95" stroke="#1e293b" stroke-width="1.5"/>'
        '<line x1="45" y1="18" x2="45" y2="108" stroke="#1e293b" stroke-width="1.5"/>'
        '<line x1="45" y1="95" x2="145" y2="35" stroke="#2563eb" stroke-width="2.5"/>'
        f'<text x="110" y="26" text-anchor="middle" font-size="11" fill="#0f172a">{label}</text>'
        "</svg>"
    )


def _build_section_questions_payload(user_text: str) -> dict[str, Any]:
    """根据大题细目表约束生成真实多学段试题（含小学数学、初中英语听力/阅读、高中数学错题/超纲题/分段函数）。"""
    sec_m = re.search(r"命题第\s*(\d+)\s*大题", user_text)
    section_num = int(sec_m.group(1)) if sec_m else 1
    is_primary_math = "学段：primary" in user_text and "学科：数学" in user_text
    is_junior_english = "学段：junior" in user_text and "学科：英语" in user_text
    is_senior_math = "学段：senior" in user_text and "学科：数学" in user_text

    constraints: list[dict[str, Any]] = []
    for m in _GEN_SPEC_LINE_RE.finditer(user_text):
        struct_desc = m.group(2)
        sub_m = re.search(r"包含\s*(\d+)\s*道子题", struct_desc)
        constraints.append(
            {
                "item_no": m.group(1),
                "is_grouped": "is_grouped=true" in struct_desc,
                "is_listening": "is_listening=True" in struct_desc or "is_listening=true" in struct_desc,
                "sub_count": int(sub_m.group(1)) if sub_m else 1,
                "question_type": m.group(3),
                "score": float(m.group(4)),
                "difficulty": m.group(5),
                "kp": m.group(6).strip(),
            }
        )

    items: list[dict[str, Any]] = []
    for idx, c in enumerate(constraints):
        item_no = c["item_no"]
        qtype = c["question_type"]
        score = c["score"]
        diff = c["difficulty"]
        kp = c["kp"]

        # ---------- 1. 初中英语（含听力题组 + 阅读题组 + 单选 + 书面表达） ----------
        if is_junior_english and c["is_grouped"]:
            sub_scores = _split_score(score, c["sub_count"])
            sub_questions: list[dict[str, Any]] = []
            if c["is_listening"]:
                script_text = (
                    f"ENG_LISTENING_SCRIPT_SECRET_{item_no}: "
                    "Woman: Hi Tom, where are you going this Sunday morning? "
                    "Boy: I am going to Tianjin Library by subway to borrow English storybooks. "
                    "Woman: What time does it open? Boy: At 9:00 a.m."
                )
                listening_bank = [
                    (
                        f"Where is Tom going this Sunday morning? (Group {item_no})",
                        ["A. Tianjin Library", "B. City Park", "C. Science Museum", "D. Post Office"],
                        "A",
                    ),
                    (
                        f"How will Tom go there? (Group {item_no})",
                        ["A. By bus", "B. By subway", "C. By bike", "D. On foot"],
                        "B",
                    ),
                    (
                        f"What books does Tom want to borrow? (Group {item_no})",
                        ["A. Maths books", "B. History books", "C. English storybooks", "D. Music books"],
                        "C",
                    ),
                    (
                        f"When does the library open? (Group {item_no})",
                        ["A. At 8:00 a.m.", "B. At 8:30 a.m.", "C. At 9:30 a.m.", "D. At 9:00 a.m."],
                        "D",
                    ),
                    (
                        f"Who is Tom talking with? (Group {item_no})",
                        ["A. A woman", "B. His brother", "C. His uncle", "D. A driver"],
                        "A",
                    ),
                ]
                for sub_i, sub_score in enumerate(sub_scores):
                    stem_txt, opts, ans_letter = listening_bank[sub_i % len(listening_bank)]
                    sub_questions.append(
                        {
                            "question_type": qtype,
                            "score": sub_score,
                            "difficulty": diff,
                            "knowledge_tags": [kp],
                            "stem_md": stem_txt,
                            "options": opts,
                            "answer_md": ans_letter,
                            "analysis_md": f"ENG_ANALYSIS_SECRET_{item_no}_{sub_i + 1}: 根据听力脚本细节可直接选 {ans_letter}。",
                            "scoring_rubric_md": f"ENG_RUBRIC_SECRET_{item_no}_{sub_i + 1}: 选对得 {sub_score:g} 分。",
                            "figure_status": "none",
                            "figure_hint": "",
                        }
                    )
                items.append(
                    {
                        "item_no": item_no,
                        "group_type": "listening",
                        "title": f"Listening Dialogue ({item_no})",
                        "material_md": "Listen to the following dialogue carefully and choose the best answer to each question.",
                        "listening_script_md": script_text,
                        "sub_questions": sub_questions,
                    }
                )
            else:
                passage = (
                    f"Read the passage carefully ({item_no}). "
                    "Tianjin is a beautiful coastal city in northern China. "
                    "Many middle school students enjoy reading along the Haihe River. "
                    "To improve English, they listen to English songs, keep vocabulary notebooks, "
                    "and practice speaking every day after school."
                )
                reading_bank = [
                    (
                        f"Where is Tianjin located according to the passage? ({item_no})",
                        ["A. In northern China", "B. In southern China", "C. In western China", "D. In central China"],
                        "A",
                    ),
                    (
                        f"Which river is mentioned in the passage? ({item_no})",
                        ["A. The Yellow River", "B. The Haihe River", "C. The Pearl River", "D. The Yangtze River"],
                        "B",
                    ),
                    (
                        f"What do students keep to improve English? ({item_no})",
                        ["A. Diaries in French", "B. Maps", "C. Vocabulary notebooks", "D. Toys"],
                        "C",
                    ),
                    (
                        f"When do students practice speaking English? ({item_no})",
                        ["A. Before breakfast", "B. At midnight", "C. During exams", "D. Every day after school"],
                        "D",
                    ),
                    (
                        f"What is the main topic of the passage? ({item_no})",
                        ["A. Tips for learning English in Tianjin", "B. Cooking seafood", "C. Climbing mountains", "D. Buying tickets"],
                        "A",
                    ),
                ]
                for sub_i, sub_score in enumerate(sub_scores):
                    stem_txt, opts, ans_letter = reading_bank[sub_i % len(reading_bank)]
                    sub_questions.append(
                        {
                            "question_type": "single_choice",
                            "score": sub_score,
                            "difficulty": diff,
                            "knowledge_tags": [kp],
                            "stem_md": stem_txt,
                            "options": opts,
                            "answer_md": ans_letter,
                            "analysis_md": f"ENG_ANALYSIS_SECRET_{item_no}_{sub_i + 1}: 原文细节定位可知答案为 {ans_letter}。",
                            "scoring_rubric_md": f"ENG_RUBRIC_SECRET_{item_no}_{sub_i + 1}: 选对得 {sub_score:g} 分。",
                            "figure_status": "none",
                            "figure_hint": "",
                        }
                    )
                items.append(
                    {
                        "item_no": item_no,
                        "group_type": "reading",
                        "title": f"Reading Comprehension ({item_no})",
                        "material_md": passage,
                        "listening_script_md": "",
                        "sub_questions": sub_questions,
                    }
                )
            continue

        if is_junior_english:
            if qtype == "writing":
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": "writing",
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": "Write a short passage (about 80 words) giving advice on how to learn English well.",
                        "options": [],
                        "answer_md": "ENG_ANS_SECRET_WRITING: English is very useful. First, why not listen to English radio every morning?",
                        "analysis_md": "ENG_ANALYSIS_SECRET_WRITING: 书面表达需包含要点并运用提建议句型。",
                        "scoring_rubric_md": "ENG_RUBRIC_SECRET_WRITING: 内容完整 10 分，语言流畅无语法错误 10 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            else:
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"Why not ____ down the new words in your English notebook? (No.{item_no})",
                        "options": ["A. write", "B. writing", "C. to write", "D. wrote"],
                        "answer_md": "A",
                        "analysis_md": f"ENG_ANALYSIS_SECRET_{item_no}: Why not 后接动词原形 write。",
                        "scoring_rubric_md": f"ENG_RUBRIC_SECRET_{item_no}: 选 A 得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            continue

        # ---------- 2. 高中数学（含刻意错答题 + 刻意超纲题 + 多行分段函数 + SVG 配图） ----------
        if is_senior_math:
            if section_num == 1 and idx == 0:
                # 刻意错答题：正确交集为 B.{2, 3}，但故意错标答案 "A"
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": ["集合的交集运算"],
                        "stem_md": "已知集合 $A = \\{1, 2, 3\\}$，$B = \\{2, 3, 4\\}$，则 $A \\cap B =$（ ）。",
                        "options": ["A. $\\{1\\}$", "B. $\\{2, 3\\}$", "C. $\\{1, 4\\}$", "D. $\\{1, 2, 3, 4\\}$"],
                        "answer_md": "A",
                        "analysis_md": "SENIOR_ANALYSIS_SECRET_Q1: 故意错误标注为仅属于 A 的元素。",
                        "scoring_rubric_md": "SENIOR_RUBRIC_SECRET_Q1: 选对得 5 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            elif section_num == 1 and idx == 1:
                # 刻意超纲题：涉及未学禁区「第七章 复数」，答案正确为 C，触发 warning
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": ["复数的模长"],
                        "stem_md": "已知复数 $z = 3 + 4i$（其中 $i$ 为虚数单位），则复数 $z$ 的模长 $|z| =$（ ）。",
                        "options": ["A. 3", "B. 4", "C. 5", "D. 7"],
                        "answer_md": "C",
                        "analysis_md": "SENIOR_ANALYSIS_SECRET_Q2: 由模长公式得 $|z| = \\sqrt{3^2 + 4^2} = 5$。",
                        "scoring_rubric_md": "SENIOR_RUBRIC_SECRET_Q2: 选 C 得 5 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            elif qtype == "single_choice":
                k_val = idx + 1
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"已知向量 $\\vec{{a}} = (1, {k_val})$，$\\vec{{b}} = ({k_val * 2}, -2)$，则 $\\vec{{a}} \\cdot \\vec{{b}} =$（ ）（题{item_no}）。",
                        "options": ["A. 0", "B. 2", "C. -2", "D. 4"],
                        "answer_md": "A",
                        "analysis_md": f"SENIOR_ANALYSIS_SECRET_Q{item_no}: 数量积为 $1 \\times {k_val * 2} + {k_val} \\times (-2) = 0$。",
                        "scoring_rubric_md": f"SENIOR_RUBRIC_SECRET_Q{item_no}: 选 A 得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            elif qtype == "fill_blank":
                n_val = idx + 2
                ans_val = n_val * 2
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"已知正实数 $x > 0$，则 $y = x + \\frac{{{n_val * n_val}}}{{x}}$ 的最小值为 ______。（第{item_no}题）",
                        "options": [],
                        "answer_md": str(ans_val),
                        "analysis_md": f"SENIOR_ANALYSIS_SECRET_Q{item_no}: 由基本不等式得最小值为 $2\\sqrt{{{n_val * n_val}}} = {ans_val}$。",
                        "scoring_rubric_md": f"SENIOR_RUBRIC_SECRET_Q{item_no}: 填 {ans_val} 得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            else:
                # 解答题（第1道必须含多行分段函数 \begin{cases} 公式，第2道附安全 SVG 配图）
                if idx == 0:
                    stem_md = (
                        "已知分段函数\n"
                        "\\[\n"
                        "f(x) = \\begin{cases}\n"
                        "x^2 + 1, & x \\le 0 \\\\\n"
                        "2x - 3, & x > 0\n"
                        "\\end{cases}\n"
                        "\\]\n"
                        "求 $f(-2)$ 与 $f(f(-1))$ 的值。"
                    )
                    ans_md = "$f(-2)=5$，$f(f(-1))=1$"
                    ana_md = (
                        "SENIOR_ANALYSIS_SECRET_Q16: 因 $-2 \\le 0$ 故 $f(-2) = (-2)^2+1=5$；"
                        "因 $-1 \\le 0$ 故 $f(-1)=2 > 0$，从而 $f(f(-1))=f(2)=2\\times 2-3=1$。"
                    )
                else:
                    stem_md = (
                        f"已知二次函数 $g(x) = x^2 - {2 * (idx + 1)}x + {(idx + 1) ** 2 - 1}$，"
                        f"求函数 $g(x)$ 在区间 $[0, {idx + 3}]$ 上的最小值。（题{item_no}）"
                    )
                    ans_md = "-1"
                    ana_md = f"SENIOR_ANALYSIS_SECRET_Q{item_no}: 配方得 $g(x) = (x - {idx + 1})^2 - 1$，对称轴在区间内故最小值为 $-1$。"

                q_obj: dict[str, Any] = {
                    "item_no": item_no,
                    "question_type": qtype,
                    "score": score,
                    "difficulty": diff,
                    "knowledge_tags": [kp],
                    "stem_md": stem_md,
                    "options": [],
                    "answer_md": ans_md,
                    "analysis_md": ana_md,
                    "scoring_rubric_md": f"SENIOR_RUBRIC_SECRET_Q{item_no}: 步骤完整准确得 {score:g} 分。",
                    "figure_status": "svg_generated" if idx == 1 else "none",
                    "figure_hint": "抛物线开口与对称轴示意" if idx == 1 else "",
                }
                if idx == 1:
                    q_obj["svg_content"] = _safe_sample_svg("g(x)")
                    q_obj["figure_caption"] = "函数单调性与最值示意图"
                items.append(q_obj)
            continue

        # ---------- 3. 小学数学与其他默认学科 ----------
        if is_primary_math:
            if qtype == "single_choice":
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"钟面上秒针走 $2$ 圈，分针正好走（ ）小格。（第{item_no}题）",
                        "options": ["A. 2", "B. 10", "C. 60", "D. 120"],
                        "answer_md": "A",
                        "analysis_md": f"PRIMARY_ANALYSIS_SECRET_{item_no}: 秒针走 1 圈是 60 秒即 1 分，分针走 1 小格，走 2 圈则分针走 2 小格。",
                        "scoring_rubric_md": f"PRIMARY_RUBRIC_SECRET_{item_no}: 选 A 得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            elif qtype == "true_false":
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"判断：$1\\text{{ 分 }} 30\\text{{ 秒}} = 90\\text{{ 秒}}$。（ ）（第{item_no}题）",
                        "options": [],
                        "answer_md": f"PRIMARY_ANS_SECRET_{item_no}: 正确",
                        "analysis_md": f"PRIMARY_ANALYSIS_SECRET_{item_no}: $1\\text{{ 分}} = 60\\text{{ 秒}}$，$60 + 30 = 90$ 秒。",
                        "scoring_rubric_md": f"PRIMARY_RUBRIC_SECRET_{item_no}: 判断正确得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            elif qtype == "fill_blank":
                val = (idx + 1) * 60
                q_fill: dict[str, Any] = {
                    "item_no": item_no,
                    "question_type": qtype,
                    "score": score,
                    "difficulty": diff,
                    "knowledge_tags": [kp],
                    "stem_md": f"单位换算：${idx + 1}\\text{{ 分}} =$ ______ 秒。（第{item_no}题）",
                    "options": [],
                    "answer_md": f"PRIMARY_ANS_SECRET_{item_no}: {val}",
                    "analysis_md": f"PRIMARY_ANALYSIS_SECRET_{item_no}: $1\\text{{ 分}} = 60\\text{{ 秒}}$，故为 ${val}$ 秒。",
                    "scoring_rubric_md": f"PRIMARY_RUBRIC_SECRET_{item_no}: 填对得 {score:g} 分。",
                    "figure_status": "svg_generated" if idx == 0 else "none",
                    "figure_hint": "",
                }
                if idx == 0:
                    q_fill["svg_content"] = _safe_sample_svg("1分=60秒")
                    q_fill["figure_caption"] = "时间换算关系图"
                items.append(q_fill)
            elif qtype == "calculation":
                a_num, b_num = 350 + idx * 10, 280
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"列竖式计算：${a_num} + {b_num} =$ ______。（第{item_no}题）",
                        "options": [],
                        "answer_md": f"PRIMARY_ANS_SECRET_{item_no}: {a_num + b_num}",
                        "analysis_md": f"PRIMARY_ANALYSIS_SECRET_{item_no}: 相同数位对齐相加得 ${a_num + b_num}$。",
                        "scoring_rubric_md": f"PRIMARY_RUBRIC_SECRET_{item_no}: 计算准确得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            else:
                items.append(
                    {
                        "item_no": item_no,
                        "question_type": qtype,
                        "score": score,
                        "difficulty": diff,
                        "knowledge_tags": [kp],
                        "stem_md": f"小明早上 $7:30$ 从家出发，$7:{45 + idx}$ 到校，路上用了多少分钟？（第{item_no}题）",
                        "options": [],
                        "answer_md": f"PRIMARY_ANS_SECRET_{item_no}: {15 + idx} 分钟",
                        "analysis_md": f"PRIMARY_ANALYSIS_SECRET_{item_no}: ${45 + idx} - 30 = {15 + idx}$（分钟）。",
                        "scoring_rubric_md": f"PRIMARY_RUBRIC_SECRET_{item_no}: 列式与结果均正确得 {score:g} 分。",
                        "figure_status": "none",
                        "figure_hint": "",
                    }
                )
            continue

        # 通用学科回退模板
        if c["is_grouped"]:
            sub_scores = _split_score(score, c["sub_count"])
            sub_questions = [
                {
                    "question_type": qtype if "choice" in qtype else "single_choice",
                    "score": sub_score,
                    "difficulty": diff,
                    "knowledge_tags": [kp],
                    "stem_md": f"第 {item_no} 组第 {sub_i + 1} 小题（{kp}）：计算 $1 + 1 =$（ ）。",
                    "options": ["A. 2", "B. 3", "C. 4", "D. 5"],
                    "answer_md": "A",
                    "analysis_md": "由基本加法可得结果为 2。",
                    "scoring_rubric_md": f"答对得 {sub_score:g} 分。",
                    "figure_status": "none",
                    "figure_hint": "",
                }
                for sub_i, sub_score in enumerate(sub_scores)
            ]
            items.append(
                {
                    "item_no": item_no,
                    "group_type": "listening" if c["is_listening"] else "material",
                    "title": f"综合材料题组 ({item_no})",
                    "material_md": f"材料正文（{item_no}）",
                    "listening_script_md": f"LISTENING_SCRIPT_{item_no}" if c["is_listening"] else "",
                    "sub_questions": sub_questions,
                }
            )
            continue

        items.append(
            {
                "item_no": item_no,
                "question_type": qtype,
                "score": score,
                "difficulty": diff,
                "knowledge_tags": [kp],
                "stem_md": f"第 {item_no} 题（{kp}）：计算 $1 + 1 =$（ ）。",
                "options": ["A. 2", "B. 3", "C. 4", "D. 5"] if "choice" in qtype else [],
                "answer_md": "A" if "choice" in qtype else "2",
                "analysis_md": "由基本加法可得结果为 2。",
                "scoring_rubric_md": f"答对得 {score:g} 分。",
                "figure_status": "none",
                "figure_hint": "",
            }
        )

    return {"items": items}


def _build_regenerated_question_payload(user_text: str) -> dict[str, Any]:
    """针对单题重写请求返回已修复且绝不超纲的合法试题 JSON。"""
    orig_m = re.search(
        r"### 原题内容[^\n]*\n(.+?)(?:\n\n### |\Z)",
        user_text,
        flags=re.DOTALL,
    )
    orig_block = orig_m.group(1) if orig_m else user_text
    if "复数" in orig_block or "z = 3 + 4i" in orig_block:
        return {
            "stem_md": "【修订防超纲】“$x > 2$”是“$x^2 > 4$”的（ ）。",
            "options": [
                "A. 充分不必要条件",
                "B. 必要不充分条件",
                "C. 充要条件",
                "D. 既不充分也不必要条件",
            ],
            "answer_md": "A",
            "analysis_md": "SENIOR_ANALYSIS_SECRET_REGEN2: 当 $x > 2$ 时必有 $x^2 > 4$；反之 $x = -3$ 满足 $x^2 > 4$ 但不满足 $x > 2$。",
            "scoring_rubric_md": "SENIOR_RUBRIC_SECRET_REGEN2: 选 A 得全分。",
            "knowledge_tags": ["充分条件与必要条件"],
            "figure_status": "none",
            "figure_hint": "",
        }

    return {
        "stem_md": "【修订纠正】已知集合 $A = \\{1, 2, 3, 5\\}$，$B = \\{2, 3, 6\\}$，则 $A \\cap B =$（ ）。",
        "options": [
            "A. $\\{1, 5\\}$",
            "B. $\\{2, 3\\}$",
            "C. $\\{6\\}$",
            "D. $\\{1, 2, 3, 5, 6\\}$",
        ],
        "answer_md": "B",
        "analysis_md": "SENIOR_ANALYSIS_SECRET_REGEN1: 同时属于集合 $A$ 与集合 $B$ 的公共元素为 $2$ 和 $3$。",
        "scoring_rubric_md": "SENIOR_RUBRIC_SECRET_REGEN1: 选 B 得全分。",
        "knowledge_tags": ["集合的交集运算"],
        "figure_status": "none",
        "figure_hint": "",
    }


def _solve_independently_without_ground_truth(user_text: str) -> dict[str, Any]:
    """完全隔离原答案与原解析，仅依据题干、选项、共享材料与未学禁区执行独立求解。"""
    stem_m = re.search(r"### 题目题干\n(.+?)(?:\n\n### |\Z)", user_text, flags=re.DOTALL)
    stem_text = stem_m.group(1).strip() if stem_m else user_text

    forbidden_m = re.search(r"### 跨册未学禁区[^\n]*\n(.+?)(?:\n\n### |\Z)", user_text, flags=re.DOTALL)
    forbidden_text = forbidden_m.group(1) if forbidden_m else ""

    # 1. 检测跨册未学禁区超纲（如复数题触及「第七章 复数」）
    out_of_scope = False
    out_of_scope_reason = ""
    if "复数" in stem_text and "复数" in forbidden_text:
        out_of_scope = True
        out_of_scope_reason = "题目考查复数概念与模长，触及未学禁区「第七章 复数」。"

    # 2. 按学科题干特征独立求解
    if "A = \\{1, 2, 3\\}" in stem_text and "B = \\{2, 3, 4\\}" in stem_text:
        return {
            "independent_answer": "B",
            "solving_steps": "集合 A={1,2,3} 与 B={2,3,4} 的公共元素为 2 和 3，因此交集为 {2,3}，对应选项 B。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "A = \\{1, 2, 3, 5\\}" in stem_text and "B = \\{2, 3, 6\\}" in stem_text:
        return {
            "independent_answer": "B",
            "solving_steps": "集合交集只取公共元素 2 与 3，对应选项 B。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "z = 3 + 4i" in stem_text:
        return {
            "independent_answer": "C",
            "solving_steps": "复数模长 |z| = sqrt(3^2 + 4^2) = 5，对应选项 C。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": out_of_scope,
            "out_of_scope_reason": out_of_scope_reason,
        }
    if "x > 2" in stem_text and "x^2 > 4" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "x>2 能推出 x^2>4，反之 x=-3 时不成立，故为充分不必要条件，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "\\vec{a} \\cdot \\vec{b}" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "向量坐标数量积相乘之和等于 0，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }

    # 高中数学填空题：x + k^2/x 最小值 = 2*k
    min_m = re.search(r"\\frac\{(\d+)\}\{x\}", stem_text)
    if min_m:
        sq = int(min_m.group(1))
        val = int(round(2 * (sq ** 0.5)))
        return {
            "independent_answer": str(val),
            "solving_steps": f"由基本不等式 x + {sq}/x >= 2*sqrt({sq}) = {val}。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }

    # 高中数学分段函数解答题
    if "\\begin{cases}" in stem_text and "f(f(-1))" in stem_text:
        return {
            "independent_answer": "$f(-2)=5$，$f(f(-1))=1$",
            "solving_steps": "由分段函数定义，-2<=0 得 f(-2)=5；-1<=0 得 f(-1)=2>0，再代入 2x-3 得 1。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }

    # 二次函数最值解答题
    if "g(x) = x^2" in stem_text:
        return {
            "independent_answer": "-1",
            "solving_steps": "配方后顶点纵坐标为 -1，在闭区间内取得最小值 -1。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }

    # 初中英语听力与阅读题目独立求解
    if "Where is Tom going" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "依据听力材料 I am going to Tianjin Library，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "How will Tom go there" in stem_text:
        return {
            "independent_answer": "B",
            "solving_steps": "依据听力材料 by subway，选 B。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "What books does Tom want to borrow" in stem_text:
        return {
            "independent_answer": "C",
            "solving_steps": "依据听力材料 borrow English storybooks，选 C。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "When does the library open" in stem_text:
        return {
            "independent_answer": "D",
            "solving_steps": "依据听力材料 At 9:00 a.m.，选 D。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "Who is Tom talking with" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "对话对象为 Woman，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "Where is Tianjin located" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "阅读材料首句 in northern China，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "Which river is mentioned" in stem_text:
        return {
            "independent_answer": "B",
            "solving_steps": "材料提到 along the Haihe River，选 B。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "What do students keep" in stem_text:
        return {
            "independent_answer": "C",
            "solving_steps": "材料提到 keep vocabulary notebooks，选 C。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "When do students practice speaking" in stem_text:
        return {
            "independent_answer": "D",
            "solving_steps": "材料末句 every day after school，选 D。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "What is the main topic" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "通篇讲述在天津学习英语的方法，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "Why not" in stem_text:
        return {
            "independent_answer": "A",
            "solving_steps": "Why not 后接动词原形 write，选 A。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }
    if "题型：writing" in user_text:
        return {
            "independent_answer": "",
            "solving_steps": "书面表达题干表述完整，要点清晰，无超纲词汇。",
            "has_contradiction": False,
            "contradiction_reason": "",
            "out_of_scope": False,
            "out_of_scope_reason": "",
        }

    return {
        "independent_answer": "A",
        "solving_steps": "根据题干已知条件推理可得标准结果 A。",
        "has_contradiction": False,
        "contradiction_reason": "",
        "out_of_scope": out_of_scope,
        "out_of_scope_reason": out_of_scope_reason,
    }


def _semantic_compare_answers(user_text: str) -> dict[str, Any]:
    """处理独立二次验算对长文本主观题的第二轮语义结论核对。"""
    indep_m = re.search(r"独立求解答案：(.+)", user_text)
    orig_m = re.search(r"待核查原标答：(.+)", user_text)
    indep = indep_m.group(1).strip() if indep_m else ""
    orig = orig_m.group(1).strip() if orig_m else ""

    # 剥离测试哨兵前缀与空白对比数值/核心结论
    cleaned_orig = re.sub(r"[A-Z_]+SECRET[A-Z0-9_]*:\s*", "", orig)
    norm_indep = re.sub(r"[\s$。，,.]", "", indep).lower()
    norm_orig = re.sub(r"[\s$。，,.]", "", cleaned_orig).lower()

    consistent = bool(norm_indep and norm_orig and (norm_indep in norm_orig or norm_orig in norm_indep))
    return {
        "is_consistent": consistent,
        "diff_reason": "" if consistent else f"独立结论({indep})与原标答({orig})不一致",
    }


class MockOpenAIServer:
    """本地 OpenAI /v1/chat/completions Mock 服务桩：智能路由 vision / generation / verification。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0
        self.vision_calls: list[dict[str, Any]] = []
        self.generation_calls: list[dict[str, Any]] = []
        self.verification_calls: list[dict[str, Any]] = []
        self.verification_leak_violations: list[str] = []

    @property
    def base_url(self) -> str:
        """返回动态绑定的 OpenAI 兼容 /v1 基础地址。"""
        return f"http://127.0.0.1:{self.port}/v1"

    def _dispatch_completion(self, payload: dict[str, Any]) -> tuple[str, dict[str, int]]:
        """按模型槽位与提示词特征分发模拟大模型响应。"""
        model = str(payload.get("model") or "mock-model")
        messages = payload.get("messages") or []
        sys_text, user_text, has_image = _extract_user_and_system_text(messages)

        # 1. 连通性探测
        if user_text.strip() == "Reply with OK.":
            return "OK", {"prompt_tokens": 5, "completion_tokens": 2, "total_tokens": 7}

        # 2. 视觉模型路由（目录页 VLM 切分 & 扫描物理页转录）
        if has_image or "vision" in model:
            with self._lock:
                self.vision_calls.append({"model": model, "prompt_preview": user_text[:120]})

            if "教材目录结构化提取专家" in user_text or "目录页" in user_text:
                obj = {
                    "units": [
                        {"title": "第一章 机械运动", "start_page": 1, "end_page": 2},
                        {"title": "第二章 声现象", "start_page": 3, "end_page": 4},
                    ]
                }
                return json.dumps(obj, ensure_ascii=False), {
                    "prompt_tokens": 120,
                    "completion_tokens": 45,
                    "total_tokens": 165,
                }

            page_m = re.search(r"第\s*(\d+)\s*页", user_text)
            page_no = int(page_m.group(1)) if page_m else 1
            if page_no == 3:
                md_text = (
                    "## 第一章 机械运动（第 3 页扫描转录）\n\n"
                    "国际单位制中长度单位为米（$\\mathrm{m}$），换算关系：$1\\,\\mathrm{km} = 1000\\,\\mathrm{m}$。\n\n"
                    "> [配图说明：刻度尺测量物体长度示意]"
                )
            elif page_no == 4:
                md_text = (
                    "## 第2节 运动的快慢（第 4 页扫描转录）\n\n"
                    "平均速度定义式：\n\n"
                    "$$v = \\frac{s}{t}$$\n\n"
                    "常用换算：$1\\,\\mathrm{m/s} = 3.6\\,\\mathrm{km/h}$。\n\n"
                    "> [配图说明：匀速直线运动 s-t 图像]"
                )
            else:
                md_text = (
                    f"## 物理扫描第 {page_no} 页转录\n\n"
                    "声音由物体振动产生，空气中声速约 $340\\,\\mathrm{m/s}$。"
                )

            obj = {"markdown_content": md_text, "has_figures": True, "quality_flag": "ok"}
            return json.dumps(obj, ensure_ascii=False), {
                "prompt_tokens": 200,
                "completion_tokens": 90,
                "total_tokens": 290,
            }

        # 3. 独立二次验算路由（物理隔离原标答检查 + 独立重解 + 二轮对比）
        if "verification" in model or "独立审校任务" in user_text or "教研审校比对助手" in sys_text:
            with self._lock:
                self.verification_calls.append({"model": model, "user_preview": user_text[:200]})
                if "独立审校任务" in user_text:
                    for forbidden_marker in ("原标答", "原答案", "原解析", "SECRET"):
                        if forbidden_marker in user_text:
                            self.verification_leak_violations.append(
                                f"首轮验算请求疑似泄漏禁止字段 '{forbidden_marker}'"
                            )

            if "教研审校比对助手" in sys_text:
                res_obj = _semantic_compare_answers(user_text)
            else:
                res_obj = _solve_independently_without_ground_truth(user_text)
            return json.dumps(res_obj, ensure_ascii=False), {
                "prompt_tokens": 80,
                "completion_tokens": 50,
                "total_tokens": 130,
            }

        # 4. 生成与精编重出路由（跨单元专题讲义 / 知识点讲义 / 双向细目表 / 分大题命题 / 单题重出）
        with self._lock:
            self.generation_calls.append({"model": model, "user_text": user_text})

        if "cross_unit_themes" in user_text or "横向串联与期末总复习" in user_text:
            obj = _build_topic_review_payload(user_text)
            return json.dumps(obj, ensure_ascii=False), {
                "prompt_tokens": 240,
                "completion_tokens": 280,
                "total_tokens": 520,
            }

        if "六大板块知识点讲义" in user_text:
            obj = _build_knowledge_payload(user_text)
            return json.dumps(obj, ensure_ascii=False), {
                "prompt_tokens": 220,
                "completion_tokens": 260,
                "total_tokens": 480,
            }

        if "双向细目表" in user_text:
            obj = _build_spec_table_payload(user_text)
            return json.dumps(obj, ensure_ascii=False), {
                "prompt_tokens": 260,
                "completion_tokens": 300,
                "total_tokens": 560,
            }

        if "请重新编写试卷" in user_text or "精准重写单道试题" in sys_text:
            obj = _build_regenerated_question_payload(user_text)
            return json.dumps(obj, ensure_ascii=False), {
                "prompt_tokens": 180,
                "completion_tokens": 140,
                "total_tokens": 320,
            }

        obj = _build_section_questions_payload(user_text)
        return json.dumps(obj, ensure_ascii=False), {
            "prompt_tokens": 320,
            "completion_tokens": 420,
            "total_tokens": 740,
        }

    def start(self) -> MockOpenAIServer:
        """绑定 127.0.0.1:0 并启动 OpenAI 兼容 Mock HTTP 服务。"""
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                if path not in ("/v1/chat/completions", "/chat/completions"):
                    _write_json_response(self, 404, {"error": {"message": f"Unknown path: {path}"}})
                    return

                payload = _read_request_json(self)
                content_str, usage = outer._dispatch_completion(payload)
                model_name = str(payload.get("model") or "mock-model")
                _write_json_response(
                    self,
                    200,
                    {
                        "id": "chatcmpl-e2e-mock",
                        "object": "chat.completion",
                        "model": model_name,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": content_str},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": usage,
                    },
                )

        class _ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = _ReusableHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"mock-openai-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        """优雅关闭 Mock 服务并释放监听端口。"""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> MockOpenAIServer:
        return self.start()

    def __exit__(self, *_args: object) -> None:
        self.stop()


class MockLocalOcrServer:
    """本地离线 OCR HTTP Mock 服务桩：支持 MinerU / PaddleOCR / Generic 响应与 503 故障注入。"""

    def __init__(
        self,
        *,
        expected_token: str | None = None,
        fail_mode: bool = False,
        fail_status_code: int = 503,
    ) -> None:
        self._expected_token = expected_token
        self.fail_mode = fail_mode
        self.fail_status_code = fail_status_code
        self._lock = threading.Lock()
        self.request_log: list[dict[str, Any]] = []
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = 0

    @property
    def base_url(self) -> str:
        """返回动态绑定的本地 OCR HTTP 基础地址。"""
        return f"http://127.0.0.1:{self.port}"

    def build_endpoint_url(self, path: str = "/file_parse") -> str:
        """构造完整本地 OCR 服务端点地址。"""
        clean_path = path if path.startswith("/") else f"/{path}"
        return f"{self.base_url}{clean_path}"

    def set_fail_mode(self, enabled: bool, *, status_code: int = 503) -> None:
        """动态切换故障注入模式，用于端到端验证 OCR 失败脱敏与缓存隔离。"""
        with self._lock:
            self.fail_mode = enabled
            self.fail_status_code = status_code

    def start(self) -> MockLocalOcrServer:
        """绑定 127.0.0.1:0 并启动后台本地 OCR HTTP 服务线程。"""
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                raw_len = self.headers.get("Content-Length") or "0"
                body_len = int(raw_len)
                raw_body = self.rfile.read(body_len) if body_len > 0 else b""
                auth_header = str(self.headers.get("Authorization") or "")
                content_type = str(self.headers.get("Content-Type") or "")

                with outer._lock:
                    fail_mode = outer.fail_mode
                    fail_code = outer.fail_status_code
                    expected_tok = outer._expected_token

                token_matched = (
                    auth_header == f"Bearer {expected_tok}"
                    if expected_tok is not None
                    else auth_header.startswith("Bearer ")
                )

                # 故意仅记录脱敏摘要，不在内存日志留存明文 token
                log_entry = {
                    "method": "POST",
                    "path": path,
                    "has_auth": bool(auth_header),
                    "token_matched": token_matched,
                    "content_type": content_type.split(";", 1)[0].strip(),
                    "body_bytes": len(raw_body),
                    "status_code": fail_code if fail_mode else 200,
                }
                with outer._lock:
                    outer.request_log.append(log_entry)

                if fail_mode:
                    # 故意在 503 响应体回显请求头中的 Authorization 原文，测试后端脱敏防泄露
                    echo_msg = (
                        f"Local OCR service unavailable (HTTP {fail_code}); "
                        f"rejected credential {auth_header}"
                    ).encode("utf-8")
                    _write_bytes_response(
                        self,
                        fail_code,
                        "text/plain; charset=utf-8",
                        echo_msg,
                    )
                    return

                if expected_tok is not None and not token_matched:
                    _write_json_response(
                        self,
                        401,
                        {"error": "Unauthorized OCR request"},
                    )
                    return

                # 根据请求路径返回 MinerU / PaddleOCR / Generic 规范结构
                if "predict" in path or "paddle" in path:
                    _write_json_response(
                        self,
                        200,
                        {
                            "results": [
                                [{"text": "## PaddleOCR 本地识别结果", "confidence": 0.99}],
                                [{"text": "瞬时速度公式：$v = \\frac{\\Delta s}{\\Delta t}$", "confidence": 0.98}],
                            ],
                            "has_figures": True,
                            "quality_flag": "ok",
                        },
                    )
                    return

                if "file_parse" in path or "mineru" in path:
                    _write_json_response(
                        self,
                        200,
                        {
                            "backend": "pipeline",
                            "results": {
                                "page_ocr.png": {
                                    "md_content": (
                                        "## MinerU 本地离线 OCR 识别结果\n\n"
                                        "运动学瞬时速度与加速度关系：\n\n"
                                        "$$v = \\frac{\\Delta s}{\\Delta t}, \\quad a = \\frac{\\Delta v}{\\Delta t}$$\n\n"
                                        "> [配图说明：本地 OCR 识别位移-时间图像]"
                                    )
                                }
                            },
                            "has_figures": True,
                            "quality_flag": "ok",
                        },
                    )
                    return

                _write_json_response(
                    self,
                    200,
                    {
                        "markdown_content": (
                            "## 本地通用 OCR 识别结果\n\n"
                            "速度与路程公式：$v = \\frac{s}{t}$。"
                        ),
                        "has_figures": False,
                        "quality_flag": "ok",
                    },
                )

        class _ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = _ReusableHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name=f"mock-ocr-{self.port}",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        """优雅关闭本地 OCR Mock 服务并释放 Socket。"""
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> MockLocalOcrServer:
        return self.start()

    def __exit__(self, *_args: object) -> None:
        self.stop()
