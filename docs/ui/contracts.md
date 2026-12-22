# Frontend–server API contracts

The types live in code, not here:
- **Telemetry event and task payload:** `frontend/src/features/assessment/telemetry/types.ts`, validated on the server by `backend/app/api/routes/v1_telemetry.py`.
- **App types:** `frontend/src/types/index.ts`.

`VITE_USE_MOCKS=true` (the default) uses local fixtures; `false` calls the server. The Vite dev server proxies `/v1` to `http://localhost:8000`.

## Registration and authorization

Call `POST /v1/user/register` with no body or authorization. A 201 returns `{user_id, token}`. The ID is a server-issued UUIDv4 and the token is a 43-character secret shown once. Keep the pair together. Old client-generated IDs cannot be claimed. The global limit is 100 registrations per hour.

Send `Authorization: Bearer <token>` on every route below. Keep the token out of URLs. Use `Content-Type: application/json` for POST bodies. GET and DELETE take query parameters only. IDs are case-insensitive. Responses are JSON except for the export download.

- 401 returns `{"detail":"invalid credentials"}` and `WWW-Authenticate: Bearer` for missing, bad, mismatched or erased credentials.
- 422 returns `{detail: [...]}` for invalid fields. Validation may run before authentication.
- 429 on registration or tasks returns `{detail}` with `Retry-After` in seconds.
- 503 returns `{detail}` and `Retry-After: 1` for unavailable storage or tasks.

## Consent

`GET /v1/user/consent?user_id=<id>` returns 200. A newly registered user receives this snapshot.

```json
{"user_id":"<id>","age_band":null,"purposes":{"telemetry":false,"coach":false,"model_training":false}}
```

`POST /v1/user/consent` takes exactly `{user_id, purpose, granted, age_band, policy_version}`. Send a JSON boolean for `granted`, a policy version string of 1–64 characters, and one of the three purpose keys above. A 200 returns the updated snapshot. Send `false` to withdraw. Only the decision is recorded for `model_training`. No training uses user data.

| Age band | Allowed grants |
| --- | --- |
| `under_16` | None. This ID cannot later declare an older band. |
| `16_17` | `telemetry`, `coach` |
| `18_plus` | All three |

A forbidden grant returns 403 with `{"detail":{"code":"consent_age_restricted"}}`. The server still records a denial and revokes any grants disallowed by the new age band. Read the snapshot again. An attempt to move up from `under_16` returns 409 with `detail.code = age_band_locked`. Withdrawal stops future use and leaves existing records in place.

## Telemetry and tasks

`POST /v1/telemetry/event` takes one event or 1–100 events for the same ID and returns 202 `{accepted}`. Mixed IDs return 401 without writing. Without telemetry consent it returns 403 with `detail.code = telemetry_consent_required`.

- Required fields are `user_id`, `session_id` (1–64 letters, digits, dash or underscore), `task_id` (1–48 characters), `trial_index` (nonnegative integer), `dimension`, `score_norm` (0–1), `response_time_ms` (0–600000), `error_flag` (boolean), `error_burst` (nonnegative integer), `hesitation_jitter` (nonnegative) and `client_ts` (ISO datetime).
- Optional fields are `keystroke_latency_ms`, `trial_meta` (up to 16 scalar entries), `voice_opt_in`, `voice_latency_ms` and `vocal_pace_hz`. Voice values require opt-in. The server overwrites `anomaly_flag`, `uncertainty_weight` and `confidence_score`.

`GET /v1/tasks/next?user_id=<id>` returns 200 `{task_id, dimension, schema_type, params, surface_seed}`. Optional filters are `schema_type`, `dimension`, `session_id`, `seq` (0–100000, default 0) and `inks` (`classic` by default or `cvd_safe`). The task quota is 120 per hour and 400 per day per ID. No telemetry grant is needed to get a task.

## Coach

`POST /v1/coach/chat` takes `{user_id, message, kind, transcript?, anomaly_flag?}`. Use `typed` or `choice` for kind. A transcript contains up to 200 `{from, text}` turns from `you` or `loti`. Message and turn text are 1–1000 characters. Missing coach consent returns 403 with `detail.code = coach_consent_required`, including in offline mode.

