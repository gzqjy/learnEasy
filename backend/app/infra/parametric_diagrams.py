"""确定性参数化学科插图渲染引擎（零幻觉、毫秒级、100% 离线）。

专为本地 4B–8B 小模型与离线模式设计：小模型无需手算复杂 SVG 坐标，
只需输出简短的结构化 `diagram_spec` JSON，由本模块确定性渲染为教科书级高精度静态 SVG。
支持 8 类中学高频标准图形：
1. meter_dial（电流表/电压表精准刻度盘与指针）
2. series_circuit（串联电路，支持电源/开关/电流表/电阻/灯泡/滑变/局部电压表）
3. parallel_circuit（并联电路，支持干路开关/干路表/双支路元件与支路表）
4. household_circuit（家庭电路：火线/零线/地线/保险丝/开关控火线接灯泡/三孔插座）
5. force_diagram（水平面或斜面物体受力分析图：G/N/f/F）
6. optics_lens（凸透镜/凹透镜标准光路成像图：主光轴/F/2F/物/像/光线）
7. coordinate_plot（平面直角坐标系与一次/二次/反比例函数图像）
8. geometry_triangle（几何三角形，支持直角符号/高线/中线/外接圆标注）
"""

from __future__ import annotations

import html
import math
from typing import Any

from app.infra.svg_sanitizer import safe_sanitize_svg

SUPPORTED_DIAGRAM_TYPES: tuple[str, ...] = (
    "meter_dial",
    "series_circuit",
    "parallel_circuit",
    "household_circuit",
    "force_diagram",
    "optics_lens",
    "coordinate_plot",
    "geometry_triangle",
)

PARAMETRIC_DIAGRAM_HINT = (
    "【离线/小模型高精度绘图优先规则】\n"
    "若题目属于以下 8 类常见中学标准图形，请优先在返回对象中提供简短 `diagram_spec` 字段（系统将用确定性引擎 100% 精准绘制，无需手写冗长 SVG 坐标）：\n"
    "- 电表读数: {\"diagram_type\":\"meter_dial\",\"meter\":\"ammeter|voltmeter\",\"range\":\"0-0.6A|0-3A|0-3V|0-15V\",\"reading\":0.24}\n"
    "- 串联电路: {\"diagram_type\":\"series_circuit\",\"components\":[{\"kind\":\"resistor|bulb|rheostat\",\"label\":\"R1\"},{\"kind\":\"bulb\",\"label\":\"L1\"}],\"ammeter\":true,\"voltmeter_across\":0,\"switch_closed\":true}\n"
    "- 并联电路: {\"diagram_type\":\"parallel_circuit\",\"branch1\":{\"kind\":\"resistor|bulb\",\"label\":\"R1\",\"ammeter\":\"A1\"},\"branch2\":{\"kind\":\"bulb\",\"label\":\"L2\"},\"main_ammeter\":\"A\"}\n"
    "- 家庭电路: {\"diagram_type\":\"household_circuit\",\"has_socket\":true,\"has_lamp\":true,\"has_fuse\":true}\n"
    "- 受力分析: {\"diagram_type\":\"force_diagram\",\"incline_deg\":0,\"label\":\"m\",\"forces\":[\"G\",\"N\",\"F\",\"f\"]}\n"
    "- 透镜光路: {\"diagram_type\":\"optics_lens\",\"lens\":\"convex|concave\",\"object_u_f\":2.4}\n"
    "- 函数图像: {\"diagram_type\":\"coordinate_plot\",\"func\":\"linear|quadratic|inverse\",\"a\":1,\"b\":0,\"c\":0,\"label\":\"y=x\"}\n"
    "- 几何三角形: {\"diagram_type\":\"geometry_triangle\",\"labels\":[\"A\",\"B\",\"C\"],\"right_angle\":false,\"altitude\":true}\n"
    "若不属于上述 8 类，则照常填写 `svg_content`。"
)


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


