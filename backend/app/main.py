"""Loti API: the one FastAPI app (BE-00).

Run from the repo root: uvicorn app.main:app --app-dir backend --reload
"""

import logging
import os
import sys
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# app/ -> backend/ -> repo root, so the module packages (ai_coach, dynamic_cache, ...) import
# however uvicorn was started.
REPO_ROOT = str(Path(__file__).resolve().parents[2])
if REPO_ROOT not in sys.path:
    sys.path.append(REPO_ROOT)

from app.settings import load_env_file  # noqa: E402

# backend/.env, if it exists (GEMINI_API_KEY, ...). Real environment variables win; never required.
load_env_file()

from ai_coach.api import router as coach_module_router  # noqa: E402
from app.lifecycle import lifespan  # noqa: E402
from app.api.routes.v1_privacy import router as privacy_router  # noqa: E402
from app.api.routes.v1_telemetry import router as v1_telemetry_router  # noqa: E402
from brain_twin_jepa.api import router as brain_twin_router  # noqa: E402
from dynamic_cache.api import router as tasks_router  # noqa: E402

DEFAULT_CORS_ORIGINS = "http://localhost:5173"


def cors_origins() -> list[str]:
    """CORS_ALLOW_ORIGINS is a comma-separated list; the Vite dev server by default."""
    raw = os.environ.get("CORS_ALLOW_ORIGINS", DEFAULT_CORS_ORIGINS)
    return [o.strip() for o in raw.split(",") if o.strip()]


app = FastAPI(
    title="Loti API",
    description="Telemetry ingest and privacy, tasks, the coach, and the profile (each from its module).",
    version="1.4.0",
    # Modules register startup/shutdown hooks in app/lifecycle.py (the task worker process).
    lifespan=lifespan,
)

# Uvicorn's standard access log includes query strings, which can contain user ids.
logging.getLogger("uvicorn.access").disabled = True

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Retry-After", "Content-Disposition", "WWW-Authenticate"],
)

# Every module owns one router; new routes go in the module, never here. The v1_interop stand-ins
# are gone: BE-04, BE-06 and BE-11 replaced every one with its module route.
for router in (
    v1_telemetry_router,
    privacy_router,
    tasks_router,
    coach_module_router,
    brain_twin_router,
):
    app.include_router(router)
# The agent engine's /api routes were unmounted and deleted in BE-00 (recoverable from 1085ec8).


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Don't echo the input: it may hold NaN/Infinity, which can't be serialized as JSON.
    errors = [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.get("/")
def health_check():
    """Liveness only."""
    return {"status": "OPERATIONAL", "version": "1.4.0"}
