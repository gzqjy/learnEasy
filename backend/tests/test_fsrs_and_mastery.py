"""FSRS 动态间隔重复、变式题防背答案门禁与知识点 0-100% 掌握度聚合算法单元测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.services.fsrs import (
    FSRSState,
    compute_knowledge_point_mastery,
    compute_retrievability,
    update_fsrs_schedule,
)


def test_retrievability_decays_monotonically() -> None:
    r0 = compute_retrievability(0.0, 5.0)
    r5 = compute_retrievability(5.0, 5.0)
    r30 = compute_retrievability(30.0, 5.0)
    assert r0 == 1.0
    assert 0.0 < r30 < r5 < r0


def test_fsrs_lapse_shortens_interval_and_increases_difficulty() -> None:
    now = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    cur = FSRSState(
        state="review",
        stability=10.0,
        difficulty=5.0,
        reps=2,
        lapses=0,
        last_review_at=now - timedelta(days=5),
        next_review_at=now,
    )
    res = update_fsrs_schedule(cur, rating=1, review_mode="original", now=now)
    assert res.state == "learning"
    assert res.lapses == 1
    assert res.stability < cur.stability
    assert res.difficulty > cur.difficulty
    assert res.interval_days == 0.5
    assert res.requires_variant_check is False


def test_fsrs_enters_variant_check_then_promotes_to_mastered() -> None:
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    cur = FSRSState(
        state="new",
        stability=1.0,
        difficulty=5.5,
        reps=0,
        lapses=0,
        last_review_at=None,
        next_review_at=t0,
    )

    # 第 1 次顺利做对原题 -> 进入 review
    r1 = update_fsrs_schedule(cur, rating=3, review_mode="original", now=t0)
    assert r1.state == "review"
    assert r1.reps == 1
    assert r1.requires_variant_check is False

    # 第 2 次顺利做对原题 -> 触发 AI 变式题防背答案门禁 variant_check
    s2 = FSRSState(
        state=r1.state,
        stability=r1.stability,
        difficulty=r1.difficulty,
        reps=r1.reps,
        lapses=r1.lapses,
        last_review_at=t0,
        next_review_at=r1.next_review_at,
    )
    r2 = update_fsrs_schedule(s2, rating=3, review_mode="original", now=t0 + timedelta(days=3))
    assert r2.state == "variant_check"
    assert r2.requires_variant_check is True
    assert r2.interval_days == 0.0

    # 通过同类变式题验证 -> 正式晋升 mastered，稳定性拉长至 >= 14 天
    s3 = FSRSState(
        state=r2.state,
        stability=r2.stability,
        difficulty=r2.difficulty,
        reps=r2.reps,
        lapses=r2.lapses,
        last_review_at=t0 + timedelta(days=3),
        next_review_at=r2.next_review_at,
    )
    r3 = update_fsrs_schedule(s3, rating=3, review_mode="variant", now=t0 + timedelta(days=3, minutes=5))
    assert r3.state == "mastered"
    assert r3.stability >= 14.0
    assert r3.interval_days >= 14.0


def test_knowledge_point_mastery_aggregation_tracks_progress() -> None:
    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    weak_rows = [
        {"state": "new", "fsrs_stability": 1.0, "fsrs_lapses": 1, "created_at": "2026-12-05 10:00:00"},
        {"state": "learning", "fsrs_stability": 0.5, "fsrs_lapses": 2, "created_at": "2026-12-05 10:00:00"},
    ]
    strong_rows = [
        {"state": "mastered", "fsrs_stability": 20.0, "fsrs_lapses": 0, "last_review_at": "2026-12-05 11:00:00"},
        {"state": "mastered", "fsrs_stability": 18.0, "fsrs_lapses": 0, "last_review_at": "2026-12-05 11:00:00"},
    ]
    weak_stats = compute_knowledge_point_mastery(weak_rows, [], now=now)
    strong_stats = compute_knowledge_point_mastery(strong_rows, [{"is_correct": 1}, {"is_correct": 1}], now=now)

    assert weak_stats["mastery_score"] < 40.0
    assert strong_stats["mastery_score"] > 90.0
    assert strong_stats["variant_pass_rate"] == 1.0
