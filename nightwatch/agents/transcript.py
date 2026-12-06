"""A record of one investigation, written while it happens, so a failure can be explained.

One JSON object per line, added at once, so a crashed or stopped run keeps what it had:
  start         the model, the alert, the limits and the message the agent was given
  instructions  the system instruction and the tools, as the model was shown them
  model         one reply: text, thinking and tool calls, with its token counts and why it
                ended (finish_reason, if the provider's library gives one). A tool call
                whose id starts "refused-" is NightWatch's stand-in for a refused call
  tool_result   what the tools answered
  model_error   the full text of an error from the model call
  adk_error     Google ADK reporting that same error again, before raising it
  reminder      the one message sent after a written answer, asking for submit_report
  limit         NightWatch stopped calling the model; the "model" line after it is ours
  crashed       the error that ended the investigation
  end           the result: status, counts, report, and what every cited id stood for

It only records. Nothing here changes what the agent is sent or does.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from nightwatch.common.masking import mask_text


class Transcript:
    def __init__(self, path: str | Path | None = None) -> None:
        """Without a path nothing is recorded."""
        self.path = Path(path) if path else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.open("x").close()  # never write over an earlier record

    def recording(self) -> bool:
        return self.path is not None

    def add(self, kind: str, **data) -> None:
        if not self.recording():
            return
        if isinstance(data.get("error"), str):  # a provider may quote what it was sent
            data["error"] = mask_text(data["error"])
        entry = {"kind": kind, "at": datetime.now(UTC).isoformat(), **data}
        self._write(entry)

    def _write(self, entry: dict) -> None:
        with self.path.open("a") as file:
            file.write(json.dumps(entry, default=str) + "\n")

    def add_event(self, event) -> None:
        """One thing Google ADK reports: a model reply, or the results of its tool calls."""
        parts = []
        if event.content:
            parts = [
                part.model_dump(mode="json", exclude_none=True)
                for part in event.content.parts or []
            ]
        data = {"parts": parts}
        if event.author:  # which agent
            data["agent"] = event.author
        # ADK's own name for why the reply ended, e.g. STOP or MAX_TOKENS.
        if event.finish_reason:
            data["finish_reason"] = getattr(event.finish_reason, "name", str(event.finish_reason))
        if event.usage_metadata:
            data["usage"] = event.usage_metadata.model_dump(mode="json", exclude_none=True)
        if event.error_code:
            data |= {"error_code": str(event.error_code), "error": event.error_message}
        if any("function_response" in part for part in parts):
            kind = "tool_result"
        elif event.error_code and not parts:
            kind = "adk_error"
        else:
            kind = "model"
        self.add(kind, **data)


def read(path: str | Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text().splitlines()]
