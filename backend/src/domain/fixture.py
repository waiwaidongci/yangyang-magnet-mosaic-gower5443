"""Create anonymous detachable and retained parts from a wall deinstallation."""
import numpy as np


FAMILIES = (
    ("back-magnet", "wood", "bar", 5.8, 31.0),
    ("edge-magnet", "silicone", "arc", 9.8, 57.0),
    ("back-magnet", "acrylic", "disk", 13.0, 72.0),
    ("clip-carrier", "wood", "frame", 19.1, 107.0),
)


def sample_rows():
    rng = np.random.default_rng(47881)
    rows = []
    for i in range(180):
        group = int(rng.choice(4, p=(0.31, 0.28, 0.24, 0.17)))
        coupling, material, shape, thickness, width = FAMILIES[group]
        if i % 61 == 11:
            coupling, material, shape, thickness, width = ("clip-carrier", "fabric", "arc", 28.0, 153.0)
        rows.append({
            "id": f"la-piece-{i + 1:03d}", "wall_panel": f"LA-P{i % 6 + 1}",
            "coupling": coupling, "material": material, "shape_group": shape,
            "thickness_mm": round(float(rng.normal(thickness, 0.45)), 3),
            "width_mm": round(float(rng.normal(width, 2.65)), 3),
            "detachable": int(i % 7 != 0),
        })
    return rows
