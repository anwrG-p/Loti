"""GET /v1/tasks/next over HTTP: the frontend contract, filters, idempotency, privacy delete/export."""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import pytest
from backend.tests.auth_helpers import authenticated_client, enroll

from dynamic_cache import api, cache_dispatcher
from dynamic_cache.generators import DIMENSION_OF, SCHEMA_TYPES, validate_payload

URL = "/v1/tasks/next"
TASK_SOURCE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "features" / "assessment" / "tasks" / "taskSource.ts"
UUID = "3f2a9c1e-8b7d-4e6f-a5c4-1d2e3f4a5b6c"  # what getUserId() stores (crypto.randomUUID)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path / "telemetry"))
    d = api.make_dispatcher(registry_dir=lambda: tmp_path / "registry", background=False)
    previous = api.set_dispatcher(d)
    yield authenticated_client(monkeypatch, purposes=())
    api.set_dispatcher(previous)
    d.close()


# A port of taskSource.ts validTask(): the frontend drops anything this rejects.
FE_SCHEMA_TYPES = [
    "n_back", "stroop", "matrix", "mental_rotation", "relational", "tower", "ufov", "mst", "stop_signal", "pal", "flanker",
]
FE_DIMENSIONS = [
    "working_memory",
    "pattern_induction",
    "executive_function",
    "spatial_orientation",
    "processing_speed",
    "episodic_memory",
]
FE_TASK_ID = re.compile(r"^[\w:.-]{1,48}$", re.ASCII)


def valid_task(t) -> bool:
    return (
        isinstance(t, dict)
        and t.get("schema_type") in FE_SCHEMA_TYPES
        and t.get("dimension") in FE_DIMENSIONS
        and isinstance(t.get("task_id"), str)
        and bool(FE_TASK_ID.match(t["task_id"]))
        and isinstance(t.get("params"), dict)
    )


@pytest.mark.skipif(not TASK_SOURCE.is_file(), reason="frontend/ is not present")
def test_the_port_matches_task_source_ts():
    src = TASK_SOURCE.read_text(encoding="utf-8")
    # F-B lists them as Object.keys({ n_back: true, ... } satisfies Record<SchemaType, true>).
    listed = re.search(r"const SCHEMA_TYPES = Object\.keys\(\{([^}]*)\}", src).group(1)
    assert re.findall(r"(\w+): true", listed) == FE_SCHEMA_TYPES
    dims = re.search(r"const DIMENSIONS[^=]*=\s*\[([^\]]*)\]", src).group(1)
    assert re.findall(r"'(\w+)'", dims) == FE_DIMENSIONS
    assert "const TASK_ID = /^[\\w:.-]{1,48}$/" in src
    # The request it sends: user_id, plus inks=cvd_safe when the colour-blind setting is on (F-D),
    # so every other query parameter must stay optional.
    assert "`/v1/tasks/next?user_id=${encodeURIComponent(userId)}${cvd ? '&inks=cvd_safe' : ''}`" in src


@pytest.mark.parametrize("suffix", ["", "&inks=cvd_safe"])
def test_the_frontends_exact_request_gets_a_valid_task(client, suffix, monkeypatch):
    client = authenticated_client(monkeypatch, UUID, purposes=())
    r = client.get(f"{URL}?user_id={UUID}{suffix}")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    t = r.json()
    assert valid_task(t)
    assert set(t) == {"task_id", "dimension", "schema_type", "params", "surface_seed"}  # TaskPayload


def test_the_frontends_cvd_request_gets_black_ink_stroop(client, monkeypatch):
    client = authenticated_client(monkeypatch, UUID, purposes=())
    # what taskSource.ts sends with the setting on, until the battery reaches Stroop
    for _ in range(len(SCHEMA_TYPES)):
        t = client.get(f"{URL}?user_id={UUID}&inks=cvd_safe").json()
        if t["schema_type"] == "stroop":
            assert set(t["params"]["colors"]) == {"blue", "yellow", "red", "black"}
            return
    pytest.fail("no Stroop in one round of the battery")


@pytest.mark.parametrize("schema_type", SCHEMA_TYPES)
def test_every_schema_is_served_and_valid(client, schema_type):
    """All 11 schemas, F-B's Stop Light, Pair Finder and Arrow Focus included."""
    r = client.get(URL, params={"user_id": "u1", "schema_type": schema_type})
    assert r.status_code == 200
    t = r.json()
    assert validate_payload(t) == []  # the served schema and the solvers
    assert t["schema_type"] == schema_type and t["dimension"] == DIMENSION_OF[schema_type]
    assert set(t) == {"task_id", "dimension", "schema_type", "params", "surface_seed"}


