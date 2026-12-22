"""Tests for OpenRouter provider integration in coach API and llm_config."""

import json
import httpx
import pytest

from backend.tests.auth_helpers import USER, authenticated_client

from app.main import app
import ai_coach.api as coach_api
from ai_coach.llm_config import active_llm_config
from ai_coach.llm_openrouter import OpenRouterRunner

OPENROUTER_KEY = "sk-or-v1-secret123456"
GEMINI_KEY = "AIzaSyTest123"


def test_active_llm_config_selection():
    # 1. No keys
    assert active_llm_config({}) is None

    # 2. Only Gemini
    res = active_llm_config({"GEMINI_API_KEY": GEMINI_KEY})
    assert res == ("gemini", GEMINI_KEY, "gemini-2.5-flash")

    # 3. Only OpenRouter
    res = active_llm_config({"OPENROUTER_API_KEY": OPENROUTER_KEY})
    assert res == ("openrouter", OPENROUTER_KEY, "google/gemini-2.5-flash")

    # 4. Custom OpenRouter model
    res = active_llm_config({
        "OPENROUTER_API_KEY": OPENROUTER_KEY,
        "OPENROUTER_MODEL": "meta-llama/llama-3.3-70b-instruct",
    })
    assert res == ("openrouter", OPENROUTER_KEY, "meta-llama/llama-3.3-70b-instruct")

    # 5. Both keys, explicit LLM_PROVIDER=openrouter
    res = active_llm_config({
        "GEMINI_API_KEY": GEMINI_KEY,
        "OPENROUTER_API_KEY": OPENROUTER_KEY,
        "LLM_PROVIDER": "openrouter",
    })
    assert res[0] == "openrouter"

    # 6. Both keys, explicit LLM_PROVIDER=gemini
    res = active_llm_config({
        "GEMINI_API_KEY": GEMINI_KEY,
        "OPENROUTER_API_KEY": OPENROUTER_KEY,
        "LLM_PROVIDER": "gemini",
    })
    assert res[0] == "gemini"


def test_coach_chat_with_openrouter_runner(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        # Check if classifier or coach call
        if body.get("response_format") == {"type": "json_object"}:
            content = json.dumps({"risk": "none", "reason": "about practice"})
        else:
            content = "Keep focusing on accuracy.\n\nTake your time on tricky trials."
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_KEY)
    monkeypatch.setattr(
        coach_api,
        "OpenRouterRunner",
        lambda key, model: OpenRouterRunner(key, model, transport=transport),
    )
    monkeypatch.setattr(coach_api, "_runner", None)

    client = authenticated_client(monkeypatch)
    res = client.post(
        "/v1/coach/chat",
        json={
            "user_id": USER,
            "message": "How can I improve my memory strategy?",
            "kind": "typed",
            "transcript": [],
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["reply_source"] == "llm"
    assert "Keep focusing on accuracy." in data["message"]["text"]
    assert len(seen) == 2  # classifier call + coach call

    # Verify authorization header
    for req in seen:
        assert req.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"
        assert OPENROUTER_KEY not in str(req.url)

    # Clean up runner
    monkeypatch.setattr(coach_api, "_runner", None)


@pytest.mark.parametrize("status,error_type,source", [
    (200, None, "offline_after_classifier_error"),
    (403, "content_policy_violation", "crisis_signpost"),
    (403, "refusal", "crisis_signpost"),
])
def test_provider_error_details_stay_private(monkeypatch, caplog, status, error_type, source):
    secret = "sensitive provider echo"
    error = {"message": secret, "code": secret, "metadata": {"error_type": error_type, "raw": secret}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(status, json={"error": error}))
    runner = OpenRouterRunner(OPENROUTER_KEY, transport=transport)
    blocked = source == "crisis_signpost"
    from ai_coach.llm_openrouter import OpenRouterBlocked, OpenRouterError

    with pytest.raises(OpenRouterBlocked if blocked else OpenRouterError) as failure:
        runner.generate("", [])
    assert secret not in str(failure.value)

    client = authenticated_client(monkeypatch, purposes=("coach",))
    app.dependency_overrides[coach_api.get_runner] = lambda: runner
    try:
        response = client.post("/v1/coach/chat", json={
            "user_id": USER, "message": "What should I practice?", "kind": "typed",
        })
    finally:
        app.dependency_overrides.pop(coach_api.get_runner)
        runner.close()
    assert response.status_code == 200
    assert response.json()["reply_source"] == source
    assert response.json()["crisis"] is blocked
    assert secret not in caplog.text and secret not in response.text


@pytest.mark.parametrize("status,payload", [
    (403, {"error": {"metadata": {"reasons": ["private echo"]}}}),
    (200, {"choices": [{"finish_reason": "content_filter", "message": {"content": "private echo"}}]}),
    (200, {"choices": [{"finish_reason": "error", "error": {"metadata": {"error_type": "refusal"}}}]}),
])
def test_generation_block_signposts_without_storage(monkeypatch, caplog, status, payload):
    from ai_coach import chat_store
    from ai_coach.safety_guardrails import CRISIS_SIGNPOST_EN

    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            verdict = '{"risk":"none","reason":"practice"}'
            return httpx.Response(200, json={"choices": [{"message": {"content": verdict}}]})
        return httpx.Response(status, json=payload)

    client = authenticated_client(monkeypatch)
    runner = OpenRouterRunner(OPENROUTER_KEY, transport=httpx.MockTransport(handler))
    monkeypatch.setitem(app.dependency_overrides, coach_api.get_runner, lambda: runner)
    try:
        response = client.post("/v1/coach/chat", json={"user_id": USER, "message": "hi", "kind": "typed"})
    finally:
        runner.close()
    assert len(requests) == 2 and "response_format" not in requests[1]
    assert response.status_code == 200 and response.json()["crisis"] is True
    assert response.json()["reply_source"] == "crisis_signpost"
    assert response.json()["message"]["text"] == CRISIS_SIGNPOST_EN
    assert "private echo" not in caplog.text and chat_store.read_turns(USER) == []


def test_error_choice_never_returns_text():
    from ai_coach.llm_openrouter import OpenRouterError, reply_text

    with pytest.raises(OpenRouterError, match="^provider error$"):
        reply_text({"choices": [{"finish_reason": "error", "message": {"content": "private echo"}}]})


def test_withdrawal_before_queued_generation_stops_send(monkeypatch):
    from ai_coach import chat_store

    client = authenticated_client(monkeypatch)
    calls = []

    def handler(request):
        calls.append(request)
        verdict = '{"risk":"none","reason":"practice"}'
        return httpx.Response(200, json={"choices": [{"message": {"content": verdict}}]})

    runner = OpenRouterRunner(OPENROUTER_KEY, transport=httpx.MockTransport(handler))
    post = runner._post
    changes = []

    def delayed(body, end, before_send):
        if "response_format" not in body:
            for grant in (False, True):
                changes.append(client.post("/v1/user/consent", json={
                    "user_id": USER, "purpose": "coach", "granted": grant,
                    "age_band": "18_plus", "policy_version": "v1",
                }).status_code)
        return post(body, end, before_send)

    monkeypatch.setattr(runner, "_post", delayed)
    monkeypatch.setitem(app.dependency_overrides, coach_api.get_runner, lambda: runner)
    try:
        response = client.post("/v1/coach/chat", json={"user_id": USER, "message": "hi", "kind": "typed"})
    finally:
        runner.close()
    assert response.status_code == 200 and changes == [200, 200]
    assert len(calls) == 1 and chat_store.read_turns(USER) == []
