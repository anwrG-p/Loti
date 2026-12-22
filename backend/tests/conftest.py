import pytest
from backend.tests.auth_helpers import authenticated_client


@pytest.fixture(autouse=True)
def isolated_stores_and_no_llm(monkeypatch, tmp_path_factory):
    """Every test: the coach store in a temp dir (never the repo's data/), and no LLM key.

    app.main loads backend/.env at import, so a developer's real key could be in os.environ;
    tests that want a runner inject a fake one instead.
    """
    monkeypatch.setenv("CONSENT_DIR", str(tmp_path_factory.mktemp("consent")))
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path_factory.mktemp("telemetry")))
    monkeypatch.setenv("COACH_DIR", str(tmp_path_factory.mktemp("coach")))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEMETRY_DIR", str(tmp_path))
    return authenticated_client(monkeypatch)
