"""Which language model NightWatch uses. One setting: LLM_PROVIDER.

  vertex      Gemini on Vertex AI (default). Paid from the Google Cloud account, so the free
              trial credit covers it. Logs in with Application Default Credentials.
  gemini_api  Gemini through an API key (GEMINI_API_KEY).
  groq        a model on Groq through LiteLLM (GROQ_API_KEY).

NIGHTWATCH_LLM_MODEL picks the model; without it each provider has a default. The older name
NIGHTWATCH_MODEL still works if the new one is not set. (LLM_MODEL is SupportLoop's setting,
and NightWatch does not read it.)

NIGHTWATCH_TPM_BUDGET (groq only) slows requests down to stay under that many tokens a minute.

SupportLoop uses Groq, so NightWatch should not: a Groq outage would then break the app and
its investigator at the same time.

Building a model object here sends nothing. Money is only spent when an agent runs with it.
"""

import logging
import os
from dataclasses import dataclass
from datetime import date

from .rate_limit import Pacer, estimate_tokens, send

PROVIDERS = ("vertex", "gemini_api", "groq")
DEFAULT_PROVIDER = "vertex"
DEFAULT_MODELS = {
    "vertex": "gemini-3.8-flash",
    "gemini_api": "gemini-3.8-flash",
    "groq": "openai/gpt-oss-120b",
}

# US dollars per million (input, output) tokens, standard tier, checked 2026-12-03
# (Groq again 2026-12-04).
# Gemini: the Gemini API price page (the Vertex AI price page could not be read, so Vertex
# costs are estimates from these). Output includes "thinking" tokens. Groq: its models page.
PRICES = {
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "openai/gpt-oss-120b": (0.33, 0.71),
}
# gemini-3.8-flash doubles in price on this day.
PRICE_CHANGE_DAY = date(2027, 1, 1)
PRICES_AFTER_CHANGE = {"gemini-3.8-flash": (1.50, 7.50)}

log = logging.getLogger("nightwatch")
no_pacing = Pacer(0)  # Gemini has no token budget here; the pacer only has to exist


@dataclass
class LlmSettings:
    provider: str
    model: str
    project: str = ""
    location: str = "global"
    api_key: str = ""
    tpm_budget: int = 0  # 0 means no pacing


def load_llm_settings() -> LlmSettings:
    provider = os.getenv("LLM_PROVIDER") or DEFAULT_PROVIDER
    if provider not in PROVIDERS:
        raise ValueError(f"LLM_PROVIDER must be one of {PROVIDERS}, not {provider!r}")
    model = os.getenv("NIGHTWATCH_LLM_MODEL") or os.getenv("NIGHTWATCH_MODEL")
    model = model or DEFAULT_MODELS[provider]
    settings = LlmSettings(provider, model)

    if provider == "vertex":
        settings.project = os.getenv("GCP_PROJECT_ID", "")
        settings.location = os.getenv("VERTEX_LOCATION") or "global"
        if not settings.project:
            raise ValueError("LLM_PROVIDER=vertex needs GCP_PROJECT_ID")
        return settings

    key_name = "GEMINI_API_KEY" if provider == "gemini_api" else "GROQ_API_KEY"
    settings.api_key = os.getenv(key_name, "")
    if not settings.api_key:
        raise ValueError(f"LLM_PROVIDER={provider} needs {key_name}")
    if provider == "groq":
        settings.tpm_budget = int(os.getenv("NIGHTWATCH_TPM_BUDGET") or 0)
        if settings.tpm_budget < 0:
            raise ValueError("NIGHTWATCH_TPM_BUDGET must not be negative")
    return settings


def without_reasoning(message: dict) -> dict:
    """The same chat message without the model's private reasoning."""
    return {name: value for name, value in message.items() if name != "reasoning_content"}


def make_groq_client(tpm_budget: int = 0):
    """A LiteLLM client for Google ADK that sends Groq only what it accepts, and no faster
    than its rate limit allows (see rate_limit.py).

    gpt-oss returns its reasoning, and ADK sends it back with the chat history as
    "reasoning_content". Groq refuses that with a 400 error on the second call.
    """
    from google.adk.models.lite_llm import LiteLLMClient  # needs the "groq" extra

    pacer = Pacer(tpm_budget)

    class GroqClient(LiteLLMClient):
        async def acompletion(self, model, messages, tools, **kwargs):
            messages = [without_reasoning(message) for message in messages]
            parent = super().acompletion
            return await send(
                lambda: parent(model, messages, tools, **kwargs),
                estimate_tokens(messages, tools),
                pacer,
                name="groq",
            )

    return GroqClient()


def make_model(settings: LlmSettings):
    """Return the model object that Google ADK drives."""
    if settings.provider == "groq":
        log.warning("NightWatch and SupportLoop would share Groq: one outage would stop both")
        # Without this, importing LiteLLM downloads a price list from GitHub.
        os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
        from google.adk.models.lite_llm import LiteLlm  # needs the "groq" extra

        return LiteLlm(
            model=f"groq/{settings.model}",
            api_key=settings.api_key,
            # No retries inside LiteLLM: it sleeps where we cannot see it, and would send a
            # refused request (HTTP 400) again outside the agent's cap on model calls.
            # rate_limit.py retries instead, and counts the waiting as waiting.
            num_retries=0,
            llm_client=make_groq_client(settings.tpm_budget),
        )

    from google.adk.models.google_llm import Gemini
    from google.genai import types

    class GeminiWithOurRetries(Gemini):
        """Gemini whose failed requests are retried by rate_limit.send, not by the library."""

        async def generate_content_async(self, llm_request, stream=False):
            parent = super().generate_content_async

            async def request():
                # A fresh copy each time: the library edits the request it is given.
                copy = llm_request.model_copy(deep=True)
                return [response async for response in parent(copy, stream)]

            for response in await send(request, 0, no_pacing, name=settings.provider):
                yield response

    if settings.provider == "vertex":
        client = {"enterprise": True, "project": settings.project, "location": settings.location}
    else:
        client = {"enterprise": False, "api_key": settings.api_key}
    return GeminiWithOurRetries(
        model=settings.model,
        client_kwargs=client,
        # One attempt only: the library's own retries sleep out of our sight (50-85 s a call
        # on the live run), and that time was counted as working time.
        retry_options=types.HttpRetryOptions(attempts=1),
    )


def cost_usd(model: str, input_tokens: int, output_tokens: int, day: date | None = None):
    """Estimated cost, or None for a model with no known price (never pretend it is free)."""
    day = day or date.today()
    model = model.removeprefix("groq/")  # LiteLLM's name for it
    prices = PRICES.get(model)
    if day >= PRICE_CHANGE_DAY:
        prices = PRICES_AFTER_CHANGE.get(model, prices)
    if prices is None:
        return None
    return (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000
