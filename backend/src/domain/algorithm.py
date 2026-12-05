"""Group detachable pieces by mixed geometry and connector descriptions."""
from dataclasses import dataclass, field

import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.spatial.distance import squareform

from src.domain.numeric import matrix, number


NUMERIC = ("thickness_mm", "width_mm")
CATEGORICAL = ("coupling", "material", "shape_group")
SEED = 32833
REFERENCE_LIMIT = 360
MIN_FAMILY_COUNT = 5


def gower(numeric, categorical, reference_numeric, reference_categorical, ranges):
    numeric_gaps = np.abs(numeric[:, None, :] - reference_numeric[None, :, :])
    numeric_distance = np.minimum(1.0, numeric_gaps / ranges).sum(axis=2)
    category_distance = np.count_nonzero(categorical[:, None, :] != reference_categorical[None, :, :], axis=2)
    return (numeric_distance + category_distance) / (len(NUMERIC) + len(CATEGORICAL))


@dataclass
class FitContext:
    """Deterministic reconstruction of one approved clustering's distance scale.

    ``distances`` is a ``(len(rows), len(reference))`` Gower matrix whose column
    ``slot`` corresponds to ``reference[slot]`` (a row index into ``rows``).
    ``group_slots[g]`` lists reference slots belonging to approved family
    ``B{g+1}`` after the same ordering used by :func:`evaluate`.
    """

    rows: list[dict]
    cut_distance: float
    numeric: np.ndarray
    categories: np.ndarray
    eligible: np.ndarray
    shuffled: np.ndarray
    holdout: np.ndarray
    reference: np.ndarray
    ranges: np.ndarray
    distances: np.ndarray
    labels: np.ndarray
    group_slots: list[np.ndarray]
    family_codes: list[str]
    family_of_row: np.ndarray
    family_mean_distance: np.ndarray
    family_info: list[dict] = field(default_factory=list)
    id_to_row: dict[str, int] = field(default_factory=dict)

    @property
    def family_count(self) -> int:
        return len(self.group_slots)

    def row_index(self, piece_id: str) -> int:
        try:
            return self.id_to_row[piece_id]
        except KeyError as exc:
            raise KeyError(piece_id) from exc

    def family_index_for_piece(self, piece_id: str) -> int:
        return int(self.family_of_row[self.row_index(piece_id)])

    def pairwise_distance(self, piece_row: int, slot: int) -> float:
        return float(self.distances[piece_row, slot])

    def standard_piece_id(self, family_index: int, slot: int) -> str:
        return self.rows[int(self.reference[slot])]["id"]

    def family_standard_slots(self, family_index: int) -> list[int]:
        return [int(slot) for slot in self.group_slots[family_index]]

    def numeric_ranges(self) -> dict[str, float]:
        return dict(zip(NUMERIC, (number(value) for value in self.ranges)))


def build_fit_context(rows, cut_distance):
    """Reproduce the fixed-seed fit split, Gower scale and average-link families."""
    numeric = matrix(rows, NUMERIC)
    categories = np.array([[row[key] for key in CATEGORICAL] for row in rows])
    eligible = np.array(sorted((i for i, row in enumerate(rows) if row["detachable"]), key=lambda i: rows[i]["id"]))
    shuffled = np.random.default_rng(SEED).permutation(eligible)
    holdout = shuffled[::5]
    reference = np.delete(shuffled, np.s_[::5])[:REFERENCE_LIMIT]
    ranges = np.ptp(numeric[reference], axis=0)
    ranges[ranges < 1e-10] = 1e-10
    distances = gower(numeric, categories, numeric[reference], categories[reference], ranges)
    condensed = squareform(distances[reference], checks=False)
    if np.ptp(condensed) <= 1e-9:
        raise ValueError("Fitting pieces have insufficient mixed geometry variation.")
    labels = fcluster(linkage(condensed, method="average"), t=cut_distance, criterion="distance")
    memberships = [np.flatnonzero(labels == label) for label in sorted(set(labels))]
    groups = [group for group in memberships if len(group) >= MIN_FAMILY_COUNT]
    if len(groups) < 2:
        raise ValueError("Fewer than two adequately supported sorting families were found.")
    groups.sort(key=lambda group: (
        tuple(min(categories[reference[group], i]) for i in range(len(CATEGORICAL))),
        float(np.median(numeric[reference[group], 0])),
    ))
    votes = np.column_stack(tuple(distances[:, group].mean(axis=1) for group in groups))
    closest = votes.argmin(axis=1)
    separation = votes.min(axis=1)
    family_info = []
    for i, group in enumerate(groups):
        center = group[distances[np.ix_(reference[group], group)].mean(axis=1).argmin()]
        exemplar = rows[reference[center]]
        family_info.append({
            "sorting_family": f"B{i + 1}", "reference_count": len(group), "representative_id": exemplar["id"],
            "reference_coupling": exemplar["coupling"], "reference_material": exemplar["material"],
        })
    return FitContext(
        rows=rows, cut_distance=float(cut_distance), numeric=numeric, categories=categories,
        eligible=eligible, shuffled=shuffled, holdout=holdout, reference=reference, ranges=ranges,
        distances=distances, labels=labels, group_slots=groups,
        family_codes=[info["sorting_family"] for info in family_info],
        family_of_row=closest, family_mean_distance=separation, family_info=family_info,
        id_to_row={row["id"]: i for i, row in enumerate(rows)},
    )


def evaluate(rows, params):
    if len([row for row in rows if row["detachable"]]) < 3 * MIN_FAMILY_COUNT:
        raise ValueError("Collect at least fifteen detachable piece cards before building baskets.")
    ctx = build_fit_context(rows, params.cut_distance)
    cut = params.cut_distance
    records = []
    for i, row in enumerate(rows):
        family = ctx.family_info[int(ctx.family_of_row[i])]
        detachable = bool(row["detachable"])
        within_family = float(ctx.family_mean_distance[i]) <= cut
        records.append({
            "id": row["id"], "wall_panel": row["wall_panel"], "coupling": row["coupling"],
            "material": row["material"], "shape_group": row["shape_group"], "detachable": detachable,
            "sorting_family": family["sorting_family"] if detachable and within_family else
                "manual_sort" if detachable else "keep_on_panel",
            "reference_id": family["representative_id"] if detachable else None,
            "family_distance": number(ctx.family_mean_distance[i]) if detachable else None,
            "review": detachable and not within_family,
        })
    return {
        "metrics": {
            "holdout_compatible_share": number(np.mean(ctx.family_mean_distance[ctx.holdout] <= cut)),
            "holdout_mean_family_distance": number(np.mean(ctx.family_mean_distance[ctx.holdout])),
            "sorting_families": len(ctx.family_info),
        },
        "diagnostics": {
            "fit_pieces": len(ctx.reference), "holdout_pieces": len(ctx.holdout), "seed": SEED,
            "cut_distance": cut, "small_families_excluded": len(set(ctx.labels)) - len(ctx.group_slots),
            "numeric_ranges": ctx.numeric_ranges(), "families": ctx.family_info,
        },
        "records": records,
    }