def _render_meter_dial(spec: dict[str, Any]) -> str:
    meter = str(spec.get("meter") or "ammeter").strip().lower()
    is_volt = meter in ("voltmeter", "v", "电压表")
    symbol = "V" if is_volt else "A"
    raw_range = str(spec.get("range") or ("0-3V" if is_volt else "0-0.6A")).replace(" ", "").upper()

    if is_volt:
        use_high = "15" in raw_range
        max_val = 15.0 if use_high else 3.0
        upper_ticks = ("0", "5", "10", "15")
        lower_ticks = ("0", "1", "2", "3")
        t_low, t_high = "3", "15"
        unit = "V"
    else:
        use_high = "3" in raw_range and "0.6" not in raw_range
        max_val = 3.0 if use_high else 0.6
        upper_ticks = ("0", "1", "2", "3")
        lower_ticks = ("0", "0.2", "0.4", "0.6")
        t_low, t_high = "0.6", "3"
        unit = "A"

    try:
        reading = float(spec.get("reading", max_val * 0.4))
    except (TypeError, ValueError):
        reading = max_val * 0.4
    ratio = max(0.0, min(1.0, reading / max_val if max_val else 0.0))

    cx, cy = 200.0, 178.0
    r_arc = 112.0
    start_deg, end_deg = 150.0, 30.0  # 左到右 120 度扇形表盘

    parts: list[str] = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 400 260'>",
        "<rect x='0' y='0' width='400' height='260' fill='#ffffff'/>",
        "<rect x='24' y='16' width='352' height='194' rx='14' fill='#f8fafc' stroke='#1e293b' stroke-width='2.2'/>",
        f"<path d='M {cx + r_arc * math.cos(math.radians(start_deg)):.1f} {cy - r_arc * math.sin(math.radians(start_deg)):.1f} "
        f"A {r_arc:.1f} {r_arc:.1f} 0 0 1 {cx + r_arc * math.cos(math.radians(end_deg)):.1f} {cy - r_arc * math.sin(math.radians(end_deg)):.1f}' "
        "fill='none' stroke='#1e293b' stroke-width='2'/>",
    ]

    # 30 个小格（每 10 个小格一个大格）
    for i in range(31):
        deg = start_deg - (start_deg - end_deg) * (i / 30.0)
        rad = math.radians(deg)
        is_major = i % 10 == 0
        is_mid = i % 5 == 0 and not is_major
        r0 = r_arc - (14.0 if is_major else (9.0 if is_mid else 5.5))
        x1, y1 = cx + r0 * math.cos(rad), cy - r0 * math.sin(rad)
        x2, y2 = cx + r_arc * math.cos(rad), cy - r_arc * math.sin(rad)
        sw = "2.2" if is_major else ("1.5" if is_mid else "1.0")
        parts.append(f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{x2:.1f}' y2='{y2:.1f}' stroke='#1e293b' stroke-width='{sw}'/>")
        if is_major:
            idx = i // 10
            ru = r_arc + 16.0
            rl = r_arc - 27.0
            ux, uy = cx + ru * math.cos(rad), cy - ru * math.sin(rad) + 4
            lx, ly = cx + rl * math.cos(rad), cy - rl * math.sin(rad) + 4
            parts.append(f"<text x='{ux:.1f}' y='{uy:.1f}' text-anchor='middle' font-size='12' font-weight='bold' fill='#0f172a'>{upper_ticks[idx]}</text>")
            parts.append(f"<text x='{lx:.1f}' y='{ly:.1f}' text-anchor='middle' font-size='11.5' fill='#334155'>{lower_ticks[idx]}</text>")

    # 指针
    p_deg = start_deg - (start_deg - end_deg) * ratio
    p_rad = math.radians(p_deg)
    px, py = cx + (r_arc - 6.0) * math.cos(p_rad), cy - (r_arc - 6.0) * math.sin(p_rad)
    parts.append(f"<line x1='{cx:.1f}' y1='{cy:.1f}' x2='{px:.1f}' y2='{py:.1f}' stroke='#dc2626' stroke-width='2.6' stroke-linecap='round'/>")
    parts.append(f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='6' fill='#1e293b'/>")
    parts.append(f"<text x='{cx:.1f}' y='142' text-anchor='middle' font-size='22' font-weight='bold' fill='#1e293b'>{symbol}</text>")

    # 底部三个接线柱及接入连线标识
    posts = [(95, "-", True), (200, t_low, not use_high), (305, t_high, use_high)]
    for x, lbl, connected in posts:
        fill = "#ef4444" if (connected and lbl != "-") else ("#1e293b" if connected else "#ffffff")
        parts.append(f"<circle cx='{x}' cy='228' r='10' fill='{fill}' stroke='#1e293b' stroke-width='2'/>")
        parts.append(f"<text x='{x}' y='252' text-anchor='middle' font-size='12.5' font-weight='bold' fill='#0f172a'>{_esc(lbl)}</text>")
        if connected:
            parts.append(f"<line x1='{x}' y1='210' x2='{x}' y2='218' stroke='#dc2626' stroke-width='2.5'/>")
    title_lbl = str(spec.get("title") or f"{'电压表' if is_volt else '电流表'}（量程 0～{int(max_val) if max_val.is_integer() else max_val}{unit}）")
    parts.append(f"<text x='200' y='34' text-anchor='middle' font-size='12' fill='#475569'>{_esc(title_lbl)}</text>")
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _draw_circuit_component(kind: str, cx: float, cy: float, label: str) -> str:
    k = (kind or "resistor").strip().lower()
    if k in ("bulb", "lamp", "灯泡"):
        return (
            f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='16' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
            f"<line x1='{cx - 11:.1f}' y1='{cy - 11:.1f}' x2='{cx + 11:.1f}' y2='{cy + 11:.1f}' stroke='#1e293b' stroke-width='1.8'/>"
            f"<line x1='{cx + 11:.1f}' y1='{cy - 11:.1f}' x2='{cx - 11:.1f}' y2='{cy + 11:.1f}' stroke='#1e293b' stroke-width='1.8'/>"
            f"<text x='{cx:.1f}' y='{cy - 22:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>{_esc(label)}</text>"
        )
    if k in ("rheostat", "sliding_resistor", "滑动变阻器"):
        return (
            f"<rect x='{cx - 28:.1f}' y='{cy - 10:.1f}' width='56' height='20' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
            f"<line x1='{cx:.1f}' y1='{cy - 26:.1f}' x2='{cx:.1f}' y2='{cy - 11:.1f}' stroke='#1e293b' stroke-width='2'/>"
            f"<polygon points='{cx - 5:.1f},{cy - 16:.1f} {cx + 5:.1f},{cy - 16:.1f} {cx:.1f},{cy - 10:.1f}' fill='#1e293b'/>"
            f"<line x1='{cx:.1f}' y1='{cy - 26:.1f}' x2='{cx + 34:.1f}' y2='{cy - 26:.1f}' stroke='#1e293b' stroke-width='2'/>"
            f"<line x1='{cx + 34:.1f}' y1='{cy - 26:.1f}' x2='{cx + 34:.1f}' y2='{cy:.1f}' stroke='#1e293b' stroke-width='2'/>"
            f"<text x='{cx - 10:.1f}' y='{cy - 28:.1f}' text-anchor='middle' font-size='12' font-weight='bold' fill='#dc2626'>P</text>"
            f"<text x='{cx:.1f}' y='{cy + 26:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>{_esc(label)}</text>"
        )
    return (
        f"<rect x='{cx - 26:.1f}' y='{cy - 11:.1f}' width='52' height='22' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>"
        f"<text x='{cx:.1f}' y='{cy - 17:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>{_esc(label)}</text>"
    )


def _render_series_circuit(spec: dict[str, Any]) -> str:
    raw_comps = spec.get("components")
    comps: list[dict[str, str]] = []
    if isinstance(raw_comps, list):
        for idx, c in enumerate(raw_comps[:3], start=1):
            if isinstance(c, dict):
                comps.append({"kind": str(c.get("kind") or "resistor"), "label": str(c.get("label") or f"R{idx}")})
    if not comps:
        comps = [{"kind": "resistor", "label": "R1"}, {"kind": "bulb", "label": "L1"}]

    show_ammeter = bool(spec.get("ammeter", True))
    v_idx = spec.get("voltmeter_across")
    switch_closed = bool(spec.get("switch_closed", True))

    parts: list[str] = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 420 250'>",
        "<rect x='0' y='0' width='420' height='250' fill='#ffffff'/>",
        # 主矩形回路
        "<rect x='50' y='66' width='320' height='124' fill='none' stroke='#1e293b' stroke-width='2.2'/>",
        # 底部左侧电源（长细正极+，短粗负极-）
        "<rect x='132' y='176' width='20' height='28' fill='#ffffff'/>",
        "<line x1='136' y1='174' x2='136' y2='206' stroke='#1e293b' stroke-width='2'/>",
        "<line x1='148' y1='182' x2='148' y2='198' stroke='#1e293b' stroke-width='4.5'/>",
        "<text x='128' y='172' font-size='13' font-weight='bold' fill='#dc2626'>+</text>",
        "<text x='152' y='172' font-size='14' font-weight='bold' fill='#1e293b'>-</text>",
        "<text x='142' y='224' text-anchor='middle' font-size='12' fill='#475569'>电源</text>",
        # 底部右侧开关 S
        "<rect x='255' y='182' width='36' height='16' fill='#ffffff'/>",
        "<circle cx='258' cy='190' r='3.5' fill='#1e293b'/>",
        "<circle cx='288' cy='190' r='3.5' fill='#1e293b'/>",
        (
            "<line x1='258' y1='190' x2='288' y2='190' stroke='#1e293b' stroke-width='2.4'/>"
            if switch_closed
            else "<line x1='258' y1='190' x2='284' y2='175' stroke='#1e293b' stroke-width='2.4'/>"
        ),
        "<text x='273' y='214' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>S</text>",
    ]

    if show_ammeter:
        parts.append("<circle cx='50' cy='128' r='16' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>")
        parts.append("<text x='50' y='133' text-anchor='middle' font-size='14' font-weight='bold' fill='#2563eb'>A</text>")

    # 顶边均匀分布串联元件
    n = len(comps)
    xs = [50.0 + (320.0 * (i + 1) / (n + 1)) for i in range(n)]
    for idx, (comp, cx) in enumerate(zip(comps, xs)):
        parts.append(_draw_circuit_component(comp["kind"], cx, 66.0, comp["label"]))
        if isinstance(v_idx, int) and v_idx == idx:
            vx1, vx2 = cx - 42.0, cx + 42.0
            parts.append(f"<polyline points='{vx1:.1f},66 {vx1:.1f},24 {vx2:.1f},24 {vx2:.1f},66' fill='none' stroke='#2563eb' stroke-width='1.8'/>")
            parts.append(f"<circle cx='{vx1:.1f}' cy='66' r='3' fill='#2563eb'/>")
            parts.append(f"<circle cx='{vx2:.1f}' cy='66' r='3' fill='#2563eb'/>")
            parts.append(f"<circle cx='{cx:.1f}' cy='24' r='14' fill='#ffffff' stroke='#2563eb' stroke-width='2'/>")
            parts.append(f"<text x='{cx:.1f}' y='29' text-anchor='middle' font-size='13' font-weight='bold' fill='#2563eb'>V</text>")

    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_parallel_circuit(spec: dict[str, Any]) -> str:
    b1 = spec.get("branch1") if isinstance(spec.get("branch1"), dict) else {"kind": "resistor", "label": "R1"}
    b2 = spec.get("branch2") if isinstance(spec.get("branch2"), dict) else {"kind": "bulb", "label": "L2"}
    main_a = str(spec.get("main_ammeter") or "A")

    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 420 260'>",
        "<rect x='0' y='0' width='420' height='260' fill='#ffffff'/>",
        # 外框干路 + 上下两支路
        "<rect x='50' y='46' width='320' height='166' fill='none' stroke='#1e293b' stroke-width='2.2'/>",
        "<line x1='96' y1='46' x2='96' y2='122' stroke='#1e293b' stroke-width='2.2'/>",
        "<line x1='324' y1='46' x2='324' y2='122' stroke='#1e293b' stroke-width='2.2'/>",
        "<line x1='96' y1='122' x2='324' y2='122' stroke='#1e293b' stroke-width='2.2'/>",
        "<circle cx='96' cy='46' r='3.5' fill='#1e293b'/>",
        "<circle cx='324' cy='46' r='3.5' fill='#1e293b'/>",
        # 电源与总开关
        "<rect x='136' y='198' width='20' height='28' fill='#ffffff'/>",
        "<line x1='140' y1='196' x2='140' y2='228' stroke='#1e293b' stroke-width='2'/>",
        "<line x1='152' y1='204' x2='152' y2='220' stroke='#1e293b' stroke-width='4.5'/>",
        "<text x='131' y='194' font-size='13' font-weight='bold' fill='#dc2626'>+</text>",
        "<text x='156' y='194' font-size='14' font-weight='bold' fill='#1e293b'>-</text>",
        "<rect x='250' y='204' width='34' height='16' fill='#ffffff'/>",
        "<circle cx='252' cy='212' r='3.5' fill='#1e293b'/>",
        "<circle cx='282' cy='212' r='3.5' fill='#1e293b'/>",
        "<line x1='252' y1='212' x2='282' y2='212' stroke='#1e293b' stroke-width='2.2'/>",
        "<text x='267' y='234' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>S</text>",
        # 干路电流表
        "<circle cx='50' cy='130' r='16' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>",
        f"<text x='50' y='135' text-anchor='middle' font-size='13' font-weight='bold' fill='#2563eb'>{_esc(main_a)}</text>",
        # 支路1与支路2元件
        _draw_circuit_component(str(b1.get("kind") or "resistor"), 210.0, 46.0, str(b1.get("label") or "R1")),
        _draw_circuit_component(str(b2.get("kind") or "bulb"), 210.0, 122.0, str(b2.get("label") or "L2")),
    ]
    if b1.get("ammeter"):
        parts.append("<circle cx='140' cy='46' r='14' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>")
        parts.append(f"<text x='140' y='51' text-anchor='middle' font-size='12' font-weight='bold' fill='#2563eb'>{_esc(b1['ammeter'])}</text>")
    if b2.get("ammeter"):
        parts.append("<circle cx='140' cy='122' r='14' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>")
        parts.append(f"<text x='140' y='127' text-anchor='middle' font-size='12' font-weight='bold' fill='#2563eb'>{_esc(b2['ammeter'])}</text>")
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_household_circuit(spec: dict[str, Any]) -> str:
    has_lamp = bool(spec.get("has_lamp", True))
    has_socket = bool(spec.get("has_socket", True))
    has_fuse = bool(spec.get("has_fuse", True))
    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 460 240'>",
        "<rect x='0' y='0' width='460' height='240' fill='#ffffff'/>",
        # 三条干线：火线 L、零线 N、地线 PE
        "<line x1='74' y1='42' x2='430' y2='42' stroke='#dc2626' stroke-width='2.4'/>",
        "<line x1='74' y1='78' x2='430' y2='78' stroke='#2563eb' stroke-width='2.4'/>",
        "<line x1='74' y1='114' x2='430' y2='114' stroke='#16a34a' stroke-width='2.2' stroke-dasharray='8,4'/>",
        "<text x='16' y='46' font-size='12.5' font-weight='bold' fill='#dc2626'>火线(L)</text>",
        "<text x='16' y='82' font-size='12.5' font-weight='bold' fill='#2563eb'>零线(N)</text>",
        "<text x='16' y='118' font-size='12.5' font-weight='bold' fill='#16a34a'>地线(PE)</text>",
    ]
    if has_fuse:
        parts.append("<rect x='96' y='34' width='34' height='16' fill='#fef3c7' stroke='#b45309' stroke-width='2'/>")
        parts.append("<text x='113' y='26' text-anchor='middle' font-size='11.5' fill='#92400e'>保险丝</text>")
    if has_lamp:
        # 开关必须接在火线上，再串联灯泡后回零线
        parts.extend([
            "<circle cx='170' cy='42' r='3.5' fill='#dc2626'/>",
            "<line x1='170' y1='42' x2='170' y2='148' stroke='#dc2626' stroke-width='2'/>",
            "<line x1='170' y1='148' x2='196' y2='148' stroke='#1e293b' stroke-width='2'/>",
            "<circle cx='196' cy='148' r='3.2' fill='#1e293b'/>",
            "<line x1='196' y1='148' x2='220' y2='137' stroke='#1e293b' stroke-width='2.2'/>",
            "<circle cx='222' cy='148' r='3.2' fill='#1e293b'/>",
            "<text x='209' y='168' text-anchor='middle' font-size='12' fill='#0f172a'>开关</text>",
            "<line x1='222' y1='148' x2='244' y2='148' stroke='#1e293b' stroke-width='2'/>",
            "<circle cx='260' cy='148' r='16' fill='#ffffff' stroke='#1e293b' stroke-width='2'/>",
            "<line x1='249' y1='137' x2='271' y2='159' stroke='#1e293b' stroke-width='1.6'/>",
            "<line x1='271' y1='137' x2='249' y2='159' stroke='#1e293b' stroke-width='1.6'/>",
            "<text x='260' y='182' text-anchor='middle' font-size='12' fill='#0f172a'>灯泡</text>",
            "<polyline points='260,132 260,78' fill='none' stroke='#2563eb' stroke-width='2'/>",
            "<circle cx='260' cy='78' r='3.5' fill='#2563eb'/>",
        ])
    if has_socket:
        # 三孔插座：左零、右火、上接地
        parts.extend([
            "<rect x='330' y='142' width='76' height='58' rx='8' fill='#f8fafc' stroke='#1e293b' stroke-width='2'/>",
            # 上孔（地线）
            "<rect x='365' y='152' width='6' height='12' fill='#16a34a'/>",
            # 左孔（零线）
            "<rect x='345' y='172' width='6' height='12' fill='#2563eb'/>",
            # 右孔（火线）
            "<rect x='385' y='172' width='6' height='12' fill='#dc2626'/>",
            "<polyline points='368,152 368,114' fill='none' stroke='#16a34a' stroke-width='2'/>",
            "<circle cx='368' cy='114' r='3.5' fill='#16a34a'/>",
            "<polyline points='348,172 348,78' fill='none' stroke='#2563eb' stroke-width='2'/>",
            "<circle cx='348' cy='78' r='3.5' fill='#2563eb'/>",
            "<polyline points='388,172 388,42' fill='none' stroke='#dc2626' stroke-width='2'/>",
            "<circle cx='388' cy='42' r='3.5' fill='#dc2626'/>",
            "<text x='368' y='218' text-anchor='middle' font-size='12' font-weight='bold' fill='#0f172a'>三孔插座（左零右火上接地）</text>",
        ])
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_force_diagram(spec: dict[str, Any]) -> str:
    try:
        angle = max(0.0, min(45.0, float(spec.get("incline_deg", 0))))
    except (TypeError, ValueError):
        angle = 0.0
    label = str(spec.get("label") or "m")
    forces = [str(f).strip() for f in (spec.get("forces") or ["G", "N", "F", "f"]) if str(f).strip()]

    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 380 240'>",
        "<rect x='0' y='0' width='380' height='240' fill='#ffffff'/>",
    ]
    if angle > 1.0:
        parts.append("<polygon points='50,200 330,200 330,105' fill='#f1f5f9' stroke='#334155' stroke-width='2'/>")
        cx, cy = 200.0, 146.0
        parts.append(f"<g transform='rotate(-{angle:.1f} {cx:.1f} {cy:.1f})'>")
        parts.append(f"<rect x='{cx - 26:.1f}' y='{cy - 18:.1f}' width='52' height='36' fill='#e0e7ff' stroke='#1e293b' stroke-width='2'/>")
        parts.append(f"<text x='{cx:.1f}' y='{cy + 5:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>{_esc(label)}</text>")
        parts.append("</g>")
    else:
        parts.append("<line x1='35' y1='178' x2='345' y2='178' stroke='#334155' stroke-width='2.5'/>")
        cx, cy = 190.0, 148.0
        parts.append(f"<rect x='{cx - 32:.1f}' y='{cy - 28:.1f}' width='64' height='58' fill='#e0e7ff' stroke='#1e293b' stroke-width='2'/>")
        parts.append(f"<text x='{cx:.1f}' y='{cy + 5:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#0f172a'>{_esc(label)}</text>")

    def _arrow(x1: float, y1: float, x2: float, y2: float, color: str, txt: str, dx: float = 0, dy: float = 0) -> None:
        parts.append(f"<line x1='{x1:.1f}' y1='{y1:.1f}' x2='{x2:.1f}' y2='{y2:.1f}' stroke='{color}' stroke-width='2.4'/>")
        ang = math.atan2(y2 - y1, x2 - x1)
        ax1, ay1 = x2 - 9 * math.cos(ang - 0.45), y2 - 9 * math.sin(ang - 0.45)
        ax2, ay2 = x2 - 9 * math.cos(ang + 0.45), y2 - 9 * math.sin(ang + 0.45)
        parts.append(f"<polygon points='{x2:.1f},{y2:.1f} {ax1:.1f},{ay1:.1f} {ax2:.1f},{ay2:.1f}' fill='{color}'/>")
        parts.append(f"<text x='{x2 + dx:.1f}' y='{y2 + dy:.1f}' font-size='13' font-weight='bold' fill='{color}'>{_esc(txt)}</text>")

    parts.append(f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='3.5' fill='#dc2626'/>")
    for f in forces:
        fl = f.upper()
        if fl.startswith("G"):
            _arrow(cx, cy, cx, cy + 72, "#dc2626", f, 8, 2)
        elif fl.startswith("N") or fl == "FN":
            rad = math.radians(angle)
            _arrow(cx, cy, cx - 68 * math.sin(rad), cy - 68 * math.cos(rad), "#2563eb", f, 8, 4)
        elif fl.startswith("F") and f != "f":
            rad = math.radians(angle)
            _arrow(cx, cy, cx + 76 * math.cos(rad), cy - 76 * math.sin(rad), "#059669", f, 6, -4)
        else:
            rad = math.radians(angle)
            _arrow(cx, cy, cx - 72 * math.cos(rad), cy + 72 * math.sin(rad), "#d97706", f, -16, -6)
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_optics_lens(spec: dict[str, Any]) -> str:
    lens = str(spec.get("lens") or "convex").strip().lower()
    is_concave = lens in ("concave", "凹透镜")
    try:
        u_f = max(0.4, min(3.0, float(spec.get("object_u_f", 2.4))))
    except (TypeError, ValueError):
        u_f = 2.4
    ox, oy = 210.0, 130.0
    f_px = 58.0
    obj_x = ox - u_f * f_px
    obj_h = 46.0

    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 420 240'>",
        "<rect x='0' y='0' width='420' height='240' fill='#ffffff'/>",
        # 主光轴
        f"<line x1='20' y1='{oy}' x2='400' y2='{oy}' stroke='#475569' stroke-width='1.5' stroke-dasharray='6,4'/>",
        # 透镜符号
        f"<line x1='{ox}' y1='34' x2='{ox}' y2='226' stroke='#2563eb' stroke-width='2.6'/>",
    ]
    if is_concave:
        parts.append(f"<polyline points='{ox - 10},26 {ox},36 {ox + 10},26' fill='none' stroke='#2563eb' stroke-width='2.4'/>")
        parts.append(f"<polyline points='{ox - 10},234 {ox},224 {ox + 10},234' fill='none' stroke='#2563eb' stroke-width='2.4'/>")
    else:
        parts.append(f"<polyline points='{ox - 10},44 {ox},34 {ox + 10},44' fill='none' stroke='#2563eb' stroke-width='2.4'/>")
        parts.append(f"<polyline points='{ox - 10},216 {ox},226 {ox + 10},216' fill='none' stroke='#2563eb' stroke-width='2.4'/>")

    for mult, lbl in ((-2, "2F"), (-1, "F"), (1, "F"), (2, "2F")):
        fx = ox + mult * f_px
        parts.append(f"<circle cx='{fx:.1f}' cy='{oy}' r='3' fill='#0f172a'/>")
        parts.append(f"<text x='{fx:.1f}' y='{oy + 18}' text-anchor='middle' font-size='12' fill='#334155'>{lbl}</text>")
    parts.append(f"<text x='{ox + 8}' y='{oy + 16}' font-size='12' fill='#334155'>O</text>")

    # 物体箭头 AB
    parts.append(f"<line x1='{obj_x:.1f}' y1='{oy}' x2='{obj_x:.1f}' y2='{oy - obj_h:.1f}' stroke='#1e293b' stroke-width='2.8'/>")
    parts.append(f"<polygon points='{obj_x:.1f},{oy - obj_h - 4:.1f} {obj_x - 5:.1f},{oy - obj_h + 6:.1f} {obj_x + 5:.1f},{oy - obj_h + 6:.1f}' fill='#1e293b'/>")
    parts.append(f"<text x='{obj_x:.1f}' y='{oy - obj_h - 10:.1f}' text-anchor='middle' font-size='12' font-weight='bold' fill='#0f172a'>A</text>")

    # 两条主光线（凸透镜 u > f 实像演示）
    if not is_concave and u_f > 1.05:
        v_f = (u_f * 1.0) / (u_f - 1.0)
        img_x = min(392.0, ox + v_f * f_px)
        img_h = min(84.0, obj_h * (v_f / u_f))
        parts.append(f"<line x1='{obj_x:.1f}' y1='{oy - obj_h:.1f}' x2='{ox:.1f}' y2='{oy - obj_h:.1f}' stroke='#dc2626' stroke-width='1.6'/>")
        parts.append(f"<line x1='{ox:.1f}' y1='{oy - obj_h:.1f}' x2='{img_x:.1f}' y2='{oy + img_h:.1f}' stroke='#dc2626' stroke-width='1.6'/>")
        parts.append(f"<line x1='{obj_x:.1f}' y1='{oy - obj_h:.1f}' x2='{img_x:.1f}' y2='{oy + img_h:.1f}' stroke='#059669' stroke-width='1.6'/>")
        # 倒立实像 A'B'
        parts.append(f"<line x1='{img_x:.1f}' y1='{oy}' x2='{img_x:.1f}' y2='{oy + img_h:.1f}' stroke='#7c3aed' stroke-width='2.6'/>")
        parts.append(f"<polygon points='{img_x:.1f},{oy + img_h + 4:.1f} {img_x - 5:.1f},{oy + img_h - 6:.1f} {img_x + 5:.1f},{oy + img_h - 6:.1f}' fill='#7c3aed'/>")
        parts.append(f"<text x='{img_x:.1f}' y='{oy + img_h + 18:.1f}' text-anchor='middle' font-size='12' font-weight='bold' fill='#7c3aed'>A'</text>")

    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_coordinate_plot(spec: dict[str, Any]) -> str:
    fn = str(spec.get("func") or "linear").strip().lower()
    a = float(spec.get("a", 1.0))
    b = float(spec.get("b", 0.0))
    c = float(spec.get("c", 0.0))
    label = str(spec.get("label") or ("y=kx+b" if fn == "linear" else ("y=ax^2+bx+c" if fn == "quadratic" else "y=k/x")))
    ox, oy, scale = 190.0, 130.0, 26.0

    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 380 260'>",
        "<rect x='0' y='0' width='380' height='260' fill='#ffffff'/>",
        f"<line x1='30' y1='{oy}' x2='352' y2='{oy}' stroke='#1e293b' stroke-width='1.8'/>",
        f"<polygon points='358,{oy} 348,{oy - 4.5} 348,{oy + 4.5}' fill='#1e293b'/>",
        f"<line x1='{ox}' y1='236' x2='{ox}' y2='24' stroke='#1e293b' stroke-width='1.8'/>",
        f"<polygon points='{ox},18 {ox - 4.5},28 {ox + 4.5},28' fill='#1e293b'/>",
        f"<text x='362' y='{oy + 5}' font-size='13' font-style='italic' fill='#0f172a'>x</text>",
        f"<text x='{ox + 8}' y='24' font-size='13' font-style='italic' fill='#0f172a'>y</text>",
        f"<text x='{ox - 14}' y='{oy + 15}' font-size='12' fill='#334155'>O</text>",
    ]

    def _plot_branch(xs: list[float]) -> None:
        pts: list[str] = []
        for x in xs:
            if fn == "quadratic":
                y = a * x * x + b * x + c
            elif fn == "inverse":
                if abs(x) < 0.25:
                    continue
                y = (a or 2.0) / x
            else:
                y = a * x + b
            px, py = ox + x * scale, oy - y * scale
            if 24 <= px <= 354 and 22 <= py <= 238:
                pts.append(f"{px:.1f},{py:.1f}")
        if len(pts) >= 2:
            parts.append(f"<polyline points='{' '.join(pts)}' fill='none' stroke='#2563eb' stroke-width='2.4'/>")

    if fn == "inverse":
        _plot_branch([-5.0 + i * 0.15 for i in range(32)])
        _plot_branch([0.3 + i * 0.15 for i in range(32)])
    else:
        _plot_branch([-5.5 + i * 0.2 for i in range(56)])

    parts.append(f"<text x='275' y='44' font-size='12.5' font-weight='bold' fill='#2563eb'>{_esc(label)}</text>")
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


