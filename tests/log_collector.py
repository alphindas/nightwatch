import json
import logging

from services.transactions.json_logging import JsonFormatter


class Collector(logging.Handler):
    """Keeps every log line, exactly as it would be printed."""

    def __init__(self):
        super().__init__()
        self.setFormatter(JsonFormatter())
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(self.format(record))

    def entries(self, message=None):
        parsed = [json.loads(line) for line in self.lines]
        return [e for e in parsed if message is None or e["message"] == message]
