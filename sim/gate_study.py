"""python -m sim.gate_study --reps 200 --users 60 --seed 1 --out results/gate/1

How often the calibration gate accepts a template whose items are -0.525, 0 or +0.525 logits easier
than ordinary ones, on the pairs Loti's real Dispatcher forms in the closed loop (CONTRACT.md).
Writes gate.csv (one row per replicate), manifest.json, config.json and environment.txt, and prints
a summary, then how far accepted-without-calibration variants push the served level.
"""

from __future__ import annotations

import argparse
import json
import math
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from calib.gate import replay_gate

from .closed_loop import Config, run
from .learners import PRESETS
from .run import manifest, pip_freeze, write_csv

# The gate's margin is on the marginal shift. Averaged over these learners, an item shift of 0.525 is a
# marginal shift of about 0.43 (printed with every result): acceptance NEAR the margin, not exactly at it.
SHIFTS = (-0.525, 0.0, 0.525)
LOOKS = (200, 400, 600)


def complete_pairs(rows: list[dict]) -> list[tuple[dict, dict]]:
    """(variant row, control row) for every pair with both answers, in the order completed: the
    learners run side by side, so trial t of everyone comes before trial t + 1 of anyone."""
    found: dict[tuple[str, str], dict[int, dict]] = {}
    for r in rows:
        if r["pair"]:
            found.setdefault((r["user"], r["pair"]), {})[r["variant"]] = r
    pairs = [(p[1], p[0]) for p in found.values() if len(p) == 2]
    return sorted(pairs, key=lambda p: (max(p[0]["t"], p[1]["t"]), p[0]["user"]))


def replicate(shift: float, users: int, seed: int, looks: tuple[int, ...] = LOOKS) -> dict:
    """One gate study: run learners until there are looks[-1] complete pairs, then replay the gate
    with zeros for ability and difficulty, as dynamic_cache/gate_cli.py does."""
    trials = 2 * math.ceil(looks[-1] / users) + 8  # two per pair, plus the unpaired first visits of a level
    while True:
        cfg = Config(users_per_preset=users // len(PRESETS), trials=trials, variant_shift=shift)
        pairs = complete_pairs(run(cfg, seed))
        if len(pairs) >= looks[-1]:
            break
        trials += 8
    pairs = pairs[: looks[-1]]
    zeros = [0.0] * len(pairs)
    result = replay_gate([v["correct"] for v, _ in pairs], [c["correct"] for _, c in pairs],
                         zeros, zeros, [v["user"] for v, _ in pairs], looks=looks)
    lo, hi = result.ci or (None, None)
    return {
        "shift": shift, "decision": result.decision, "pairs": result.n,
        "delta": result.delta, "ci_low": lo, "ci_high": hi,
        # over every collected pair, not only those the gate looked at before stopping
        "p_variant": float(np.mean([v["p_true"] for v, _ in pairs])),
        "p_control": float(np.mean([c["p_true"] for _, c in pairs])),
    }


def summarize(rows: list[dict]) -> dict:
    reps = len(rows)
    accept = sum(r["decision"] == "accept" for r in rows) / reps
    p_v, p_c = (float(np.mean([r[k] for r in rows])) for k in ("p_variant", "p_control"))
    return {
        "accept": accept,
        "accept_se": math.sqrt(accept * (1 - accept) / reps),
        "mean_pairs": float(np.mean([r["pairs"] for r in rows])),
        "marginal_shift": math.log(p_v / (1 - p_v)) - math.log(p_c / (1 - p_c)),
        "p_control": p_c,
    }


def late_levels(users: int, seed: int, **variants) -> np.ndarray:
    """Each learner's mean served level over the last quarter of the default-length run."""
    cfg = Config(users_per_preset=users // len(PRESETS), **variants)
    levels: dict[str, list[float]] = {}
    for r in run(cfg, seed):
        if r["t"] >= 3 * cfg.trials // 4:
            levels.setdefault(r["user"], []).append(r["served_level"])
    return np.array([np.mean(v) for v in levels.values()])


def mean_ci(x: np.ndarray) -> str:
    half = 1.96 * x.std(ddof=1) / math.sqrt(len(x))
    return f"{x.mean():.3f} [{x.mean() - half:.3f}, {x.mean() + half:.3f}]"


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reps", type=int, required=True)
    ap.add_argument("--users", type=int, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.reps < 1 or args.users < 40 or args.users % len(PRESETS):
        ap.error(f"need at least 1 rep and at least 40 users (the gate's floor), in multiples of {len(PRESETS)}")
    if args.out.exists() and any(args.out.iterdir()):
        ap.error(f"{args.out} is not empty: a new run beside an old result would be misread")
    raw = json.dumps({"reps": args.reps, "users": args.users, "shifts": SHIFTS, "looks": LOOKS}).encode()
    freeze = pip_freeze()
    ran = manifest(raw, args.seed, freeze)
    # One seed per replicate, the same across shifts.
    seeds = [int(np.random.SeedSequence([args.seed, k]).generate_state(1)[0]) for k in range(args.reps)]
    jobs = [(shift, k) for shift in SHIFTS for k in range(args.reps)]
    with ProcessPoolExecutor(max_workers=3) as pool:
        done = pool.map(replicate, [s for s, _ in jobs], [args.users] * len(jobs), [seeds[k] for _, k in jobs])
        rows = [{"replicate": k, **row} for (_, k), row in zip(jobs, done)]
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(rows, args.out / "gate.csv", list(rows[0]))
    (args.out / "config.json").write_bytes(raw)
    (args.out / "environment.txt").write_bytes(freeze)
    (args.out / "manifest.json").write_text(json.dumps(ran, indent=2) + "\n", encoding="utf-8")
    for shift in SHIFTS:
        s = summarize([r for r in rows if r["shift"] == shift])
        print(f"item shift {shift:+.3f}: accept {s['accept']:.3f} (SE {s['accept_se']:.3f}), "
              f"mean pairs {s['mean_pairs']:.0f}, marginal shift {s['marginal_shift']:+.3f}, "
              f"control accuracy {s['p_control']:.3f}")
    ungated = late_levels(args.users, args.seed, variant_shift=0.43, variant_scored=True)
    unshifted = late_levels(args.users, args.seed, variant_shift=0.0, variant_scored=True)
    procedural = late_levels(args.users, args.seed)
    print(f"served level, last quarter: ungated +0.43 {mean_ci(ungated)}, procedural {mean_ci(procedural)}, "
          f"difference {mean_ci(ungated - procedural)}, of which the shift {mean_ci(ungated - unshifted)}")


if __name__ == "__main__":
    main()
