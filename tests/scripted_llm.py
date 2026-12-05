"""A model that does exactly what a test tells it to, and keeps everything it was sent."""

import asyncio
import json

from google.adk.models import BaseLlm, LlmResponse
from google.genai import types
from pydantic import Field


def submit(**changes) -> tuple:
    report = {
        "guesses": [
            {"service": "transactions", "category": "unknown", "explanation": "-", "confidence": 0}
        ],
        "evidence_ids": [],
        "fix_action": "escalate",
    }
    return ("submit_report", {**report, **changes})


class ScriptedLlm(BaseLlm):
    model: str = "scripted"
    # Each step is (tool name, arguments) or a plain text reply. The last one repeats.
    steps: list = Field(default_factory=list)
    requests: list = Field(default_factory=list)
    delay: float = 0
    tokens_per_call: int = 10
    finish_reason: str | None = None

    async def generate_content_async(self, llm_request, stream=False):
        await asyncio.sleep(self.delay)
        # Everything the real model would be sent: instruction, tools and conversation.
        self.requests.append(
            json.dumps(
                {
                    "config": llm_request.config.model_dump(mode="json", exclude_none=True),
                    "contents": [
                        c.model_dump(mode="json", exclude_none=True) for c in llm_request.contents
                    ],
                },
                default=str,
            )
        )
        step = self.steps[min(len(self.requests), len(self.steps)) - 1]
        if isinstance(step, str):
            part = types.Part(text=step)
        else:
            part = types.Part(function_call=types.FunctionCall(name=step[0], args=step[1]))
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=self.tokens_per_call, candidates_token_count=1
        )
        yield LlmResponse(
            content=types.Content(role="model", parts=[part]),
            usage_metadata=usage,
            finish_reason=types.FinishReason(self.finish_reason) if self.finish_reason else None,
        )
