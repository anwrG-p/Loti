"""Calibrate marginal shifts, replay the paired gate, and compare late served levels."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, replace
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import numpy as np
from scipy.special import logit
from scipy.stats import binomtest

from calib.gate import replay_gate

from .closed_loop import Config, run
from .families import response_family
from .learners import PRESETS
from .run import manifest, pip_freeze, write_csv

TARGETS = (-0.64, -0.43, 0.0, 0.43, 0.64)
LOOKS = (200, 400, 600)
BRACKET = (-4.0, 4.0)
TOLERANCE = 0.005
MAX_STEPS = 20
WORKERS = 4
GATE = {"alpha": 0.05, "margin": 0.43, "min_people": 40}


def study_seeds(seed: int, calibration_reps: int, reps: int) -> tuple[list[int], list[int]]:
    def seeds(branch, n):
        return [int(s.generate_state(1, dtype=np.uint64)[0]) for s in branch.spawn(n)]

    calibration, evaluation = np.random.SeedSequence(seed).spawn(2)
    return seeds(calibration, calibration_reps), seeds(evaluation, reps)


def complete_pairs(rows: list[dict]) -> list[tuple[dict, dict]]:
    """(variant row, control row) for every pair with both answers, in the order completed: the
    learners run side by side, so trial t of everyone comes before trial t + 1 of anyone."""
    found: dict[tuple[str, str], dict[int, dict]] = {}
    for r in rows:
        if r["pair"]:
            found.setdefault((r["user"], r["pair"]), {})[r["variant"]] = r
    pairs = [(p[1], p[0]) for p in found.values() if len(p) == 2]
    return sorted(pairs, key=lambda p: (max(p[0]["t"], p[1]["t"]), p[0]["user"]))


def collect_pairs(users: int, seed: int, family: str, limit: int, shift: float = 0.0):
    trials = 2 * math.ceil(limit / users) + 8  # two per pair, plus unpaired first visits
    while True:
        cfg = Config(users_per_preset=users // len(PRESETS), trials=trials, variant_shift=shift, family=family)
        draws = {}
        pairs = complete_pairs(run(cfg, seed, variant_trials=draws))
        if len(pairs) >= limit:
            return [(v, c, *draws[v["user"], v["t"]]) for v, c in pairs[:limit]]
        trials += 8


def variant_probabilities(pairs, shift, p_correct):
    return [p_correct(ability + shift, v, v["task_id"]) for v, _, ability, _ in pairs]


def replay(pairs, shift, p_correct, looks):
    probabilities = variant_probabilities(pairs, shift, p_correct)
    zeros = [0.0] * len(pairs)
    result = replay_gate([int(draw < p) for (_, _, _, draw), p in zip(pairs, probabilities)],
                         [c["correct"] for _, c, _, _ in pairs],
                         zeros, zeros, [v["user"] for v, _, _, _ in pairs], looks=looks, **GATE)
    lo, hi = result.ci or (None, None)
    return {
        "item_shift": shift, "decision": result.decision, "pairs": result.n,
        "delta": result.delta, "ci_low": lo, "ci_high": hi,
        # Use the logged precision, over all collected pairs including those after a gate stop.
        "p_variant": float(np.mean([round(p, 6) for p in probabilities])),
        "p_control": float(np.mean([c["p_true"] for _, c, _, _ in pairs])),
    }


def replicate(shift: float, users: int, seed: int, looks: tuple[int, ...] = LOOKS, family: str = "f1") -> dict:
    return evaluate(seed, users, family, [shift], looks)[0]


def evaluate(seed, users, family, shifts, looks):
    p_correct = response_family(family)
    pairs = collect_pairs(users, seed, family, looks[-1])
    return [replay(pairs, shift, p_correct, looks) for shift in shifts]


def marginal_shift(p_variant, p_control):
    return float(logit(p_variant) - logit(p_control))


def calibrate(target, pairs, p_correct):
    control = np.mean([c["p_true"] for _, c, _, _ in pairs])

    def marginal(shift):
        probabilities = variant_probabilities(pairs, shift, p_correct)
        return marginal_shift(np.mean([round(p, 6) for p in probabilities]), control)

    low, high = BRACKET
    lower, upper = marginal(low), marginal(high)
    if not lower <= target <= upper:
        raise ValueError(f"marginal target {target:+.3f} is outside the calibration bracket [{lower:+.3f}, {upper:+.3f}]")
    for _ in range(MAX_STEPS):
        shift = (low + high) / 2
        achieved = marginal(shift)
        if abs(achieved - target) <= TOLERANCE:
            return shift
        if achieved < target:
            low = shift
        else:
            high = shift
    raise ValueError(f"calibration did not converge for marginal target {target:+.3f}")


def summarize(rows: list[dict]) -> dict:
    reps = len(rows)
    accepted = sum(r["decision"] == "accept" for r in rows)
    ci = binomtest(accepted, reps).proportion_ci()
    lower = binomtest(accepted, reps, alternative="greater").proportion_ci().low
    upper = binomtest(accepted, reps, alternative="less").proportion_ci().high
    p_v, p_c = (float(np.mean([r[k] for r in rows])) for k in ("p_variant", "p_control"))
    return {
        "marginal_shift": marginal_shift(p_v, p_c),
        "acceptance_rate": accepted / reps,
        "ci95_low": ci.low, "ci95_high": ci.high,
        "one_sided95_lower": lower, "one_sided95_upper": upper,
        "mean_pairs": float(np.mean([r["pairs"] for r in rows])),
        "p_control": p_c,
    }


def late_levels(cfg: Config, seed: int) -> np.ndarray:
    """Each learner's mean served level over the last quarter of a run."""
    levels: dict[str, list[float]] = {}
    for r in run(cfg, seed):
        if r["t"] >= 3 * cfg.trials // 4:
            levels.setdefault(r["user"], []).append(r["served_level"])
    return np.array([np.mean(v) for v in levels.values()])


