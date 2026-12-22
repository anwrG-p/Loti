import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from ai_coach import api as coach_api, chat_store
from app.main import app
from app.privacy import consent_store, retention, telemetry_store
from backend.tests.auth_helpers import enroll
from backend.tests.test_telemetry_event import EVENT

CONSENT = "/v1/user/consent"
INGEST = "/v1/telemetry/event"
DELETE = "/v1/user/telemetry"
EXPORT = "/v1/user/export"
CHAT = "/v1/coach/chat"


@pytest.fixture
def raw(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path / "telemetry"))
    return TestClient(app)


def change(client, key, headers, purpose="telemetry", age="18_plus", granted=True):
    return client.post(CONSENT, headers=headers, json={
        "user_id": key, "purpose": purpose, "granted": granted,
        "age_band": age, "policy_version": "v1",
    })


def snapshot(client, key, headers):
    response = client.get(CONSENT, headers=headers, params={"user_id": key})
    assert response.status_code == 200
    return response.json()


def test_registration_uses_uuid_and_stores_only_hash_and_global_limit(raw, monkeypatch):
    monkeypatch.setattr(consent_store, "REGISTER_LIMIT", 1)
    monkeypatch.setattr(consent_store.time, "time", lambda: 60)
    out = raw.post("/v1/user/register")
    assert out.status_code == 201
    key, token = out.json()["user_id"], out.json()["token"]
    assert UUID(key).version == 4 and len(token) == 43
    digest = sha256(token.encode()).hexdigest()
    assert consent_store.credential_path(key).read_text() == digest
    refused = TestClient(app).post("/v1/user/register")
    assert refused.status_code == 429 and refused.headers["retry-after"] == "3540"


def test_auth_failures_are_indistinguishable_and_mixed_batch_writes_nothing(raw):
    key, own = enroll(raw, purposes=("telemetry",))
    other, foreign = enroll(raw, purposes=("telemetry",))
    wrong = {"Authorization": "Bearer " + "x" * 43}
    malformed = {"Authorization": "Basic ignored"}
    for uid, headers in [(key, {}), (key, malformed), (key, wrong), (key, foreign), ("unknown", wrong)]:
        response = raw.get(CONSENT, params={"user_id": uid}, headers=headers)
        assert response.status_code == 401
        assert response.json() == {"detail": "invalid credentials"}
        assert response.headers["www-authenticate"] == "Bearer"
    batch = [{**EVENT, "user_id": key}, {**EVENT, "user_id": other}]
    for events in (batch, batch[::-1]):
        assert raw.post(INGEST, headers=own, json=events).status_code == 401
    assert not list(telemetry_store.telemetry_dir().glob("*.jsonl"))


@pytest.mark.parametrize("method,path,in_body", [
    ("GET", "/v1/tasks/next", False),
    ("GET", CONSENT, False),
    ("POST", CONSENT, True),
    ("POST", INGEST, True),
    ("POST", CHAT, True),
    ("DELETE", DELETE, False),
    ("GET", EXPORT, False),
    ("GET", "/v1/coach/collaboration-score", False),
    ("GET", "/v1/dashboard/profile", False),
    ("POST", "/v1/clustering/evaluate", True),
])
def test_protected_routes_reject_wrong_owner(raw, method, path, in_body):
    key, _ = enroll(raw, purposes=("telemetry", "coach"))
    _, headers = enroll(raw)
    payload = {
        CONSENT: {"purpose": "coach", "granted": False, "age_band": "18_plus", "policy_version": "v1"},
        CHAT: {"message": "hi", "kind": "typed"},
        INGEST: EVENT,
    }.get(path, {})
    fields = {**payload, "user_id": key} if in_body else {"user_id": key}
    response = raw.request(method, path, headers=headers, **{"json" if in_body else "params": fields})
    assert response.status_code == 401 and response.json() == {"detail": "invalid credentials"}


def test_empty_batch_has_no_user_to_authenticate(raw):
    _, headers = enroll(raw)
    assert raw.post(INGEST, headers=headers, json=[]).status_code == 422


