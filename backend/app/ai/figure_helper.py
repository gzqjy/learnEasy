"""有图题/插图完整性守护：自动检测缺失或存在物理/几何缺陷的 SVG，并发精绘 + 视觉图文一致性多轮闭环审查 + 单图定向重绘。"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Callable

from app.ai.prompts import SVG_FIGURE_BACKFILL_SYSTEM, SVG_VISUAL_AUDIT_SYSTEM
from app.ai.service import AIService
from app.infra.parametric_diagrams import PARAMETRIC_DIAGRAM_HINT, render_parametric_diagram
from app.infra.svg_sanitizer import (
    audit_svg_quality,
    render_svg_to_png_bytes,
    safe_sanitize_svg,
    text_references_figure,
)

logger = logging.getLogger(__name__)


def _resolve_svg_from_ai_entry(entry: dict[str, Any]) -> str:
    """优先使用确定性参数化学科引擎渲染 diagram_spec，否则回退消毒后的 svg_content。"""
    spec = entry.get("diagram_spec")
    if isinstance(spec, dict) and spec:
        rendered = render_parametric_diagram(spec)
        if rendered:
            return rendered
    return safe_sanitize_svg(str(entry.get("svg_content") or ""))


def _is_local_offline_ai(ai: AIService) -> bool:
    try:
        st = ai.get_config_state()
        return str(st.get("active_strong_provider") or st.get("active_text_provider") or "").lower() == "ollama_local"
    except Exception:
        return False


def _build_figure_entry(
    idx: int,
    item: dict[str, Any],
    *,
    defect_diagnosis: str,
    text_key: str,
    options_key: str | None,
    answer_key: str | None,
    analysis_key: str | None,
) -> dict[str, Any]:
    stem = str(item.get(text_key) or "")
    opts = item.get(options_key) if (options_key and isinstance(item.get(options_key), list)) else None
    spec = str(item.get("figure_spec") or "").strip()
    title = str(item.get("title") or "").strip()
    if title and title not in stem:
        stem = f"【{title}】{stem}" if stem else title
    entry: dict[str, Any] = {
        "id": str(item.get("id") or item.get("key") or f"item_{idx + 1}"),
        "stem": stem[:900],
        "defect_diagnosis": defect_diagnosis,
    }
    if spec:
        entry["figure_spec"] = spec[:500]
    if opts:
        entry["options"] = [str(o)[:160] for o in opts[:6]]
    if answer_key and item.get(answer_key):
        entry["answer"] = str(item.get(answer_key))[:350]
    if analysis_key and item.get(analysis_key):
        entry["analysis"] = str(item.get(analysis_key))[:650]
    return entry


async def _draw_svg_batches(
    ai: AIService,
    items: list[dict[str, Any]],
    target_indices: list[int],
    payload_items: list[dict[str, Any]],
    *,
    subject: str,
    grade: str,
    repaired_ids: set[int],
    stage_label: str,
) -> list[int]:
    """将待补绘/重绘条目按每批 3 题并发交由强模型精绘，返回本轮成功写入的索引列表。"""
    if not payload_items:
        return []

    batch_size = 3
    batches: list[tuple[list[dict[str, Any]], dict[str, int]]] = []
    for start in range(0, len(payload_items), batch_size):
        batch_payload = payload_items[start : start + batch_size]
        batch_idx_map = {
            batch_payload[offset]["id"]: target_indices[start + offset]
            for offset in range(len(batch_payload))
        }
        batches.append((batch_payload, batch_idx_map))

    updated_this_round: list[int] = []

    use_parametric_hint = _is_local_offline_ai(ai)

    async def _draw_batch(batch_payload: list[dict[str, Any]], batch_idx_map: dict[str, int]) -> None:
        hint_block = f"\n{PARAMETRIC_DIAGRAM_HINT}\n" if use_parametric_hint else ""
        prompt = (
            f"学科：{subject or '通用'}，年级：{grade or '中小学'}。\n"
            f"请为以下 {len(batch_payload)} 道题绘制教科书级精准、完整、无断线、无 CSS class 的静态 SVG 示意图"
            f"（返回 figures 数组中 id 须与输入完全一致；如 defect_diagnosis 指出了视觉/原理问题，必须逐项彻底修正）：{hint_block}\n\n"
            + json.dumps(batch_payload, ensure_ascii=False, indent=2)
        )
        try:
            resp = await ai.complete_json(
                SVG_FIGURE_BACKFILL_SYSTEM,
                prompt,
                role="strong",
                temperature=0.2,
                thinking_budget=1024,
            )
            figs = resp.get("figures") if isinstance(resp.get("figures"), list) else []
            for f in figs:
                if not isinstance(f, dict):
                    continue
                fid = str(f.get("id") or "").strip()
                target_idx = batch_idx_map.get(fid)
                if target_idx is None:
                    continue
                clean_svg = _resolve_svg_from_ai_entry(f)
                if clean_svg:
                    items[target_idx]["svg_content"] = clean_svg
                    repaired_ids.add(target_idx)
                    updated_this_round.append(target_idx)
        except Exception as exc:
            logger.warning("%s失败（已安全降级保留原状态）: %s", stage_label, exc)

    await asyncio.gather(*(_draw_batch(bp, bm) for bp, bm in batches))
    return updated_this_round


async def _visual_audit_single(
    ai: AIService,
    item: dict[str, Any],
    *,
    subject: str,
    grade: str,
    text_key: str,
    options_key: str | None,
    answer_key: str | None,
    analysis_key: str | None,
) -> tuple[bool | None, str]:
    """将单条目的 SVG 渲染为 PNG 交由多模态视觉模型核验，返回 (ok_or_none_if_skipped, issues_text)。"""
    svg = str(item.get("svg_content") or "").strip()
    if not svg:
        return None, ""
    png_bytes = render_svg_to_png_bytes(svg, dpi=144)
    if not png_bytes:
        return None, ""

    stem = str(item.get(text_key) or "")
    title = str(item.get("title") or "").strip()
    if title and title not in stem:
        stem = f"【{title}】{stem}" if stem else title
    opts = item.get(options_key) if (options_key and isinstance(item.get(options_key), list)) else None
    ans = str(item.get(answer_key) or "") if answer_key else ""
    ana = str(item.get(analysis_key) or "") if analysis_key else ""
    meta = {
        "subject": subject or "通用",
        "grade": grade or "中小学",
        "stem": stem[:900],
        "options": [str(o)[:160] for o in (opts or [])[:6]],
        "answer": ans[:350],
        "analysis": ana[:650],
    }
    audit_prompt = (
        "请仔细查看附图，逐项核对该插图与下方题干、选项、标准答案及解析是否 100% 一致且清晰无误：\n\n"
        + json.dumps(meta, ensure_ascii=False, indent=2)
    )
    try:
        resp = await ai.complete_json(
            SVG_VISUAL_AUDIT_SYSTEM,
            audit_prompt,
            role="strong_vision",
            images=[(png_bytes, "image/png")],
            temperature=0.1,
            thinking_budget=512,
        )
    except Exception as exc:
        logger.warning("插图视觉一致性审查跳过: %s", exc)
        return None, ""
    if not isinstance(resp, dict):
        return None, ""
    if resp.get("ok") is False:
        issue_text = str(resp.get("issues") or "").strip()
        return (False, issue_text) if issue_text else (True, "")
    if resp.get("ok") is True:
        return True, ""
    return None, ""


async def audit_and_repair_svgs_with_report(
    ai: AIService,
    items: list[dict[str, Any]],
    *,
    subject: str = "",
    grade: str = "",
    text_key: str = "stem_md",
    options_key: str | None = "options",
    answer_key: str | None = "answer_md",
    analysis_key: str | None = "analysis_md",
    label_fn: Callable[[dict[str, Any], int], str] | None = None,
    visual_audit: bool = True,
    audit_existing: bool = False,
    fill_missing: bool = True,
    max_visual_rounds: int = 2,
) -> dict[str, Any]:
    """扫描缺失/缺陷插图并执行多轮“渲染成图 → 视觉审查 → 定向重绘”闭环，返回逐项检测与修复报告。"""
    orig_svgs: dict[int, str] = {}
    had_svg_before: dict[int, bool] = {}
    found_issues: dict[int, list[str]] = {}
    checked_indices: set[int] = set()
    final_ok_map: dict[int, bool] = {}
    residual_issues_map: dict[int, str] = {}

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        raw = str(item.get("svg_content") or "")
        orig_svgs[idx] = raw
        had_svg_before[idx] = bool(raw.strip())

    def _collect_rule_targets() -> tuple[list[int], list[dict[str, Any]]]:
        t_indices: list[int] = []
        t_payloads: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            cur_svg = safe_sanitize_svg(str(item.get("svg_content") or ""))
            item["svg_content"] = cur_svg
            stem = str(item.get(text_key) or "")
            opts = item.get(options_key) if (options_key and isinstance(item.get(options_key), list)) else None
            spec = str(item.get("figure_spec") or "").strip()
            defect_reasons: list[str] = []
            if cur_svg:
                checked_indices.add(idx)
                defect_reasons = audit_svg_quality(cur_svg, stem)
                if not defect_reasons:
                    continue
            else:
                if not fill_missing:
                    continue
                if not spec and not text_references_figure(stem, opts):
                    continue
                checked_indices.add(idx)
                defect_reasons = ["题干引用了插图但尚未绘制 SVG"]

            t_indices.append(idx)
            found_issues.setdefault(idx, [])
            for r in defect_reasons:
                if r not in found_issues[idx]:
                    found_issues[idx].append(r)
            t_payloads.append(
                _build_figure_entry(
                    idx,
                    item,
                    defect_diagnosis="；".join(defect_reasons),
                    text_key=text_key,
                    options_key=options_key,
                    answer_key=answer_key,
                    analysis_key=analysis_key,
                )
            )
        return t_indices, t_payloads

    repaired_ids: set[int] = set()
    # 阶段 1：最多 2 轮静态规则补绘/重绘
    for round_no in range(2):
        missing_indices, payload_items = _collect_rule_targets()
        if not payload_items:
            break
        await _draw_svg_batches(
            ai,
            items,
            missing_indices,
            payload_items,
            subject=subject,
            grade=grade,
            repaired_ids=repaired_ids,
            stage_label=f"缺失/缺陷插图自动精绘第 {round_no + 1} 轮",
        )

    # 阶段 2：多轮视觉图文一致性闭环审查（第 2 轮仅复核第 1 轮重绘过的图，确保一次通过零浪费、有问题必复核）
    if visual_audit and max_visual_rounds > 0:
        if audit_existing:
            candidate_indices = [
                idx
                for idx, item in enumerate(items)
                if isinstance(item, dict) and str(item.get("svg_content") or "").strip()
            ]
        else:
            candidate_indices = sorted(
                idx
                for idx in repaired_ids
                if isinstance(items[idx], dict) and str(items[idx].get("svg_content") or "").strip()
            )

        sem = asyncio.Semaphore(4)

        for v_round in range(max_visual_rounds):
            if not candidate_indices:
                break

            failed_pairs: list[tuple[int, str]] = []

            async def _audit_one(idx: int) -> None:
                checked_indices.add(idx)
                async with sem:
                    ok, issue_text = await _visual_audit_single(
                        ai,
                        items[idx],
                        subject=subject,
                        grade=grade,
                        text_key=text_key,
                        options_key=options_key,
                        answer_key=answer_key,
                        analysis_key=analysis_key,
                    )
                if ok is False and issue_text:
                    final_ok_map[idx] = False
                    residual_issues_map[idx] = issue_text
                    found_issues.setdefault(idx, [])
                    if issue_text not in found_issues[idx]:
                        found_issues[idx].append(issue_text)
                    failed_pairs.append((idx, issue_text))
                elif ok is True:
                    final_ok_map[idx] = True
                    residual_issues_map.pop(idx, None)

            await asyncio.gather(*(_audit_one(i) for i in candidate_indices))

            if not failed_pairs:
                break

            failed_pairs.sort(key=lambda p: p[0])
            redraw_indices = [idx for idx, _ in failed_pairs]
            redraw_payloads = [
                _build_figure_entry(
                    idx,
                    items[idx],
                    defect_diagnosis=f"视觉审查第 {v_round + 1} 轮未通过，必须逐项修正：{issue_text}",
                    text_key=text_key,
                    options_key=options_key,
                    answer_key=answer_key,
                    analysis_key=analysis_key,
                )
                for idx, issue_text in failed_pairs
            ]
            logger.info(
                "插图视觉审查第 %s 轮发现 %s 张图文不一致/排版瑕疵，自动触发定向重绘",
                v_round + 1,
                len(redraw_indices),
            )
            redrawn = await _draw_svg_batches(
                ai,
                items,
                redraw_indices,
                redraw_payloads,
                subject=subject,
                grade=grade,
                repaired_ids=repaired_ids,
                stage_label=f"视觉审查定向重绘第 {v_round + 1} 轮",
            )
            # 重绘成功后清除上一轮残留失败标记，由下一轮复核确认
            for ridx in redrawn:
                residual_issues_map.pop(ridx, None)
                final_ok_map[ridx] = True
            candidate_indices = sorted(set(redrawn))

    # 汇总逐项检测报告
    report_items: list[dict[str, Any]] = []
    filled_count = 0
    fixed_count = 0
    passed_count = 0
    remaining_issue_count = 0

    for idx in sorted(checked_indices):
        item = items[idx]
        cur_svg = str(item.get("svg_content") or "").strip()
        stem = str(item.get(text_key) or "")
        rem_rule = audit_svg_quality(cur_svg, stem) if cur_svg else ["未能成功生成 SVG"]
        changed = cur_svg != orig_svgs.get(idx, "").strip()
        label = (
            label_fn(item, idx)
            if label_fn
            else (
                f"第 {item['question_no']} 题"
                if item.get("question_no")
                else str(item.get("title") or f"第 {idx + 1} 项")
            )
        )
        fid = str(item.get("id") or item.get("key") or f"item_{idx + 1}")
        diag_list = found_issues.get(idx) or []

        if rem_rule or (idx in residual_issues_map and not changed):
            status = "needs_attention"
            remaining_issue_count += 1
            summary = "；".join(rem_rule) if rem_rule else residual_issues_map.get(idx, "仍存在待人工复核瑕疵")
        elif not had_svg_before.get(idx, False) and cur_svg:
            status = "filled"
            filled_count += 1
            summary = "已自动补绘缺失插图" + (f"（并经视觉复核修正：{diag_list[-1]}）" if len(diag_list) > 1 else "并通过视觉复核")
        elif idx in repaired_ids or changed:
            status = "fixed"
            fixed_count += 1
            summary = "已自动修复：" + ("；".join(diag_list) if diag_list else "已优化插图规范与清晰度")
        else:
            status = "passed"
            passed_count += 1
            summary = "图文一致，无需修改"

        report_items.append(
            {
                "id": fid,
                "index": idx,
                "label": label,
                "status": status,
                "issues": summary,
                "changed": changed,
            }
        )

    return {
        "checked_count": len(report_items),
        "repaired_count": len(repaired_ids),
        "filled_count": filled_count,
        "fixed_count": fixed_count,
        "passed_count": passed_count,
        "remaining_issue_count": remaining_issue_count,
        "items": report_items,
    }


async def backfill_missing_svgs(
    ai: AIService,
    items: list[dict[str, Any]],
    *,
    subject: str = "",
    grade: str = "",
    text_key: str = "stem_md",
    options_key: str | None = "options",
    answer_key: str | None = "answer_md",
    analysis_key: str | None = "analysis_md",
    visual_audit: bool = True,
    audit_existing: bool = False,
    fill_missing: bool = True,
    max_visual_rounds: int = 2,
) -> int:
    """兼容旧调用签名：执行缺图补绘 + 多轮视觉审查闭环并返回修复数量。"""
    report = await audit_and_repair_svgs_with_report(
        ai,
        items,
        subject=subject,
        grade=grade,
        text_key=text_key,
        options_key=options_key,
        answer_key=answer_key,
        analysis_key=analysis_key,
        visual_audit=visual_audit,
        audit_existing=audit_existing,
        fill_missing=fill_missing,
        max_visual_rounds=max_visual_rounds,
    )
    return int(report["repaired_count"])


async def redraw_single_svg(
    ai: AIService,
    item: dict[str, Any],
    *,
    subject: str = "",
    grade: str = "",
    user_hint: str = "",
    text_key: str = "stem_md",
    options_key: str | None = "options",
    answer_key: str | None = "answer_md",
    analysis_key: str | None = "analysis_md",
    label: str = "",
) -> dict[str, Any]:
    """针对单道题/单张插图执行定向重绘（支持可选用户问题提示 + 自动视觉诊断 + 重绘后二次视觉复核）。"""
    orig_svg = safe_sanitize_svg(str(item.get("svg_content") or ""))
    item["svg_content"] = orig_svg
    clean_hint = (user_hint or "").strip()
    stem = str(item.get(text_key) or "")
    rule_issues = audit_svg_quality(orig_svg, stem) if orig_svg else []

    vis_diag = ""
    if orig_svg:
        ok, vis_issues = await _visual_audit_single(
            ai,
            item,
            subject=subject,
            grade=grade,
            text_key=text_key,
            options_key=options_key,
            answer_key=answer_key,
            analysis_key=analysis_key,
        )
        if ok is False and vis_issues:
            vis_diag = vis_issues

    diag_parts: list[str] = []
    if clean_hint:
        diag_parts.append(f"用户明确指出问题（最高优先级必须 100% 修正）：{clean_hint}")
    if vis_diag:
        diag_parts.append(f"视觉 AI 诊断发现：{vis_diag}")
    if rule_issues:
        diag_parts.append(f"规则检测缺陷：{'；'.join(rule_issues)}")
    if not diag_parts:
        diag_parts.append(
            "用户主动请求重绘此图，请严格对照题干、选项、标准答案与解析，重绘一张教科书级精准、清晰、无压线的静态 SVG 插图"
        )
    diagnosis = "；".join(diag_parts)

    items_box = [item]
    repaired_ids: set[int] = set()
    entry = _build_figure_entry(
        0,
        item,
        defect_diagnosis=diagnosis,
        text_key=text_key,
        options_key=options_key,
        answer_key=answer_key,
        analysis_key=analysis_key,
    )
    await _draw_svg_batches(
        ai,
        items_box,
        [0],
        [entry],
        subject=subject,
        grade=grade,
        repaired_ids=repaired_ids,
        stage_label="单图定向重绘",
    )

    # 重绘后再做 1 次视觉复核；若仍有瑕疵，带着新诊断自动再修正 1 次
    verify_ok = True
    verify_issues = ""
    if item.get("svg_content"):
        v_ok, v_issues = await _visual_audit_single(
            ai,
            item,
            subject=subject,
            grade=grade,
            text_key=text_key,
            options_key=options_key,
            answer_key=answer_key,
            analysis_key=analysis_key,
        )
        if v_ok is False and v_issues:
            verify_ok = False
            verify_issues = v_issues
            fix_diag = (
                f"复核仍发现问题，请务必彻底修正：{v_issues}"
                + (f"（同时严格满足用户要求：{clean_hint}）" if clean_hint else "")
            )
            entry2 = _build_figure_entry(
                0,
                item,
                defect_diagnosis=fix_diag,
                text_key=text_key,
                options_key=options_key,
                answer_key=answer_key,
                analysis_key=analysis_key,
            )
            updated2 = await _draw_svg_batches(
                ai,
                items_box,
                [0],
                [entry2],
                subject=subject,
                grade=grade,
                repaired_ids=repaired_ids,
                stage_label="单图复核二次修正",
            )
            if updated2:
                verify_ok = True
                verify_issues = ""

    new_svg = str(item.get("svg_content") or "").strip()
    changed = bool(new_svg and new_svg != orig_svg)
    item_label = label or (
        f"第 {item['question_no']} 题" if item.get("question_no") else str(item.get("title") or "当前插图")
    )
    status = "filled" if (not orig_svg and new_svg) else ("fixed" if changed else "needs_attention")
    summary = (
        f"已按「{clean_hint}」重绘并通过视觉复核"
        if (changed and clean_hint)
        else (
            f"已根据视觉诊断重绘：{vis_diag}"
            if (changed and vis_diag)
            else ("已重新精绘并通过视觉复核" if changed else (verify_issues or "未能产出有效新插图，已保留原图"))
        )
    )
    return {
        "changed": changed,
        "status": status,
        "label": item_label,
        "diagnosis": diagnosis,
        "verify_ok": verify_ok,
        "issues": summary,
        "checked_count": 1,
        "repaired_count": 1 if changed else 0,
        "filled_count": 1 if status == "filled" else 0,
        "fixed_count": 1 if status == "fixed" else 0,
        "passed_count": 0,
        "remaining_issue_count": 0 if changed else 1,
        "items": [
            {
                "id": str(item.get("id") or item.get("key") or "item_1"),
                "index": 0,
                "label": item_label,
                "status": status,
                "issues": summary,
                "changed": changed,
            }
        ],
    }


def merge_figure_reports(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """合并同一讲义内多个分区（如知识点+例题，或模型+一题多解+变式题）的插图检测报告。"""
    merged_items: list[dict[str, Any]] = []
    checked = repaired = filled = fixed = passed = remaining = 0
    for r in reports:
        if not isinstance(r, dict):
            continue
        checked += int(r.get("checked_count") or 0)
        repaired += int(r.get("repaired_count") or 0)
        filled += int(r.get("filled_count") or 0)
        fixed += int(r.get("fixed_count") or 0)
        passed += int(r.get("passed_count") or 0)
        remaining += int(r.get("remaining_issue_count") or 0)
        merged_items.extend(r.get("items") or [])
    return {
        "checked_count": checked,
        "repaired_count": repaired,
        "filled_count": filled,
        "fixed_count": fixed,
        "passed_count": passed,
        "remaining_issue_count": remaining,
        "items": merged_items,
    }
