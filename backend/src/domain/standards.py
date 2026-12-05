"""复拣台实物标样的选样与签验时效规则（纯领域逻辑，不依赖数据库）。

业务规则（与任务说明逐条对应）：

1. 沿用获批分群的 Gower 距离尺度（``cut_distance`` 与拟合集数值范围），从完好的
   拟合件中挑选最少的实物标样；每件待检件必须有 ``required``（默认 2）块**同族**
   标样的两两距离在距离线内。任一件凑不齐则整单不可开检。
2. 签验记录当场实际比过且合格（距离线内）的标样，比对记录不可变。
3. 晚到的报损按**实际损坏时间**追查：判定原签在签验当时是否仍有至少
   ``required`` 块标样完好（损坏时间不晚于签验时间即视为当时已损）。满足则原签
   对应件保留结论，否则该件退回复检。
4. 补借标样只是新增可用样，必须在新的签验中重新比过才计入新结论；旧签不会被
   补借样追溯修复。
5. 回读时同时给出原签用过的全部标样、各自当时是否完好、现在是否仍作数。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Collection, Iterable, Mapping, Sequence

REQUIRED_STANDARDS = 2

VERDICT_RETAINED = "retained"
VERDICT_RETURNED = "returned"
SIGN_RETAINED = "retained"
SIGN_PARTIAL = "partially_returned"
SIGN_RETURNED = "returned"

PLAN_READY = "ready"
PLAN_BLOCKED = "blocked"

ORIGIN_SELECTED = "selected"
ORIGIN_SUPPLEMENTAL = "supplemental"


def ensure_utc(value: datetime | str | None) -> datetime | None:
    """Normalize datetimes/ISO strings to timezone-aware UTC."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        value = datetime.fromisoformat(text)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def intact_at(damage_times: Iterable[datetime | str | None], at: datetime | str) -> bool:
    """A sample is intact at ``at`` iff no damage happened at or before ``at``."""
    moment = ensure_utc(at)
    for raw in damage_times:
        damaged = ensure_utc(raw)
        if damaged is not None and damaged <= moment:
            return False
    return True


# ---------------------------------------------------------------------------
# Minimum double (multi) cover selection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CoverSolution:
    """Exact minimum-cardinality multi-cover for one same-family group."""

    feasible: bool
    required: int
    selected: tuple[str, ...]
    covering: dict[str, tuple[str, ...]]
    available_counts: dict[str, int]
    unsatisfied: tuple[str, ...]
    minimum_count: int | None
    candidate_count: int

    def to_dict(self) -> dict:
        return {
            "feasible": self.feasible,
            "required": self.required,
            "selected": list(self.selected),
            "covering": {pid: list(ids) for pid, ids in self.covering.items()},
            "available_counts": dict(self.available_counts),
            "unsatisfied": list(self.unsatisfied),
            "minimum_count": self.minimum_count,
            "candidate_count": self.candidate_count,
        }


