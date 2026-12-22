"""F1 (tuning family): a 1PL whose item difficulty is additive in the matrix radicals."""

from __future__ import annotations

import math

# Spans about -2.5 (theta 0) to +2.1 (theta 1), roughly the controller's b range: close, not equal.
B0, B_VARY, B_DIST, B_OPTIONS = -2.5, 1.2, 0.6, 0.4


def difficulty(rad: dict) -> float:
    return B0 + B_VARY * (rad["n_vary"] - 1) + B_DIST * rad["n_dist"] + B_OPTIONS * (rad["n_options"] > 4)


def p_correct(ability: float, rad: dict, task_id: str) -> float:
    return 1.0 / (1.0 + math.exp(-(ability - difficulty(rad))))
