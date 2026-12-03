import tomllib
from datetime import date
from pathlib import Path

import pytest

from nightwatch.agents.llm import LlmSettings, cost_usd, load_llm_settings, make_model

ROOT = Path(__file__).resolve().parent.parent
NAMES = ["LLM_PROVIDER", "NIGHTWATCH_MODEL", "GCP_PROJECT_ID", "VERTEX_LOCATION"]
KEYS = ["GEMINI_API_KEY", "GROQ_API_KEY"]


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in NAMES + KEYS:
        monkeypatch.delenv(name, raising=False)


def test_default_is_gemini_on_vertex(monkeypatch):
    monkeypatch.setenv("GCP_PROJECT_ID", "my-project")
    settings = load_llm_settings()
    assert (settings.provider, settings.model) == ("vertex", "gemini-3.8-flash")
    model = make_model(settings)
    assert model.client_kwargs == {
        "enterprise": True,
        "project": "my-project",
        "location": "global",
    }


def test_gemini_api_uses_the_key_not_the_cloud_project(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini_api")
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.setenv("NIGHTWATCH_MODEL", "gemini-3.5-flash-lite")
    model = make_model(load_llm_settings())
    assert model.model == "gemini-3.5-flash-lite"
    assert model.api_client.vertexai is False  # building the client sends nothing


def test_groq_goes_through_litellm():
    pytest.importorskip("litellm")
    model = make_model(LlmSettings("groq", "openai/gpt-oss-120b", api_key="not-a-real-key"))
    assert model.model == "groq/openai/gpt-oss-120b"


@pytest.mark.parametrize(
    "provider, missing",
    [
        ("vertex", "GCP_PROJECT_ID"),
        ("gemini_api", "GEMINI_API_KEY"),
        ("groq", "GROQ_API_KEY"),
        ("openai", "LLM_PROVIDER"),
    ],
)
def test_missing_settings_are_explained(monkeypatch, provider, missing):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    with pytest.raises(ValueError, match=missing):
        load_llm_settings()


def test_cost_estimate_and_price_change():
    before, after = date(2026, 12, 3), date(2027, 1, 1)
    assert cost_usd("gemini-3.8-flash", 1_000_000, 1_000_000, before) == 4.5
    assert cost_usd("gemini-3.8-flash", 1_000_000, 1_000_000, after) == 9.0
    assert cost_usd("gemini-3.5-flash-lite", 1_000_000, 0, after) == 0.30
    assert cost_usd("some-new-model", 10, 10) is None


def test_litellm_is_pinned_away_from_the_compromised_releases():
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    (pin,) = [item for item in extras["groq"] if item.startswith("litellm")]
    assert pin == "litellm==1.106.2"
    assert pin.split("==")[1] not in ("1.82.7", "1.82.8")