def minimum_multi_cover(
    pending_ids: Sequence[str],
    candidate_ids: Sequence[str],
    covers: Mapping[str, Collection[str]],
    required: int = REQUIRED_STANDARDS,
) -> CoverSolution:
    """Pick the fewest candidates covering every pending id at least ``required`` times.

    ``covers[pending_id]`` is the collection of candidate ids that are (a) in the
    same approved family and (b) within the approved distance line. The caller owns
    the distance scale and the intactness filter.

    The search is exact (small handcrafted/bench-scale instances; the demo families
    are also small). Among all optimal sets it returns the lexicographically
    smallest tuple of candidate ids, which makes borrow lists deterministic.
    """
    if required < 1:
        raise ValueError("required must be at least 1")
    pending = tuple(dict.fromkeys(pending_ids))
    candidates = tuple(sorted(dict.fromkeys(candidate_ids)))
    c_index = {cid: j for j, cid in enumerate(candidates)}
    p_index = {pid: i for i, pid in enumerate(pending)}

    masks: list[int] = []
    available: dict[str, int] = {}
    for pid in pending:
        mask = 0
        for cid in covers.get(pid, ()):  # type: ignore[arg-type]
            j = c_index.get(cid)
            if j is not None:
                mask |= 1 << j
        masks.append(mask)
        available[pid] = mask.bit_count()

    unsatisfied = tuple(pid for pid, mask in zip(pending, masks) if mask.bit_count() < required)
    if unsatisfied:
        return CoverSolution(
            feasible=False, required=required, selected=(), covering={pid: () for pid in pending},
            available_counts=available, unsatisfied=unsatisfied, minimum_count=None,
            candidate_count=len(candidates),
        )
    if not pending:
        return CoverSolution(
            feasible=True, required=required, selected=(), covering={}, available_counts={},
            unsatisfied=(), minimum_count=0, candidate_count=len(candidates),
        )

    p_count = len(pending)
    c_count = len(candidates)
    # columns[j] = pending indices covered by candidate j
    columns: list[list[int]] = [[] for _ in range(c_count)]
    for pi, mask in enumerate(masks):
        bits = mask
        while bits:
            low = bits & -bits
            j = low.bit_length() - 1
            columns[j].append(pi)
            bits -= low
    # suffix[p][j] = number of candidates with index >= j covering pending p
    suffix = [[0] * (c_count + 1) for _ in range(p_count)]
    for pi in range(p_count):
        for j in range(c_count - 1, -1, -1):
            suffix[pi][j] = suffix[pi][j + 1] + (1 if (masks[pi] >> j) & 1 else 0)

    def greedy_upper_bound() -> int:
        have = [0] * p_count
        used = 0
        count = 0
        while any(h < required for h in have):
            best_j = -1
            best_score = 0
            best_breadth = -1
            for j in range(c_count):
                if used >> j & 1:
                    continue
                marginal = sum(1 for pi in columns[j] if have[pi] < required)
                breadth = len(columns[j])
                if marginal > best_score or (marginal == best_score and marginal > 0 and breadth > best_breadth):
                    best_j, best_score, best_breadth = j, marginal, breadth
            if best_j < 0 or best_score <= 0:
                return c_count  # exhaustive fallback cannot be worse than taking all
            used |= 1 << best_j
            count += 1
            for pi in columns[best_j]:
                have[pi] += 1
        return count

    upper = min(c_count, greedy_upper_bound())
    have = [0] * p_count

    def search(k: int) -> list[str] | None:
        chosen: list[str] = []

        def dfs(start: int, need: int) -> list[str] | None:
            if need == 0:
                if all(h >= required for h in have):
                    return list(chosen)
                return None
            if c_count - start < need:
                return None
            for pi in range(p_count):
                if have[pi] + suffix[pi][start] < required:
                    return None
            last_j = c_count - need
            for j in range(start, last_j + 1):
                touched = columns[j]
                for pi in touched:
                    have[pi] += 1
                chosen.append(candidates[j])
                solution = dfs(j + 1, need - 1)
                if solution is not None:
                    return solution
                chosen.pop()
                for pi in touched:
                    have[pi] -= 1
            return None

        return dfs(0, k)

    for k in range(required, upper + 1):
        solution = search(k)
        if solution is not None:
            selected = tuple(solution)
            covering: dict[str, tuple[str, ...]] = {}
            for pid, mask in zip(pending, masks):
                covering[pid] = tuple(cid for cid in selected if (mask >> c_index[cid]) & 1)
            return CoverSolution(
                feasible=True, required=required, selected=selected, covering=covering,
                available_counts=available, unsatisfied=(), minimum_count=len(selected),
                candidate_count=c_count,
            )
    # Feasibility was proven against the full pool; the all-candidate set is a fallback.
    selected = candidates
    covering = {pid: tuple(cid for cid in selected if (mask >> c_index[cid]) & 1)
                for pid, mask in zip(pending, masks)}
    return CoverSolution(
        feasible=True, required=required, selected=selected, covering=covering,
        available_counts=available, unsatisfied=(), minimum_count=len(selected),
        candidate_count=c_count,
    )


# ---------------------------------------------------------------------------
# Convenience planner over explicit pairwise distances
# ---------------------------------------------------------------------------


@dataclass
class StandardSpec:
    piece_id: str
    family: str
    intact: bool = True


@dataclass
class PendingSpec:
    piece_id: str
    family: str


@dataclass
class BorrowPlan:
    feasible: bool
    required: int
    cut_distance: float
    selected: dict[str, list[str]]
    coverage: list[dict]
    unsatisfied: list[str]
    minimum_standard_count: int

    def to_dict(self) -> dict:
        return {
            "feasible": self.feasible,
            "required": self.required,
            "cut_distance": self.cut_distance,
            "selected_by_family": self.selected,
            "coverage": self.coverage,
            "unsatisfied_piece_ids": self.unsatisfied,
            "minimum_standard_count": self.minimum_standard_count,
        }


