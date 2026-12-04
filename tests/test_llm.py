import asyncio
import tomllib
from datetime import date
from pathlib import Path

import pytest

from nightwatch.agents.llm import LlmSettings, cost_usd, load_llm_settings, make_model

ROOT = Path(__file__).resolve().parent.parent
NAMES = [
    "LLM_PROVIDER",
    "LLM_MODEL",
    "NIGHTWATCH_LLM_MODEL",
    "NIGHTWATCH_MODEL",
    "GCP_PROJECT_ID",
    "VERTEX_LOCATION",
]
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


def test_nightwatch_llm_model_picks_the_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "not-a-real-key")
    assert load_llm_settings().model == "openai/gpt-oss-120b"
    monkeypatch.setenv("LLM_MODEL", "standin-small")  # SupportLoop's setting: not ours
    assert load_llm_settings().model == "openai/gpt-oss-120b"
    monkeypatch.setenv("NIGHTWATCH_MODEL", "the-older-name")
    assert load_llm_settings().model == "the-older-name"
    monkeypatch.setenv("NIGHTWATCH_LLM_MODEL", "openai/gpt-oss-20b")
    assert load_llm_settings().model == "openai/gpt-oss-20b"


def second_call_messages(model, monkeypatch) -> list[dict]:
    """What would be sent on an agent's second call: the history holds the model's
    reasoning and a tool call, followed by the tool's answer. Nothing leaves the machine."""
    lite_llm = pytest.importorskip("google.adk.models.lite_llm")
    from google.adk.models.llm_request import LlmRequest
    from google.genai import types
    from litellm import ModelResponse

    sent = []

    async def fake_acompletion(self, model, messages, tools, **kwargs):
        sent.extend(messages)
        return ModelResponse(choices=[{"message": {"role": "assistant", "content": "done"}}])

    monkeypatch.setattr(lite_llm.LiteLLMClient, "acompletion", fake_acompletion)
    call = types.Part(function_call=types.FunctionCall(id="c1", name="get_logs", args={}))
    answer = types.Part(
        function_response=types.FunctionResponse(id="c1", name="get_logs", response={"ok": 1})
    )
    request = LlmRequest(
        contents=[
            types.Content(role="user", parts=[types.Part(text="what broke?")]),
            types.Content(
                role="model", parts=[types.Part(text="let me think", thought=True), call]
            ),
            types.Content(role="user", parts=[answer]),
        ]
    )

    async def run():
        async for _ in model.generate_content_async(request):
            pass

    asyncio.run(run())
    return sent


def test_groq_is_never_sent_the_reasoning(monkeypatch):
    model = make_model(LlmSettings("groq", "openai/gpt-oss-120b", api_key="not-a-real-key"))
    sent = second_call_messages(model, monkeypatch)
    assert [message for message in sent if "reasoning_content" in message] == []
    # Everything else is still there: the tool call and its answer.
    assert [m["tool_calls"][0]["id"] for m in sent if m.get("tool_calls")] == ["c1"]
    assert [m["tool_call_id"] for m in sent if m["role"] == "tool"] == ["c1"]


def test_without_the_fix_adk_would_send_the_reasoning(monkeypatch):
    """Shows the test above can fail. If this one fails, ADK changed: look at the fix again."""
    lite_llm = pytest.importorskip("google.adk.models.lite_llm")
    plain = lite_llm.LiteLlm(model="groq/openai/gpt-oss-120b", api_key="not-a-real-key")
    sent = second_call_messages(plain, monkeypatch)
    assert any(message.get("reasoning_content") for message in sent)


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
