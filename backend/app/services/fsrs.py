"""LearnEasy v2 错题掌握算法：FSRS 动态遗忘曲线调度 + 变式题防“背答案”验证 + 知识点 0-100% 掌握度聚合。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

MistakeState = Literal["new", "learning", "review", "variant_check", "mastered"]
ReviewMode = Literal["original", "variant"]


@dataclass(slots=True)
class FSRSState:
    state: MistakeState
    stability: float
    difficulty: float
    reps: int
    lapses: int
    last_review_at: datetime | None
    next_review_at: datetime


@dataclass(slots=True)
class FSRSUpdateResult:
    state: MistakeState
    stability: float
    difficulty: float
    reps: int
    lapses: int
    retrievability: float
    interval_days: float
    next_review_at: datetime
    requires_variant_check: bool


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def format_iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def compute_retrievability(elapsed_days: float, stability: float) -> float:
    """FSRS 遗忘曲线保持率 R(t, S) = (1 + t / (9 * S))^-1，范围 (0, 1]。"""
    s = max(0.25, float(stability))
    t = max(0.0, float(elapsed_days))
    return 1.0 / (1.0 + t / (9.0 * s))


def update_fsrs_schedule(
    current: FSRSState,
    *,
    rating: int,
    review_mode: ReviewMode = "original",
    now: datetime | None = None,
) -> FSRSUpdateResult:
    """根据本次复习评分（1=忘记/做错, 2=模糊, 3=顺利做对, 4=非常轻松）与模式更新 FSRS 调度。

    核心机制：
    1. 做错（rating=1）立即触发遗忘衰减：稳定性骤降、难度上调、安排短期重练；
    2. 原题连续过关进入巩固阶段时，自动切入 `variant_check` 变式题门禁，防止“背原题答案”假掌握；
    3. 只有通过 AI 生成的同类变式题（review_mode='variant' 且 rating>=3），才大幅提升稳定性并晋升为 `mastered`。
    """
    r = max(1, min(4, int(rating)))
    ts = now or utc_now()
    elapsed_days = 0.0
    if current.last_review_at is not None:
        elapsed_days = max(0.0, (ts - current.last_review_at).total_seconds() / 86400.0)

    old_s = max(0.25, float(current.stability))
    old_d = max(1.0, min(10.0, float(current.difficulty)))
    retrievability = compute_retrievability(elapsed_days, old_s)

    # 难度动态更新（带轻微向中值 5.0 均值回归）
    new_d = old_d - 0.65 * (r - 3) + 0.05 * (5.0 - old_d)
    new_d = round(max(1.0, min(10.0, new_d)), 3)

    if r == 1:
        # 答错 / 忘记：立即缩短间隔、增加遗忘计数、退出变式门禁或已掌握态
        new_lapses = current.lapses + 1
        new_s = round(max(0.5, old_s * 0.35), 3)
        interval_days = 0.5  # 12 小时内需重练
        new_state: MistakeState = "learning"
        return FSRSUpdateResult(
            state=new_state,
            stability=new_s,
            difficulty=new_d,
            reps=current.reps,
            lapses=new_lapses,
            retrievability=round(retrievability, 4),
            interval_days=interval_days,
            next_review_at=ts + timedelta(hours=12),
            requires_variant_check=False,
        )

    new_reps = current.reps + 1
    if current.reps == 0:
        init_map = {2: 1.0, 3: 2.5, 4: 5.0}
        new_s = init_map[r]
    else:
        bonus_map = {2: 0.85, 3: 1.0, 4: 1.35}
        bonus = bonus_map[r]
        if review_mode == "variant":
            bonus *= 1.45
        # 即使提前复习也保证有效正向巩固增益
        effective_gap = max(0.18, 1.0 - retrievability)
        growth = 1.0 + math.exp(0.45) * (11.0 - new_d) * (old_s ** -0.15) * (math.exp(0.85 * effective_gap) - 1.0) * bonus
        new_s = max(old_s + 1.0, old_s * growth)

    new_s = round(min(180.0, new_s), 3)

    # 状态机与“变式题防背答案”门禁流转
    requires_variant = False
    if review_mode == "variant":
        if r >= 3:
            new_state = "mastered"
            new_s = round(max(new_s, 14.0), 3)
        else:
            # 变式题勉强模糊做对，继续保留在复习池巩固
            new_state = "review"
    else:
        if current.state == "mastered":
            new_state = "mastered"
        elif r >= 3 and (new_reps >= 2 or new_s >= 5.0):
            # 原题已掌握得很好，进入 AI 同类变式题验证门禁
            new_state = "variant_check"
            requires_variant = True
        elif new_reps == 1 and r == 2:
            new_state = "learning"
        else:
            new_state = "review"

    if requires_variant:
        # 变式题验证立即可做（无需等好几天）
        interval_days = 0.0
        next_at = ts
    else:
        # 目标 90% 记忆保持率对应间隔约等于 stability 天
        interval_days = round(max(1.0, min(90.0, new_s)), 2)
        next_at = ts + timedelta(days=interval_days)

    return FSRSUpdateResult(
        state=new_state,
        stability=new_s,
        difficulty=new_d,
        reps=new_reps,
        lapses=current.lapses,
        retrievability=round(retrievability, 4),
        interval_days=interval_days,
        next_review_at=next_at,
        requires_variant_check=requires_variant,
    )


def compute_knowledge_point_mastery(
    mistake_rows: list[dict[str, Any]],
    variant_reviews: list[dict[str, Any]],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """聚合同一知识点下全部错题的 FSRS 保持率与变式通过率，输出 0–100% 掌握度。"""
    ts = now or utc_now()
    total = len(mistake_rows)
    if total == 0:
        return {"mastery_score": 100.0, "mistake_count": 0, "mastered_count": 0, "variant_pass_rate": 1.0}

    state_base = {
        "new": 0.12,
        "learning": 0.25,
        "review": 0.50,
        "variant_check": 0.72,
        "mastered": 0.90,
    }
    state_gain = {
        "new": 0.05,
        "learning": 0.15,
        "review": 0.25,
        "variant_check": 0.13,
        "mastered": 0.10,
    }

    score_sum = 0.0
    mastered_count = 0
    total_lapses = 0
    for row in mistake_rows:
        st = str(row.get("state") or "new")
        if st == "mastered":
            mastered_count += 1
        last_dt = parse_iso_utc(row.get("last_review_at")) or parse_iso_utc(row.get("created_at"))
        elapsed = max(0.0, (ts - last_dt).total_seconds() / 86400.0) if last_dt else 0.0
        ret = compute_retrievability(elapsed, float(row.get("fsrs_stability") or 1.0))
        base = state_base.get(st, 0.12)
        gain = state_gain.get(st, 0.10)
        score_sum += (base + gain * ret) * 100.0
        total_lapses += int(row.get("fsrs_lapses") or 0)

    avg_score = score_sum / total

    # 变式题通过率加成（体现真实举一反三能力）
    if variant_reviews:
        passed = sum(1 for r in variant_reviews if int(r.get("is_correct") or 0) == 1)
        variant_pass_rate = passed / len(variant_reviews)
        avg_score += (variant_pass_rate - 0.5) * 14.0
    else:
        variant_pass_rate = 0.0

    # 反复遗忘惩罚（每次平均遗忘略降掌握度）
    avg_lapses = total_lapses / total
    avg_score -= min(18.0, avg_lapses * 4.5)

    final_score = round(max(5.0, min(100.0, avg_score)), 1)
    return {
        "mastery_score": final_score,
        "mistake_count": total,
        "mastered_count": mastered_count,
        "variant_pass_rate": round(variant_pass_rate, 3),
    }