A 200 returns `{crisis, reply_source, message: {id, text, choices, pose?}}`. A provider moderation block during classification or generation returns `crisis: true` and `reply_source: "crisis_signpost"`. An in-flight answer can arrive after withdrawal. No further provider call starts for the turn and the exchange is discarded.

`GET /v1/coach/collaboration-score?user_id=<id>` returns 200 with `{status:"not_enough_data", evidence?}` or `{status:"ok", composite_score, dimension_scores, dimension_weights, growth_recommendation, evidence}`. Evidence contains `typed_turns` and `marked_turns`.

## Export and deletion

`GET /v1/user/export?user_id=<id>` returns 200 `application/x-ndjson` with `Content-Disposition: attachment; filename="<lowercase-id>-my-data.jsonl"`. Rows include telemetry, owned auxiliary files (`record: "file"`), chat (`coach_turn`), consent (`consent`), and registered stores (`task_registry`, `state_bus`) when present. Credentials are excluded. Empty exports return 404 and exports over 50 MiB return 413.

`DELETE /v1/user/telemetry?user_id=<id>` erases all those stores and the credential. A 200 returns `{deleted_events, deleted_chat_turns, deleted_files}` for this attempt, including the ledger and credential in the file count. Discard the pair after success. On 503 keep it and retry DELETE with the same token. Once marked for erasure, all other requests for that ID return 401. A successful delete leaves only a hashed-ID marker. See [ADR 0003](../adr/0003-server-credentials-consent-and-erasure.md).

## `GET /v1/dashboard/profile`

`GET /v1/dashboard/profile?user_id=<id>&h=<1..6>`. `h` is the forecast horizon in sessions (default 1); any other value is 422. The profile is computed from the user's stored telemetry on every call.

**Statuses:**
- 200 covers both profile shapes for an authenticated user.
- 413 means the stored telemetry is over the read limit.
- 503 + `Retry-After` means the store is busy; retry.

**Not enough data.** Returned when no session has scored any skill yet. A `collaboration` section may also be present when typed chat provides evidence.

```json
{"user_id": "u1", "status": "not_enough_data", "sessions": 0, "min_sessions": 1}
```

**OK.** Every key is always present. A section that cannot be computed is `null`, and its `*_reason` says why:

```json
{
  "user_id": "u1",
  "status": "ok",
  "sessions": 4,
  "min_sessions": 1,
  "pillars": {
    "focus":   {"latest": 62.1, "uncertainty": 14.2, "average": 58.4, "sessions": 4},
    "agility": {"latest": 51.0, "uncertainty": 20.1, "average": 49.7, "sessions": 4},
    "impulse": null,
    "memory":  {"latest": 75.0, "uncertainty": 34.6, "average": 60.0, "sessions": 2},
    "visual":  {"latest": 72.0, "uncertainty": 17.3, "average": 60.3, "sessions": 4}
  },
  "archetype": {"name": "Methodical solver", "confidence": 0.97, "model_id": "ea1e3e86bbd09c97"},
  "archetype_reason": null,
  "forecast": {"status": "ok", "validated": false, "mode": "shadow", "source": "synthetic: ...", "h": 1, "...": "BE-10 payload"},
  "forecast_reason": null,
  "collaboration": {"status": "not_enough_data"},
  "snapshots": [{"snapshot_id":"s1","timestamp_iso":"2026-11-01T10:50:00Z","trigger_event":"session_complete","profile_pct":{},"uncertainty_sigma":{},"cluster_id":"mixed"}],
  "fatigue_grid": [{"day_of_week":0,"time_of_day_bucket":"morning","mean_rt_ms":480,"error_rate":0.1,"session_count":1}],
  "why_this": [
    {"kind": "harder", "reason": "Memory Gauntlet got a little harder because your recent rounds went well.", "at": "2026-11-01T10:54:02+00:00"},
    {"kind": "style", "reason": "Your practice style reads as Methodical solver.", "at": "2026-11-01T10:50:00+00:00"}
  ]
}
```

