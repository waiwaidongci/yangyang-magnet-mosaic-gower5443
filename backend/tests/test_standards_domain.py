"""纯领域规则测试：最少双覆盖选样、距离尺度规划与签验时效追查。

这些用例不依赖 PostgreSQL/Redis，可在任意安装了项目依赖的环境运行。
"""
import itertools
import random
from datetime import datetime, timedelta, timezone

import pytest

from src.domain.standards import (
    REQUIRED_STANDARDS,
    PendingSpec,
    StandardSpec,
    ensure_utc,
    evaluate_sign,
    intact_at,
    minimum_multi_cover,
    plan_borrow_set,
)


def test_minimum_double_cover_matches_brute_force_oracle():
    rng = random.Random(20261205)
    for _ in range(200):
        p_count = rng.randint(1, 5)
        c_count = rng.randint(1, 7)
        required = rng.choice([1, 2, 2, 3])
        pending = [f"p{i}" for i in range(p_count)]
        candidates = [f"s{j:02d}" for j in range(c_count)]
        covers = {p: [c for c in candidates if rng.random() < 0.5] for p in pending}

        solution = minimum_multi_cover(pending, candidates, covers, required)
        feasible = all(len(covers[p]) >= required for p in pending)
        assert solution.feasible is feasible
        if not feasible:
            assert set(solution.unsatisfied) == {p for p in pending if len(covers[p]) < required}
            continue

        best = None
        for size in range(1, c_count + 1):
            for combo in itertools.combinations(candidates, size):
                if all(sum(c in covers[p] for c in combo) >= required for p in pending):
                    best = combo
                    break
            if best is not None:
                break
        assert solution.minimum_count == len(best)
        # 确定性的字典序最优解
        assert tuple(solution.selected) == tuple(sorted(best))
        for p in pending:
            assert len(solution.covering[p]) == sum(c in solution.selected for c in covers[p])


def test_known_minimum_is_the_shared_pair():
    covers = {"p1": ["a", "b", "c"], "p2": ["b", "c", "d"]}
    solution = minimum_multi_cover(["p1", "p2"], ["a", "b", "c", "d"], covers, 2)
    assert solution.feasible
    assert solution.selected == ("b", "c")
    assert solution.minimum_count == 2


def test_insufficient_coverers_blocks():
    solution = minimum_multi_cover(["p1"], ["a"], {"p1": ["a"]}, REQUIRED_STANDARDS)
    assert not solution.feasible
    assert solution.unsatisfied == ("p1",)
    assert solution.selected == ()


def test_empty_pending_needs_no_standards():
    solution = minimum_multi_cover([], ["a", "b"], {}, 2)
    assert solution.feasible and solution.minimum_count == 0 and solution.selected == ()


def test_plan_borrow_set_enforces_family_line_intactness_and_self_exclusion():
    pending = [PendingSpec("p1", "F1"), PendingSpec("p2", "F1"), PendingSpec("q1", "F2")]
    standards = [
        StandardSpec("s1", "F1"), StandardSpec("s2", "F1"),
        StandardSpec("s3", "F1", intact=False),
        StandardSpec("t1", "F2"), StandardSpec("t2", "F2"),
    ]
    distances = {}
    for p in ("p1", "p2"):
        for sid, dist in [("s1", 0.10), ("s2", 0.20), ("s3", 0.05)]:
            distances[(p, sid)] = dist
    for sid, dist in [("t1", 0.10), ("t2", 0.20)]:
        distances[("q1", sid)] = dist

    plan = plan_borrow_set(pending, standards, distances, cut_distance=0.25, required=2)
    assert plan.feasible
    assert plan.selected["F1"] == ["s1", "s2"]
    assert plan.selected["F2"] == ["t1", "t2"]
    assert plan.minimum_standard_count == 4

    # 距离线是闭区间边界：0.25 恰好算线内
    boundary = plan_borrow_set(
        [PendingSpec("p", "F")], [StandardSpec("a", "F"), StandardSpec("b", "F")],
        {("p", "a"): 0.25, ("p", "b"): 0.25}, 0.25, 2,
    )
    assert boundary.feasible and boundary.minimum_standard_count == 2

    # 待检件自身不能充当自己的标样
    self_plan = plan_borrow_set(
        [PendingSpec("s1", "F1")], [StandardSpec("s1", "F1"), StandardSpec("s2", "F1")],
        {("s1", "s1"): 0.0, ("s1", "s2"): 0.1}, 0.25, 2,
    )
    assert not self_plan.feasible and self_plan.unsatisfied == ["s1"]


