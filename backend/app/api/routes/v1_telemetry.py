from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.privacy.auth import Authorization, active_user, require_consent, require_user, store_busy, unauthorized
from app.privacy.telemetry_store import ID_PATTERN, UserErased, append_events, user_key
from assessment_engine.anomaly_detector import detect_button_masher

# The anonymous device id (R13) and the session id. user_id is also a file name: no dots or
# slashes. The store lowercases it, so u1 and U1 are one user.
Id = Annotated[str, StringConstraints(pattern=ID_PATTERN)]
MetaKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,32}$")]
MetaValue = Annotated[str, StringConstraints(max_length=64)] | int | float | bool

Dimension = Literal[
    "working_memory",
    "pattern_induction",
    "executive_function",
    "spatial_orientation",
    "processing_speed",
    "episodic_memory",
]


class TelemetryEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    user_id: Id
    session_id: Id
    # 48 so the client item_id `${task_id}:${trial_index}` always fits the 64-char meta string limit.
    task_id: Annotated[str, StringConstraints(min_length=1, max_length=48)]
    trial_index: Annotated[int, Field(ge=0)]
    dimension: Dimension
    score_norm: Annotated[float, Field(ge=0, le=1)]
    response_time_ms: Annotated[float, Field(ge=0, le=600_000)]
    error_flag: bool
    error_burst: Annotated[int, Field(ge=0)]
    hesitation_jitter: Annotated[float, Field(ge=0)]
    keystroke_latency_ms: Annotated[float, Field(ge=0)] | None = None
    uncertainty_weight: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0
    confidence_score: Annotated[float, Field(ge=0.0, le=1.0)] = 1.0
    anomaly_flag: Annotated[str, StringConstraints(max_length=32)] | None = None
    trial_meta: Annotated[dict[MetaKey, MetaValue], Field(max_length=16)] = {}
    voice_opt_in: bool = False
    voice_latency_ms: Annotated[float, Field(ge=0)] | None = None
    vocal_pace_hz: Annotated[float, Field(ge=0)] | None = None
    client_ts: datetime

    @model_validator(mode="after")
    def voice_requires_opt_in(self):
        if not self.voice_opt_in and (
            self.voice_latency_ms is not None or self.vocal_pace_hz is not None
        ):
            raise ValueError("voice fields require voice_opt_in")
        return self


Batch = Annotated[list[TelemetryEvent], Field(min_length=1, max_length=100)]

# Mounted by app/main.py. The frontend tracker (frontend/src/features/assessment/telemetry) posts here.
# Thin wrapper: the append, the lock and the id lowercasing live in app.privacy.telemetry_store.
router = APIRouter()


@router.post("/v1/telemetry/event", status_code=202)
def ingest(body: TelemetryEvent | Batch, authorization: Authorization = None) -> dict[str, int]:
    # Sync handler, so it runs in the threadpool: waiting on the lock never stalls the event loop.
    events = body if isinstance(body, list) else [body]
    try:
        key = require_user(events[0].user_id, authorization)
        if any(user_key(event.user_id) != key for event in events):
            raise unauthorized()
        with active_user(key):
            require_consent(key, "telemetry")
            event_dicts = [e.model_dump(mode="json") for e in events]
            for ed in event_dicts:
                # The server's detector overwrites the client-supplied scores and flag.
                r = detect_button_masher(ed)
                ed["anomaly_flag"] = r.anomaly_type if r.is_anomaly else None
                ed["uncertainty_weight"] = r.uncertainty_weight if r.is_anomaly else 1.0
                ed["confidence_score"] = r.confidence_score if r.is_anomaly else 1.0
            accepted = append_events(event_dicts)
    except UserErased:
        raise unauthorized() from None
    except (OSError, ValueError):
        raise store_busy() from None
    return {"accepted": accepted}
