"""A tool call with the wrong shape: a missing or misspelt field, or a wrong type.

It is noticed in one of two places:
  the provider  Groq checks the arguments itself and refuses the whole request (HTTP 400,
                code tool_use_failed). The agent never receives the call.
  here          for anything a provider lets through.
Either way the model gets the reason as the tool's error and may try again. Each try is an
ordinary model call, so the cap on model calls still holds.
"""

import json
import re

from google.adk.models import LlmResponse
from google.genai import types
from pydantic import ValidationError

from .report import ReportArguments

REPORT_EXAMPLE = """{"guesses": [{"service": "<service>", "category": "<one of the possible causes>",
              "explanation": "<one or two sentences>", "confidence": <0 to 1>}],
 "evidence_ids": ["<id you were shown>"],
 "fix_action": "<one of the possible fixes>", "fix_reason": "<why>",
 "setting_changes": [{"service": "<service>", "revision": "<revision>", "setting": "<name>",
                      "before": "<old value>", "after": "<new value>"}],
 "ruled_out": [{"service": "<service>", "category": "<another cause>",
                "reason": "<what speaks against it>", "evidence_ids": ["<id>"]}]}"""

MAX_REASON = 600
FAILED_TOOL = re.compile(r"parameters for tool (\w+) did not match")


def provider_refusal(error: Exception) -> tuple[str, str] | None:
    """(tool name, reason) if the provider refused a tool call, else None. The name is ""
    when the provider does not say which tool it was."""
    text = str(error)
    if "tool_use_failed" not in text and "ool call validation failed" not in text:
        return None
    reason = text
    start = text.find("{")
    if start >= 0:
        try:
            body, _ = json.JSONDecoder().raw_decode(text[start:])
            reason = body["error"]["message"]
        except (ValueError, KeyError, TypeError):
            pass  # not the expected JSON: pass the whole text on
    found = FAILED_TOOL.search(reason)
    return (found.group(1) if found else ""), reason[:MAX_REASON]


def report_shape_problem(arguments: dict) -> str:
    """Empty if the arguments of submit_report have the right shape."""
    try:
        ReportArguments.model_validate(arguments)
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors()
        ]
        return "; ".join(problems)[:MAX_REASON]
    return ""


def refusal(reason: str, report: bool) -> dict:
    message = f"Your tool call was refused: {reason}"
    if report:
        message += f"\nCall submit_report again with this shape:\n{REPORT_EXAMPLE}"
    else:
        message += "\nCall the tool again with arguments that match its description."
    return {"error": message}


class FormatErrors:
    """The two callbacks for one investigation, and what they counted."""

    def __init__(self) -> None:
        self.retries = 0
        self.report_refused = False  # the latest submit_report had the wrong shape
        self._waiting: dict[str, tuple[str, str]] = {}  # call id -> (tool, reason)

    def on_model_error(self, callback_context, llm_request, error):
        """The provider refused the call. Put a stand-in call in the chat, so that the
        reason can be handed back as that call's result."""
        refused = provider_refusal(error)
        if refused is None:
            return None  # a different failure: let it be raised
        tool = refused[0]
        self.retries += 1
        self.report_refused |= tool == "submit_report"
        call_id = f"refused-{self.retries}"
        self._waiting[call_id] = refused
        # The model's own arguments are not available, so the stand-in has none.
        known = llm_request.tools_dict
        name = tool if tool in known else "submit_report"
        if name not in known:  # an agent without the report tool
            name = next(iter(known))
        call = types.FunctionCall(id=call_id, name=name, args={})
        return LlmResponse(
            content=types.Content(role="model", parts=[types.Part(function_call=call)])
        )

    def before_tool(self, tool, args, tool_context):
        """Returning something here means the tool does not run."""
        waiting = self._waiting.pop(tool_context.function_call_id, None)
        if waiting:
            name, reason = waiting
            return refusal(reason, report=name == "submit_report")
        if tool.name == "submit_report":
            problem = report_shape_problem(args)
            self.report_refused = bool(problem)
            if problem:
                self.retries += 1
                return refusal(problem, report=True)
        return None
