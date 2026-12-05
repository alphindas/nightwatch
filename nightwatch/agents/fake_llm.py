"""A FAKE model: a few fixed rules, so everything can be built and tested for free.

It is not intelligent and its answers say nothing about how good a real model would be. It
is deliberately crude: it looks only at the alerting service, matches a few words, and rolls
back whenever there is a recent deploy. Do not improve it to raise the score.
"""

import json
import re

from google.adk.models import BaseLlm, LlmResponse
from google.genai import types

# The first word found in a warning or error decides the guess.
RULES = (
    ("timed out", "query_timeout_too_short"),
    ("memory", "memory_leak_in_code"),
    ("database", "slow_dependency"),
    ("llm", "llm_provider_outage"),
)


def tool_replies(contents) -> dict:
    return {
        part.function_response.name: part.function_response.response
        for content in contents
        for part in content.parts or []
        if part.function_response
    }


def handed_over(message: str, service: str) -> dict:
    """The writer's evidence lines, in the shape the reading tools would have given."""
    found = re.findall(r"^([LD]\d+): (.*)$", message, re.MULTILINE)
    logs = [{"id": i, "message": text} for i, text in found if i.startswith("L")]
    deploys = [
        {"id": i, "revision": text.split()[2]}
        for i, text in found
        if i.startswith("D") and text.startswith(f"{service} deploy ")
    ]
    return {"get_logs": {"results": logs}, "get_deploys": {"results": deploys}}


class FakeLlm(BaseLlm):
    model: str = "fake"

    async def generate_content_async(self, llm_request, stream=False):
        alert = llm_request.contents[0].parts[0].text
        service = re.search(r"Alert on (\w+)", alert).group(1)
        replies = tool_replies(llm_request.contents)
        tools = llm_request.tools_dict

        if "submit_findings" in tools:  # one of the specialists
            call = self.specialist(service, tools, replies)
        elif "get_logs" not in tools:  # the report writer: it only has what it was handed
            call = ("submit_report", self.write_report(service, handed_over(alert, service)))
        elif "get_logs" not in replies:
            call = ("get_logs", {"service": service, "min_severity": "WARNING"})
        elif "get_deploys" not in replies:
            call = ("get_deploys", {"service": service})
        else:
            call = ("submit_report", self.write_report(service, replies))

        part = types.Part(function_call=types.FunctionCall(name=call[0], args=call[1]))
        # Rough token counts (4 characters each), so the accounting has something to add up.
        sent = len(json.dumps([c.model_dump(mode="json") for c in llm_request.contents]))
        usage = types.GenerateContentResponseUsageMetadata(
            prompt_token_count=sent // 4,
            candidates_token_count=len(json.dumps(call[1])) // 4,
        )
        yield LlmResponse(content=types.Content(role="model", parts=[part]), usage_metadata=usage)

    @staticmethod
    def specialist(service: str, tools: dict, replies: dict) -> tuple:
        arguments = {
            "get_logs": {"service": service, "min_severity": "WARNING"},
            "get_metric": {"service": service, "metric": "error_rate"},
            "get_deploys": {"service": service},
        }
        reading = next(name for name in arguments if name in tools)
        if reading not in replies:
            return reading, arguments[reading]
        results = replies[reading].get("results", [])
        items = results if isinstance(results, list) else [results]
        ids = [item["id"] for item in items][-2:]
        finding = {"text": "Seen by a fixed rule (fake model).", "evidence_ids": ids}
        return "submit_findings", {"findings": [finding]}

    @staticmethod
    def write_report(service: str, replies: dict) -> dict:
        logs = replies["get_logs"].get("results", [])
        deploys = replies["get_deploys"].get("results", [])
        text = " ".join(line["message"].lower() for line in logs)
        category = next((cause for word, cause in RULES if word in text), "unknown")
        cited = [line["id"] for line in logs[-2:]] + [item["id"] for item in deploys[:1]]
        report = {
            "guesses": [
                {
                    "service": service,
                    "category": category,
                    "explanation": "Chosen by a fixed word-matching rule (fake model).",
                    "confidence": 0.5,
                },
                {
                    "service": service,
                    "category": "invalid_setting_value",
                    "explanation": "Fixed second guess (fake model).",
                    "confidence": 0.3,
                },
            ],
            "evidence_ids": cited,
            "fix_action": "escalate",
            "fix_reason": "Fixed rule of the fake model.",
            "ruled_out": [
                {
                    "service": service,
                    "category": "expensive_model",
                    "reason": "Fixed entry of the fake model.",
                    "evidence_ids": [],
                }
            ],
        }
        if not cited:
            report["guesses"] = [{**report["guesses"][0], "category": "unknown"}]
        if len(deploys) > 1:
            report |= {
                "fix_action": "rollback",
                "fix_service": service,
                "fix_revision": deploys[1]["revision"],
            }
        return report
