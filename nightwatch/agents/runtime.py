"""What every investigation shares, with one agent or several: the limits, running one agent,
the clock, and the checks on the finished report."""

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass

from google.adk.agents import LlmAgent, RunConfig
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import errors, types

from nightwatch.common.masking import mask_text
from nightwatch.common.telemetry import Telemetry
from nightwatch.safety.claims import alternative_problem, check_claims

from .format_errors import FormatErrors
from .rate_limit import RateLimited, Waits, current_waits
from .report import Result
from .transcript import Transcript

# Sent once if the model ends with a written answer instead of handing in the report.
REMINDER = "You replied with text, so nothing has been submitted. Call the submit_report tool now."


@dataclass
class Limits:
    """Enforced in code, so a confused model cannot run up a bill. For a whole investigation,
    however many agents it has."""

    llm_calls: int = 10
    tool_calls: int = 12  # reading tools; handing in the report is always allowed
    total_tokens: int = 200_000
    seconds: float = 240  # long enough to sit out a Cloud Logging rate limit
    rate_limit_wait: float = 180  # most seconds spent waiting after the model's 429s


@dataclass
class Share:
    """What one agent may use of those limits."""

    llm_calls: int
    total_tokens: int
    used_calls: int = 0
    used_tokens: int = 0
    stopped: bool = False  # it hit a limit


async def run_agent(
    *,
    name: str,
    model: BaseLlm,
    instruction: str,
    tools: list,
    message: str,
    result: Result,
    share: Share,
    overall_calls: int,
    overall_tokens: int,
    transcript: Transcript,
    formats: FormatErrors,
    submitted=None,  # if given and still False after a written answer, remind once
) -> None:
    """Run one agent on one message. Counts go into both its own share and the result."""

    def before_model(callback_context, llm_request):
        tokens = result.input_tokens + result.output_tokens
        if (
            share.used_calls >= share.llm_calls
            or share.used_tokens >= share.total_tokens
            or result.llm_calls >= overall_calls
            or tokens >= overall_tokens
        ):
            share.stopped = True
            transcript.add("limit", agent=name, llm_calls=result.llm_calls, tokens=tokens)
            # Returning a response here means the model is not called.
            stop = types.Content(role="model", parts=[types.Part(text="stopped: limit")])
            return LlmResponse(content=stop)
        if share.used_calls == 0:
            shown = llm_request.config.model_dump(
                mode="json", exclude_none=True, include={"system_instruction", "tools"}
            )
            transcript.add("instructions", agent=name, **shown)
        share.used_calls += 1
        result.llm_calls += 1
        return None

    def after_model(callback_context, llm_response):
        usage = llm_response.usage_metadata
        if usage:
            sent = usage.prompt_token_count or 0
            # "Thinking" tokens are billed as output.
            back = (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
            result.input_tokens += sent
            result.output_tokens += back
            share.used_tokens += sent + back

    def on_model_error(callback_context, llm_request, error):
        transcript.add("model_error", agent=name, error=f"{type(error).__name__}: {error}")
        return formats.on_model_error(callback_context, llm_request, error)

    agent = LlmAgent(
        name=name,
        model=model,
        # A function, so that ADK does not treat braces in the text as variables.
        instruction=lambda context: instruction,
        tools=tools,
        before_model_callback=before_model,
        after_model_callback=after_model,
        # A tool call with the wrong shape goes back to the model instead of ending the run.
        on_model_error_callback=on_model_error,
        before_tool_callback=formats.before_tool,
    )
    runner = InMemoryRunner(agent=agent, app_name="nightwatch")
    session = await runner.session_service.create_session(app_name="nightwatch", user_id="oncall")

    async def send(text: str) -> bool:
        """True if the agent ended with a written answer."""
        ended_in_text = False
        events = runner.run_async(
            user_id="oncall",
            session_id=session.id,
            new_message=types.Content(role="user", parts=[types.Part(text=text)]),
            run_config=RunConfig(max_llm_calls=share.llm_calls + 1),
        )
        async for event in events:
            transcript.add_event(event)
            parts = (event.content and event.content.parts) or []
            ended_in_text = any(p.text and not p.thought for p in parts) and not any(
                p.function_call or p.function_response for p in parts
            )
        return ended_in_text

    wrote_text = await send(message)
    # Once, and only while the caps allow another model call.
    unsubmitted = submitted and not submitted() and not share.stopped
    allowed = share.used_calls < share.llm_calls and result.llm_calls < overall_calls
    if wrote_text and unsubmitted and allowed:
        result.reminded = True
        transcript.add("reminder", agent=name, message=REMINDER)
        await send(REMINDER)


class Clock:
    """The time limit, and the rate limit waiting that does not count towards it."""

    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.waited = 0.0
        self.deadline = None

    def new_waits(self, group: list) -> Waits:
        """Waiting counter for one of the agents running side by side. `group` holds all of
        theirs: they wait at the same time, so only the longest of them counts."""
        before = self.waited
        waits = Waits(cap=max(self.limits.rate_limit_wait - before, 0))

        def on_wait(seconds: float) -> None:
            longest = before + max(w.total for w in group)
            if longest > self.waited:
                self.deadline.reschedule(self.deadline.when() + longest - self.waited)
                self.waited = longest

        waits.on_wait = on_wait
        group.append(waits)
        return waits


def is_rate_limit(error: Exception) -> bool:
    """A provider still refusing with 429 and no wait left (rate_limit.send ran out of cap)."""
    return isinstance(error, errors.APIError) and error.code == 429


@asynccontextmanager
async def timed(result: Result, limits: Limits, transcript: Transcript):
    """Run an investigation inside the time limit, and record how it ended."""
    clock = Clock(limits)
    started = time.perf_counter()
    try:
        async with asyncio.timeout(limits.seconds) as clock.deadline:
            yield clock
    except TimeoutError:
        result.status = "time_limit"
    except RateLimited:
        result.status = "rate_limited"
    except Exception as error:
        if is_rate_limit(error):
            result.status = "rate_limited"
            transcript.add("model_error", error=f"{type(error).__name__}: {error}")
        else:
            transcript.add(
                "crashed",
                error=f"{type(error).__name__}: {error}",
                llm_calls=result.llm_calls,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
            raise
    elapsed = time.perf_counter() - started
    result.wait_seconds = round(clock.waited, 3)
    result.seconds = round(max(elapsed - clock.waited, 0), 3)


async def in_waits(waits: Waits, work):
    """Run one agent's coroutine with its own waiting counter."""
    token = current_waits.set(waits)
    try:
        return await work
    finally:
        current_waits.reset(token)


async def conclude(
    result: Result, report, formats: list, telemetry: Telemetry, transcript: Transcript
) -> Result:
    """The status, and the evidence checker on the final report."""
    result.format_retries = sum(f.retries for f in formats)
    if report:
        result.report = report
        result.status = "ok"
    elif formats[-1].report_refused and result.status not in ("time_limit", "rate_limited"):
        result.status = "bad_report_format"
    if result.report:
        result.alternative_problem = alternative_problem(result.report)
        try:
            result.unverified_claims = await check_claims(result.report, result.evidence, telemetry)
        except Exception as error:  # noqa: BLE001  e.g. a cloud rate limit: say so, keep the report
            result.claim_check_error = mask_text(f"{type(error).__name__}: {error}")[:300]
    transcript.add("end", result=result.model_dump(mode="json"))
    return result