@pytest.mark.parametrize("schema_type", ["stop_signal", "pal", "flanker"])
def test_the_frontend_accepts_the_new_exercises(client, schema_type):
    t = client.get(URL, params={"user_id": "u1", "schema_type": schema_type}).json()
    src = TASK_SOURCE.read_text(encoding="utf-8")  # the live list, not the port
    match = re.search(r"const SCHEMA_TYPES[^=]*=\s*\[([^\]]*)\]", src)
    if match:
        listed = re.findall(r"'(\w+)'", match.group(1))
    else:
        listed = re.findall(r"(\w+):\s*true", src)
    assert t["schema_type"] in listed


def test_dimension_filter(client):
    for _ in range(6):
        t = client.get(URL, params={"user_id": "u1", "dimension": "executive_function"}).json()
        assert t["schema_type"] in {"stroop", "tower", "stop_signal", "flanker"}


# --- Stroop inks: the colour-blind-safe preset ------------------------------------------------------


def _stroop(client, user, headers=None, **params):
    r = client.get(URL, headers=headers, params={"user_id": user, "schema_type": "stroop", **params})
    assert r.status_code == 200
    return r.json()


def test_inks_cvd_safe_serves_the_colour_blind_safe_stroop(client):
    t = _stroop(client, "u1", inks="cvd_safe")
    assert validate_payload(t) == []
    assert set(t["params"]["colors"]) == {"blue", "yellow", "red", "black"}
    assert set(_stroop(client, *enroll(client))["params"]["colors"]) == {"red", "green", "blue", "yellow"}  # default
    assert set(_stroop(client, *enroll(client), inks="classic")["params"]["colors"]) == {"red", "green", "blue", "yellow"}


@pytest.mark.parametrize("inks", ["pastel", "CVD_SAFE", "", "black"])
def test_unknown_inks_are_422(client, inks):
    assert client.get(URL, params={"user_id": "u1", "inks": inks}).status_code == 422


def test_inks_never_mix_in_the_pools(client):
    """The two presets fill separate pools, and a session replay keeps the preset it was served."""
    d = api.get_dispatcher()
    d.warm(schema_types=("stroop",), at=0.5, inks=cache_dispatcher.INKS)  # stocked pools to draw from
    for k in range(6):
        assert "black" in _stroop(client, *enroll(client), inks="cvd_safe")["params"]["colors"]
        assert "black" not in _stroop(client, *enroll(client))["params"]["colors"]
    stroop_pools = {key for key in d._pools if key[1] == "stroop"}
    assert {key[3] for key in stroop_pools} == {"classic", "cvd_safe"}
    assert sum(len(d._pools[key]) for key in stroop_pools) >= 2 * (cache_dispatcher.POOL_SIZE - 6)
    for key in stroop_pools:
        for entry in d._pools[key]:
            assert ("black" in json.loads(entry.body)["params"]["colors"]) == (key[3] == "cvd_safe")
    # Idempotency is per preset: the same session and seq with the other inks is another task.
    replay = enroll(client)
    a = _stroop(client, *replay, session_id="s1", seq=0, inks="cvd_safe")
    assert _stroop(client, *replay, session_id="s1", seq=0, inks="cvd_safe") == a
    b = _stroop(client, *replay, session_id="s1", seq=0)
    assert b["task_id"] != a["task_id"] and "black" not in b["params"]["colors"]


def test_inks_leave_other_schemas_alone(client):
    # n-back has no inks: both kinds of user draw from the one pool
    a = client.get(URL, params={"user_id": "u1", "schema_type": "n_back", "inks": "cvd_safe"})
    assert a.status_code == 200 and validate_payload(a.json()) == []
    assert {key[3] for key in api.get_dispatcher()._pools if key[1] == "n_back"} == {""}


@pytest.mark.parametrize(
    "params",
    [
        {"user_id": "u1", "schema_type": "go_no_go"},
        {"user_id": "u1", "dimension": "vibes"},
        {"user_id": "u1", "schema_type": "stroop", "dimension": "working_memory"},
        {"user_id": "u1", "session_id": "a.b"},
        {"user_id": "u1", "session_id": "s1", "seq": -1},
        {"user_id": "../u1"},
        {},
    ],
)
def test_bad_requests_are_422(client, params):
    assert client.get(URL, params=params).status_code == 422