def test_intact_at_uses_actual_damage_time_boundary():
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    assert intact_at([t0], t0) is False            # 损坏恰在签验时刻：当时已损
    assert intact_at([t0 - timedelta(seconds=1)], t0) is False
    assert intact_at([t0 + timedelta(seconds=1)], t0) is True
    assert ensure_utc("2026-12-05T10:00:00Z") == t0


def test_sign_retained_when_two_standards_intact_at_sign_time():
    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    comparisons = [
        {"piece_id": "p1", "standard_id": "u1", "standard_piece_id": "s1"},
        {"piece_id": "p1", "standard_id": "u2", "standard_piece_id": "s2"},
        {"piece_id": "p1", "standard_id": "u3", "standard_piece_id": "s3"},
    ]
    damage = {
        # 实际损坏早于签验，但报损晚到
        "u1": [{"id": "d1", "damaged_at": (t0 - timedelta(hours=2)).isoformat()}],
        "u2": [],
        # 损坏发生在签验之后：不影响原签保留，但现在不作数
        "u3": [{"id": "d2", "damaged_at": (t0 + timedelta(hours=2)).isoformat()}],
    }
    evaluation = evaluate_sign(
        signed_at=t0, comparisons=comparisons, damage_by_standard=damage,
        now=t0 + timedelta(hours=5), required=2,
    )
    data = evaluation.to_dict()
    assert data["status"] == "retained"
    piece = data["pieces"][0]
    assert piece["intact_at_sign_count"] == 2
    views = {c["standard_id"]: c for c in piece["comparisons"]}
    assert views["u1"]["intact_at_sign"] is False and views["u1"]["intact_now"] is False
    assert views["u3"]["intact_at_sign"] is True and views["u3"]["intact_now"] is False
    assert views["u2"]["intact_now"] is True
    assert set(data["used_standard_piece_ids"]) == {"s1", "s2", "s3"}


def test_late_damage_leaving_one_intact_returns_piece():
    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    comparisons = [
        {"piece_id": "p1", "standard_id": "u1", "standard_piece_id": "s1"},
        {"piece_id": "p1", "standard_id": "u2", "standard_piece_id": "s2"},
    ]
    damage = {
        "u1": [{"id": "d1", "damaged_at": (t0 - timedelta(days=1)).isoformat()}],
        "u2": [{"id": "d2", "damaged_at": (t0 - timedelta(minutes=30)).isoformat()}],
    }
    evaluation = evaluate_sign(signed_at=t0, comparisons=comparisons,
                               damage_by_standard=damage, required=2)
    data = evaluation.to_dict()
    assert data["status"] == "returned"
    assert data["recheck_piece_ids"] == ["p1"]
    assert data["pieces"][0]["intact_at_sign_count"] == 0


def test_partial_sign_status_and_per_piece_verdicts():
    t0 = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    comparisons = [
        {"piece_id": "p1", "standard_id": "u2", "standard_piece_id": "s2"},
        {"piece_id": "p1", "standard_id": "u3", "standard_piece_id": "s3"},
        {"piece_id": "p2", "standard_id": "u1", "standard_piece_id": "s1"},
        {"piece_id": "p2", "standard_id": "u4", "standard_piece_id": "s4"},
    ]
    damage = {
        "u1": [{"id": "d1", "damaged_at": (t0 - timedelta(hours=1)).isoformat()}],
        "u2": [],
        "u3": [],
        "u4": [],
    }
    evaluation = evaluate_sign(signed_at=t0, comparisons=comparisons,
                               damage_by_standard=damage, required=2)
    data = evaluation.to_dict()
    assert data["status"] == "partially_returned"
    assert data["recheck_piece_ids"] == ["p2"]
    verdicts = {p["piece_id"]: p["verdict"] for p in data["pieces"]}
    assert verdicts == {"p1": "retained", "p2": "returned"}
