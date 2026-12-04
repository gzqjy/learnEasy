"""Task 7 单元测试：知识点六大板块引擎（KnowledgeEngine）与配图/SVG 消毒（DiagramManager）。"""

from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pymupdf
import pytest
import yaml
from pytest_httpx import HTTPXMock

from app.config.loader import ConfigLoader
from app.config.secrets_store import SecretsStore
from app.db.connection import DatabaseManager
from app.diagram import DiagramManager, SVGSanitizationError, sanitize_svg
from app.knowledge import (
    KnowledgeEngine,
    KnowledgePointItem,
    KnowledgeSections,
    UnitNotParsedError,
    WorkedExampleItem,
)
from app.llm import LLMRouter


def _clear_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    """清理测试环境中的 LEARNEASY_* 与系统代理变量，避免宿主机环境变量干扰单测。"""
    proxy_vars = {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for key in list(os.environ.keys()):
        if key.startswith("LEARNEASY_") or key in proxy_vars:
            monkeypatch.delenv(key, raising=False)


def _create_valid_png_bytes(width: int = 120, height: int = 80) -> bytes:
    """使用 PyMuPDF 构造真实合法的 PNG 字节流。"""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pix.set_rect(pix.irect, (220, 230, 245))
    return pix.tobytes("png")


def _build_test_env(tmp_path: Path) -> tuple[ConfigLoader, DatabaseManager, LLMRouter]:
    """构造测试专用的 ConfigLoader、已迁移 DatabaseManager 与 LLMRouter。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "learneasy_task7_test.db"
    secrets_path = data_dir / "secrets.json"

    db = DatabaseManager(db_path)
    db.run_migrations()
    secrets = SecretsStore(secrets_path)

    yaml_path = tmp_path / "settings.yaml"
    yaml_payload: dict[str, Any] = {
        "paths": {
            "data_dir": str(data_dir),
            "db_path": str(db_path),
            "secrets_path": str(secrets_path),
            "local_import_dir": str(data_dir / "local_imports"),
            "export_dir": str(data_dir / "exports"),
        },
        "llm": {
            "default": {
                "base_url": "https://mock-gen.invalid/v1",
                "api_key": "test-generation-key",
                "model": "mock-generation-model",
                "timeout_seconds": 15.0,
                "max_retries": 0,
                "temperature": 0.2,
                "max_concurrency": 2,
            }
        },
    }
    yaml_path.write_text(
        yaml.safe_dump(yaml_payload, allow_unicode=True),
        encoding="utf-8",
    )
    loader = ConfigLoader(yaml_path, db, secrets)
    router = LLMRouter(loader)
    return loader, db, router


def _seed_textbook_and_units(db: DatabaseManager) -> dict[str, str]:
    """向测试库插入示例教材、两个单元（已解析与未解析）及两个课节。"""
    textbook_id = "tb-tj-math-7a"
    unit_parsed_id = "unit-1-rational"
    lesson_1_id = "lesson-1-1-positive-negative"
    lesson_2_id = "lesson-1-2-number-axis"
    unit_unparsed_id = "unit-2-polynomial"

    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO textbooks (
                id, title, stage, grade, term, subject, publisher_version, edition_year,
                source_type, file_path, sha256, page_count, toc_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                textbook_id,
                "义务教育教科书 数学 七年级上册",
                "junior",
                "7",
                "上册",
                "数学",
                "人教版",
                "2024",
                "local",
                "/tmp/mock_math_7a.pdf",
                "abc123sha256mock",
                120,
                "confirmed",
            ),
        )
        conn.execute(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (unit_parsed_id, textbook_id, None, "unit", "第一章 有理数", 1, 1, 6, "parsed"),
        )
        conn.execute(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lesson_1_id, textbook_id, unit_parsed_id, "lesson", "1.1 正数和负数", 1, 1, 3, "parsed"),
        )
        conn.execute(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lesson_2_id, textbook_id, unit_parsed_id, "lesson", "1.2 有理数与数轴", 2, 4, 6, "parsed"),
        )
        conn.execute(
            """
            INSERT INTO textbook_units (
                id, textbook_id, parent_id, level, title, sort_order, start_page, end_page, parse_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (unit_unparsed_id, textbook_id, None, "unit", "第二章 整式的加减", 2, 7, 12, "pending"),
        )

        # 为第一章写入逐页解析结果
        conn.execute(
            """
            INSERT INTO parsed_pages (
                id, textbook_id, page_no, parser_type, markdown_content, has_figures, quality_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "page-1",
                textbook_id,
                1,
                "text",
                "### 1.1 正数和负数\n大于 0 的数叫做正数，在正数前面加上负号 '-' 的数叫做负数。0 既不是正数也不是负数。",
                0,
                "ok",
            ),
        )
        conn.execute(
            """
            INSERT INTO parsed_pages (
                id, textbook_id, page_no, parser_type, markdown_content, has_figures, quality_flag
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "page-4",
                textbook_id,
                4,
                "vlm",
                "### 1.2 数轴与相反数\n规定了原点、正方向和单位长度的直线叫做数轴。只有符号不同的两个数互为相反数，绝对值 $|a| \\ge 0$。",
                1,
                "ok",
            ),
        )

    return {
        "textbook_id": textbook_id,
        "unit_parsed_id": unit_parsed_id,
        "lesson_1_id": lesson_1_id,
        "lesson_2_id": lesson_2_id,
        "unit_unparsed_id": unit_unparsed_id,
    }


def _sample_six_sections_payload() -> dict[str, Any]:
    """构造完整的六大板块结构化讲义 JSON 载荷。"""
    return {
        "mindmap_mermaid": (
            "mindmap\n"
            "  root((第一章 有理数))\n"
            "    正数与负数\n"
            "      0的分界意义\n"
            "    数轴三要素\n"
            "      原点 正方向 单位长度\n"
            "    相反数与绝对值"
        ),
        "core_points": [
            {
                "title": "正数、负数与 0 的概念",
                "summary": "0 既不是正数也不是负数，是正负数的分界基准。",
                "detail_md": "用正负数可以表示具有相反意义的量，例如零上温度与零下温度、收入与支出。",
                "page_refs": [1, 2],
            },
            {
                "title": "数轴三要素与绝对值性质",
                "summary": "数轴包含原点、正方向、单位长度；任意实数绝对值非负。",
                "detail_md": "当 $a \\ge 0$ 时 $|a|=a$；当 $a < 0$ 时 $|a|=-a$。",
                "page_refs": [4],
            },
        ],
        "key_difficulties": [
            {
                "title": "绝对值非负性与分类讨论",
                "difficulty_analysis": "学生容易忽略绝对值内部的符号分类情况。",
                "breakthrough_method": "先确定零点分界，再按正负区间去绝对值符号。",
                "page_refs": [4, 5],
            }
        ],
        "common_pitfalls": [
            {
                "title": "误把 0 当作正数或最小有理数",
                "misconception": "认为非负数就是正数，忽略了 0。",
                "correction": "非负数包含正数和 0，判断概念时务必单独检验 0。",
            }
        ],
        "worked_examples": [
            {
                "title": "例1：绝对值非负和模型求解",
                "problem_md": "已知 $|x - 2| + |y + 3| = 0$，求 $x + y$ 的值。",
                "hint_md": "利用几个非负数的和为 0，则每一项均为 0。",
                "solution_md": "由非负性得 $x - 2 = 0$ 且 $y + 3 = 0$，解得 $x = 2, y = -3$，故 $x + y = -1$。",
                "variation_md": "变式：若 $|a - 1| + (b + 2)^2 = 0$，求 $a^b$。",
            }
        ],
        "tianjin_exam_tips": [
            "天津中考第 1 题常直接考查相反数、倒数或绝对值基础运算（3 分必拿）。",
            "注意结合数轴点位判断代数式正负的数形结合小题。",
        ],
    }


async def test_generate_edit_and_rollback_knowledge_guide(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证未解析单元拦截、六大板块生成入库、在线修订版本递增、压缩上下文反哺及单步回滚。"""
    _clear_env_vars(monkeypatch)
    _, db, router = _build_test_env(tmp_path)
    ids = _seed_textbook_and_units(db)
    engine = KnowledgeEngine(db, router)

    # 1. 未解析单元必须抛 UnitNotParsedError
    with pytest.raises(UnitNotParsedError):
        await engine.generate_guide(ids["unit_unparsed_id"], granularity="unit")

    # 2. 已解析单元成功调用 LLMRouter 生成六大板块讲义
    original_payload = _sample_six_sections_payload()
    httpx_mock.add_response(
        url="https://mock-gen.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-generation-model",
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(original_payload, ensure_ascii=False),
                    }
                }
            ],
            "usage": {"prompt_tokens": 180, "completion_tokens": 320, "total_tokens": 500},
        },
    )

    guide = await engine.generate_guide(ids["unit_parsed_id"], granularity="unit")
    assert guide["version"] == 1
    assert guide["is_user_edited"] is False
    assert guide["unit_id"] == ids["unit_parsed_id"]
    assert guide["textbook_id"] == ids["textbook_id"]
    assert guide["granularity"] == "unit"
    assert set(guide["sections"].keys()) == {
        "mindmap_mermaid",
        "core_points",
        "key_difficulties",
        "common_pitfalls",
        "worked_examples",
        "tianjin_exam_tips",
    }

    fetched = engine.get_guide(ids["unit_parsed_id"], granularity="unit")
    assert fetched is not None
    assert fetched["id"] == guide["id"]
    assert fetched["sections"]["core_points"][0]["title"] == "正数、负数与 0 的概念"

    # 3. 在线修订：version == 2, is_user_edited == True，保留旧版快照
    edited_sections = KnowledgeSections.model_validate(
        {
            **original_payload,
            "key_difficulties": [
                {
                    "title": "教师修订重难点：双绝对值几何距离模型",
                    "difficulty_analysis": "强调 |x-a| 表示数轴上 x 到 a 的距离。",
                    "breakthrough_method": "优先画数轴定位分段零点，不硬拆绝对值。",
                    "page_refs": [4, 5, 6],
                }
            ],
        }
    )
    updated = engine.update_guide(guide["id"], edited_sections)
    assert updated["version"] == 2
    assert updated["is_user_edited"] is True
    assert updated["sections"]["key_difficulties"][0]["title"] == "教师修订重难点：双绝对值几何距离模型"

    # 4. 构建面向命题引擎的压缩上下文：优先采用修订版本且严格受 max_chars_per_unit 约束
    contexts = engine.build_compressed_exam_context(
        [ids["unit_parsed_id"], ids["lesson_1_id"]],
        max_chars_per_unit=480,
    )
    assert len(contexts) == 2

    unit_ctx = contexts[0]
    assert unit_ctx["unit_id"] == ids["unit_parsed_id"]
    assert unit_ctx["textbook_id"] == ids["textbook_id"]
    assert unit_ctx["unit_title"] == "第一章 有理数"
    assert unit_ctx["source_kind"] == "knowledge_guide"
    assert unit_ctx["is_user_edited"] is True
    assert "双绝对值几何距离模型" in unit_ctx["summary_md"]
    assert len(unit_ctx["summary_md"]) <= 480

    # lesson_1 无独立讲义时，应回退截断 parsed_pages 且同样受 max_chars_per_unit 约束
    lesson_ctx = contexts[1]
    assert lesson_ctx["unit_id"] == ids["lesson_1_id"]
    assert lesson_ctx["source_kind"] == "parsed_pages"
    assert lesson_ctx["is_user_edited"] is False
    assert "正数和负数" in lesson_ctx["summary_md"]
    assert len(lesson_ctx["summary_md"]) <= 480

    # 5. 单步回滚：精确恢复原第 1 版内容
    rolled_back = engine.rollback_guide(guide["id"])
    assert rolled_back["is_user_edited"] is False
    assert rolled_back["sections"]["key_difficulties"] == original_payload["key_difficulties"]
    assert rolled_back["sections"]["core_points"] == original_payload["core_points"]

    # 回滚后单步快照已消费，再次回滚应抛出 ValueError
    with pytest.raises(ValueError, match="快照"):
        engine.rollback_guide(guide["id"])


async def test_mermaid_syntax_guard_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证非法 Mermaid 头部、未闭合括号与含破坏性标签时自动回退为安全 flowchart TD 而不崩溃。"""
    _clear_env_vars(monkeypatch)
    _, db, router = _build_test_env(tmp_path)
    ids = _seed_textbook_and_units(db)
    engine = KnowledgeEngine(db, router)

    base = _sample_six_sections_payload()

    # 情况 1：非法头文本
    s_bad_header = KnowledgeSections.model_validate(
        {
            **base,
            "mindmap_mermaid": "not_a_mermaid_header\n核心知识 -> 实数运算\n绝对值性质",
        }
    )
    assert s_bad_header.mindmap_mermaid.startswith("flowchart TD\n")
    assert "-->" in s_bad_header.mindmap_mermaid or '["' in s_bad_header.mindmap_mermaid

    # 情况 2：包含破坏语法/XSS HTML 标签
    s_bad_tag = KnowledgeSections.model_validate(
        {
            **base,
            "mindmap_mermaid": "mindmap\n  root((实数))<script>alert(1)</script>\n  分支A",
        }
    )
    assert s_bad_tag.mindmap_mermaid.startswith("flowchart TD")
    assert "<script" not in s_bad_tag.mindmap_mermaid.lower()

    # 情况 3：括号未闭合破坏语法
    s_unclosed = KnowledgeSections.model_validate(
        {
            **base,
            "mindmap_mermaid": "flowchart TD\n  A[未闭合节点 --> B[正常节点]",
        }
    )
    assert s_unclosed.mindmap_mermaid.startswith("flowchart TD")
    assert s_unclosed.mindmap_mermaid != "flowchart TD\n  A[未闭合节点 --> B[正常节点]"

    # 情况 4：空白字符串回退安全占位树
    s_empty = KnowledgeSections.model_validate({**base, "mindmap_mermaid": "   \n  "})
    assert s_empty.mindmap_mermaid.startswith("flowchart TD\n")

    # 情况 5：带代码围栏的合法 flowchart LR 应正常剥离围栏并保留
    s_valid_fenced = KnowledgeSections.model_validate(
        {
            **base,
            "mindmap_mermaid": "```mermaid\nflowchart LR\n  A[\"正数与负数\"] --> B[\"数轴\"]\n```",
        }
    )
    assert s_valid_fenced.mindmap_mermaid.startswith("flowchart LR\n")
    assert "```" not in s_valid_fenced.mindmap_mermaid

    # 通过 LLMRouter 实际生成路径再验一次非法 Mermaid 回退
    bad_llm_payload = {
        **base,
        "mindmap_mermaid": "graph_unknown\n  第一章有理数\n  数轴与绝对值",
    }
    httpx_mock.add_response(
        url="https://mock-gen.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-generation-model",
            "choices": [{"message": {"role": "assistant", "content": json.dumps(bad_llm_payload)}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 150, "total_tokens": 250},
        },
    )
    guide = await engine.generate_guide(ids["lesson_1_id"], granularity="lesson")
    assert guide["sections"]["mindmap_mermaid"].startswith("flowchart TD")


def test_svg_sanitizer_strips_xss_payloads() -> None:
    """钉死 Review Focus #2：XML DOM 白名单重建必须 100% 清除 XSS 与 XXE 载荷，同时保留合法矢量图形。"""
    malicious_svg = """
    <svg xmlns="http://www.w3.org/2000/svg"
         xmlns:xlink="http://www.w3.org/1999/xlink"
         viewBox="0 0 320 200"
         onload="evil()"
         onclick="stealCookie()">
      <defs>
        <marker id="arrow-head" markerWidth="10" markerHeight="10" refX="6" refY="3" orient="auto">
          <path d="M0,0 L0,6 L6,3 z" fill="#1e293b" onmouseover="alert(9)"/>
        </marker>
      </defs>
      <script>alert(1)</script>
      <foreignObject x="10" y="10" width="120" height="60">
        <body xmlns="http://www.w3.org/1999/xhtml">
          <script>alert("xss-in-foreign-object")</script>
        </body>
      </foreignObject>
      <iframe src="https://evil.test/frame.html"></iframe>
      <a xlink:href="javascript:alert(1)">
        <rect x="5" y="5" width="30" height="30"/>
      </a>
      <g id="geometry-layer" style="fill:none; background:url(https://evil.test/track.png); width:expression(alert(2));">
        <line x1="20" y1="150" x2="280" y2="150" stroke="#0f172a" stroke-width="2" marker-end="url(#arrow-head)" onerror="evil()"/>
        <circle cx="150" cy="90" r="35" fill="#e2e8f0" stroke="#2563eb" xlink:href="javascript:alert(1)" href="https://evil.test/x.svg"/>
        <path d="M20,150 L150,40 L260,150 Z" fill="none" stroke="#16a34a" href="#arrow-head"/>
        <text x="150" y="185" text-anchor="middle" font-size="14" onclick="hack()">直角三角形示意图</text>
      </g>
    </svg>
    """.strip()

    cleaned = sanitize_svg(malicious_svg)
    lowered = cleaned.lower()

    # 1. 所有危险标签、事件属性、外链与脚本 URI 必须 100% 被清除
    for forbidden in (
        "<script",
        "<foreignobject",
        "<iframe",
        "onload",
        "onclick",
        "onmouseover",
        "onerror",
        "javascript:",
        "https://evil.test",
        "url(https://",
        "expression(",
        "alert(",
    ):
        assert forbidden not in lowered, f"消毒后仍残留危险内容: {forbidden}\n{cleaned}"

    # 2. 通过 XML 解析器二次验证重建后的 DOM 结构与白名单元素完好无损
    root = ET.fromstring(cleaned)
    local_tags = {elem.tag.rsplit("}", 1)[-1] for elem in root.iter()}
    assert local_tags.issubset(
        {
            "svg",
            "g",
            "path",
            "line",
            "rect",
            "circle",
            "ellipse",
            "polygon",
            "polyline",
            "text",
            "tspan",
            "defs",
            "marker",
            "title",
            "desc",
        }
    )
    assert {"svg", "defs", "marker", "g", "line", "circle", "path", "text"}.issubset(local_tags)

    # 3. 验证合法属性、内部 #id 引用和文本内容保留完好
    lines = [el for el in root.iter() if el.tag.endswith("line")]
    assert len(lines) == 1
    assert lines[0].attrib.get("marker-end") == "url(#arrow-head)"
    assert lines[0].attrib.get("x2") == "280"

    paths = [el for el in root.iter() if el.tag.endswith("path") and el.attrib.get("href")]
    assert len(paths) == 1
    assert paths[0].attrib.get("href") == "#arrow-head"

    texts = [el for el in root.iter() if el.tag.endswith("text")]
    assert len(texts) == 1
    assert texts[0].text == "直角三角形示意图"

    # 4. 测试 XXE / DOCTYPE / ENTITY 载荷必须直接拒绝
    xxe_payload = """<?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE svg [
      <!ENTITY xxe SYSTEM "file:///etc/passwd">
    ]>
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
      <text x="10" y="20">&xxe;</text>
    </svg>
    """
    with pytest.raises(SVGSanitizationError):
        sanitize_svg(xxe_payload)

    with pytest.raises(SVGSanitizationError):
        sanitize_svg('<!doctype svg><svg xmlns="http://www.w3.org/2000/svg"></svg>')


def test_diagram_manager_upload_and_delete_asset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证图片上传魔数校验、路径穿越防护、题目/题组/知识点关联查询、SVG 入库与磁盘文件彻底删除。"""
    _clear_env_vars(monkeypatch)
    loader, db, _ = _build_test_env(tmp_path)
    manager = DiagramManager(loader, db)
    settings = loader.load()
    figures_dir = (Path(settings.paths.data_dir) / "figures").resolve()

    png_bytes = _create_valid_png_bytes()

    # 1. 上传有效 PNG 绑定单题，刻意传入带 ../ 路径穿越的文件名验证安全 UUID 落盘
    q_asset = manager.attach_uploaded_image(
        owner_type="question",
        owner_id="q-001",
        filename="../../etc/evil_override.png",
        content=png_bytes,
        caption="图1：函数图像",
        width_percent=75,
    )
    assert q_asset["owner_type"] == "question"
    assert q_asset["owner_id"] == "q-001"
    assert q_asset["source_type"] == "upload"
    assert q_asset["caption"] == "图1：函数图像"
    assert q_asset["width_percent"] == 75

    saved_path = Path(q_asset["file_path"]).resolve()
    assert saved_path.is_file()
    assert saved_path.parent == figures_dir
    assert saved_path.suffix == ".png"
    assert "evil_override" not in saved_path.name
    assert saved_path.read_bytes() == png_bytes

    # 2. 上传有效 JPEG/WEBP/GIF 绑定题组与知识点
    jpeg_asset = manager.attach_uploaded_image(
        owner_type="question_group",
        owner_id="grp-001",
        filename="photo.jpg",
        content=b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01",
        caption="材料插图",
        width_percent=100,
    )
    assert Path(jpeg_asset["file_path"]).suffix == ".jpg"

    webp_asset = manager.attach_uploaded_image(
        owner_type="knowledge",
        owner_id="guide-001",
        filename="diagram.webp",
        content=b"RIFF\x24\x00\x00\x00WEBPVP8 ",
        width_percent=10,
    )
    assert Path(webp_asset["file_path"]).suffix == ".webp"

    gif_asset = manager.attach_uploaded_image(
        owner_type="question",
        owner_id="q-001",
        filename="anim.gif",
        content=b"GIF89a\x01\x00\x01\x00\x00\x00\x00;",
        width_percent=50,
    )
    assert Path(gif_asset["file_path"]).suffix == ".gif"

    # 3. 绑定经过自动 XSS 消毒的 SVG 配图
    svg_asset = manager.attach_svg_figure(
        owner_type="knowledge",
        owner_id="guide-001",
        raw_svg='<svg xmlns="http://www.w3.org/2000/svg" onload="evil()"><script>alert(1)</script><circle cx="10" cy="10" r="5"/></svg>',
        caption="几何圆示意图",
        width_percent=40,
    )
    assert svg_asset["source_type"] == "svg"
    assert "<script" not in svg_asset["svg_content"].lower()
    assert "onload" not in svg_asset["svg_content"].lower()
    assert "circle" in svg_asset["svg_content"]

    # 4. 列表与单条查询
    q_list = manager.list_figures("question", "q-001")
    assert [item["id"] for item in q_list] == [q_asset["id"], gif_asset["id"]]
    assert len(manager.list_figures("question_group", "grp-001")) == 1
    assert len(manager.list_figures("knowledge", "guide-001")) == 2
    assert manager.get_figure(q_asset["id"]) is not None

    # 5. 删除后数据库记录与磁盘文件均应彻底清理
    deleted = manager.delete_figure(q_asset["id"])
    assert deleted is True
    assert not saved_path.exists()
    assert manager.get_figure(q_asset["id"]) is None
    assert [item["id"] for item in manager.list_figures("question", "q-001")] == [gif_asset["id"]]
    assert manager.delete_figure(q_asset["id"]) is False

    # 6. 非法字节、越界缩放与非法 owner_type 必须拒绝
    with pytest.raises(ValueError, match="魔数"):
        manager.attach_uploaded_image(
            owner_type="question",
            owner_id="q-002",
            filename="fake.png",
            content=b"this is definitely not an image file",
        )
    with pytest.raises(ValueError, match="魔数"):
        manager.attach_uploaded_image(
            owner_type="question",
            owner_id="q-002",
            filename="pdf_disguised.png",
            content=b"%PDF-1.7 fake payload",
        )
    with pytest.raises(ValueError, match="width_percent"):
        manager.attach_uploaded_image(
            owner_type="question",
            owner_id="q-002",
            filename="small.png",
            content=png_bytes,
            width_percent=9,
        )
    with pytest.raises(ValueError, match="width_percent"):
        manager.attach_uploaded_image(
            owner_type="question",
            owner_id="q-002",
            filename="large.png",
            content=png_bytes,
            width_percent=101,
        )
    with pytest.raises(ValueError, match="owner_type"):
        manager.attach_uploaded_image(
            owner_type="invalid_owner",  # type: ignore[arg-type]
            owner_id="q-002",
            filename="ok.png",
            content=png_bytes,
        )


def test_svg_sanitizer_advanced_bypass_and_rejection() -> None:
    """验证 SVG 消毒器对 CSS 十六进制转义、实体编码 URI、处理指令与非 svg 根节点的防御能力，以及数学符号在 Mermaid 中的安全放行。"""
    # 1. CSS 转义绕过、HTML 实体编码 javascript: 与 data: URI 必须全部剥离
    bypass_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 100 100">
      <rect x="0" y="0" width="80" height="40"
            style="fill:#3b82f6; background:\\75\\72\\6c(https://evil.test/css); color:red"
            href="&#x6a;&#x61;&#x76;&#x61;&#x73;&#x63;&#x72;&#x69;&#x70;&#x74;:alert(1)"
            xlink:href="data:text/html,&lt;script&gt;alert(1)&lt;/script&gt;" />
      <path d="M0,0 L50,50" xlink:href="#safe-marker" />
    </svg>
    """
    cleaned = sanitize_svg(bypass_svg)
    lowered = cleaned.lower()
    assert "evil.test" not in lowered
    assert "javascript:" not in lowered
    assert "data:text/html" not in lowered
    assert "url(" not in lowered
    assert "#safe-marker" in cleaned
    assert "fill:#3b82f6" in lowered

    # 2. 危险 XML 处理指令、非 svg 根节点、空串、空字节必须拒绝
    with pytest.raises(SVGSanitizationError):
        sanitize_svg('<?xml-stylesheet type="text/xsl" href="https://evil.test/x.xsl"?><svg xmlns="http://www.w3.org/2000/svg"/>')
    with pytest.raises(SVGSanitizationError):
        sanitize_svg('<html xmlns="http://www.w3.org/1999/xhtml"><script>alert(1)</script></html>')
    with pytest.raises(SVGSanitizationError):
        sanitize_svg("   ")
    with pytest.raises(SVGSanitizationError):
        sanitize_svg("<svg xmlns='http://www.w3.org/2000/svg'>\x00</svg>")

    # 3. 验证 Mermaid 中包含常规数学不等号（如 0 < a 且 b > 0）不会被误判为破坏性 HTML 标签
    valid_math_mermaid = 'flowchart TD\n    A["当 a < b 且 c > 0 时"] --> B["不等式性质"]'
    sec = KnowledgeSections.model_validate({**_sample_six_sections_payload(), "mindmap_mermaid": valid_math_mermaid})
    assert sec.mindmap_mermaid == valid_math_mermaid


async def test_knowledge_lesson_aggregation_and_edge_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    httpx_mock: HTTPXMock,
) -> None:
    """验证课节讲义修订自动反哺整单元上下文、重复生成快照覆盖、Prompt 元信息注入与参数校验。"""
    _clear_env_vars(monkeypatch)
    _, db, router = _build_test_env(tmp_path)
    ids = _seed_textbook_and_units(db)
    engine = KnowledgeEngine(db, router)

    base = _sample_six_sections_payload()
    httpx_mock.add_response(
        url="https://mock-gen.invalid/v1/chat/completions",
        method="POST",
        status_code=200,
        json={
            "model": "mock-generation-model",
            "choices": [{"message": {"role": "assistant", "content": json.dumps(base)}}],
            "usage": {"prompt_tokens": 90, "completion_tokens": 110, "total_tokens": 200},
        },
    )

    lesson_guide = await engine.generate_guide(ids["lesson_1_id"], granularity="lesson")
    assert lesson_guide["granularity"] == "lesson"
    assert lesson_guide["token_usage"]["total_tokens"] == 200

    # 检查发出的提示词确实包含学段/学科元信息与解析页正文
    req = httpx_mock.get_requests()[0]
    req_body = json.loads(req.content.decode("utf-8"))
    user_prompt = req_body["messages"][1]["content"]
    assert "数学" in user_prompt
    assert "junior" in user_prompt
    assert "正数和负数" in user_prompt

    # 修改课节讲义后，尚未直接生成整单元讲义的父单元在构建压缩上下文时应自动聚合下属课节修订内容
    edited_lesson = KnowledgeSections.model_validate(
        {
            **base,
            "tianjin_exam_tips": ["课节补充考情：天津七年级期中必考零的非正非负性判定。"],
        }
    )
    engine.update_guide(lesson_guide["id"], edited_lesson)

    parent_ctx = engine.build_compressed_exam_context([ids["unit_parsed_id"]], max_chars_per_unit=800)
    assert len(parent_ctx) == 1
    assert parent_ctx[0]["source_kind"] == "knowledge_guide"
    assert parent_ctx[0]["is_user_edited"] is True
    assert "零的非正非负性判定" in parent_ctx[0]["summary_md"]

    # 校验查询与边界异常
    assert engine.get_guide_by_id(lesson_guide["id"]) is not None
    assert engine.get_guide_by_id("non-existent-id") is None
    assert engine.build_compressed_exam_context([]) == []
    with pytest.raises(ValueError, match="max_chars_per_unit"):
        engine.build_compressed_exam_context([ids["unit_parsed_id"]], max_chars_per_unit=0)
    with pytest.raises(ValueError, match="单元不存在"):
        engine.build_compressed_exam_context(["missing-unit"])


def test_round1_security_and_mermaid_edge_cases() -> None:
    """Fix Round 1 专项验证：跨分号 CSS 注释绕过、url() 空白控制符外链绕过，以及合法 Mermaid 语法不误降级。"""
    # 1. style 属性跨分号 CSS 注释拆分绕过必须彻底清除且不残留 /* 或 */
    cross_semicolon_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
      <rect x="0" y="0" width="50" height="50"
            style="fill:expression/*; color:*/(alert(1)); stroke:#0f172a; opacity:/*unclosed; color:red" />
      <circle cx="80" cy="40" r="20"
              style="fill:url/*; color:*/(https://evil.test/x); stroke-width:2px" />
    </svg>
    """
    cleaned_style_svg = sanitize_svg(cross_semicolon_svg)
    lowered_style = cleaned_style_svg.lower()
    for forbidden in ("expression(", "alert(", "url(", "evil.test", "/*", "*/"):
        assert forbidden not in lowered_style, f"残留危险内容 {forbidden}: {cleaned_style_svg}"

    style_root = ET.fromstring(cleaned_style_svg)
    rects = [el for el in style_root.iter() if el.tag.endswith("rect")]
    circles = [el for el in style_root.iter() if el.tag.endswith("circle")]
    assert len(rects) == 1 and len(circles) == 1
    assert "stroke:#0f172a" in (rects[0].attrib.get("style") or "")
    assert "stroke-width:2px" in (circles[0].attrib.get("style") or "")

    # 2. _URL_REF_ATTRS 空白与制表符等控制符 url (...) 外链绕过必须彻底剥离，合法 url(#arrow) 保留
    url_bypass_svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
      <defs>
        <marker id="arrow" markerWidth="10" markerHeight="10" refX="6" refY="3" orient="auto">
          <path d="M0,0 L0,6 L6,3 z" fill="#1e293b"/>
        </marker>
      </defs>
      <rect x="10" y="10" width="40" height="40" fill="url (https://evil.test/x.svg#g)" />
      <line x1="10" y1="60" x2="180" y2="60" stroke="#1e293b" marker-end="url&#x09;(https://evil.test/m.svg)" />
      <line x1="10" y1="80" x2="180" y2="80" stroke="#1e293b" marker-end="url(#arrow)" />
    </svg>
    """
    cleaned_url_svg = sanitize_svg(url_bypass_svg)
    assert "evil.test" not in cleaned_url_svg.lower()

    url_root = ET.fromstring(cleaned_url_svg)
    url_rects = [el for el in url_root.iter() if el.tag.endswith("rect")]
    url_lines = [el for el in url_root.iter() if el.tag.endswith("line")]
    assert len(url_rects) == 1 and "fill" not in url_rects[0].attrib
    assert len(url_lines) == 2
    assert "marker-end" not in url_lines[0].attrib
    assert url_lines[1].attrib.get("marker-end") == "url(#arrow)"

    # 3. 合法 Mermaid 边界语法不得被误降级：A[\梯形\]、A>旗帜]、引号内 "95%%"、mindmap 下 1) 概念
    base = _sample_six_sections_payload()

    trapezoid_and_percent = (
        'flowchart TD\n'
        '    A[\\反向梯形节点\\] --> B["正确率95%%"]\n'
        '    B --> C>旗帜节点]'
    )
    sec_flow = KnowledgeSections.model_validate({**base, "mindmap_mermaid": trapezoid_and_percent})
    assert sec_flow.mindmap_mermaid == trapezoid_and_percent

    mindmap_with_numbered_items = (
        "mindmap\n"
        "  root((第二章 实数))\n"
        "    1) 概念理解\n"
        "    2) 绝对值性质\n"
        "    1.1) 拓展延伸"
    )
    sec_mindmap = KnowledgeSections.model_validate({**base, "mindmap_mermaid": mindmap_with_numbered_items})
    assert sec_mindmap.mindmap_mermaid == mindmap_with_numbered_items