def test_idempotent_per_user_and_session(client):
    q = {"user_id": "u1", "session_id": "sess-1", "seq": 0}
    a, b = client.get(URL, params=q), client.get(URL, params=q)
    assert a.status_code == b.status_code == 200 and a.content == b.content
    assert client.get(URL, params={**q, "seq": 1}).json()["task_id"] != a.json()["task_id"]
    # The id is case-insensitive (user_key), so U1 is the same user in the same session.
    assert client.get(URL, params={**q, "user_id": "U1"}).content == a.content


def test_no_fresh_task_is_503(client, monkeypatch):
    api.get_dispatcher().seed_source = lambda: 7
    assert client.get(URL, params={"user_id": "u1", "schema_type": "matrix"}).status_code == 200
    r = client.get(URL, params={"user_id": "u1", "schema_type": "matrix"})
    assert r.status_code == 503 and r.headers["retry-after"] == "1"


def test_delete_clears_the_registry(client, tmp_path, monkeypatch):
    other = authenticated_client(monkeypatch, "u2", purposes=())
    assert client.get(URL, params={"user_id": "u1", "session_id": "s1"}).status_code == 200
    assert other.get(URL, params={"user_id": "u2", "session_id": "s1"}).status_code == 200
    api.get_dispatcher().flush()
    reg = tmp_path / "registry"
    assert (reg / "u1.json").exists() and (reg / "u2.json").exists()

    r = client.delete("/v1/user/telemetry", params={"user_id": "U1"})
    assert r.status_code == 200 and r.json() == {"deleted_events": 0, "deleted_chat_turns": 0, "deleted_files": 2}
    assert not (reg / "u1.json").exists()
    assert (reg / "u2.json").exists()  # other users untouched
    assert api.get_dispatcher().export("u1") is None  # memory too, not only the file
    assert client.delete("/v1/user/telemetry", params={"user_id": "u1"}).status_code == 401
    assert "u1" not in api.limiter._hits


def test_export_includes_the_registry(client):
    assert client.get("/v1/user/export", params={"user_id": "u1"}).status_code == 404
    assert client.get(URL, params={"user_id": "u1", "session_id": "s1"}).status_code == 200
    r = client.get("/v1/user/export", params={"user_id": "u1"})
    assert r.status_code == 200
    rows = [json.loads(line) for line in r.text.splitlines()]
    assert len(rows) == 1 and rows[0]["record"] == "task_registry" and rows[0]["user_id"] == "u1"
    assert set(rows[0]["data"]) == {"v", "seen", "sessions", "schemas", "last"}


def test_export_puts_the_registry_after_the_events(client):
    event = {
        "user_id": "u1",
        "session_id": "s1",
        "task_id": "n_back-1-abc",
        "trial_index": 0,
        "dimension": "working_memory",
        "score_norm": 1.0,
        "response_time_ms": 500.0,
        "error_flag": False,
        "error_burst": 0,
        "hesitation_jitter": 1.0,
        "client_ts": "2026-10-31T12:00:00Z",
    }
    assert client.post("/v1/user/consent", json={
        "user_id": "u1", "purpose": "telemetry", "granted": True, "age_band": "18_plus", "policy_version": "v1",
    }).status_code == 200
    assert client.post("/v1/telemetry/event", json=event).status_code == 202
    client.get(URL, params={"user_id": "u1"})
    rows = [json.loads(line) for line in client.get("/v1/user/export", params={"user_id": "u1"}).text.splitlines()]
    assert rows[0]["task_id"] == "n_back-1-abc"
    # The stores follow the events; the state bus (BE-11) keeps a record for this user too.
    assert "task_registry" in [r.get("record") for r in rows[1:]]


def test_openapi_documents_the_payload(client):
    op = client.get("/openapi.json").json()["paths"][URL]["get"]
    assert "TaskPayload" in json.dumps(op["responses"]["200"])
    assert {p["name"] for p in op["parameters"]} == {"user_id", "schema_type", "dimension", "session_id", "seq", "inks", "authorization"}
    inks = next(p for p in op["parameters"] if p["name"] == "inks")
    assert inks["schema"]["enum"] == list(cache_dispatcher.INKS)
    assert [p["name"] for p in op["parameters"] if p["required"]] == ["user_id"]