def plan_borrow_set(
    pending: Sequence[PendingSpec],
    standards: Sequence[StandardSpec],
    distance: Mapping[tuple[str, str], float] | Callable[[str, str], float],
    cut_distance: float,
    required: int = REQUIRED_STANDARDS,
) -> BorrowPlan:
    """End-to-end rule engine over explicit piece/family/distance descriptions.

    ``distance`` maps ``(pending_id, standard_piece_id)`` to the approved-scale
    Gower distance (or is a callable with that signature). Only intact standards of
    the same family with distance ``<= cut_distance`` count.
    """
    distance_of: Callable[[str, str], float]
    if callable(distance):
        distance_of = distance
    else:
        table = distance

        def distance_of(pid: str, sid: str) -> float:
            return float(table[(pid, sid)])

    intact_by_family: dict[str, list[str]] = {}
    for std in standards:
        if std.intact:
            intact_by_family.setdefault(std.family, []).append(std.piece_id)

    selected_by_family: dict[str, list[str]] = {}
    coverage_rows: list[dict] = []
    unsatisfied: list[str] = []
    total = 0
    by_family_pending: dict[str, list[PendingSpec]] = {}
    for item in pending:
        by_family_pending.setdefault(item.family, []).append(item)

    for family in sorted(set([p.family for p in pending] + list(intact_by_family))):
        family_pending = by_family_pending.get(family, [])
        candidates = intact_by_family.get(family, [])
        covers: dict[str, list[str]] = {}
        pair_distances: dict[tuple[str, str], float] = {}
        for item in family_pending:
            row: list[str] = []
            for sid in candidates:
                if sid == item.piece_id:
                    continue  # a piece cannot be its own reference standard
                dist = distance_of(item.piece_id, sid)
                pair_distances[(item.piece_id, sid)] = dist
                if dist <= cut_distance:
                    row.append(sid)
            covers[item.piece_id] = row
        solution = minimum_multi_cover(
            [item.piece_id for item in family_pending], candidates, covers, required,
        )
        selected_by_family[family] = list(solution.selected)
        total += solution.minimum_count or 0
        if not solution.feasible:
            unsatisfied.extend(solution.unsatisfied)
        for item in family_pending:
            chosen = solution.covering.get(item.piece_id, ())
            coverage_rows.append({
                "piece_id": item.piece_id,
                "family_code": family,
                "required": required,
                "available_within_line": solution.available_counts.get(item.piece_id, 0),
                "covering_standard_ids": list(chosen),
                "covering_distances": [
                    {"standard_piece_id": sid, "distance": round(pair_distances[(item.piece_id, sid)], 6)}
                    for sid in chosen
                ],
                "feasible": item.piece_id not in solution.unsatisfied,
            })

    return BorrowPlan(
        feasible=not unsatisfied, required=required, cut_distance=cut_distance,
        selected=selected_by_family, coverage=coverage_rows, unsatisfied=unsatisfied,
        minimum_standard_count=total,
    )


# ---------------------------------------------------------------------------
# Sign / damage temporal evaluation and read-back
# ---------------------------------------------------------------------------


@dataclass
class DamageEvent:
    id: str
    damaged_at: datetime
    reported_at: datetime | None = None
    note: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "damaged_at": self.damaged_at.isoformat() if self.damaged_at else None,
            "reported_at": self.reported_at.isoformat() if self.reported_at else None,
            "note": self.note,
        }


@dataclass
class ComparisonVerdict:
    piece_id: str
    standard_id: str
    standard_piece_id: str
    family_code: str | None
    distance: float | None
    within_line: bool
    damage_events: list[DamageEvent]
    intact_at_sign: bool
    intact_now: bool

    def to_dict(self) -> dict:
        return {
            "piece_id": self.piece_id,
            "standard_id": self.standard_id,
            "standard_piece_id": self.standard_piece_id,
            "family_code": self.family_code,
            "distance": self.distance,
            "within_line": self.within_line,
            "damage_reports": [event.to_dict() for event in self.damage_events],
            "intact_at_sign": self.intact_at_sign,
            "intact_now": self.intact_now,
            "valid_now": self.intact_now,
        }


@dataclass
class PieceSignVerdict:
    piece_id: str
    verdict: str
    required: int
    compared_count: int
    intact_at_sign_count: int
    intact_at_sign_standard_ids: list[str]
    comparisons: list[ComparisonVerdict]

    def to_dict(self) -> dict:
        return {
            "piece_id": self.piece_id,
            "verdict": self.verdict,
            "retained": self.verdict == VERDICT_RETAINED,
            "required": self.required,
            "compared_count": self.compared_count,
            "intact_at_sign_count": self.intact_at_sign_count,
            "intact_at_sign_standard_ids": list(self.intact_at_sign_standard_ids),
            "comparisons": [item.to_dict() for item in self.comparisons],
        }