def mean_ci(comparison: str, x: np.ndarray) -> dict:
    mean = float(x.mean())
    half = 1.96 * x.std(ddof=1) / math.sqrt(len(x))
    return {"comparison": comparison, "mean": mean, "ci95_low": mean - half, "ci95_high": mean + half}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reps", type=int, required=True)
    ap.add_argument("--calibration-reps", type=int, default=40)
    ap.add_argument("--users", type=int, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--family", default="f1")
    args = ap.parse_args(argv)
    try:
        p_correct = response_family(args.family)
    except (KeyError, PermissionError) as exc:
        ap.error(str(exc))
    if min(args.reps, args.calibration_reps) < 1 or args.users < 40 or args.users % len(PRESETS):
        ap.error(f"need positive replicate counts and at least 40 users in multiples of {len(PRESETS)}")
    if args.seed < 0:
        ap.error("seed must be nonnegative")
    if args.out.exists() and any(args.out.iterdir()):
        ap.error(f"{args.out} is not empty: a new run beside an old result would be misread")

    late_config = Config(users_per_preset=args.users // len(PRESETS), family=args.family)
    config = {k: v for k, v in vars(args).items() if k != "out"}
    config.update(targets=TARGETS, looks=LOOKS, gate=GATE, calibration_bracket=BRACKET,
                  calibration_tolerance=TOLERANCE, calibration_max_steps=MAX_STEPS,
                  workers=WORKERS, served_config=asdict(late_config))
    freeze = pip_freeze()
    calibration_seeds, seeds = study_seeds(args.seed, args.calibration_reps, args.reps)
    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        collect = partial(collect_pairs, family=args.family, limit=LOOKS[-1])
        pooled = [pair for pairs in pool.map(collect, [args.users] * len(calibration_seeds), calibration_seeds)
                  for pair in pairs]
        shifts = [calibrate(target, pooled, p_correct) if target else 0.0 for target in TARGETS]
        config["item_shifts"] = shifts
        # The ungated variants sit at the edge of the margin the gate tests, which is marginal.
        served_shift = config["served_shift"] = shifts[TARGETS.index(GATE["margin"])]
        raw = json.dumps(config, indent=2).encode()
        ran = manifest(raw, args.seed, freeze)
        evaluate_seed = partial(evaluate, users=args.users, family=args.family, shifts=shifts, looks=LOOKS)
        rows = [[] for _ in shifts]
        for k, evaluated in enumerate(pool.map(evaluate_seed, seeds)):
            for target, row, group in zip(TARGETS, evaluated, rows):
                group.append({"replicate": k, "target_marginal_shift": target, **row})

    summary = [{"target_marginal_shift": target, "item_shift": shift, **summarize(group)}
               for target, shift, group in zip(TARGETS, shifts, rows)]
    ungated = late_levels(replace(late_config, variant_shift=served_shift, variant_scored=True), args.seed)
    unshifted = late_levels(replace(late_config, variant_shift=0.0, variant_scored=True), args.seed)
    procedural = late_levels(late_config, args.seed)
    served = [mean_ci(label, values) for label, values in (
        ("ungated", ungated), ("procedural", procedural), ("difference", ungated - procedural),
        ("shift_only", ungated - unshifted),
    )]
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (("gate", [row for group in rows for row in group]), ("summary", summary), ("served_level", served)):
        write_csv(data, args.out / f"{name}.csv", list(data[0]))
    (args.out / "config.json").write_bytes(raw)
    (args.out / "environment.txt").write_bytes(freeze)
    (args.out / "manifest.json").write_text(json.dumps(ran, indent=2) + "\n", encoding="utf-8")
    for row in summary + served:
        print(row)


if __name__ == "__main__":
    main()
