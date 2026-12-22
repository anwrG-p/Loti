# AGENTS.md

Instructions, conventions, and configuration for autonomous AI agents working in this repository.

## Agent skills

### Issue tracker

Issues and specs for this repo live as local markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Canonical triage roles mapped 1:1 (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context repo layout with canonical consumer vocabulary in `docs/GLOSSARY.md` and architecture decision records in `docs/adr/`. See `docs/agents/domain.md`.

## Project Architecture & Engineering Notes

- **Project**: Loti (CISTAC 1.0): cognitive training with Loti (coach) and Momo (dolphin: mood and celebrations); 5 skills (pillars) in the UI.
- **Frontend Stack**: Vite, React 18, TypeScript, Tailwind CSS with design tokens in `frontend/src/styles/tokens.css` (the classroom board: brand v2).
- **Centralized Docs**: All specs and architecture documents live under `docs/` (index: `docs/README.md`; vocabulary: `docs/GLOSSARY.md`; decisions: `docs/adr/`). Never link with `file:///`; `tests/test_docs_links.py` fails on it.
- **Verification Suite**: Run `cd frontend && npm run qa:checks` (`lint:tokens`, `lint:copy`, `check:contrast`, `test`, `build`).

## Backend

- **One API server**: `backend/app` (FastAPI). Run from the repo root: `uvicorn app.main:app --app-dir backend --reload` (port 8000; the Vite dev server proxies `/v1` to it). On Windows, `scripts/run_dev.ps1` starts it and the frontend.
- **One router per module**: `backend/app/main.py` mounts `app/api/routes/v1_telemetry.py`, `v1_privacy.py`, `dynamic_cache/api.py`, `ai_coach/api.py` and `brain_twin_jepa/api.py`. New routes go in the module, never in `main.py`.
- **Tests**: `pip install -r requirements.txt`, then `pytest -q` from the repo root runs every Python suite, `backend/tests` included.
- **Telemetry and privacy**: `backend/app/privacy/telemetry_store.py` owns the JSONL files (append, delete, export, the shared lock, id lowercasing) with no FastAPI; `v1_telemetry.py` and `v1_privacy.py` are thin wrappers. Retention: `python -m backend.app.privacy.retention --days 30` from the repo root, daily (see `scripts/README.md`).
- **Credentials and consent** (`docs/adr/0003-server-credentials-consent-and-erasure.md`): `POST /v1/user/register` gives a device its id and secret token; every route that takes a user id needs `Authorization: Bearer <token>`. Telemetry and the coach also need a consent stored in `CONSENT_DIR`, with an age band; under 16 none can be given. Run the API as **one process**: the locks are in-process. Retention also runs daily inside the server.
- **Config**: `CORS_ALLOW_ORIGINS` (comma-separated, default `http://localhost:5173`), `TELEMETRY_DIR` (default `data/raw/telemetry`), `STATE_BUS_DIR` (default `data/processed/state_bus`), `CLUSTER_MODEL_PATH` (default `models/clustering/gmm.json`), `TWIN_CHECKPOINT` (default `models/checkpoints/sat_jepa.pt`; both made by `python -m brain_twin_jepa.bootstrap`), `TEMPLATE_LIST_PATH` (default `data/processed/calib/templates.json`). See `backend/.env.example`. In `docker-compose.yml`, telemetry lives in the named volume `telemetry` (the image runs as uid 10001), not in the host folder.
- **Simulator** (`sim/`, read `sim/CONTRACT.md` first): seeded learners answer matrix tasks served by the real `Dispatcher`. `python -m sim.run --config sim/configs/smoke.json --seed 1 --out results/smoke/1`, then `python -m sim.analysis results/smoke/1/trials.csv`. `sim.analysis` also writes `curves.csv`; use `sim/configs/progress.json` for the paper figure. Run the paper gate and recovery studies with `python -m sim.gate_study` and `python -m sim.recovery`. `results/` is gitignored; each run writes a `manifest.json`. `sim/families/f2.py` is a sealed held-out family: never edit it to tune a result.
- **LLM matrix variants** from undecided templates are served with a matched procedural item when a match is available. Run `python -m dynamic_cache.gate_cli` to replay complete pairs and save final decisions. After a server restart, accepted templates count toward ability and rejected templates are skipped.
- **Payloads**: user-facing responses carry dimension ids, never brain-region names (spec U5: we don't measure your brain). The agent engine's internal state nodes stay internal.
