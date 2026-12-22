from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.privacy.auth import Authorization, active_user, require_user, store_busy
from app.privacy.consent_store import (
    AgeBand, Purpose, RegistrationLimited, append_consent, consent_snapshot, erase_registered_user,
    register_user,
)

from app.privacy.telemetry_store import (
    EXPORT_MAX_BYTES,
    ID_PATTERN,
    ExportTooLarge,
    LockTimeout,
    StoreUnavailable,
    export_user,
)

router = APIRouter()

UserId = Annotated[str, Query(pattern=ID_PATTERN)]


@router.post("/v1/user/register", status_code=201)
def register() -> dict[str, str]:
    try:
        user_id, token = register_user()
    except RegistrationLimited as exc:
        raise HTTPException(429, "registration limit reached", headers={"Retry-After": str(exc.args[0])})
    except (OSError, ValueError, StoreUnavailable):
        raise store_busy() from None
    return {"user_id": user_id, "token": token}


class ConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: Annotated[str, Field(pattern=ID_PATTERN)]
    purpose: Purpose
    granted: StrictBool
    age_band: AgeBand
    policy_version: Annotated[str, Field(min_length=1, max_length=64)]


@router.get("/v1/user/consent")
def get_consent(user_id: UserId, authorization: Authorization = None) -> dict:
    key = require_user(user_id, authorization)
    with active_user(key):
        return consent_snapshot(key)


@router.post("/v1/user/consent")
def post_consent(req: ConsentRequest, authorization: Authorization = None) -> dict:
    key = require_user(req.user_id, authorization)
    with active_user(key):
        code = append_consent(key, req.purpose, req.granted, req.age_band, req.policy_version)
        if code:
            raise HTTPException(409 if code == "age_band_locked" else 403, {"code": code})
        return consent_snapshot(key)


@router.delete("/v1/user/telemetry", responses={503: {}})
def delete_telemetry(user_id: UserId, authorization: Authorization = None) -> dict[str, int]:
    """Delete everything stored for this id and say exactly what was removed."""
    try:
        key = require_user(user_id, authorization)
        return erase_registered_user(key)
    except LockTimeout:
        raise store_busy()
    except (StoreUnavailable, OSError, ValueError):
        # Some data may already be gone; repeating the delete finishes the job.
        raise store_busy("a user data store is unavailable; retry the delete") from None


@router.get(
    "/v1/user/export",
    response_class=Response,
    responses={404: {}, 413: {"description": f"export over {EXPORT_MAX_BYTES} bytes"}, 503: {}},
)
def export_telemetry(user_id: UserId, authorization: Authorization = None) -> Response:
    """Export telemetry, chat, consent decisions and registered store records."""
    try:
        key = require_user(user_id, authorization)
        with active_user(key):
            data = export_user(key)
    except (StoreUnavailable, ValueError):
        raise store_busy("a user data store is unavailable; retry the export") from None
    except ExportTooLarge as e:
        raise HTTPException(status_code=413, detail=str(e))
    if data is None:
        raise HTTPException(status_code=404, detail="nothing stored for this id")
    return Response(
        data,
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="{user_id.lower()}-my-data.jsonl"'
        },
    )
