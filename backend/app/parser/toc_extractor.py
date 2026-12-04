"""PDF 两阶段目录切分与持久化：原生书签树提取 + 扫描版目录页 VLM 辅助识别与物理页码边界强校验。"""

from __future__ import annotations

import base64
import uuid
from typing import Any

import pymupdf

from app.config.loader import ConfigLoader
from app.db.connection import DatabaseManager
from app.llm import LLMRouter, parse_structured_json
from app.parser.base import (
    TocLevel,
    TocNode,
    fetch_textbook_record,
    require_render_dpi,
    require_toc_scan_pages,
    resolve_textbook_pdf_path,
    row_to_unit_dict,
)

_TOC_LIST_KEYS: tuple[str, ...] = ("units", "chapters", "items", "toc", "nodes", "sections")
_CHILD_LIST_KEYS: tuple[str, ...] = ("lessons", "children", "sections", "items", "subitems")


def _parse_optional_int(value: Any, field_name: str, title: str) -> int | None:
    """将 VLM 返回的可选页码字段严格解析为整数，禁止 bool 或不可解析文本静默混入。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"目录项 '{title}' 的 {field_name} 不能为布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"目录项 '{title}' 的 {field_name} 必须为整数页码，当前为: {value}")
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        try:
            return int(stripped)
        except ValueError as exc:
            raise ValueError(
                f"目录项 '{title}' 的 {field_name} 无法解析为整数页码: {value!r}"
            ) from exc
    raise ValueError(f"目录项 '{title}' 的 {field_name} 类型无效: {type(value).__name__}")


def _build_toc_vlm_prompt(page_no: int, prev_unit_title: str | None) -> str:
    """构造从教材目录页图像提取两级目录与印刷页码的 VLM 提示词。"""
    continuation_hint = (
        f"提示：上一目录页最后的单元标题为「{prev_unit_title}」，若本页开头直接延续其下属课节且未重复单元标题，请继续归属该单元或标注层级。\n"
        if prev_unit_title
        else ""
    )
    return (
        f"你是一位教材目录结构化提取专家。请识别这张教材目录页（PDF 第 {page_no} 页）上的所有单元与课/节条目。\n"
        f"{continuation_hint}"
        "严格要求：\n"
        "1. 仅提取目录上真实印出的单元（unit）和课/节（lesson）标题及其印刷起始页码（如无法确认结束页码可省略 end_page，由系统按下一条目推算）；\n"
        "2. 保留目录页上的原始印刷页码（整数），不要自行猜测页码偏移；\n"
        "3. 最多提取两级（unit -> lesson），严格输出合法 JSON 对象，格式如下：\n"
        '{"units": [{"title": "第一单元 ...", "start_page": 1, "end_page": 10, '
        '"lessons": [{"title": "第1课 ...", "start_page": 1, "end_page": 4}]}]}'
    )


def _extract_raw_toc_entries(parsed_json: dict[str, Any] | list[Any]) -> list[dict[str, Any]]:
    """从 VLM 返回的多种合理 JSON 结构中提取顶层目录条目列表，支持混合续页（lessons + units）。"""
    if isinstance(parsed_json, list):
        return [item for item in parsed_json if isinstance(item, dict)]

    entries: list[dict[str, Any]] = []

    # 跨页续接时，前半段可能为上一单元延续的 lessons，需优先合并并排在后半段新开 units 之前
    raw_lessons = parsed_json.get("lessons")
    if isinstance(raw_lessons, list):
        for item in raw_lessons:
            if isinstance(item, dict):
                entries.append({**item, "level": item.get("level") or "lesson"})

    for key in _TOC_LIST_KEYS:
        candidate = parsed_json.get(key)
        if isinstance(candidate, list):
            for item in candidate:
                if isinstance(item, dict):
                    entries.append(item)
            break

    if entries:
        return entries

    if any(k in parsed_json for k in ("title", "name")):
        return [parsed_json]
    return []


def _parse_entry_physical_pages(
    entry: dict[str, Any],
    title: str,
    page_offset: int,
) -> tuple[int, int | None]:
    """统一提取目录条目的印刷起止页码并叠加 page_offset 换算为物理页码。"""
    raw_start = entry.get("start_page") if entry.get("start_page") is not None else entry.get("page")
    printed_start = _parse_optional_int(raw_start, "start_page", title)
    if printed_start is None:
        raise ValueError(f"目录项 '{title}' 缺少有效的 start_page 页码")
    printed_end = _parse_optional_int(entry.get("end_page"), "end_page", title)
    phys_start = printed_start + page_offset
    phys_end = (printed_end + page_offset) if printed_end is not None else None
    return phys_start, phys_end


class TocExtractor:
    """教材目录树提取器：支持原生 PDF 书签解析、目录页缩略图筛选、VLM 提取与物理页码强校验落库。"""

    def __init__(
        self,
        config_loader: ConfigLoader,
        db: DatabaseManager,
        llm_router: LLMRouter,
    ) -> None:
        self._config_loader = config_loader
        self._db = db
        self._llm_router = llm_router

    def list_units(self, textbook_id: str) -> list[dict[str, Any]]:
        """按 sort_order 顺序查询教材已落库的全部单元/课节目录节点。"""
        fetch_textbook_record(self._db, textbook_id)
        with self._db.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM textbook_units
                WHERE textbook_id = ?
                ORDER BY sort_order ASC, rowid ASC
                """,
                (textbook_id,),
            ).fetchall()
        return [row_to_unit_dict(row) for row in rows]

    def save_units(self, textbook_id: str, nodes: list[TocNode]) -> list[dict[str, Any]]:
        """强校验所有节点的物理页码边界与父子关系后，事务替换 textbook_units 并更新 toc_status。"""
        textbook = fetch_textbook_record(self._db, textbook_id)
        page_count = int(textbook["page_count"])
        if page_count < 1:
            pdf_path = resolve_textbook_pdf_path(textbook)
            with pymupdf.open(str(pdf_path)) as doc:
                page_count = int(doc.page_count)

        # 第一阶段：全量内存预校验，任何异常必须在动数据库前拒绝
        normalized_nodes: list[TocNode] = []
        seen_ids: set[str] = set()
        for raw_node in nodes:
            node = raw_node if isinstance(raw_node, TocNode) else TocNode.model_validate(raw_node)
            clean_title = (node.title or "").strip()
            if not clean_title:
                raise ValueError("目录节点标题不能为空")
            if node.level not in ("unit", "lesson"):
                raise ValueError(f"不支持的目录节点层级: {node.level}，仅允许 'unit' 或 'lesson'")

            # 钉死 Review Focus #1：严格拒绝任何起止页码越界或倒挂
            if node.start_page < 1:
                raise ValueError(
                    f"目录节点 '{clean_title}' 的起始页码 ({node.start_page}) 不能小于 1"
                )
            if node.end_page > page_count:
                raise ValueError(
                    f"目录节点 '{clean_title}' 的结束页码 ({node.end_page}) 超出教材总页数 ({page_count})"
                )
            if node.start_page > node.end_page:
                raise ValueError(
                    f"目录节点 '{clean_title}' 的起始页码 ({node.start_page}) 不能大于结束页码 ({node.end_page})"
                )

            assigned_id = (node.id or "").strip() or uuid.uuid4().hex
            if assigned_id in seen_ids:
                raise ValueError(f"目录节点 ID 重复: {assigned_id}")
            seen_ids.add(assigned_id)

            clean_parent_id = (node.parent_id or "").strip() or None
            normalized_nodes.append(
                TocNode(
                    id=assigned_id,
                    parent_id=clean_parent_id,
                    level=node.level,
                    title=clean_title,
                    sort_order=int(node.sort_order),
                    start_page=int(node.start_page),
                    end_page=int(node.end_page),
                )
            )

        node_by_id: dict[str, TocNode] = {n.id: n for n in normalized_nodes if n.id is not None}

        # 校验 parent_id 合法性与两级树层级约束
        for node in normalized_nodes:
            if node.level == "unit" and node.parent_id is not None:
                raise ValueError(
                    f"一级单元 '{node.title}' 不允许设置 parent_id（{node.parent_id}）"
                )
            if node.parent_id is not None:
                if node.parent_id == node.id:
                    raise ValueError(f"目录节点 '{node.title}' 的 parent_id 不能指向自身")
                parent = node_by_id.get(node.parent_id)
                if parent is None:
                    raise ValueError(
                        f"目录节点 '{node.title}' 引用的 parent_id 不在当前目录树中: {node.parent_id}"
                    )
                if parent.level != "unit":
                    raise ValueError(
                        f"课节 '{node.title}' 的父节点 '{parent.title}' 必须为 unit 层级，不能挂载在 lesson 下"
                    )
                if not (parent.start_page <= node.start_page and node.end_page <= parent.end_page):
                    raise ValueError(
                        f"课节 '{node.title}' 的页码区间 ({node.start_page}..{node.end_page}) "
                        f"越出所属父单元 '{parent.title}' 的页码区间 ({parent.start_page}..{parent.end_page})"
                    )

        has_explicit_order = any(n.sort_order != 0 for n in normalized_nodes)
        ordered_nodes: list[TocNode] = []
        for idx, node in enumerate(normalized_nodes):
            effective_order = node.sort_order if has_explicit_order else idx
            ordered_nodes.append(node.model_copy(update={"sort_order": effective_order}))

        # 第二阶段：单个事务替换落库（先插入父级 unit，再插入子级 lesson 以满足外键约束）
        unit_rows = [n for n in ordered_nodes if n.level == "unit"]
        lesson_rows = [n for n in ordered_nodes if n.level == "lesson"]
        next_toc_status = "ready" if ordered_nodes else "pending"

        with self._db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute(
                "DELETE FROM textbook_units WHERE textbook_id = ?",
                (textbook_id,),
            )
            for node in unit_rows + lesson_rows:
                conn.execute(
                    """
                    INSERT INTO textbook_units (
                        id, textbook_id, parent_id, level, title, sort_order,
                        start_page, end_page, parse_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')
                    """,
                    (
                        node.id,
                        textbook_id,
                        node.parent_id,
                        node.level,
                        node.title,
                        node.sort_order,
                        node.start_page,
                        node.end_page,
                    ),
                )
            conn.execute(
                "UPDATE textbooks SET toc_status = ? WHERE id = ?",
                (next_toc_status, textbook_id),
            )

        return self.list_units(textbook_id)

    def extract_from_bookmarks(self, textbook_id: str) -> list[TocNode]:
        """读取 PDF 原生 Outline 书签，切出最多两级（unit -> lesson）及起止物理页码并落库。"""
        textbook = fetch_textbook_record(self._db, textbook_id)
        pdf_path = resolve_textbook_pdf_path(textbook)

        with pymupdf.open(str(pdf_path)) as doc:
            page_count = int(doc.page_count)
            raw_toc = doc.get_toc(simple=True)

        valid_entries: list[tuple[int, str, int]] = []
        for entry in raw_toc:
            if len(entry) < 3:
                continue
            raw_lvl, raw_title, raw_page = entry[0], entry[1], entry[2]
            clean_title = str(raw_title or "").strip()
            if not clean_title:
                continue
            if not isinstance(raw_page, int) or raw_page < 1 or raw_page > page_count:
                continue
            valid_entries.append((int(raw_lvl), clean_title, int(raw_page)))

        if not valid_entries:
            return []

        min_lvl = min(item[0] for item in valid_entries)
        lesson_lvl = min_lvl + 1

        # 组装最多两级的中间树结构：[dict(level, title, start_page, children=[...])]
        top_items: list[dict[str, Any]] = []
        current_unit: dict[str, Any] | None = None
        for lvl, title, start_page in valid_entries:
            if lvl == min_lvl:
                unit_entry: dict[str, Any] = {
                    "level": "unit",
                    "title": title,
                    "start_page": start_page,
                    "children": [],
                }
                top_items.append(unit_entry)
                current_unit = unit_entry
            elif lvl == lesson_lvl:
                lesson_entry = {
                    "level": "lesson",
                    "title": title,
                    "start_page": start_page,
                }
                if current_unit is not None:
                    current_unit["children"].append(lesson_entry)
                else:
                    # 兼容首个单元之前出现的孤立二级书签
                    top_items.append(
                        {
                            "level": "lesson",
                            "title": title,
                            "start_page": start_page,
                            "children": [],
                        }
                    )

        if not top_items:
            return []

        nodes_to_save: list[TocNode] = []
        sort_idx = 0
        total_tops = len(top_items)

        for i, top in enumerate(top_items):
            top_start = int(top["start_page"])
            if i + 1 < total_tops:
                next_top_start = int(top_items[i + 1]["start_page"])
                top_end = min(page_count, max(top_start, next_top_start - 1))
            else:
                top_end = page_count

            top_id = uuid.uuid4().hex
            top_level: TocLevel = top["level"]
            nodes_to_save.append(
                TocNode(
                    id=top_id,
                    parent_id=None,
                    level=top_level,
                    title=top["title"],
                    sort_order=sort_idx,
                    start_page=top_start,
                    end_page=top_end,
                )
            )
            sort_idx += 1

            children: list[dict[str, Any]] = top["children"]
            total_children = len(children)
            for j, child in enumerate(children):
                child_start = int(child["start_page"])
                if j + 1 < total_children:
                    next_child_start = int(children[j + 1]["start_page"])
                    raw_child_end = max(child_start, next_child_start - 1)
                else:
                    raw_child_end = top_end

                upper_bound = top_end if child_start <= top_end else page_count
                child_end = min(upper_bound, max(child_start, raw_child_end))

                nodes_to_save.append(
                    TocNode(
                        id=uuid.uuid4().hex,
                        parent_id=top_id,
                        level="lesson",
                        title=child["title"],
                        sort_order=sort_idx,
                        start_page=child_start,
                        end_page=child_end,
                    )
                )
                sort_idx += 1

        saved_rows = self.save_units(textbook_id, nodes_to_save)
        return [TocNode.model_validate(row) for row in saved_rows]

    def render_toc_candidates(
        self,
        textbook_id: str,
        *,
        dpi: int | None = None,
    ) -> list[dict[str, Any]]:
        """仅渲染教材前 min(toc_scan_pages, page_count) 页 PNG 缩略图供目录页初筛与偏移标定。"""
        settings = self._config_loader.load()
        toc_scan_pages = require_toc_scan_pages(settings)
        effective_dpi = dpi if dpi is not None else require_render_dpi(settings)
        if effective_dpi < 1:
            raise ValueError(f"渲染 DPI 必须大于等于 1，当前为: {effective_dpi}")

        textbook = fetch_textbook_record(self._db, textbook_id)
        pdf_path = resolve_textbook_pdf_path(textbook)

        candidates: list[dict[str, Any]] = []
        with pymupdf.open(str(pdf_path)) as doc:
            scan_limit = min(toc_scan_pages, int(doc.page_count))
            for page_idx in range(scan_limit):
                page = doc.load_page(page_idx)
                pixmap = page.get_pixmap(dpi=effective_dpi, alpha=False)
                png_bytes = pixmap.tobytes("png")
                candidates.append(
                    {
                        "page_no": page_idx + 1,
                        "width": int(pixmap.width),
                        "height": int(pixmap.height),
                        "image_base64": base64.b64encode(png_bytes).decode("ascii"),
                    }
                )
        return candidates

    async def extract_from_toc_pages(
        self,
        textbook_id: str,
        page_nos: list[int],
        page_offset: int = 0,
    ) -> list[TocNode]:
        """渲染用户选中的目录页交由 VLM 提取目录 JSON，叠加 page_offset 换算物理页码，强校验后落库。"""
        if isinstance(page_offset, bool) or not isinstance(page_offset, int):
            raise ValueError(f"page_offset 必须为整数，当前为: {page_offset!r}")
        if not page_nos:
            raise ValueError("请至少指定 1 个目录页码")

        settings = self._config_loader.load()
        render_dpi = require_render_dpi(settings)

        textbook = fetch_textbook_record(self._db, textbook_id)
        pdf_path = resolve_textbook_pdf_path(textbook)

        with pymupdf.open(str(pdf_path)) as doc:
            page_count = int(doc.page_count)
            unique_page_nos: list[int] = []
            seen_pages: set[int] = set()
            for raw_pno in page_nos:
                if isinstance(raw_pno, bool) or not isinstance(raw_pno, int):
                    raise ValueError(f"目录页码必须为整数: {raw_pno!r}")
                if raw_pno < 1 or raw_pno > page_count:
                    raise ValueError(
                        f"指定的目录页码 {raw_pno} 超出教材有效范围（1..{page_count}）"
                    )
                if raw_pno not in seen_pages:
                    seen_pages.add(raw_pno)
                    unique_page_nos.append(raw_pno)

            # 强制按页码升序遍历，防止乱序传入（如 [3, 2]）导致跨页续接课节错挂到后续单元
            unique_page_nos.sort()

            rendered_pages: list[tuple[int, bytes]] = []
            for pno in unique_page_nos:
                pixmap = doc.load_page(pno - 1).get_pixmap(dpi=render_dpi, alpha=False)
                rendered_pages.append((pno, pixmap.tobytes("png")))

        # 逐页调用 vision_extract 并聚合跨页目录树
        tree_items: list[dict[str, Any]] = []
        last_unit: dict[str, Any] | None = None

        for pno, png_bytes in rendered_pages:
            prompt = _build_toc_vlm_prompt(
                pno,
                str(last_unit["title"]) if last_unit is not None else None,
            )
            response = await self._llm_router.vision_extract(png_bytes, "image/png", prompt)
            parsed_json = parse_structured_json(response.content)
            raw_entries = _extract_raw_toc_entries(parsed_json)

            for item in raw_entries:
                title = str(item.get("title") or item.get("name") or "").strip()
                if not title:
                    continue

                raw_level = str(item.get("level") or "unit").strip().lower()
                phys_start, phys_end = _parse_entry_physical_pages(item, title, page_offset)

                if raw_level == "lesson":
                    lesson_item = {
                        "title": title,
                        "start_page": phys_start,
                        "end_page": phys_end,
                    }
                    if last_unit is not None:
                        last_unit["children"].append(lesson_item)
                    else:
                        tree_items.append(
                            {
                                "level": "lesson",
                                "title": title,
                                "start_page": phys_start,
                                "end_page": phys_end,
                                "children": [],
                            }
                        )
                    continue

                unit_item: dict[str, Any] = {
                    "level": "unit",
                    "title": title,
                    "start_page": phys_start,
                    "end_page": phys_end,
                    "children": [],
                }
                for child_key in _CHILD_LIST_KEYS:
                    raw_children = item.get(child_key)
                    if not isinstance(raw_children, list):
                        continue
                    for child in raw_children:
                        if not isinstance(child, dict):
                            continue
                        child_title = str(child.get("title") or child.get("name") or "").strip()
                        if not child_title:
                            continue
                        c_phys_start, c_phys_end = _parse_entry_physical_pages(
                            child, child_title, page_offset
                        )
                        unit_item["children"].append(
                            {
                                "title": child_title,
                                "start_page": c_phys_start,
                                "end_page": c_phys_end,
                            }
                        )
                    break

                tree_items.append(unit_item)
                last_unit = unit_item

        if not tree_items:
            raise ValueError("未能从指定目录页中识别出有效的目录条目，请调整目录页选择后重试")

        # 补全未显式提供 end_page 的节点，同时严禁夹断越界页码（交由 save_units 统一拒绝）
        nodes_to_save: list[TocNode] = []
        sort_idx = 0
        total_tops = len(tree_items)

        for i, top in enumerate(tree_items):
            top_start = int(top["start_page"])
            if top["end_page"] is not None:
                top_end = int(top["end_page"])
            elif i + 1 < total_tops:
                top_end = max(top_start, int(tree_items[i + 1]["start_page"]) - 1)
            else:
                top_end = max(top_start, page_count)

            top_id = uuid.uuid4().hex
            top_level: TocLevel = "lesson" if top["level"] == "lesson" else "unit"
            nodes_to_save.append(
                TocNode(
                    id=top_id,
                    parent_id=None,
                    level=top_level,
                    title=str(top["title"]),
                    sort_order=sort_idx,
                    start_page=top_start,
                    end_page=top_end,
                )
            )
            sort_idx += 1

            children = top["children"]
            total_children = len(children)
            for j, child in enumerate(children):
                child_start = int(child["start_page"])
                if child["end_page"] is not None:
                    child_end = int(child["end_page"])
                else:
                    if j + 1 < total_children:
                        raw_child_end = max(child_start, int(children[j + 1]["start_page"]) - 1)
                    else:
                        raw_child_end = max(child_start, top_end)
                    # 当且仅当起始页已在父单元区间内且由系统自动推断结束页时，收敛至不超过父单元边界；
                    # 若起始页本身已越界则保留原值交由 save_units() 统一校验拒绝
                    if child_start <= top_end:
                        child_end = min(top_end, raw_child_end)
                    else:
                        child_end = child_start

                nodes_to_save.append(
                    TocNode(
                        id=uuid.uuid4().hex,
                        parent_id=top_id,
                        level="lesson",
                        title=str(child["title"]),
                        sort_order=sort_idx,
                        start_page=child_start,
                        end_page=child_end,
                    )
                )
                sort_idx += 1

        saved_rows = self.save_units(textbook_id, nodes_to_save)
        return [TocNode.model_validate(row) for row in saved_rows]
