"""Check recovery of F1's additive item effects in the closed loop."""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from functools import partial
from pathlib import Path

import numpy as np
from scipy.stats import norm

from calib.lltm import UnidentifiedError, fit_lltm

from .closed_loop import Config, run
from .families import response_family
from .families.f1 import B_DIST, B_OPTIONS, B_VARY
from .run import manifest, pip_freeze, write_csv

TRUTH = {"n_vary_minus_one": B_VARY, "n_dist": B_DIST, "options_gt_four": B_OPTIONS}
Z95 = norm.ppf(0.975)
WORKERS = 3


def replicate(cfg: Config, seed: int, redraw: bool = False) -> dict:
    response_family(cfg.family)
    if cfg.family != "f1":
        raise ValueError("recovery is F1-only: the family must have F1's additive effects")
    rows = run(cfg, seed)
    correct = [r["correct"] for r in rows]
    if redraw:  # fresh answers to the same items, so no answer has influenced which items were served
        draws = np.random.default_rng([seed, 1]).random(len(rows))
        correct = [int(u < r["p_true"]) for u, r in zip(draws, rows)]
    # The centered ability penalty requires an intercept for F1's nonzero baseline difficulty.
    design = [[1, r["n_vary"] - 1, r["n_dist"], r["n_options"] > 4] for r in rows]
    try:
        fit = fit_lltm(design, correct, [r["user"] for r in rows])
        estimates, errors = fit.eta[1:], fit.se[1:]
        if not np.isfinite([estimates, errors]).all():
            raise RuntimeError("nonfinite estimates or standard errors")
        return {"status": "ok", "error": "", **{
            key: float(value)
            for effect, eta, se in zip(TRUTH, estimates, errors)
            for key, value in ((effect, eta), (f"{effect}_se", se))
        }}
    except (UnidentifiedError, ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
        return {"status": type(exc).__name__, "error": str(exc)}


def summarize(rows: list[dict]) -> list[dict]:
    successful = [r for r in rows if r["status"] == "ok"]
    n = len(successful)
    summary = []
    for effect, truth in TRUTH.items():
        estimates = np.array([r[effect] for r in successful])
        se = np.array([r[f"{effect}_se"] for r in successful])
        error = estimates - truth
        empirical_se = float(estimates.std(ddof=1)) if n > 1 else None
        coverage = float(np.mean(abs(error) <= Z95 * se)) if n else None
        summary.append({
            "effect": effect, "truth": truth, "reps": len(rows), "successful": n, "failed": len(rows) - n,
            "mean_estimate": float(estimates.mean()) if n else None,
            "bias": float(error.mean()) if n else None,
            "empirical_se": empirical_se,
            "rmse": float(np.sqrt(np.mean(error**2))) if n else None,
            "mean_model_se": float(se.mean()) if n else None,
            "coverage95": coverage,
            "bias_mcse": empirical_se / np.sqrt(n) if n > 1 else None,
            "coverage_mcse": np.sqrt(coverage * (1 - coverage) / n) if n else None,
        })
    return summary


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    for arg in ("reps", "users", "trials", "seed"):
        ap.add_argument(f"--{arg}", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--family", default="f1")
    ap.add_argument("--redraw", action="store_true", help="redraw the answers, to isolate the effect of adaptive selection")
    args = ap.parse_args(argv)
    try:
        response_family(args.family)
    except (KeyError, PermissionError) as exc:
        ap.error(str(exc))
    if args.family != "f1":
        ap.error("recovery is F1-only: the family must have F1's additive effects")
    if min(args.reps, args.users, args.trials) < 1 or args.seed < 0:
        ap.error("reps, users and trials must be positive and seed must be nonnegative")
    if args.out.exists() and any(args.out.iterdir()):
        ap.error(f"{args.out} is not empty: a new run beside an old result would be misread")

    cfg = Config(users_per_preset=args.users, trials=args.trials, presets=("stationary",), family=args.family)
    raw = json.dumps({**asdict(cfg), "reps": args.reps, "seed": args.seed, "redraw": args.redraw}, indent=2).encode()
    freeze = pip_freeze()
    ran = manifest(raw, args.seed, freeze)
    seeds = [int(s.generate_state(1, dtype=np.uint64)[0]) for s in np.random.SeedSequence(args.seed).spawn(args.reps)]
    with ProcessPoolExecutor(max_workers=WORKERS) as pool:
        fits = pool.map(partial(replicate, cfg, redraw=args.redraw), seeds)
        rows = [{"replicate": k, "seed": seed, **fit} for k, (seed, fit) in enumerate(zip(seeds, fits))]
    summary = summarize(rows)
    fields = ["replicate", "seed", "status", "error"] + [k for effect in TRUTH for k in (effect, f"{effect}_se")]
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(rows, args.out / "recovery.csv", fields)
    write_csv(summary, args.out / "summary.csv", list(summary[0]))
    (args.out / "config.json").write_bytes(raw)
    (args.out / "environment.txt").write_bytes(freeze)
    (args.out / "manifest.json").write_text(json.dumps(ran, indent=2) + "\n", encoding="utf-8")
    for row in summary:
        print(row)


if __name__ == "__main__":
    main()
