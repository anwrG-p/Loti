"""python -m sim.analysis results/smoke/1/trials.csv

Progress signals against true ability (CONTRACT.md "Analysis"). Per user, after a warm-up: the OLS
slope per 100 trials of accuracy on served items, of the served controller level, of probe accuracy
and of true ability. Per preset: the mean slope with a bootstrap 95% CI across users, and a verdict
against the pre-specified negligible band: "flat" (CI inside it), "changing" (CI outside it) or
"inconclusive" (CI across an edge, or too few users). Writes summary.json next to the CSV.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

WARMUP = 60  # trials before slopes are measured: the staircase is still finding the learner
BAND = {"accuracy": 0.02, "probe_accuracy": 0.02, "served_level": 0.05}  # per 100 trials (CONTRACT.md)
BOOT = 2000
MIN_USERS = 20  # below this the bootstrap CI is too narrow (measured coverage at 5 users: 83%, not 95%)


def slope(t: np.ndarray, y: np.ndarray) -> float:
    """OLS slope per 100 trials; NaN with fewer than 3 points."""
    if len(t) < 3 or np.ptp(t) == 0:
        return float("nan")
    return float(np.polyfit(t, y, 1)[0] * 100)


def user_slopes(rows: list[dict]) -> dict[str, float]:
    served = [r for r in rows if not int(r["probe"]) and int(r["t"]) >= WARMUP]
    probes = [r for r in rows if int(r["probe"]) and int(r["t"]) >= WARMUP]

    def col(rs, k):
        return np.array([float(r[k]) for r in rs])

    t = col(served, "t")
    return {
        "accuracy": slope(t, col(served, "correct")),
        "served_level": slope(t, col(served, "served_level")),
        "true_ability": slope(t, col(served, "true_ability")),
        "probe_accuracy": slope(col(probes, "t"), col(probes, "correct")) if probes else float("nan"),
    }


def summarize(rows: list[dict], seed: int = 0) -> dict:
    by_user: dict[str, list[dict]] = {}
    for r in rows:
        by_user.setdefault(r["user"], []).append(r)
    per_user = {u: (rs[0]["preset"], user_slopes(rs)) for u, rs in sorted(by_user.items())}  # row order never matters
    out: dict[str, dict] = {}
    for preset in sorted({p for p, _ in per_user.values()}):
        slopes = [s for p, s in per_user.values() if p == preset]
        out[preset] = {"users": len(slopes)}
        for signal in ("accuracy", "served_level", "probe_accuracy", "true_ability"):
            x = np.array([s[signal] for s in slopes])
            x = x[~np.isnan(x)]
            if len(x) == 0:
                continue
            # A fresh stream per signal: a CI does not depend on which other presets are in the file.
            boot = np.random.default_rng(seed).choice(x, size=(BOOT, len(x))).mean(axis=1)
            lo, hi = (float(v) for v in np.percentile(boot, [2.5, 97.5]))
            entry = {"n": len(x), "mean": float(x.mean()), "ci95": [lo, hi]}
            if signal in BAND:
                band = BAND[signal]
                entry["verdict"] = (
                    "inconclusive" if len(x) < MIN_USERS
                    else "flat" if -band < lo and hi < band
                    else "changing" if lo > band or hi < -band
                    else "inconclusive"
                )
            out[preset][signal] = entry
    return out


def main(argv: list[str] | None = None) -> None:
    path = Path((argv or sys.argv[1:])[0])
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    summary = summarize(rows)
    (path.parent / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