# --- privacy: scoped hooks, the real registry, failures -------------------------------------------


def test_a_pre_existing_registry_file_outside_tmp_is_never_touched(client, tmp_path, monkeypatch):
    """Simulate the default repo folder outside the served registry."""
    from app.privacy.telemetry_store import delete_user, export_user

    monkeypatch.setattr(cache_dispatcher, "__file__", str(tmp_path / "dynamic_cache" / "cache_dispatcher.py"))
    with monkeypatch.context() as patch:
        patch.delenv("TASK_REGISTRY_DIR")
        default = cache_dispatcher.default_registry_dir()
    assert default == tmp_path / "data" / "processed" / "task_registry"
    default.mkdir(parents=True)
    probe = default / "u1.json"
    probe.write_text('{"v": 1, "probe": true}')
    stamp = probe.stat().st_mtime_ns
    q = {"user_id": "u1"}
    assert client.get(URL, params=q).status_code == 200
    assert client.get("/v1/user/export", params=q).status_code == 200
    assert client.delete("/v1/user/telemetry", params=q).status_code == 200
    delete_user("u1")
    export_user("u1")
    api.get_dispatcher().flush()
    assert probe.read_text() == '{"v": 1, "probe": true}' and probe.stat().st_mtime_ns == stamp


def test_store_hooks_keep_to_an_explicit_directory(client, tmp_path):
    from app.privacy.telemetry_store import delete_user, export_user

    assert client.get(URL, params={"user_id": "u1", "session_id": "s1"}).status_code == 200
    api.get_dispatcher().flush()
    served = tmp_path / "registry" / "u1.json"
    before = served.read_bytes()
    tool_dir = tmp_path / "tool"
    (tool_dir / "task_registry").mkdir(parents=True)
    (tool_dir / "task_registry" / "u1.json").write_text('{"v": 1}')
    rows = export_user("u1", tool_dir).decode().splitlines()
    assert [json.loads(r)["data"] for r in rows] == [{"v": 1}]
    assert delete_user("u1", tool_dir) == {"deleted_events": 0, "deleted_chat_turns": 0, "deleted_files": 1}
    assert not (tool_dir / "task_registry" / "u1.json").exists()
    assert served.read_bytes() == before  # the served registry is untouched


def test_a_failing_store_makes_delete_503_and_still_runs_the_others(client, tmp_path, caplog):
    from app.privacy import telemetry_store

    ran = []
    telemetry_store.register_user_store("broken", lambda key, d: 1 / 0, lambda key, d: None)
    telemetry_store.register_user_store("after", lambda key, d: ran.append(key) or 0, lambda key, d: None)
    try:
        assert client.get(URL, params={"user_id": "u1", "session_id": "s1"}).status_code == 200
        api.get_dispatcher().flush()
        r = client.delete("/v1/user/telemetry", params={"user_id": "u1"})
        assert r.status_code == 503 and r.headers["retry-after"] == "1"
        assert ran == ["u1"]  # the other stores still ran
        assert not (tmp_path / "registry" / "u1.json").exists()  # and so did the registry's
        assert "broken" in caplog.text and "ZeroDivisionError" in caplog.text and "u1" not in caplog.text
    finally:
        del telemetry_store._USER_STORES["broken"], telemetry_store._USER_STORES["after"]
    assert client.delete("/v1/user/telemetry", params={"user_id": "u1"}).status_code == 200  # the retry


def test_a_failing_store_makes_export_503(client):
    from app.privacy import telemetry_store

    telemetry_store.register_user_store("broken", lambda key, d: 0, lambda key, d: 1 / 0)
    try:
        assert client.get("/v1/user/export", params={"user_id": "u1"}).status_code == 503
    finally:
        del telemetry_store._USER_STORES["broken"]


def test_a_corrupt_registry_does_not_block_the_telemetry_export(client, tmp_path):
    (tmp_path / "registry").mkdir(exist_ok=True)
    (tmp_path / "registry" / "u1.json").write_text("{oops")
    r = client.get("/v1/user/export", params={"user_id": "u1"})
    assert r.status_code == 200
    assert json.loads(r.text)["data"] == {"unreadable": "{oops"}


# --- rate limit ---------------------------------------------------------------------------------------