@pytest.mark.parametrize("purpose", consent_store.PURPOSES)
def test_under_16_cannot_grant_any_purpose_or_move_older(raw, purpose):
    key, headers = enroll(raw)
    response = change(raw, key, headers, purpose=purpose, age="under_16")
    assert response.status_code == 403 and response.json()["detail"]["code"] == "consent_age_restricted"
    assert snapshot(raw, key, headers) == {
        "user_id": key, "age_band": "under_16", "purposes": dict.fromkeys(consent_store.PURPOSES, False),
    }
    for age in ("16_17", "18_plus"):
        older = change(raw, key, headers, age=age, granted=False)
        assert older.status_code == 409 and older.json()["detail"]["code"] == "age_band_locked"


def test_age_downgrades_and_latest_decision_per_purpose(raw):
    key, headers = enroll(raw, purposes=consent_store.PURPOSES)
    assert all(snapshot(raw, key, headers)["purposes"].values())
    r = change(raw, key, headers, purpose="model_training", age="16_17")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "consent_age_restricted"
    assert snapshot(raw, key, headers)["purposes"] == {"coach": True, "telemetry": True, "model_training": False}
    assert change(raw, key, headers, purpose="coach", age="16_17", granted=False).status_code == 200
    assert snapshot(raw, key, headers)["purposes"]["coach"] is False
    assert change(raw, key, headers, purpose="coach", age="16_17").status_code == 200
    assert change(raw, key, headers, age="16_17").status_code == 200
    assert change(raw, key, headers).json()["purposes"]["model_training"] is False
    assert change(raw, key, headers, purpose="model_training").status_code == 200
    assert change(raw, key, headers, age="16_17").json()["purposes"]["model_training"] is False
    assert change(raw, key, headers, purpose="model_training").status_code == 200
    assert change(raw, key, headers, age="under_16", granted=False).status_code == 200
    assert not any(snapshot(raw, key, headers)["purposes"].values())


def test_consent_is_required_before_ingest_or_the_coach_runner(raw):
    key, headers = enroll(raw)
    assert snapshot(raw, key, headers)["age_band"] is None
    assert not any(snapshot(raw, key, headers)["purposes"].values())

    def unexpected_runner():
        pytest.fail("runner dependency called without consent")

    app.dependency_overrides[coach_api.get_runner] = unexpected_runner
    try:
        r = raw.post(CHAT, headers=headers, json={"user_id": key, "message": "hi", "kind": "typed"})
    finally:
        app.dependency_overrides.pop(coach_api.get_runner)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "coach_consent_required"
    assert chat_store.read_turns(key) == []
    r = raw.post(INGEST, headers=headers, json={**EVENT, "user_id": key})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "telemetry_consent_required"
    assert not list(telemetry_store.telemetry_dir().glob("*.jsonl"))


def test_in_flight_coach_reply_does_not_restore_erased_history(raw):
    key, headers = enroll(raw, purposes=("coach",))

    class Runner:
        def generate(self, *args, **kwargs):
            return '{"risk":"none","reason":"practice"}'

        def __call__(self, *args, **kwargs):
            deleted = raw.delete(DELETE, params={"user_id": key}, headers=headers)
            assert deleted.status_code == 200
            return "Take your time on the next round."

    app.dependency_overrides[coach_api.get_runner] = Runner
    try:
        out = raw.post(CHAT, headers=headers, json={"user_id": key, "message": "hi", "kind": "typed"})
    finally:
        app.dependency_overrides.pop(coach_api.get_runner)
    assert out.status_code == 200 and out.json()["reply_source"] == "llm"
    assert telemetry_store.is_tombstoned(key)
    assert chat_store.read_turns(key) == []


