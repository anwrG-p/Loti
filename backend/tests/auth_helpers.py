"""Shared HTTP setup for tests that exercise the authenticated API."""

from fastapi.testclient import TestClient

from app.main import app
from app.privacy import consent_store

USER = "u1"
OTHER = "abcdef01-0000-4000-8000-000000000002"


def enroll(client, *, purposes=(), age="18_plus"):
    response = client.post("/v1/user/register")
    assert response.status_code == 201
    data = response.json()
    headers = {"Authorization": f"Bearer {data['token']}"}
    for purpose in purposes:
        response = client.post("/v1/user/consent", headers=headers, json={
            "user_id": data["user_id"], "purpose": purpose, "granted": True,
            "age_band": age, "policy_version": "test-v1",
        })
        assert response.status_code == 200
    return data["user_id"], headers


def authenticated_client(monkeypatch, key=USER, purposes=("telemetry", "coach")):
    client = TestClient(app)
    # Stable IDs let older tests seed and inspect per-user files directly.
    with monkeypatch.context() as patch:
        patch.setattr(consent_store, "_new_id", lambda: key)
        assert_id, headers = enroll(client, purposes=purposes)
    assert assert_id == key
    client.headers.update(headers)
    return client
