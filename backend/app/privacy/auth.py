"""Bearer authorization shared by the routes."""

import re
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from hmac import compare_digest
from typing import Annotated

from fastapi import Header, HTTPException

from .consent_store import decisions, read_credential
from .telemetry_store import consent_dir, is_tombstoned, telemetry_lock, user_key

Authorization = Annotated[str | None, Header()]


def unauthorized() -> HTTPException:
    return HTTPException(401, "invalid credentials", headers={"WWW-Authenticate": "Bearer"})


def require_user(user_id: str, authorization: str | None) -> str:
    match = re.fullmatch(r"(?i:Bearer) ([A-Za-z0-9_-]{43})", authorization or "")
    if match is None:
        raise unauthorized()
    try:
        key = user_key(user_id)
    except ValueError:
        raise unauthorized() from None
    try:
        saved = read_credential(key)
    except OSError:
        raise store_busy() from None
    digest = sha256(match[1].encode()).hexdigest()
    if not compare_digest(saved or "0" * 64, digest) or saved is None:
        raise unauthorized()
    return key


@contextmanager
def active_user(key: str) -> Iterator[None]:
    """Serialize a user operation with consent changes and the erasure marker."""
    try:
        with telemetry_lock(consent_dir()):
            if is_tombstoned(key):
                raise unauthorized()
            yield
    except (OSError, UnicodeError):
        raise store_busy() from None


def require_consent(key: str, purpose: str) -> int:
    grant = decisions(key)[1].get(purpose)
    if not grant:
        raise HTTPException(403, {"code": f"{purpose}_consent_required"})
    return grant


def store_busy(detail: str = "user data store unavailable") -> HTTPException:
    return HTTPException(503, detail, headers={"Retry-After": "1"})
