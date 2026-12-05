"""知识点与重难点六大板块引擎：生成、查询、在线修订快照、单步回滚与命题压缩上下文构建。"""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any, Literal

from app.db.connection import DatabaseManager
from app.knowledge.models import KnowledgeSections, TopicReviewSections, UnitNotParsedError
from app.llm import LLMRouter

GranularityType = Literal["unit", "lesson"]
_VALID_GRANULARITIES: frozenset[str] = frozenset({"unit", "lesson"})


def _truncate_text(text: str, max_chars: int) -> str:
    """将文本安全截断至不超过 max_chars 字符，超长时附带省略号。"""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    return text[: max_chars - 3].rstrip() + "..."


def _format_dict_item(item: dict[str, Any], *, max_field_chars: int | None = None) -> str:
    """将重难点或易错点字典条目格式化为紧凑可读的单行/短段文本。"""
    preferred_keys = (
        "title",
        "topic",
        "difficulty_analysis",
        "breakthrough_method",
        "misconception",
        "correction",
        "pitfall_tip",
        "description",
    )
    parts: list[str] = []
    used_keys: set[str] = set()

    for key in preferred_keys:
        if key in item and item[key] not in (None, "", []):
            val = item[key]
            text = ", ".join(str(v) for v in val) if isinstance(val, list) else str(val)
            text = text.strip()
            if text:
                if max_field_chars is not None and key != "title":
                    text = _truncate_text(text, max_field_chars)
                parts.append(text)
            used_keys.add(key)

    for key, val in item.items():
        if key in used_keys or key == "page_refs" or val in (None, "", []):
            continue
        text = ", ".join(str(v) for v in val) if isinstance(val, list) else str(val)
        text = text.strip()
        if text:
            if max_field_chars is not None:
                text = _truncate_text(text, max_field_chars)
            parts.append(text)

    refs = item.get("page_refs")
    if isinstance(refs, list) and refs:
        refs_str = ",".join(f"P{r}" for r in refs)
        parts.append(f"[{refs_str}]")

    return " | ".join(parts)


