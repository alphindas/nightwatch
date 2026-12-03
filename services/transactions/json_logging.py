"""Write every log line as one JSON object on stdout.

Cloud Logging reads the "severity" and "message" fields specially; all other fields become
searchable under jsonPayload.
"""

import json
import logging
import sys
from datetime import UTC, datetime


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "severity": record.levelname,
            "message": record.getMessage(),
        }
        # Extra fields are passed as: log.info("...", extra={"fields": {...}})
        entry.update(getattr(record, "fields", {}))
        if record.exc_info:
            entry["stack_trace"] = self.formatException(record.exc_info)
        # json.dumps escapes newlines, so user input cannot fake a second log line.
        return json.dumps(entry)


def setup_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    # Send our logs and the web server's own logs through the same JSON handler.
    for name in ("transactions", "uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = [handler]
        logger.setLevel(logging.INFO)
        logger.propagate = False

    # Our middleware writes a better request log, so turn off uvicorn's.
    logging.getLogger("uvicorn.access").disabled = True