def test_failed_delete_blocks_writes_and_can_resume_with_same_token(raw, monkeypatch):
    key, headers = enroll(raw, purposes=("coach", "telemetry"))
    event = {**EVENT, "user_id": key}
    assert raw.post(INGEST, headers=headers, json=event).status_code == 202
    export = raw.get(EXPORT, headers=headers, params={"user_id": key})
    assert export.status_code == 200
    row = json.loads(export.text.splitlines()[-1])
    assert row["record"] == "consent" and row["user_id"] == key and row["policy_version"] == "test-v1"
    assert consent_store.credential_path(key).read_text() not in export.text
    assert headers["Authorization"].split()[1] not in export.text
    original = Path.unlink
    events = telemetry_store.telemetry_dir() / f"{key}.jsonl"

    def unlink(path, *args, **kwargs):
        if path == events:
            assert telemetry_store.is_tombstoned(key)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    stamp = None

    def fail_after_telemetry(uid, _directory):
        nonlocal stamp
        assert telemetry_store.is_tombstoned(uid)
        marker = telemetry_store.tombstone_path(uid)
        assert marker.name == sha256(uid.encode()).hexdigest() + ".erased"
        stamp = marker.read_text()
        assert uid not in stamp
        raise PermissionError("private path")

    with monkeypatch.context() as patch:
        patch.setitem(telemetry_store._USER_STORES, "test_failure", (fail_after_telemetry, lambda *_: None))
        assert raw.delete(DELETE, headers=headers, params={"user_id": key}).status_code == 503
    assert stamp is not None
    assert not (telemetry_store.telemetry_dir() / f"{key}.jsonl").exists()
    assert consent_store.credential_path(key).exists()
    assert raw.post(INGEST, headers=headers, json=event).status_code == 401
    with pytest.raises(telemetry_store.UserErased):
        telemetry_store.append_events([event])
    assert change(raw, key, headers).status_code == 401
    assert chat_store.append_exchange(key, "later", "typed", "answer", "llm") == 0

    monkeypatch.setattr(consent_store, "_new_id", lambda: key)
    retry = raw.delete(DELETE, headers=headers, params={"user_id": key})
    assert retry.status_code == 200 and retry.json()["deleted_events"] == 0
    assert telemetry_store.tombstone_path(key).read_text() == stamp
    assert not consent_store.credential_path(key).exists()
    assert raw.post("/v1/user/register").status_code == 503
    assert not (telemetry_store.consent_dir() / f"{key}.jsonl").exists()
    assert raw.delete(DELETE, headers=headers, params={"user_id": key}).status_code == 401


def test_retention_leaves_consent_credentials_and_tombstones(raw):
    import os

    key, _ = enroll(raw, purposes=("telemetry",))
    erased, headers = enroll(raw)
    assert raw.delete(DELETE, headers=headers, params={"user_id": erased}).status_code == 200
    ledger = telemetry_store.consent_dir() / f"{key}.jsonl"
    row = json.loads(ledger.read_text())
    row["received_at"] = "2000-01-01T00:00:00+00:00"
    ledger.write_text(json.dumps(row) + "\n")
    files = [ledger, consent_store.credential_path(key), telemetry_store.tombstone_path(erased)]
    for path in files:
        os.utime(path, (946684800, 946684800))
    contents = {path: path.read_bytes() for path in files}
    expired = telemetry_store.telemetry_dir() / f"{key}.jsonl"
    expired.parent.mkdir(exist_ok=True)
    expired.write_text(json.dumps(row))
    retention.sweep(30)
    assert not expired.exists()
    assert {path: path.read_bytes() for path in files} == contents


def test_registration_failure_and_clock_rollback(raw, monkeypatch, caplog):
    monkeypatch.setattr(consent_store, "REGISTER_LIMIT", 1)
    monkeypatch.setattr(consent_store.time, "time", lambda: 3660)
    directory = telemetry_store.consent_dir()
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("private path")
        patch.setattr(Path, "replace", fail)
        assert raw.post("/v1/user/register").status_code == 503
    assert "private path" not in caplog.text
    assert not list(directory.glob("*.tmp"))
    enroll(raw)
    monkeypatch.setattr(consent_store.time, "time", lambda: 60)
    assert raw.post("/v1/user/register").status_code == 429
    # A fresh interpreter reads the persisted window too.
    subprocess.run([sys.executable, "-B", "-c", """
from backend.app.privacy import consent_store as c
c.REGISTER_LIMIT = 1
c.time.time = lambda: 3660
try:
    c.register_user()
except c.RegistrationLimited:
    pass
else:
    raise AssertionError("counter reset")
"""], check=True)
    monkeypatch.setattr(consent_store.time, "time", lambda: 7200)
    enroll(raw)