**`pillars`.** The keys are the 5 skill ids. A skill no session has scored yet is `null`. All values are 0–100 points:
- `latest`: the most recent session's score.
- `uncertainty`: that session's 95% half-width. This is the app's own method (`pillars.ts`, ported to `brain_twin_jepa/features.py`), so the server and the UI agree. Hamza's Kalman filter is not used: its noise terms are fixed constants with no data behind them, so its sigma would claim precision nobody measured.
- `average`: the mean over every session that scored the skill.
- `sessions`: how many sessions scored it.

R12 still applies: the UI shows ranges only in "View as table".

**`archetype`.** The practice style, a plain consumer name from the clustering engine (BE-09), or "Mixed profile". It changes only after 3 finished sessions confirm a new style (the hysteresis gate). A session counts as finished once a later one starts, or after 30 minutes with no new answers. `confidence` is the style's posterior on the latest finished session. `archetype_reason` takes one of these values:
- `no_model`: no clustering model is installed.
- `invalid_model`: the model file does not load.
- `not_enough_data`: no finished session has scored all 5 skills yet.

**`forecast`** (R17, shadow mode). This is BE-10's twin forecast for the session `h` sessions ahead:
- It says `validated: false` and `mode: "shadow"` until `python -m brain_twin_jepa.validate` promotes the twin on real users (then `validated: true`, `mode: "live"`), plus the `source` its calibration came from.
- **The UI shows measured values only.** It must not draw this forecast until `validated` is true.
- Below 3 sessions it is `{"status": "not_enough_data", "validated": false, "mode": "shadow", ...}`.
- `null` with a `forecast_reason`: `no_model` (no checkpoint), `outdated_model` (a checkpoint from before the calibrated-range format: retrain), `not_installed` (no torch) or `invalid_model`.

**`collaboration`.** BE-06's score from the stored chat history, the same body as `GET /v1/coach/collaboration-score` (`{"status": "not_enough_data"}` until there is enough). `{"status": "unavailable"}` means the chat store was busy. Its archetype weights are not applied, because they assume cluster ids ordered from beginner to advanced, and the practice styles have no such order.

**`why_this`.** The last 5 adaptation decisions, newest first, as plain reasons with no numbers:
- `harder` / `easier`: a staircase moved the difficulty of one exercise.
- `style`: the practice style was set or changed.

**No brain-region names, ever** (U5). The keys are skill ids.

How the README names map: `profile_pct` is `pillars.*.latest`, `uncertainty_sigma` is `pillars.*.uncertainty`, `collab_score` is `collaboration` and `predictions` is `forecast`.

## `POST /v1/clustering/evaluate`

The body is `{"user_id": "<id>"}` and nothing else. Any other field is 422: the server clusters what it measured, never a vector a client sends.

The call runs the user's profile through the state bus (GMM posteriors, then the hysteresis gate) and answers:
- `200 {"user_id", "status": "ok", "archetype": {"name", "confidence", "model_id"}, "frames", "transition_occurred"}`. `frames` counts the finished sessions seen. `transition_occurred` is true only on the call whose new session confirmed a style change.
- `200 {"user_id", "status": "not_enough_data"}` before the first finished session that scored all 5 skills.
- `501 {"detail": "no clustering model is installed"}`.
- 413 and 503 as for the profile.

The models are made by `python -m brain_twin_jepa.bootstrap`, which `scripts/run_dev.ps1` and the Docker build run (see `scripts/README.md`).

## Dimensions and skills

Telemetry events carry one of 6 **dimension** keys: `working_memory`, `pattern_induction`, `executive_function`, `spatial_orientation`, `processing_speed`, `episodic_memory`. The UI never shows them. It shows the **5 skills** (pillars), which `frontend/src/features/insights/pillars.ts` computes from per-exercise scores (`taskScores.ts`). See the [glossary](../GLOSSARY.md) for which exercise feeds which skill.

*Rewritten 2026-10-31. The earlier version (7-dimension registry, `WhyThisTrail`, `BrainTwinProfile`, the requests to the backend team) is in git history.*
