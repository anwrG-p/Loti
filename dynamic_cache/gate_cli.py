"""Replay the matrix template calibration gate over recorded matched pairs."""

import argparse
import json
import os
import sys
import time
from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from calib.gate import replay_gate
from .cache_dispatcher import (
    KEY_RE, default_registry_dir, read_template_lists, stored_doc, task_template, template_list_path,
)

_BACKEND = str(Path(__file__).resolve().parents[1] / "backend")
if _BACKEND not in sys.path:
    sys.path.append(_BACKEND)

from app.privacy.retention import configured_days  # noqa: E402
from app.privacy.telemetry_store import telemetry_lock  # noqa: E402
from brain_twin_jepa.telemetry_io import EventsTooLarge, read_events  # noqa: E402


def _started(path):
    """When each undecided template's study began, as the last run saw it."""
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")).get("started") or {})
    except (OSError, ValueError):
        return {}


def run(*, dry_run=False, looks=(200, 400, 600)):
    path = template_list_path()
    started, max_age = _started(path), configured_days() * 86400
    accepted, rejected = map(set, read_template_lists(path))
    rows, missing = defaultdict(list), defaultdict(Counter)
    # shortcut: a study must end within the telemetry retention (RETENTION_DAYS). Past it the oldest answers are
    # deleted, and testing the same look again on other pairs would add chances to accept: no decision then.
    for registry in sorted(default_registry_dir().glob("*.json")):
        person = registry.stem
        if not KEY_RE.fullmatch(person):
            continue
        pairs = []
        for pair in (stored_doc(registry) or {}).get("pairs", []):
            template = task_template(pair["variant"])
            if template and template.startswith("matrix:") and template not in accepted and template not in rejected:
                pairs.append((template, pair))
        if not pairs:
            continue

        answers = {}
        for event in read_events(person):
            task_id, error = event.get("task_id"), event.get("error_flag")
            if not isinstance(task_id, str) or not task_id.startswith("matrix-") or not isinstance(error, bool):
                continue
            try:
                received = datetime.fromisoformat(event["received_at"]).timestamp()
            except (KeyError, TypeError, ValueError, OSError, OverflowError):
                continue
            answers.setdefault(task_id, (received, not error))

        used = set()
        for template, pair in pairs:
            started[template] = min(started.get(template, pair["at"]), pair["at"])
            if pair["variant"] in used:
                continue  # the same content again, weeks later: its first answer is already counted
            used.add(pair["variant"])
            variant, control = answers.get(pair["variant"]), answers.get(pair["control"])
            if variant is None or control is None:
                arm = "both" if variant is None and control is None else "variant" if variant is None else "control"
                missing[template][arm] += 1
            else:
                rows[template].append((max(variant[0], control[0]), person, variant[1], control[1]))

    # Take the decision lock after reading telemetry, whose directory may share this lock.
    with nullcontext() if dry_run else telemetry_lock(path.parent):
        if not dry_run:
            accepted, rejected = map(set, read_template_lists(path))

        for template in sorted((rows.keys() | missing.keys()) - accepted - rejected):
            complete = sorted(rows[template], key=lambda row: row[0])
            people = [row[1] for row in complete]
            if time.time() - started[template] > max_age:
                print(f"{template} complete={len(complete)} decision=none: the study outlived the telemetry "
                      "retention. Raise RETENTION_DAYS and start again with a new prompt version.")
                continue
            # The gate tests the marginal shift: the difference between the two arms' overall accuracies, in
            # logits. That needs no per-person offset, even when learners differ in success rate.
            zeros = [0.0] * len(complete)
            result = replay_gate([row[2] for row in complete], [row[3] for row in complete],
                                 zeros, zeros, people, looks=looks)
            counts = Counter(people[:result.n or len(people)])
            effective = sum(counts.values()) ** 2 / sum(n * n for n in counts.values()) if counts else 0
            absent = missing[template]
            ci = "none" if result.ci is None else f"[{result.ci[0]:.4f}, {result.ci[1]:.4f}]"
            print(f"{template} complete={len(complete)} incomplete={sum(absent.values())} "
                  f"missing_variant={absent['variant']} missing_control={absent['control']} "
                  f"missing_both={absent['both']} effective_people={effective:.1f} "
                  f"decision={result.decision} delta={result.delta} CI={ci}")
            if result.decision in ("accept", "reject"):
                (accepted if result.decision == "accept" else rejected).add(template)

        if not dry_run and started:
            open_studies = {k: v for k, v in started.items() if k not in accepted | rejected}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"accepted": sorted(accepted), "rejected": sorted(rejected),
                                       "started": open_studies}), encoding="utf-8")
            os.replace(tmp, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="report decisions without saving them")
    args = parser.parse_args()
    try:
        run(dry_run=args.dry_run)
    except (OSError, ValueError, KeyError, TypeError, EventsTooLarge) as exc:
        parser.exit(1, f"gate replay failed ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