def _render_geometry_triangle(spec: dict[str, Any]) -> str:
    raw_lbls = spec.get("labels")
    lbls = [str(x) for x in raw_lbls[:3]] if isinstance(raw_lbls, list) and len(raw_lbls) >= 3 else ["A", "B", "C"]
    is_right = bool(spec.get("right_angle", False))
    show_alt = bool(spec.get("altitude", False))

    ax, ay = (92.0, 44.0) if is_right else (178.0, 42.0)
    bx, by = 92.0, 198.0
    cx, cy = 304.0, 198.0

    parts = [
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 380 240'>",
        "<rect x='0' y='0' width='380' height='240' fill='#ffffff'/>",
        f"<polygon points='{ax:.1f},{ay:.1f} {bx:.1f},{by:.1f} {cx:.1f},{cy:.1f}' fill='#eff6ff' fill-opacity='0.45' stroke='#1e293b' stroke-width='2.2'/>",
        f"<text x='{ax:.1f}' y='{ay - 10:.1f}' text-anchor='middle' font-size='14' font-weight='bold' fill='#0f172a'>{_esc(lbls[0])}</text>",
        f"<text x='{bx - 16:.1f}' y='{by + 16:.1f}' text-anchor='middle' font-size='14' font-weight='bold' fill='#0f172a'>{_esc(lbls[1])}</text>",
        f"<text x='{cx + 16:.1f}' y='{cy + 16:.1f}' text-anchor='middle' font-size='14' font-weight='bold' fill='#0f172a'>{_esc(lbls[2])}</text>",
    ]
    if is_right:
        parts.append(f"<polyline points='{bx + 14:.1f},{by:.1f} {bx + 14:.1f},{by - 14:.1f} {bx:.1f},{by - 14:.1f}' fill='none' stroke='#dc2626' stroke-width='1.8'/>")
    elif show_alt:
        parts.append(f"<line x1='{ax:.1f}' y1='{ay:.1f}' x2='{ax:.1f}' y2='{by:.1f}' stroke='#2563eb' stroke-width='1.8' stroke-dasharray='6,4'/>")
        parts.append(f"<polyline points='{ax + 12:.1f},{by:.1f} {ax + 12:.1f},{by - 12:.1f} {ax:.1f},{by - 12:.1f}' fill='none' stroke='#2563eb' stroke-width='1.5'/>")
        parts.append(f"<text x='{ax:.1f}' y='{by + 18:.1f}' text-anchor='middle' font-size='13' font-weight='bold' fill='#2563eb'>D</text>")
    parts.append("</svg>")
    return safe_sanitize_svg("".join(parts))


_RENDERERS = {
    "meter_dial": _render_meter_dial,
    "series_circuit": _render_series_circuit,
    "parallel_circuit": _render_parallel_circuit,
    "household_circuit": _render_household_circuit,
    "force_diagram": _render_force_diagram,
    "optics_lens": _render_optics_lens,
    "coordinate_plot": _render_coordinate_plot,
    "geometry_triangle": _render_geometry_triangle,
}


def render_parametric_diagram(spec: dict[str, Any] | None) -> str:
    """根据结构化参数字典确定性渲染标准学科 SVG；不支持的类型返回空字符串。"""
    if not isinstance(spec, dict):
        return ""
    dtype = str(spec.get("diagram_type") or spec.get("type") or "").strip().lower()
    fn = _RENDERERS.get(dtype)
    if fn is None:
        return ""
    try:
        return fn(spec)
    except Exception:
        return ""