@dataclass
class SignEvaluation:
    signed_at: datetime
    now: datetime
    required: int
    status: str
    pieces: list[PieceSignVerdict]
    used_standards: list[ComparisonVerdict]
    recheck_piece_ids: list[str]

    def to_dict(self) -> dict:
        return {
            "signed_at": self.signed_at.isoformat(),
            "evaluated_at": self.now.isoformat(),
            "required_per_piece": self.required,
            "status": self.status,
            "retained": self.status == SIGN_RETAINED,
            "pieces": [piece.to_dict() for piece in self.pieces],
            "used_standards": [item.to_dict() for item in self.used_standards],
            "used_standard_ids": [item.standard_id for item in self.used_standards],
            "used_standard_piece_ids": [item.standard_piece_id for item in self.used_standards],
            "recheck_piece_ids": list(self.recheck_piece_ids),
        }


def _coerce_events(raw_events: Iterable[Mapping] | None) -> list[DamageEvent]:
    events: list[DamageEvent] = []
    for raw in raw_events or ():
        events.append(DamageEvent(
            id=str(raw["id"]),
            damaged_at=ensure_utc(raw["damaged_at"]) or now_utc(),
            reported_at=ensure_utc(raw.get("reported_at")),
            note=str(raw.get("note") or ""),
        ))
    events.sort(key=lambda event: event.damaged_at)
    return events


def evaluate_sign(
    *,
    signed_at: datetime | str,
    comparisons: Sequence[Mapping],
    damage_by_standard: Mapping[str, Iterable[Mapping]],
    now: datetime | str | None = None,
    required: int = REQUIRED_STANDARDS,
) -> SignEvaluation:
    """Evaluate an immutable sign's comparisons against the damage ledger.

    ``comparisons`` items need keys: ``piece_id``, ``standard_id``,
    ``standard_piece_id``; optional ``family_code``, ``distance``,
    ``within_line``. ``damage_by_standard`` maps ``standard_id`` to damage
    event mappings (``id``, ``damaged_at``, ...).
    """
    signed = ensure_utc(signed_at) or now_utc()
    moment_now = ensure_utc(now) or now_utc()
    events_by_standard: dict[str, list[DamageEvent]] = {
        sid: _coerce_events(events) for sid, events in damage_by_standard.items()
    }

    piece_order: list[str] = []
    by_piece: dict[str, list[ComparisonVerdict]] = {}
    used_by_standard: dict[str, ComparisonVerdict] = {}
    for raw in comparisons:
        piece_id = str(raw["piece_id"])
        standard_id = str(raw["standard_id"])
        events = events_by_standard.get(standard_id, [])
        damaged_times = [event.damaged_at for event in events]
        view = ComparisonVerdict(
            piece_id=piece_id,
            standard_id=standard_id,
            standard_piece_id=str(raw.get("standard_piece_id") or standard_id),
            family_code=raw.get("family_code"),
            distance=raw.get("distance"),
            within_line=bool(raw.get("within_line", True)),
            damage_events=events,
            intact_at_sign=intact_at(damaged_times, signed),
            intact_now=intact_at(damaged_times, moment_now),
        )
        if piece_id not in by_piece:
            by_piece[piece_id] = []
            piece_order.append(piece_id)
        by_piece[piece_id].append(view)
        # A standard may be compared against several pieces; keep one read-back view
        # per physical standard but preserve the piece-specific views above.
        used_by_standard.setdefault(standard_id, view)

    piece_verdicts: list[PieceSignVerdict] = []
    recheck: list[str] = []
    all_retained = True
    for piece_id in piece_order:
        views = by_piece[piece_id]
        intact_ids = [view.standard_id for view in views if view.intact_at_sign]
        verdict = VERDICT_RETAINED if len(set(intact_ids)) >= required else VERDICT_RETURNED
        if verdict == VERDICT_RETURNED:
            all_retained = False
            recheck.append(piece_id)
        piece_verdicts.append(PieceSignVerdict(
            piece_id=piece_id, verdict=verdict, required=required,
            compared_count=len({view.standard_id for view in views}),
            intact_at_sign_count=len(set(intact_ids)),
            intact_at_sign_standard_ids=tuple(dict.fromkeys(intact_ids)),
            comparisons=views,
        ))

    if not piece_verdicts:
        status = SIGN_RETAINED
    elif all_retained:
        status = SIGN_RETAINED
    elif recheck and len(recheck) == len(piece_verdicts):
        status = SIGN_RETURNED
    else:
        status = SIGN_PARTIAL
    return SignEvaluation(
        signed_at=signed, now=moment_now, required=required, status=status,
        pieces=piece_verdicts, used_standards=list(used_by_standard.values()),
        recheck_piece_ids=recheck,
    )