def _render_sections_summary_md(
    *,
    unit_title: str,
    start_page: int,
    end_page: int,
    sections: KnowledgeSections,
    max_chars: int,
) -> str:
    """将六大板块讲义压缩为面向命题的 Markdown 摘要，并严格控制在 max_chars 以内。"""
    header = f"### {unit_title}（第{start_page}-{end_page}页）"

    core_lines: list[str] = []
    for pt in sections.core_points:
        refs = f"[{','.join(f'P{p}' for p in pt.page_refs)}]" if pt.page_refs else ""
        detail_snippet = f"（{_truncate_text(pt.detail_md, 80)}）" if pt.detail_md else ""
        line = f"- {pt.title}{refs}：{pt.summary}{detail_snippet}".strip("：")
        core_lines.append(line)

    diff_lines = [f"- {_format_dict_item(item)}" for item in sections.key_difficulties if item]
    pitfall_lines = [f"- {_format_dict_item(item)}" for item in sections.common_pitfalls if item]
    tip_lines = [f"- {tip}" for tip in sections.tianjin_exam_tips if tip]
    example_lines = [
        f"- {ex.title}：{_truncate_text(ex.problem_md, 80)}（解：{_truncate_text(ex.solution_md, 80)}）"
        for ex in sections.worked_examples
    ]

    full_blocks: list[str] = [header]
    if core_lines:
        full_blocks.append("#### 核心知识点\n" + "\n".join(core_lines))
    if diff_lines:
        full_blocks.append("#### 重难点剖析\n" + "\n".join(diff_lines))
    if pitfall_lines:
        full_blocks.append("#### 易错点辨析\n" + "\n".join(pitfall_lines))
    if tip_lines:
        full_blocks.append("#### 天津考情提示\n" + "\n".join(tip_lines))
    if example_lines:
        full_blocks.append("#### 典型例题\n" + "\n".join(example_lines))

    full_text = "\n".join(full_blocks)
    if len(full_text) <= max_chars:
        return full_text

    # 超出字符预算时，按高命题价值板块均衡分配配额，避免靠后板块（如重难点/易错点/考情）被整段切掉
    compact_blocks: list[tuple[str, str]] = []
    if sections.core_points:
        compact_core = "; ".join(
            f"{pt.title}"
            + (f"[{','.join(f'P{p}' for p in pt.page_refs)}]" if pt.page_refs else "")
            + (f":{_truncate_text(pt.summary, 36)}" if pt.summary else "")
            for pt in sections.core_points
        )
        compact_blocks.append(("核心", compact_core))
    if sections.key_difficulties:
        compact_diff = "; ".join(
            _format_dict_item(item, max_field_chars=48) for item in sections.key_difficulties if item
        )
        compact_blocks.append(("重难点", compact_diff))
    if sections.common_pitfalls:
        compact_pit = "; ".join(
            _format_dict_item(item, max_field_chars=40) for item in sections.common_pitfalls if item
        )
        compact_blocks.append(("易错点", compact_pit))
    if sections.tianjin_exam_tips:
        compact_tips = "; ".join(_truncate_text(tip, 48) for tip in sections.tianjin_exam_tips if tip)
        compact_blocks.append(("考情", compact_tips))
    if sections.worked_examples:
        compact_ex = "; ".join(
            f"{ex.title}:{_truncate_text(ex.problem_md, 40)}" for ex in sections.worked_examples
        )
        compact_blocks.append(("例题", compact_ex))

    if not compact_blocks:
        return _truncate_text(header, max_chars)

    short_header = f"{unit_title}(P{start_page}-{end_page})"
    if len(short_header) >= max_chars:
        return _truncate_text(short_header, max_chars)

    remaining = max_chars - len(short_header) - 1
    block_count = len(compact_blocks)
    per_block_budget = max(16, remaining // block_count)

    rendered_lines = [short_header]
    for label, body in compact_blocks:
        prefix = f"[{label}]"
        avail = max(4, per_block_budget - len(prefix) - 1)
        rendered_lines.append(f"{prefix}{_truncate_text(body, avail)}")

    result = "\n".join(rendered_lines)
    return _truncate_text(result, max_chars)


def _merge_sections_list(sections_list: list[KnowledgeSections]) -> KnowledgeSections:
    """将多个下属课节讲义聚合为统一六大板块结构，供整单元压缩上下文复用。"""
    core_points = []
    key_difficulties = []
    common_pitfalls = []
    worked_examples = []
    tianjin_exam_tips = []
    seen_tips: set[str] = set()

    for sec in sections_list:
        core_points.extend(sec.core_points)
        key_difficulties.extend(sec.key_difficulties)
        common_pitfalls.extend(sec.common_pitfalls)
        worked_examples.extend(sec.worked_examples)
        for tip in sec.tianjin_exam_tips:
            if tip not in seen_tips:
                seen_tips.add(tip)
                tianjin_exam_tips.append(tip)

    first_mindmap = sections_list[0].mindmap_mermaid if sections_list else "flowchart TD\n    root[\"核心知识脉络\"]"
    return KnowledgeSections(
        mindmap_mermaid=first_mindmap,
        core_points=core_points,
        key_difficulties=key_difficulties,
        common_pitfalls=common_pitfalls,
        worked_examples=worked_examples,
        tianjin_exam_tips=tianjin_exam_tips,
    )


def _row_to_guide_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 knowledge_guides 数据库行转换为统一业务字典。"""
    raw_sections = json.loads(str(row["sections_json"] or "{}"))
    sections = KnowledgeSections.model_validate(raw_sections)
    return {
        "id": str(row["id"]),
        "textbook_id": str(row["textbook_id"]),
        "unit_id": str(row["unit_id"]),
        "granularity": str(row["granularity"]),
        "sections": sections.model_dump(),
        "is_user_edited": bool(row["is_user_edited"]),
        "version": int(row["version"]),
        "has_previous_snapshot": bool(row["previous_snapshot_json"]),
        "updated_at": str(row["updated_at"]),
    }


def _row_to_topic_review_dict(row: sqlite3.Row) -> dict[str, Any]:
    """将 topic_review_guides 数据库行转换为统一业务字典。"""
    raw_unit_ids = json.loads(str(row["unit_ids_json"] or "[]"))
    unit_ids = [str(uid) for uid in raw_unit_ids if str(uid).strip()] if isinstance(raw_unit_ids, list) else []
    raw_sections = json.loads(str(row["sections_json"] or "{}"))
    sections = TopicReviewSections.model_validate(raw_sections)
    return {
        "id": str(row["id"]),
        "title": str(row["title"]),
        "stage": str(row["stage"]),
        "grade": str(row["grade"]),
        "subject": str(row["subject"]),
        "unit_ids": unit_ids,
        "sections": sections.model_dump(),
        "is_user_edited": bool(row["is_user_edited"]),
        "version": int(row["version"]),
        "has_previous_snapshot": bool(row["previous_snapshot_json"]),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _build_topic_review_prompt(
    *,
    title: str,
    stage: str,
    grade: str,
    subject: str,
    unit_records: list[dict[str, Any]],
    compressed_contexts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """构造跨单元/跨册期中期末总复习专题讲义生成提示词。"""
    unit_lookup = {rec["unit_id"]: rec for rec in unit_records}
    scope_lines: list[str] = []
    for rec in unit_records:
        book_desc = f"{rec['textbook_title']}（{rec['publisher_version']} {rec['grade']}{rec['term']}）"
        scope_lines.append(
            f"- {book_desc} -> {rec['unit_title']}（第 {rec['start_page']}-{rec['end_page']} 页）"
        )

    context_blocks: list[str] = []
    for ctx in compressed_contexts:
        rec = unit_lookup.get(ctx["unit_id"], {})
        book_tag = rec.get("textbook_title") or ctx["textbook_id"]
        edited_tag = " [教师已修订]" if ctx.get("is_user_edited") else ""
        context_blocks.append(
            f"【教材：{book_tag}{edited_tag} | 来源：{ctx['source_kind']}】\n{ctx['summary_md']}"
        )

    user_content = "\n\n".join(
        [
            f"专题讲义标题：{title}\n学段：{stage} | 年级：{grade or '综合'} | 学科：{subject}",
            "覆盖教材与单元范围：\n" + "\n".join(scope_lines),
            "各单元知识点与教材摘要：\n" + "\n\n".join(context_blocks),
            (
                "请基于以上跨单元/跨册知识内容进行深度横向串联与期末总复习提炼，严格输出合法 JSON 对象，"
                "必须精确包含以下 6 个字段：\n"
                "1. mindmap_mermaid: 字符串，规范 Mermaid 跨单元知识网络源码（使用 mindmap 或 flowchart TD 开头，严禁包含 HTML 标签）；\n"
                "2. cross_unit_themes: 对象数组，每项含 title, summary, unit_titles（列表）, core_ideas（列表）；\n"
                "3. key_connections: 对象数组，每项含 title, from_topic, to_topic, connection；\n"
                "4. high_freq_pitfalls: 对象数组，每项含 title, misconception, correction；\n"
                "5. exam_sprint_strategy: 对象数组，每项含 title, phase, action_plan；\n"
                "6. tianjin_exam_tips: 字符串数组，结合天津本地期中期末及升学考情给出综合命题与审题提示。\n"
                "注意：所有数学/理化公式统一使用标准 LaTeX 定界符 $...$ 或 $$...$$。"
            ),
        ]
    )
    return [
        {
            "role": "system",
            "content": (
                "你是精通天津中小学全学段教研与期中期末总复习命题规律的资深学科教研员。"
                "请只输出合法 JSON 对象，不要包含额外说明文字。"
            ),
        },
        {"role": "user", "content": user_content},
    ]


def _build_knowledge_prompt(
    *,
    unit_info: dict[str, Any],
    granularity: GranularityType,
    parsed_pages: list[dict[str, Any]],
    lesson_guides_summary: str,
) -> list[dict[str, Any]]:
    """构造六大板块知识点提炼提示词（注入学段/学科元信息、天津考情导向与逐页解析原文）。"""
    granularity_label = "单元级全章整合" if granularity == "unit" else "单课节精细梳理"
    meta_desc = (
        f"教材：{unit_info['textbook_title']} | "
        f"学段：{unit_info['stage']} | 年级：{unit_info['grade']} | 学期：{unit_info['term']} | "
        f"学科：{unit_info['subject']} | 版本：{unit_info['publisher_version']}"
    )
    pages_text = "\n\n".join(
        f"--- [第 {page['page_no']} 页] ---\n{page['markdown_content']}"
        for page in parsed_pages
    )

    user_sections = [
        f"教学背景：{meta_desc}",
        f"当前目标：{unit_info['unit_title']}（物理页码第 {unit_info['start_page']} 页至第 {unit_info['end_page']} 页，生成粒度：{granularity_label}）",
    ]
    if lesson_guides_summary:
        user_sections.append(f"已确认的下属课节讲义参考：\n{lesson_guides_summary}")
    user_sections.append(f"教材逐页解析正文如下：\n{pages_text}")
    user_sections.append(
        "请严格基于以上教材原文提炼六大板块知识点讲义，严禁编造教材范围外知识点。输出严格合法的 JSON 对象，必须精确包含以下 6 个字段：\n"
        "1. mindmap_mermaid: 字符串，规范 Mermaid 源码（使用 mindmap 或 flowchart TD 开头，无 HTML 标签）；\n"
        "2. core_points: 对象数组，每项含 title, summary, detail_md, page_refs（整数页码列表）；\n"
        "3. key_difficulties: 对象数组，每项含 title, difficulty_analysis, breakthrough_method, page_refs；\n"
        "4. common_pitfalls: 对象数组，每项含 title, misconception, correction；\n"
        "5. worked_examples: 对象数组，每项含 title, problem_md, hint_md, solution_md, variation_md；\n"
        "6. tianjin_exam_tips: 字符串数组，结合天津本地学段考情与高频命题角度给出复习与审题提示。\n"
        "注意：所有数学/理化公式一律使用标准 LaTeX 定界符 $...$ 或 $$...$$。"
    )

    return [
        {
            "role": "system",
            "content": (
                "你是精通天津中小学全学段教研与命题规律的资深学科教研员。"
                "请只输出合法 JSON 对象，不要包含额外说明文字。"
            ),
        },
        {"role": "user", "content": "\n\n".join(user_sections)},
    ]


class KnowledgeEngine:
    """知识点与重难点六大板块引擎：生成、查询、修订、单步回滚及命题压缩上下文构建。"""

    def __init__(self, db: DatabaseManager, llm_router: LLMRouter) -> None:
        self._db = db
        self._llm_router = llm_router

    def _fetch_unit_context(self, unit_id: str) -> dict[str, Any]:
        """查询单元与所属教材元数据；单元不存在时抛出 ValueError。"""
        clean_id = (unit_id or "").strip()
        if not clean_id:
            raise ValueError("单元 ID 不能为空")

        with self._db.connect() as conn:
            row = conn.execute(
                """
                SELECT
                    u.id AS unit_id,
                    u.textbook_id AS textbook_id,
                    u.parent_id AS parent_id,
                    u.level AS level,
                    u.title AS unit_title,
                    u.start_page AS start_page,
                    u.end_page AS end_page,
                    t.title AS textbook_title,
                    t.stage AS stage,
                    t.grade AS grade,
                    t.term AS term,
                    t.subject AS subject,
                    t.publisher_version AS publisher_version
                FROM textbook_units u
                INNER JOIN textbooks t ON t.id = u.textbook_id
                WHERE u.id = ?
                """,
                (clean_id,),
            ).fetchone()

        if row is None:
            raise ValueError(f"单元不存在: {clean_id}")

        return {
            "unit_id": str(row["unit_id"]),
            "textbook_id": str(row["textbook_id"]),
            "parent_id": str(row["parent_id"]) if row["parent_id"] is not None else None,
            "level": str(row["level"]),
            "unit_title": str(row["unit_title"]),
            "start_page": int(row["start_page"]),
            "end_page": int(row["end_page"]),
            "textbook_title": str(row["textbook_title"]),
            "stage": str(row["stage"]),
            "grade": str(row["grade"]),
            "term": str(row["term"]),
            "subject": str(row["subject"]),
            "publisher_version": str(row["publisher_version"]),
        }

    def _fetch_parsed_pages_for_range(
        self,
        textbook_id: str,
        start_page: int,
        end_page: int,
    ) -> list[dict[str, Any]]:
        """按物理页码区间读取已持久化缓存的 parsed_pages 记录。"""
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT page_no, parser_type, markdown_content, has_figures, quality_flag
                FROM parsed_pages
                WHERE textbook_id = ? AND page_no >= ? AND page_no <= ?
                ORDER BY page_no ASC
                """,
                (textbook_id, start_page, end_page),
            ).fetchall()

        return [
            {
                "page_no": int(row["page_no"]),
                "parser_type": str(row["parser_type"]),
                "markdown_content": str(row["markdown_content"] or ""),
                "has_figures": bool(row["has_figures"]),
                "quality_flag": str(row["quality_flag"]),
            }
            for row in rows
        ]

    def _fetch_child_lesson_guides(self, parent_unit_id: str) -> list[KnowledgeSections]:
        """查询单元下属课节已有的讲义（优先用户修订版），供整单元生成或压缩上下文参考。"""
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT kg.unit_id, kg.sections_json, kg.is_user_edited, kg.version
                FROM knowledge_guides kg
                INNER JOIN textbook_units u ON u.id = kg.unit_id
                WHERE u.parent_id = ?
                ORDER BY u.sort_order ASC, kg.is_user_edited DESC, kg.version DESC, kg.rowid DESC
                """,
                (parent_unit_id,),
            ).fetchall()

        seen_lessons: set[str] = set()
        collected: list[KnowledgeSections] = []
        for row in rows:
            lesson_id = str(row["unit_id"])
            if lesson_id in seen_lessons:
                continue
            seen_lessons.add(lesson_id)
            raw_sections = json.loads(str(row["sections_json"] or "{}"))
            collected.append(KnowledgeSections.model_validate(raw_sections))
        return collected

    async def generate_guide(
        self,
        unit_id: str,
        *,
        granularity: GranularityType = "unit",
    ) -> dict[str, Any]:
        """基于单元已解析页面生成六大板块知识点讲义并持久化入库；未解析单元抛出 UnitNotParsedError。"""
        if granularity not in _VALID_GRANULARITIES:
            raise ValueError(f"不支持的讲义粒度 '{granularity}'，仅支持 unit 或 lesson")

        unit_info = self._fetch_unit_context(unit_id)
        parsed_pages = self._fetch_parsed_pages_for_range(
            unit_info["textbook_id"],
            unit_info["start_page"],
            unit_info["end_page"],
        )
        non_empty_pages = [p for p in parsed_pages if p["markdown_content"].strip()]
        if not non_empty_pages:
            raise UnitNotParsedError(
                f"单元 '{unit_info['unit_title']}'（第 {unit_info['start_page']}-{unit_info['end_page']} 页）"
                "尚无已解析页面，请先运行教材按需解析后再生成讲义。"
            )

        lesson_guides_summary = ""
        if granularity == "unit":
            child_sections = self._fetch_child_lesson_guides(unit_info["unit_id"])
            if child_sections:
                merged = _merge_sections_list(child_sections)
                lesson_guides_summary = _render_sections_summary_md(
                    unit_title=unit_info["unit_title"],
                    start_page=unit_info["start_page"],
                    end_page=unit_info["end_page"],
                    sections=merged,
                    max_chars=2000,
                )

        messages = _build_knowledge_prompt(
            unit_info=unit_info,
            granularity=granularity,
            parsed_pages=non_empty_pages,
            lesson_guides_summary=lesson_guides_summary,
        )
        raw_payload, usage = await self._llm_router.chat_json("generation", messages)
        if not isinstance(raw_payload, dict):
            raise ValueError("大模型返回的知识点讲义根节点必须为 JSON 对象")

        sections = KnowledgeSections.model_validate(raw_payload)
        sections_json = json.dumps(sections.model_dump(), ensure_ascii=False)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            existing = conn.execute(
                """
                SELECT * FROM knowledge_guides
                WHERE unit_id = ? AND granularity = ?
                ORDER BY version DESC, rowid DESC
                LIMIT 1
                """,
                (unit_info["unit_id"], granularity),
            ).fetchone()

            if existing is None:
                guide_id = uuid.uuid4().hex
                conn.execute(
                    """
                    INSERT INTO knowledge_guides (
                        id, textbook_id, unit_id, granularity, sections_json,
                        is_user_edited, version, previous_snapshot_json
                    ) VALUES (?, ?, ?, ?, ?, 0, 1, NULL)
                    """,
                    (
                        guide_id,
                        unit_info["textbook_id"],
                        unit_info["unit_id"],
                        granularity,
                        sections_json,
                    ),
                )
            else:
                guide_id = str(existing["id"])
                snapshot = {
                    "sections": json.loads(str(existing["sections_json"] or "{}")),
                    "is_user_edited": bool(existing["is_user_edited"]),
                    "version": int(existing["version"]),
                }
                conn.execute(
                    """
                    UPDATE knowledge_guides
                    SET sections_json = ?,
                        is_user_edited = 0,
                        version = ?,
                        previous_snapshot_json = ?,
                        updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (
                        sections_json,
                        int(existing["version"]) + 1,
                        json.dumps(snapshot, ensure_ascii=False),
                        guide_id,
                    ),
                )

            saved_row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (guide_id,),
            ).fetchone()

        assert saved_row is not None
        result = _row_to_guide_dict(saved_row)
        result["token_usage"] = usage.model_dump()
        return result

    def get_guide(
        self,
        unit_id: str,
        *,
        granularity: GranularityType | None = None,
    ) -> dict[str, Any] | None:
        """按单元 ID（可选粒度）查询生效讲义，优先返回用户已修订版本。"""
        clean_id = (unit_id or "").strip()
        if not clean_id:
            raise ValueError("单元 ID 不能为空")
        if granularity is not None and granularity not in _VALID_GRANULARITIES:
            raise ValueError(f"不支持的讲义粒度 '{granularity}'，仅支持 unit 或 lesson")

        with self._db.connect() as conn:
            if granularity is not None:
                row = conn.execute(
                    """
                    SELECT * FROM knowledge_guides
                    WHERE unit_id = ? AND granularity = ?
                    ORDER BY is_user_edited DESC, version DESC, updated_at DESC, rowid DESC
                    LIMIT 1
                    """,
                    (clean_id, granularity),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM knowledge_guides
                    WHERE unit_id = ?
                    ORDER BY
                        is_user_edited DESC,
                        CASE WHEN granularity = 'unit' THEN 0 ELSE 1 END,
                        version DESC,
                        updated_at DESC,
                        rowid DESC
                    LIMIT 1
                    """,
                    (clean_id,),
                ).fetchone()

        if row is None:
            return None
        return _row_to_guide_dict(row)

    def get_guide_by_id(self, guide_id: str) -> dict[str, Any] | None:
        """按讲义主键 ID 精确查询讲义记录。"""
        clean_id = (guide_id or "").strip()
        if not clean_id:
            raise ValueError("讲义 ID 不能为空")
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_guide_dict(row)

    def update_guide(
        self,
        guide_id: str,
        sections: KnowledgeSections | dict[str, Any],
    ) -> dict[str, Any]:
        """在线修订知识点讲义：保留当前内容到快照，置 is_user_edited=1 并递增 version。"""
        clean_id = (guide_id or "").strip()
        if not clean_id:
            raise ValueError("讲义 ID 不能为空")

        validated = (
            sections
            if isinstance(sections, KnowledgeSections)
            else KnowledgeSections.model_validate(sections)
        )
        new_sections_json = json.dumps(validated.model_dump(), ensure_ascii=False)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"知识点讲义不存在: {clean_id}")

            snapshot = {
                "sections": json.loads(str(row["sections_json"] or "{}")),
                "is_user_edited": bool(row["is_user_edited"]),
                "version": int(row["version"]),
            }
            next_version = int(row["version"]) + 1
            conn.execute(
                """
                UPDATE knowledge_guides
                SET sections_json = ?,
                    is_user_edited = 1,
                    version = ?,
                    previous_snapshot_json = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    new_sections_json,
                    next_version,
                    json.dumps(snapshot, ensure_ascii=False),
                    clean_id,
                ),
            )
            updated_row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()

        assert updated_row is not None
        return _row_to_guide_dict(updated_row)

    def rollback_guide(self, guide_id: str) -> dict[str, Any]:
        """从 previous_snapshot_json 执行单步回滚，还原上一版本内容并更新版本记录。"""
        clean_id = (guide_id or "").strip()
        if not clean_id:
            raise ValueError("讲义 ID 不能为空")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"知识点讲义不存在: {clean_id}")

            raw_snapshot = row["previous_snapshot_json"]
            if not raw_snapshot or not str(raw_snapshot).strip():
                raise ValueError("该讲义没有可回滚的历史快照")

            try:
                parsed_snapshot = json.loads(str(raw_snapshot))
            except ValueError as exc:
                raise ValueError(f"讲义历史快照数据损坏，无法回滚: {exc}") from exc

            if not isinstance(parsed_snapshot, dict):
                raise ValueError("讲义历史快照结构无效，无法回滚")

            if "sections" in parsed_snapshot and isinstance(parsed_snapshot["sections"], dict):
                restored_sections_raw = parsed_snapshot["sections"]
                restored_edited = 1 if parsed_snapshot.get("is_user_edited") else 0
            else:
                restored_sections_raw = parsed_snapshot
                restored_edited = 0

            restored_sections = KnowledgeSections.model_validate(restored_sections_raw)
            restored_json = json.dumps(restored_sections.model_dump(), ensure_ascii=False)
            next_version = int(row["version"]) + 1

            conn.execute(
                """
                UPDATE knowledge_guides
                SET sections_json = ?,
                    is_user_edited = ?,
                    version = ?,
                    previous_snapshot_json = NULL,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (restored_json, restored_edited, next_version, clean_id),
            )
            rolled_back_row = conn.execute(
                "SELECT * FROM knowledge_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()

        assert rolled_back_row is not None
        return _row_to_guide_dict(rolled_back_row)

    def build_compressed_exam_context(
        self,
        unit_ids: list[str],
        max_chars_per_unit: int = 4000,
    ) -> list[dict[str, Any]]:
        """为智能命题引擎构建按单元预算压缩的上下文（优先取修订后讲义，无讲义时回退截取解析页）。"""
        if max_chars_per_unit <= 0:
            raise ValueError(f"max_chars_per_unit 必须大于 0，当前为: {max_chars_per_unit}")
        if not unit_ids:
            return []

        dedup_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in unit_ids:
            clean_id = (raw_id or "").strip()
            if not clean_id:
                raise ValueError("unit_ids 列表中不能包含空的单元 ID")
            if clean_id not in seen:
                seen.add(clean_id)
                dedup_ids.append(clean_id)

        contexts: list[dict[str, Any]] = []
        for unit_id in dedup_ids:
            unit_info = self._fetch_unit_context(unit_id)
            guide = self.get_guide(unit_id)

            if guide is not None:
                sections = KnowledgeSections.model_validate(guide["sections"])
                summary_md = _render_sections_summary_md(
                    unit_title=unit_info["unit_title"],
                    start_page=unit_info["start_page"],
                    end_page=unit_info["end_page"],
                    sections=sections,
                    max_chars=max_chars_per_unit,
                )
                contexts.append(
                    {
                        "unit_id": unit_id,
                        "textbook_id": unit_info["textbook_id"],
                        "unit_title": unit_info["unit_title"],
                        "source_kind": "knowledge_guide",
                        "is_user_edited": bool(guide["is_user_edited"]),
                        "summary_md": summary_md,
                    }
                )
                continue

            # 若整单元无独立讲义但下属课节有已生成/修订讲义，优先聚合下属课节讲义
            if unit_info["level"] == "unit":
                with self._db.connect() as conn:
                    child_rows = conn.execute(
                        """
                        SELECT kg.unit_id, kg.sections_json, kg.is_user_edited, kg.version
                        FROM knowledge_guides kg
                        INNER JOIN textbook_units u ON u.id = kg.unit_id
                        WHERE u.parent_id = ?
                        ORDER BY u.sort_order ASC, kg.is_user_edited DESC, kg.version DESC, kg.rowid DESC
                        """,
                        (unit_id,),
                    ).fetchall()
                if child_rows:
                    seen_child: set[str] = set()
                    child_sections: list[KnowledgeSections] = []
                    any_edited = False
                    for row in child_rows:
                        cid = str(row["unit_id"])
                        if cid in seen_child:
                            continue
                        seen_child.add(cid)
                        if row["is_user_edited"]:
                            any_edited = True
                        child_sections.append(
                            KnowledgeSections.model_validate(
                                json.loads(str(row["sections_json"] or "{}"))
                            )
                        )
                    merged_sections = _merge_sections_list(child_sections)
                    summary_md = _render_sections_summary_md(
                        unit_title=unit_info["unit_title"],
                        start_page=unit_info["start_page"],
                        end_page=unit_info["end_page"],
                        sections=merged_sections,
                        max_chars=max_chars_per_unit,
                    )
                    contexts.append(
                        {
                            "unit_id": unit_id,
                            "textbook_id": unit_info["textbook_id"],
                            "unit_title": unit_info["unit_title"],
                            "source_kind": "knowledge_guide",
                            "is_user_edited": any_edited,
                            "summary_md": summary_md,
                        }
                    )
                    continue

            # 回退至 parsed_pages 前缀摘要
            parsed_pages = self._fetch_parsed_pages_for_range(
                unit_info["textbook_id"],
                unit_info["start_page"],
                unit_info["end_page"],
            )
            non_empty_pages = [p for p in parsed_pages if p["markdown_content"].strip()]
            if non_empty_pages:
                header = f"### {unit_info['unit_title']}（第{unit_info['start_page']}-{unit_info['end_page']}页）"
                body = "\n\n".join(
                    f"[第{p['page_no']}页]\n{p['markdown_content'].strip()}"
                    for p in non_empty_pages
                )
                summary_md = _truncate_text(f"{header}\n{body}", max_chars_per_unit)
                contexts.append(
                    {
                        "unit_id": unit_id,
                        "textbook_id": unit_info["textbook_id"],
                        "unit_title": unit_info["unit_title"],
                        "source_kind": "parsed_pages",
                        "is_user_edited": False,
                        "summary_md": summary_md,
                    }
                )
            else:
                summary_md = _truncate_text(
                    f"### {unit_info['unit_title']}（第{unit_info['start_page']}-{unit_info['end_page']}页，暂未解析）",
                    max_chars_per_unit,
                )
                contexts.append(
                    {
                        "unit_id": unit_id,
                        "textbook_id": unit_info["textbook_id"],
                        "unit_title": unit_info["unit_title"],
                        "source_kind": "empty",
                        "is_user_edited": False,
                        "summary_md": summary_md,
                    }
                )

        return contexts

    async def generate_topic_review(
        self,
        title: str,
        stage: str,
        grade: str,
        subject: str,
        unit_ids: list[str],
    ) -> dict[str, Any]:
        """跨单元/跨册生成期中期末总复习专题讲义并落库 topic_review_guides（严格校验同段同科）。"""
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("专题讲义标题不能为空")
        clean_stage = (stage or "").strip()
        if not clean_stage:
            raise ValueError("学段 stage 不能为空")
        clean_grade = (grade or "").strip()
        clean_subject = (subject or "").strip()
        if not clean_subject:
            raise ValueError("学科 subject 不能为空")

        if not isinstance(unit_ids, list) or not unit_ids:
            raise ValueError("unit_ids 不能为空，至少需要选择一个教材单元")

        dedup_ids: list[str] = []
        seen: set[str] = set()
        for raw_uid in unit_ids:
            uid = (raw_uid or "").strip()
            if not uid:
                raise ValueError("unit_ids 列表中不能包含空的单元 ID")
            if uid not in seen:
                seen.add(uid)
                dedup_ids.append(uid)

        unit_records = [self._fetch_unit_context(uid) for uid in dedup_ids]
        for rec in unit_records:
            if rec["stage"] != clean_stage:
                raise ValueError(
                    f"禁止跨学段混选：目标学段为 '{clean_stage}'，但单元 '{rec['unit_title']}' 所属教材学段为 '{rec['stage']}'"
                )
            if rec["subject"] != clean_subject:
                raise ValueError(
                    f"禁止跨学科混选：目标学科为 '{clean_subject}'，但单元 '{rec['unit_title']}' 所属教材学科为 '{rec['subject']}'"
                )

        compressed_contexts = self.build_compressed_exam_context(
            dedup_ids, max_chars_per_unit=3500
        )
        messages = _build_topic_review_prompt(
            title=clean_title,
            stage=clean_stage,
            grade=clean_grade,
            subject=clean_subject,
            unit_records=unit_records,
            compressed_contexts=compressed_contexts,
        )
        raw_payload, usage = await self._llm_router.chat_json("generation", messages)
        if not isinstance(raw_payload, dict):
            raise ValueError("大模型返回的专题讲义根节点必须为 JSON 对象")

        sections = TopicReviewSections.model_validate(raw_payload)
        sections_json = json.dumps(sections.model_dump(), ensure_ascii=False)
        unit_ids_json = json.dumps(dedup_ids, ensure_ascii=False)
        review_id = uuid.uuid4().hex

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                """
                INSERT INTO topic_review_guides (
                    id, title, stage, grade, subject, unit_ids_json,
                    sections_json, is_user_edited, version, previous_snapshot_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 1, NULL)
                """,
                (
                    review_id,
                    clean_title,
                    clean_stage,
                    clean_grade,
                    clean_subject,
                    unit_ids_json,
                    sections_json,
                ),
            )
            saved_row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (review_id,),
            ).fetchone()

        assert saved_row is not None
        result = _row_to_topic_review_dict(saved_row)
        result["token_usage"] = usage.model_dump()
        return result

    def list_topic_reviews(
        self,
        stage: str | None = None,
        subject: str | None = None,
    ) -> list[dict[str, Any]]:
        """按可选学段与学科筛选查询跨单元总复习专题讲义列表（按更新时间倒序）。"""
        conditions: list[str] = []
        params: list[Any] = []
        if stage is not None and stage.strip():
            conditions.append("stage = ?")
            params.append(stage.strip())
        if subject is not None and subject.strip():
            conditions.append("subject = ?")
            params.append(subject.strip())

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        sql = (
            f"SELECT * FROM topic_review_guides {where_clause} "
            "ORDER BY updated_at DESC, rowid DESC"
        )
        with self._db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [_row_to_topic_review_dict(row) for row in rows]

    def get_topic_review(self, review_id: str) -> dict[str, Any] | None:
        """按专题讲义 ID 查询跨单元总复习专题讲义详情。"""
        clean_id = (review_id or "").strip()
        if not clean_id:
            raise ValueError("专题讲义 ID 不能为空")
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
        if row is None:
            return None
        return _row_to_topic_review_dict(row)

    def update_topic_review(
        self,
        review_id: str,
        sections: TopicReviewSections | dict[str, Any],
        *,
        title: str | None = None,
    ) -> dict[str, Any]:
        """在线修订总复习专题讲义：记录单步快照、置 is_user_edited=1 并递增 version。"""
        clean_id = (review_id or "").strip()
        if not clean_id:
            raise ValueError("专题讲义 ID 不能为空")

        clean_title: str | None = None
        if title is not None:
            clean_title = title.strip()
            if not clean_title:
                raise ValueError("专题讲义标题不能为空")

        validated = (
            sections
            if isinstance(sections, TopicReviewSections)
            else TopicReviewSections.model_validate(sections)
        )
        new_sections_json = json.dumps(validated.model_dump(), ensure_ascii=False)

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"专题讲义不存在: {clean_id}")

            snapshot = {
                "title": str(row["title"]),
                "sections": json.loads(str(row["sections_json"] or "{}")),
                "is_user_edited": bool(row["is_user_edited"]),
                "version": int(row["version"]),
            }
            next_version = int(row["version"]) + 1
            next_title = clean_title if clean_title is not None else str(row["title"])

            conn.execute(
                """
                UPDATE topic_review_guides
                SET title = ?,
                    sections_json = ?,
                    is_user_edited = 1,
                    version = ?,
                    previous_snapshot_json = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (
                    next_title,
                    new_sections_json,
                    next_version,
                    json.dumps(snapshot, ensure_ascii=False),
                    clean_id,
                ),
            )
            updated_row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()

        assert updated_row is not None
        return _row_to_topic_review_dict(updated_row)

    def rollback_topic_review(self, review_id: str) -> dict[str, Any]:
        """从 previous_snapshot_json 执行单步回滚，恢复上一版本专题内容与标题。"""
        clean_id = (review_id or "").strip()
        if not clean_id:
            raise ValueError("专题讲义 ID 不能为空")

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"专题讲义不存在: {clean_id}")

            raw_snapshot = row["previous_snapshot_json"]
            if not raw_snapshot or not str(raw_snapshot).strip():
                raise ValueError("该专题讲义没有可回滚的历史快照")

            try:
                parsed_snapshot = json.loads(str(raw_snapshot))
            except ValueError as exc:
                raise ValueError(f"专题讲义历史快照数据损坏，无法回滚: {exc}") from exc

            if not isinstance(parsed_snapshot, dict):
                raise ValueError("专题讲义历史快照结构无效，无法回滚")

            if "sections" in parsed_snapshot and isinstance(parsed_snapshot["sections"], dict):
                restored_sections_raw = parsed_snapshot["sections"]
                restored_edited = 1 if parsed_snapshot.get("is_user_edited") else 0
                restored_title = str(parsed_snapshot.get("title") or row["title"]).strip() or str(
                    row["title"]
                )
            else:
                restored_sections_raw = parsed_snapshot
                restored_edited = 0
                restored_title = str(row["title"])

            restored_sections = TopicReviewSections.model_validate(restored_sections_raw)
            restored_json = json.dumps(restored_sections.model_dump(), ensure_ascii=False)
            next_version = int(row["version"]) + 1

            conn.execute(
                """
                UPDATE topic_review_guides
                SET title = ?,
                    sections_json = ?,
                    is_user_edited = ?,
                    version = ?,
                    previous_snapshot_json = NULL,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (restored_title, restored_json, restored_edited, next_version, clean_id),
            )
            rolled_back_row = conn.execute(
                "SELECT * FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            ).fetchone()

        assert rolled_back_row is not None
        return _row_to_topic_review_dict(rolled_back_row)

    def delete_topic_review(self, review_id: str) -> bool:
        """按专题讲义 ID 删除总复习专题讲义记录。"""
        clean_id = (review_id or "").strip()
        if not clean_id:
            raise ValueError("专题讲义 ID 不能为空")
        with self._db.connect() as conn:
            cursor = conn.execute(
                "DELETE FROM topic_review_guides WHERE id = ?",
                (clean_id,),
            )
        return cursor.rowcount > 0
