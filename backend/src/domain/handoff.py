"""Use finite baskets for compatible pieces and keep manual items separate."""
from collections import Counter, defaultdict


def plan(records, capacity):
    manual = []
    retained = 0
    grouped = defaultdict(list)
    for row in records:
        if not row["detachable"]:
            retained += 1
        elif row["review"]:
            manual.append(row["id"])
        else:
            grouped[row["sorting_family"]].append(row)
    ranked = sorted(grouped, key=lambda family: (-len(grouped[family]), family))
    items = []
    for family in ranked[:capacity]:
        rows = grouped[family]
        panel_counts = Counter(row["wall_panel"] for row in rows)
        items.append({
            "id": family, "reference_piece_id": rows[0]["reference_id"],
            "compatible_detachable_pieces": len(rows), "pieces_by_panel": dict(sorted(panel_counts.items())),
            "piece_ids": sorted(row["id"] for row in rows),
        })
    return {
        "items": items, "capacity_unit": "recovery_baskets", "retained_on_display_count": retained,
        "manual_sort_piece_ids": sorted(manual), "unassigned_families": ranked[capacity:],
        "unassigned_compatible_piece_count": sum(len(grouped[family]) for family in ranked[capacity:]),
    }
