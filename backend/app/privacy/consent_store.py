"""Credential and consent files, sharing the consent directory's lock."""

import json
import os
import secrets
import time
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Literal
from uuid import uuid4 as _new_id

from .telemetry_store import (
    StoreUnavailable, consent_dir, delete_user, is_tombstoned, telemetry_lock,
    tombstone_path,
)

Purpose = Literal["telemetry", "coach", "model_training"]
AgeBand = Literal["under_16", "16_17", "18_plus"]
PURPOSES = ("telemetry", "coach", "model_training")
ALLOWED = {"under_16": (), "16_17": PURPOSES[:2], "18_plus": PURPOSES}
REGISTER_LIMIT = 100
REGISTER_WINDOW = 3600


class RegistrationLimited(Exception):
    pass


def credential_path(key: str) -> Path:
    return consent_dir() / f"{key}.credential"


def _write(path: Path, content: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def register_user() -> tuple[str, str]:
    directory = consent_dir()
    with telemetry_lock(directory):
        rate = directory / ".registration"
        now = int(time.time())
        window = now // REGISTER_WINDOW
        try:
            saved_window, hits = json.loads(rate.read_text(encoding="utf-8"))
        except TypeError:
            raise StoreUnavailable("invalid registration count") from None
        except FileNotFoundError:
            saved_window, hits = window, 0
        if type(saved_window) is not int or type(hits) is not int or hits < 0:
            raise StoreUnavailable("invalid registration count")
        if window > saved_window:
            saved_window, hits = window, 0
        if hits >= REGISTER_LIMIT:
            raise RegistrationLimited((saved_window + 1) * REGISTER_WINDOW - now)
        key = str(_new_id())
        path = credential_path(key)
        if is_tombstoned(key) or path.exists():
            raise StoreUnavailable("registration unavailable")
        token = secrets.token_urlsafe(32)
        _write(path, sha256(token.encode()).hexdigest())
        try:
            _write(rate, json.dumps([saved_window, hits + 1]))
        except OSError:
            path.unlink()
            raise
        return key, token


def read_credential(key: str) -> str | None:
    try:
        return credential_path(key).read_text(encoding="ascii")
    except (FileNotFoundError, UnicodeError):
        return None


def decisions(key: str) -> tuple[AgeBand | None, dict[str, int]]:
    """Replay under the consent lock. A grant's line number identifies it across a coach turn."""
    age = None
    grants = {}
    try:
        stream = (consent_dir() / f"{key}.jsonl").open("rb")
    except FileNotFoundError:
        return age, grants
    with stream:
        for number, line in enumerate(stream, 1):
            try:
                row = json.loads(line)
                band, purpose = row["age_band"], row["purpose"]
                if row["user_id"] != key or band not in ALLOWED or purpose not in PURPOSES:
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError):
                # A torn row may have withdrawn any grant. Keep prior age restrictions.
                grants.clear()
                continue
            if age != "under_16":
                age = band
            for other in PURPOSES:
                if other not in ALLOWED[age]:
                    grants.pop(other, None)
            if (
                row.get("granted") is True and purpose in ALLOWED[age]
                and row.get("record") == "consent" and row.get("policy_version") and row.get("received_at")
            ):
                grants[purpose] = number
            else:
                grants.pop(purpose, None)
    return age, grants


def consent_snapshot(key: str) -> dict:
    age, grants = decisions(key)
    return {"user_id": key, "age_band": age, "purposes": {p: p in grants for p in PURPOSES}}


def coach_grant(key: str) -> int | None:
    return None if is_tombstoned(key) else decisions(key)[1].get("coach")


def append_consent(key: str, purpose: Purpose, granted: bool, age_band: AgeBand, policy_version: str) -> str | None:
    """Append under the consent lock and return a refusal code when applicable."""
    current = consent_snapshot(key)
    if current["age_band"] == "under_16" and age_band != "under_16":
        return "age_band_locked"
    allowed = ALLOWED[age_band]
    base = {
        "record": "consent", "user_id": key, "received_at": datetime.now(timezone.utc).isoformat(),
        "age_band": age_band, "policy_version": policy_version,
    }
    rows = [
        {**base, "purpose": other, "granted": False}
        for other, active in current["purposes"].items()
        if active and other != purpose and other not in allowed
    ]
    refused = granted and purpose not in allowed
    rows.append({**base, "purpose": purpose, "granted": granted and not refused})
    with (consent_dir() / f"{key}.jsonl").open("a+b") as f:
        if f.tell():
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                f.write(b"\n")
        f.write(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
        f.flush()
        os.fsync(f.fileno())
    if refused:
        return "consent_age_restricted"
    return None


def erase_registered_user(key: str) -> dict[str, int]:
    with telemetry_lock(consent_dir()):
        path = tombstone_path(key)
        if not path.exists():
            _write(path, datetime.now(timezone.utc).isoformat())
    counts = delete_user(key)
    with telemetry_lock(consent_dir()):
        ledger = consent_dir() / f"{key}.jsonl"
        if ledger.exists():
            ledger.unlink()
            counts["deleted_files"] += 1
        credential = credential_path(key)
        if credential.exists():
            credential.unlink()
            counts["deleted_files"] += 1
    return counts