@pytest.mark.parametrize("stage", ["classification", "generation"])
def test_coach_withdrawal_during_provider_call(raw, monkeypatch, stage):
    key, headers = enroll(raw, purposes=("coach",))
    calls = []

    class Runner:
        def generate(self, *args, **kwargs):
            calls.append("classification")
            if stage == "classification":
                assert change(raw, key, headers, "coach", granted=False).status_code == 200
            return '{"risk":"none","reason":"practice"}'

        def __call__(self, *args, **kwargs):
            calls.append("generation")
            if stage == "generation":
                assert change(raw, key, headers, "coach", granted=False).status_code == 200
            return "Take your time."

    monkeypatch.setitem(app.dependency_overrides, coach_api.get_runner, Runner)
    out = raw.post(CHAT, headers=headers, json={"user_id": key, "message": "hi", "kind": "typed"})
    assert out.status_code == 200
    assert calls == (["classification"] if stage == "classification" else ["classification", "generation"])
    assert snapshot(raw, key, headers)["purposes"]["coach"] is False
    assert chat_store.read_turns(key) == []
    assert chat_store.append_exchange(key, "later", "typed", "answer", "llm") == 0


def test_torn_decision_and_missing_newline(raw):
    key, headers = enroll(raw, purposes=("telemetry", "coach"))
    ledger = telemetry_store.consent_dir() / f"{key}.jsonl"
    ledger.write_bytes(ledger.read_bytes().rstrip())
    assert change(raw, key, headers, "model_training").status_code == 200
    assert all(snapshot(raw, key, headers)["purposes"].values())
    with ledger.open("ab") as f:
        f.write(b'{"purpose":"telemetry","granted":fa')
    assert raw.post(INGEST, headers=headers, json={**EVENT, "user_id": key}).status_code == 403
    assert change(raw, key, headers, "coach").status_code == 200
    assert not snapshot(raw, key, headers)["purposes"]["telemetry"]
    assert change(raw, key, headers).json()["purposes"]["telemetry"]
    assert change(raw, key, headers, age="under_16", granted=False).status_code == 200
    ledger.write_bytes(b"".join(ledger.read_bytes().splitlines(keepends=True)[:-1]) + b"{")
    assert not any(snapshot(raw, key, headers)["purposes"].values())
    assert change(raw, key, headers).status_code == 409


def test_delete_invalid_bytes_and_delayed_writers(raw, tmp_path):
    from dynamic_cache.cache_dispatcher import Dispatcher
    from brain_twin_jepa import state_bus

    key, headers = enroll(raw, purposes=("telemetry", "coach"))
    directory = tmp_path / "late"
    d = Dispatcher(registry_dir=lambda: directory, background=False)
    try:
        d.next_task(key, schema_type="stroop")
        for folder in (telemetry_store.coach_dir(), telemetry_store.telemetry_dir(), telemetry_store.consent_dir()):
            folder.mkdir(exist_ok=True)
            (folder / f"{key}.jsonl").write_bytes(b"\xff")
        deleted = raw.delete(DELETE, params={"user_id": key}, headers=headers)
        assert deleted.status_code == 200
        assert deleted.json() == {"deleted_files": 4, "deleted_events": 1, "deleted_chat_turns": 1}
        assert d.flush() == 0 and d.export(key) is None
        assert not (directory / f"{key}.json").exists()
        state_bus._save(key, state_bus.UserState())
        assert state_bus.load(key) is None
        assert chat_store.append_exchange(key, "x", "typed", "y", "offline") == 0
        assert chat_store.read_turns(key) == []
    finally:
        d.close()


def test_auth_before_quota_and_dispatch(raw, monkeypatch):
    from dynamic_cache import api

    key, _ = enroll(raw)

    def unexpected(*args):
        pytest.fail("unauthenticated task activity")
    monkeypatch.setattr(api.limiter, "hit", unexpected)
    monkeypatch.setattr(api, "get_dispatcher", unexpected)
    assert raw.get("/v1/tasks/next", params={"user_id": key}).status_code == 401


def test_unreadable_history_does_not_log_user_id(raw, monkeypatch, caplog):
    key, headers = enroll(raw, purposes=("coach",))

    def fail(*args, **kwargs):
        raise PermissionError(f"private/{key}.jsonl")
    monkeypatch.setattr(chat_store, "read_turns", fail)
    response = raw.post(CHAT, headers=headers, json={"user_id": key, "message": "hi", "kind": "typed"})
    assert response.status_code == 200
    response = raw.get("/v1/coach/collaboration-score", headers=headers, params={"user_id": key})
    assert response.status_code == 503 and key not in response.text and key not in caplog.text
