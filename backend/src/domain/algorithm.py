"""Group detachable pieces by mixed geometry and connector descriptions."""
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


def evaluate(rows, params):
    numeric = matrix(rows, NUMERIC)
    categories = np.array([[row[key] for key in CATEGORICAL] for row in rows])
    eligible = np.array(sorted((i for i, row in enumerate(rows) if row["detachable"]), key=lambda i: rows[i]["id"]))
    if len(eligible) < 3 * MIN_FAMILY_COUNT:
        raise ValueError("Collect at least fifteen detachable piece cards before building baskets.")
    shuffled = np.random.default_rng(SEED).permutation(eligible)
    holdout = shuffled[::5]
    reference = np.delete(shuffled, np.s_[::5])[:REFERENCE_LIMIT]
    ranges = np.ptp(numeric[reference], axis=0)
    ranges[ranges < 1e-10] = 1e-10
    distances = gower(numeric, categories, numeric[reference], categories[reference], ranges)
    condensed = squareform(distances[reference], checks=False)
    if np.ptp(condensed) <= 1e-9:
        raise ValueError("Fitting pieces have insufficient mixed geometry variation.")
    labels = fcluster(linkage(condensed, method="average"), t=params.cut_distance, criterion="distance")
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
    records = []
    for i, row in enumerate(rows):
        family = family_info[closest[i]]
        detachable = bool(row["detachable"])
        within_family = separation[i] <= params.cut_distance
        records.append({
            "id": row["id"], "wall_panel": row["wall_panel"], "coupling": row["coupling"],
            "material": row["material"], "shape_group": row["shape_group"], "detachable": detachable,
            "sorting_family": family["sorting_family"] if detachable and within_family else
                "manual_sort" if detachable else "keep_on_panel",
            "reference_id": family["representative_id"] if detachable else None,
            "family_distance": number(separation[i]) if detachable else None,
            "review": detachable and not within_family,
        })
    return {
        "metrics": {
            "holdout_compatible_share": number(np.mean(separation[holdout] <= params.cut_distance)),
            "holdout_mean_family_distance": number(np.mean(separation[holdout])),
            "sorting_families": len(groups),
        },
        "diagnostics": {
            "fit_pieces": len(reference), "holdout_pieces": len(holdout), "seed": SEED,
            "cut_distance": params.cut_distance, "small_families_excluded": len(memberships) - len(groups),
            "numeric_ranges": dict(zip(NUMERIC, map(number, ranges))), "families": family_info,
        },
        "records": records,
    }
