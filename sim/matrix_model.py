"""Radicals of a served matrix payload, read back from what the learner actually sees.

The generator (dynamic_cache/generators/matrix.py) sets three difficulty knobs from theta. This module
recovers them from the payload alone, so the simulator models the item served, not the level asked for:
  n_vary    attributes (shape, count, colour) that vary over the 3x3 grid, 1-3
  n_dist    varying attributes on the distribution rule (a Latin square: varies along rows and columns)
  n_options answer options shown, 4 or 6
"""

from __future__ import annotations

ATTRS = ("shape", "count", "color")


def radicals(payload: dict) -> dict[str, int]:
    params = payload["params"]
    cells = list(params["cells"])
    cells[8] = params["options"][params["answer"]]  # the missing cell is the answer
    n_vary = n_dist = 0
    for attr in ATTRS:
        grid = [[cells[3 * r + c][attr] for c in range(3)] for r in range(3)]
        if len({v for row in grid for v in row}) == 1:
            continue  # fixed
        n_vary += 1
        varies_in_row = any(len(set(row)) > 1 for row in grid)
        varies_in_col = any(len({grid[r][c] for r in range(3)}) > 1 for c in range(3))
        n_dist += varies_in_row and varies_in_col  # row rule: columns constant; progression: rows equal
    return {"n_vary": n_vary, "n_dist": n_dist, "n_options": len(params["options"])}
