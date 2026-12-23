"""Does a real LLM write usable matrix variants? Plan: docs/paper/llm-variants-plan.md.

python -m sim.llm_matrix generate --out replies.jsonl   (calls Claude Code in headless mode)
python -m sim.llm_matrix analyse replies.jsonl --out results/paper/llm-matrix
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from dynamic_cache.cache_dispatcher import NEUTRAL
from dynamic_cache.generators import generate
from dynamic_cache.generators.matrix import ATTRS, radicals
from dynamic_cache.llm_worker import (
    VARIANTS_PER_CALL, VariantParseError, build_prompt, check_variant, parse_variants, reference,
    response_schema, template_id, variant_id,
)

from .run import write_csv

MODEL, EFFORT = "claude-sonnet-5-6", "medium"
LEVELS, CALLS_PER_LEVEL, COUNT = (0.0, 0.3, 0.5, 0.8, 1.0), 10, VARIANTS_PER_CALL["matrix"]
WORKERS, ATTEMPTS, TIMEOUT_S = 3, 3, 300
KEEP = ("result", "is_error", "duration_ms", "num_turns", "stop_reason", "usage", "modelUsage")


def ask(level: float, cwd: str) -> dict:
    system, contents = build_prompt("matrix", reference(NEUTRAL, "matrix", level), level, COUNT)
    system += " Response schema: " + json.dumps(response_schema("matrix", COUNT))
    cmd = [shutil.which("claude") or "claude", "-p", "--model", MODEL, "--effort", EFFORT, "--output-format", "json", "--tools", "",
           "--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--system-prompt", system]
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    for attempt in range(1, ATTEMPTS + 1):
        try:
            done = subprocess.run(cmd, input=contents[0]["parts"][0]["text"], capture_output=True, encoding="utf-8",
                                  cwd=cwd, env=env, timeout=TIMEOUT_S)
            reply = json.loads(done.stdout)
        except (subprocess.TimeoutExpired, ValueError):
            continue
        if done.returncode == 0 and not reply.get("is_error"):
            return {"attempts": attempt, **{k: reply.get(k) for k in KEEP}}
    raise RuntimeError(f"no reply at level {level} after {ATTEMPTS} attempts")


def generate_replies(out: Path, calls: list[float]) -> None:
    if out.exists():
        raise SystemExit(f"{out} exists: replies are never overwritten")
    version = subprocess.run([shutil.which("claude") or "claude", "--version"], capture_output=True, text=True).stdout.strip()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as cwd, ThreadPoolExecutor(WORKERS) as pool, out.open("w", encoding="utf-8", newline="\n") as f:
        for i, (level, reply) in enumerate(zip(calls, pool.map(lambda lv: ask(lv, cwd), calls))):
            f.write(json.dumps({"call": i, "level": level, "model": MODEL, "effort": EFFORT, "cli": version, **reply}) + "\n")
            f.flush()


def solved(payload: dict) -> list[dict]:
    p = payload["params"]
    return [p["options"][p["answer"]] if c is None else c for c in p["cells"]]


def rule_pattern(payload: dict) -> str:
    cells = solved(payload)
    out = []
    for attr in ATTRS:
        rows = [[cells[3 * r + c][attr] for c in range(3)] for r in range(3)]
        if len({v for row in rows for v in row}) == 1:
            out.append("fixed")
        elif all(len(set(row)) == 1 for row in rows):
            out.append("row")
        else:
            out.append("progression" if rows[0] == rows[1] == rows[2] else "distribution")
    return "/".join(out)


def grid(payload: dict) -> str:
    """The solved 3x3 grid: two puzzles with one grid differ only in their options."""
    return json.dumps(solved(payload), sort_keys=True)


def mixed_colours(payload: dict) -> int:
    """1 if the answer options differ in colour, so colour alone rules some out."""
    return int(len({o["color"] for o in payload["params"]["options"]}) > 1)


def repeats(grids: list[str]) -> int:
    return len(grids) - len(set(grids))


def entropy(patterns: list[str]) -> float:
    n = len(patterns)
    return -sum(c / n * math.log2(c / n) for c in Counter(patterns).values())


def check(replies: list[dict]) -> list[dict]:
    """One row per requested puzzle, in call order."""
    rows, template = [], template_id("matrix", MODEL)
    for r in replies:
        ref = reference(NEUTRAL, "matrix", r["level"])
        # ids are content hashes: the example's own id marks a copy of it
        seen = {row["task_id"] for row in rows if row["task_id"]} | {variant_id("matrix", ref["params"], template)[0]}
        try:
            variants, missing = parse_variants(r["result"] or "", COUNT), "missing"
        except VariantParseError:
            variants, missing = [], "parse"
        for k in range(COUNT):
            row = {"call": r["call"], "level": r["level"], "slot": k, "outcome": missing, "detail": "", "features_match": "",
                   "pattern": "", "grid": "", "mixed_colours": "", "answer": "", "n_options": "", "task_id": ""}
            rows.append(row)
            if k >= len(variants):
                continue
            payload, reason, problems = check_variant("matrix", variants[k], ref, template)
            row["detail"] = "; ".join(problems)[:300]
            if reason in (None, "shape", "content"):  # past the solver: exactly one correct answer
                row["features_match"] = int(radicals({"params": variants[k]}) == radicals(ref))
                row["grid"] = grid({"params": variants[k]})
            if payload is None:
                row["outcome"] = reason
            elif payload["task_id"] in seen:
                row["outcome"] = "duplicate"
            else:
                seen.add(payload["task_id"])
                row.update(outcome="accepted", task_id=payload["task_id"], pattern=rule_pattern(payload),
                           mixed_colours=mixed_colours(payload),
                           answer=payload["params"]["answer"], n_options=len(payload["params"]["options"]))
    return rows


def match_ci(rows: list[dict]) -> tuple[float, float, float]:
    """Share of solvable puzzles with the requested features, with a 95% bootstrap interval over calls within level."""
    calls: dict[tuple, list[int]] = {}
    for r in rows:
        c = calls.setdefault((r["level"], r["call"]), [0, 0])
        c[0] += r["features_match"] == 1
        c[1] += r["features_match"] != ""
    rng, total = np.random.default_rng(0), np.zeros((4000, 2))
    for level in sorted({k[0] for k in calls}):
        a = np.array([v for k, v in calls.items() if k[0] == level])
        total += a[rng.integers(len(a), size=(4000, len(a)))].sum(axis=1)
    n, d = np.sum(list(calls.values()), axis=0)
    if not d:
        return (float("nan"),) * 3
    total = total[total[:, 1] > 0]  # a draw with no solvable puzzle has no share
    return n / d, *np.percentile(total[:, 0] / total[:, 1], [2.5, 97.5])


def procedural(level: float, n: int, n_grids: int, sets: int = 200) -> tuple[float, float, float, float]:
    """Means over sets of rule-generated puzzles with the level's features: number of patterns and
    entropy of `n` puzzles, repeated grids among `n_grids`. Last, the share of the whole pool with options of mixed colours."""
    want, pool, seed = radicals(reference(NEUTRAL, "matrix", level)), [], 0
    while len(pool) < 3000:
        item = generate("matrix", level, seed)
        seed += 1
        if radicals(item) == want:
            pool.append((rule_pattern(item), grid(item), mixed_colours(item)))
    rng = np.random.default_rng(0)
    draws = [[pool[i][0] for i in rng.integers(len(pool), size=n)] for _ in range(sets)]
    # without replacement: drawing one pool item twice would count as a repeat the generator did not make
    grids = [repeats([pool[i][1] for i in rng.choice(len(pool), n_grids, replace=False)]) for _ in range(sets)]
    return float(np.mean([len(set(d)) for d in draws])), float(np.mean([entropy(d) for d in draws])), float(np.mean(grids)), float(np.mean([p[2] for p in pool]))


def analyse(replies: list[dict]) -> tuple[list[dict], list[dict]]:
    rows, summary = check(replies), []
    for level in [None, *sorted({r["level"] for r in rows})]:
        part = [r for r in rows if level is None or r["level"] == level]
        got = [r for r in part if r["outcome"] == "accepted"]
        m = match_ci(part)
        count = Counter(r["outcome"] for r in part)
        row = {"level": "all" if level is None else level, "requested": len(part), "accepted": len(got),
               "yield": len(got) / len(part), "solvable": sum(r["features_match"] != "" for r in part),
               "feature_match": m[0], "match_low": m[1], "match_high": m[2],
               **{k: count[k] for k in ("parse", "missing", "schema", "solver", "shape", "content", "duplicate")},
               "patterns": "", "entropy": "", "procedural_patterns": "", "procedural_entropy": "",
               "repeated_grids": "", "procedural_repeats": "",
               "mixed_colours": "", "procedural_mixed_share": "", "answers": ""}
        if level is not None and got:
            p = [r["pattern"] for r in got]
            grids = [r["grid"] for r in part if r["features_match"] == 1]  # like for like: the rule set has these features
            patterns, bits, repeated, mixed = procedural(level, len(p), len(grids))
            row.update(patterns=len(set(p)), entropy=entropy(p), procedural_patterns=patterns, procedural_entropy=bits,
                       repeated_grids=repeats(grids), procedural_repeats=repeated,
                       mixed_colours=sum(r["mixed_colours"] for r in got), procedural_mixed_share=mixed,
                       answers=" ".join(str(sum(r["answer"] == a for r in got)) for a in range(got[0]["n_options"])))
        summary.append(row)
    return rows, summary


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="do", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--out", type=Path, required=True)
    g.add_argument("--trial", action="store_true", help="one call only, to check the plumbing")
    a = sub.add_parser("analyse")
    a.add_argument("replies", type=Path)
    a.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    if args.do == "generate":
        # levels interleaved, so a drift during the run does not look like an effect of level
        generate_replies(args.out, [0.5] if args.trial else list(LEVELS) * CALLS_PER_LEVEL)
        return
    rows, summary = analyse([json.loads(line) for line in args.replies.read_text(encoding="utf-8").splitlines()])
    args.out.mkdir(parents=True, exist_ok=True)
    for name, data in (("puzzles", rows), ("summary", summary)):
        write_csv(data, args.out / f"{name}.csv", list(data[0]))
    for row in summary:
        print({k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()})


if __name__ == "__main__":
    main()
