"""Retention: drop telemetry events and coach chat turns received more than N days ago, and task
registries (GET /v1/tasks/next's per-user files) and state bus files (BE-11) nobody touched for
N days.

Run from the repo root (e.g. daily from cron):  python -m backend.app.privacy.retention --days 30
In the container (WORKDIR /srv is the repo root there too):
    docker compose exec backend python -m backend.app.privacy.retention --days 30
Prints one JSON line:
{"files", "kept", "dropped", "undated", "removed_files", "coach": {...}, "registries_removed",
 "state_bus_removed"}.
The top-level counts are the telemetry store's; "coach" has the same counts for the chat history
(COACH_DIR); "registries_removed" and "state_bus_removed" count idle per-user files deleted. "dropped" counts expired
lines; "undated" counts lines with no readable received_at, which are also removed. No FastAPI
here: another server can import purge_expired.
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Relative, so the module runs as `backend.app.privacy.retention` from the repo root and
# imports as `app.privacy.retention` inside the server and the tests.
from .telemetry_store import LockTimeout, coach_dir, state_bus_dir, telemetry_dir, telemetry_lock

# GDPR Art 5(1)(e) storage limitation; the period README.md promises for raw telemetry.
DEFAULT_DAYS = 30
log = logging.getLogger(__name__)


def configured_days() -> int:
    """The one retention setting: env RETENTION_DAYS (whole days, at least 1), else DEFAULT_DAYS.
    This CLI's default, and the server's task registry (dynamic_cache.api passes it to the
    dispatcher, which drops registries idle that long), both read it."""
    raw = os.environ.get("RETENTION_DAYS", "").strip()
    if not raw:
        return DEFAULT_DAYS
    try:
        days = int(raw)
    except ValueError:
        days = 0
    if days < 1:
        raise ValueError(f"RETENTION_DAYS must be a whole number of days, at least 1; got {raw!r}")
    return days


def _received_at(line: str) -> datetime | None:
    try:
        ts = datetime.fromisoformat(json.loads(line)["received_at"])
    except (ValueError, KeyError, TypeError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _keep(lines: list[str], cutoff: datetime) -> tuple[list[str], int]:
    """Lines received at or after `cutoff`, and how many lines had no readable date.

    An undated line is not kept: retention must not hold forever what it cannot date.
    """
    kept, undated = [], 0
    for line in lines:
        ts = _received_at(line)
        if ts is None:
            undated += 1
        elif ts >= cutoff:
            kept.append(line)
    return kept, undated


def purge_expired(
    directory: Path,
    days: int,
    now: datetime | None = None,
    on_wait: Callable[[], None] | None = None,
) -> dict[str, int]:
    """Rewrite every `*.jsonl` in `directory` without lines older than `days`.

    Raises LockTimeout if the lock stays busy; files already done stay done.
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    report = {"files": 0, "kept": 0, "dropped": 0, "undated": 0, "removed_files": 0}
    if not directory.is_dir():
        return report
    try:
        with telemetry_lock(directory, on_wait=on_wait):
            for left in directory.glob("*.jsonl.tmp"):  # a rewrite cut short: the original still stands
                left.unlink(missing_ok=True)
    except LockTimeout:
        raise
    except OSError as exc:
        log.warning("retention could not remove a leftover file (%s)", type(exc).__name__)
    for path in sorted(directory.glob("*.jsonl")):
        # One file per lock hold, so ingest waits for one rewrite, not the whole sweep.
        try:
            with telemetry_lock(directory, on_wait=on_wait):
                if not path.is_file():  # deleted by the privacy route since the glob
                    continue
                lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
                kept, undated = _keep(lines, cutoff)
                report["files"] += 1
                report["kept"] += len(kept)
                report["undated"] += undated
                report["dropped"] += len(lines) - len(kept) - undated
                if not kept:
                    path.unlink()
                    report["removed_files"] += 1
                elif len(kept) < len(lines):
                    tmp = path.with_name(path.name + ".tmp")
                    tmp.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
                    os.replace(tmp, path)
        except LockTimeout:
            raise
        except (OSError, UnicodeError, RecursionError) as exc:
            log.warning("retention skipped one file (%s)", type(exc).__name__)
    return report


def _days(value: str) -> int:
    days = int(value)
    if days < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return days


def _say_waiting() -> None:
    print("retention: waiting for the telemetry lock", file=sys.stderr, flush=True)


def sweep(days: int, on_wait: Callable[[], None] | None = None) -> dict:
    from dynamic_cache.cache_dispatcher import default_registry_dir, purge_idle

    report = {}
    failures = []
    for name, purge, directory in (
        ("telemetry", purge_expired, telemetry_dir()),
        ("coach", purge_expired, coach_dir()),
        ("registries_removed", purge_idle, default_registry_dir()),
        ("state_bus_removed", purge_idle, state_bus_dir()),
    ):
        try:
            if purge is purge_idle:
                report[name] = purge(directory, days)
            elif name == "coach":
                report[name] = purge(directory, days, on_wait=on_wait)
            else:
                report.update(purge(directory, days, on_wait=on_wait))
        except OSError:
            failures.append(name)
    if failures:
        raise OSError("retention unavailable for " + ", ".join(failures))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.app.privacy.retention", description=__doc__
    )
    parser.add_argument("--days", type=_days, default=None, help="default: env RETENTION_DAYS, else 30")
    args = parser.parse_args(argv)
    try:
        days = args.days if args.days is not None else configured_days()
    except ValueError as e:
        print(f"retention: {e}", file=sys.stderr)
        return 2
    try:
        report = sweep(days, on_wait=_say_waiting)
    except OSError as e:
        print(f"retention: {e}; run again later", file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
