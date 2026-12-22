"""python -m sim.run --config sim/configs/smoke.json --seed 1 --out results/smoke/1

Writes trials.csv (one row per served or probe trial), steps.csv (every move of the served level),
manifest.json (what ran: git revision, seed, config, contract and environment hashes) and the hashed
config.json and environment.txt themselves, so every result can be traced and rerun.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

from .closed_loop import Config, run
from .families import response_family

ROOT = Path(__file__).resolve().parents[1]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def pip_freeze() -> bytes:
    return subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True, check=True).stdout


def manifest(config_bytes: bytes, seed: int, freeze: bytes) -> dict:
    return {
        "git_sha": git("rev-parse", "HEAD"),
        "git_dirty": bool(git("status", "--porcelain")),  # untracked counts: new code is code
        "seed": seed,
        "config_sha256": sha256(config_bytes),
        "contract_sha256": sha256((ROOT / "sim" / "CONTRACT.md").read_bytes().replace(b"\r\n", b"\n")),
        "f2_sha256": sha256((ROOT / "sim" / "families" / "f2.py").read_bytes().replace(b"\r\n", b"\n")),
        "env_sha256": sha256(freeze),
        "python": platform.python_version(),
    }


def write_csv(rows: list[dict], path: Path, fieldnames: list[str]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.out.exists() and any(args.out.iterdir()):
        ap.error(f"{args.out} is not empty: a new run beside an old summary.json would be misread")
    raw = args.config.read_bytes()
    cfg = Config.from_json(json.loads(raw))
    response_family(cfg.family)
    freeze = pip_freeze()
    ran = manifest(raw, args.seed, freeze)  # before the run: the code as it starts, and no wasted run if this fails
    steps: list[dict] = []
    rows = run(cfg, args.seed, steps=steps)
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(rows, args.out / "trials.csv", list(rows[0]))
    write_csv(steps, args.out / "steps.csv", ["user", "at", "old_level", "new_level"])
    (args.out / "config.json").write_bytes(raw)
    (args.out / "environment.txt").write_bytes(freeze)
    (args.out / "manifest.json").write_text(json.dumps(ran, indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows -> {args.out}")


if __name__ == "__main__":
    main()
