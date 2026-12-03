"""Log lines as JSON, one object per line.

Plain text logs are fine to read but painful to search. With JSON every line
can be filtered with ``jq`` or loaded into whatever log tool production uses
(Cloud Logging reads this format as is). Each line carries the trace id of the
question it belongs to, plus anything passed in ``extra=``.
"""

import json
import logging
from datetime import UTC, datetime
from typing import Any

from retail_agent.shared.tracing import current_trace_id

# Attributes every LogRecord has. Anything else came from extra= and is worth keeping.
_STANDARD = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None)).keys() | {"message", "asctime"}
)


class TraceIdFilter(logging.Filter):
    """Stamps the active trace id on each record, at the moment it's logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "trace_id", None):
            record.trace_id = current_trace_id()
        return True


def _plain(value: Any) -> Any:
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    return str(value)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "trace_id": getattr(record, "trace_id", None),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and key not in entry:
                entry[key] = _plain(value)
        if record.exc_info:
            entry["error"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)
