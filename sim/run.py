"""python -m sim.run --config sim/configs/smoke.json --seed 1 --out results/smoke/1

Writes trials.csv (one row per served or probe trial) and manifest.json (what ran: git revision,
seed, config, contract and environment hashes), so every result can be traced and rerun.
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

ROOT = Path(__file__).resolve().parents[1]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def manifest(config_bytes: bytes, seed: int) -> dict:
    freeze = subprocess.run([sys.executable, "-m", "pip", "freeze"], capture_output=True).stdout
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


def write_csv(rows: list[dict], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    raw = args.config.read_bytes()
    rows = run(Config.from_json(json.loads(raw)), args.seed)
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(rows, args.out / "trials.csv")
    (args.out / "manifest.json").write_text(json.dumps(manifest(raw, args.seed), indent=2) + "\n", encoding="utf-8")
    print(f"{len(rows)} rows -> {args.out}")


if __name__ == "__main__":
    main()