def test_too_many_calls_for_one_id_are_429(client, monkeypatch):
    now = [1_790_000_000.0]
    monkeypatch.setattr(api, "limiter", api.RateLimiter(limits=((3600, 3),), clock=lambda: now[0]))
    for _ in range(3):
        assert client.get(URL, params={"user_id": "u1"}).status_code == 200
    r = client.get(URL, params={"user_id": "U1"})  # the same id in another case
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= 3600
    other = authenticated_client(monkeypatch, "u2", purposes=())
    assert other.get(URL, params={"user_id": "u2"}).status_code == 200  # per id
    now[0] += 3600
    assert client.get(URL, params={"user_id": "u1"}).status_code == 200  # next window


def test_rate_limiter_windows_and_bound():
    now = [0.0]
    rl = api.RateLimiter(limits=((10, 2), (100, 3)), clock=lambda: now[0], max_keys=2)
    assert rl.hit("a") is None and rl.hit("a") is None
    assert rl.hit("a") == 10  # the short window is full: retry when it ends
    now[0] = 10.0
    assert rl.hit("a") is None  # a new short window; the long one now holds 3
    now[0] = 20.0
    assert rl.hit("a") == 80  # the long window is full until t = 100
    rl.hit("b"), rl.hit("c")
    assert list(rl._hits) == ["b", "c"]  # at most max_keys ids tracked


def test_default_limits():
    assert api.RATE_LIMITS == ((3600, 120), (86_400, 400))


# --- lifespan -----------------------------------------------------------------------------------------


def test_lifespan_starts_and_stops_the_dispatcher(client):
    d = api.get_dispatcher()
    with client as c:
        assert c.get(URL, params={"user_id": "u1"}).status_code == 200
    assert d._closed and api._dispatcher is None


def test_lifespan_runs_a_real_worker_process_and_stops_it(tmp_path, monkeypatch):
    """Startup spawns the worker (without blocking boot), requests are served while it refills,
    and shutdown stops it and writes the registry."""
    d = api.make_dispatcher(registry_dir=lambda: tmp_path / "live", background=True)
    previous = api.set_dispatcher(d)
    try:
        with authenticated_client(monkeypatch, purposes=()) as c:
            procs = list(d._workers._processes.values())  # spawned by the startup hook
            assert len(procs) == cache_dispatcher.WORKERS
            pid = d._workers.submit(cache_dispatcher.worker_pid).result(timeout=60)
            assert pid in {p.pid for p in procs} and pid != os.getpid()
            for _ in range(12):  # drains the pool below half: a refill runs in a worker
                assert c.get(URL, params={"user_id": "u1", "schema_type": "tower"}).status_code == 200
            deadline = time.monotonic() + 60
            while d._refills_done == 0 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert d._refills_done > 0  # a refill came back from a worker process
        assert d._closed and api._dispatcher is None
        assert all(p.exitcode is not None for p in procs)  # the worker processes have exited
        with pytest.raises(RuntimeError):
            d._pumper.submit(lambda: None)  # the pumper thread is stopped too
        assert (tmp_path / "live" / "u1.json").exists()  # pending registry written on shutdown
    finally:
        api.set_dispatcher(previous)
        d.close()


def test_a_worker_that_cannot_start_leaves_the_server_serving_inline(tmp_path, caplog, monkeypatch):
    class NoSpawn:
        def submit(self, *a, **k):
            raise OSError("no processes for you")

        def shutdown(self, *a, **k):
            pass

    d = api.make_dispatcher(registry_dir=lambda: tmp_path / "live", background=True)
    real_pool, d._workers = d._workers, NoSpawn()
    previous = api.set_dispatcher(d)
    try:
        with authenticated_client(monkeypatch, purposes=()) as c:  # boots despite the failed spawn
            assert c.get(URL, params={"user_id": "u1"}).status_code == 200
            assert d._workers is None  # inline from now on
        assert "task worker process unavailable (OSError)" in caplog.text
    finally:
        api.set_dispatcher(previous)
        real_pool.shutdown()
        d.close()


def test_server_retention_days_come_from_the_one_setting(monkeypatch):
    monkeypatch.setenv("RETENTION_DAYS", "7")
    d = api.make_dispatcher(background=False)
    assert d.retention_days == 7
    monkeypatch.delenv("RETENTION_DAYS")
    assert api.make_dispatcher(background=False).retention_days == 30
