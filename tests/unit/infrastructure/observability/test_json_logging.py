"""Every log line is one JSON object, tagged with the question's trace id."""

import json
import logging

import pytest

from retail_agent.infrastructure.observability.json_logging import JsonFormatter, TraceIdFilter
from retail_agent.shared.tracing import trace_scope


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(JsonFormatter())
        self.addFilter(TraceIdFilter())

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture
def capture() -> Capture:
    handler = Capture()
    log = logging.getLogger("test.json")
    log.handlers = [handler]
    log.setLevel(logging.DEBUG)
    log.propagate = False
    return handler


def entries(capture: Capture) -> list[dict[str, object]]:
    return [json.loads(line) for line in capture.lines]


def test_a_line_is_json_with_the_basics(capture: Capture) -> None:
    logging.getLogger("test.json").info("ran %d queries", 2)

    (entry,) = entries(capture)
    assert entry["message"] == "ran 2 queries"
    assert entry["level"] == "INFO"
    assert entry["logger"] == "test.json"
    assert str(entry["ts"]).endswith("+00:00")
    assert entry["trace_id"] is None


def test_lines_inside_a_trace_carry_its_id(capture: Capture) -> None:
    with trace_scope("trc_abc123abc123"):
        logging.getLogger("test.json").info("inside")
    logging.getLogger("test.json").info("outside")

    inside, outside = entries(capture)
    assert inside["trace_id"] == "trc_abc123abc123"
    assert outside["trace_id"] is None


def test_extra_fields_are_kept(capture: Capture) -> None:
    logging.getLogger("test.json").info(
        "blocked", extra={"category": "pii", "rows": 3, "models": ("a", "b"), "odd": object()}
    )

    (entry,) = entries(capture)
    assert entry["category"] == "pii"
    assert entry["rows"] == 3
    assert entry["models"] == ["a", "b"]
    assert str(entry["odd"]).startswith("<object")


def test_exceptions_are_included_as_text(capture: Capture) -> None:
    try:
        raise KeyError("boom")
    except KeyError:
        logging.getLogger("test.json").exception("it broke")

    (entry,) = entries(capture)
    assert "KeyError: 'boom'" in str(entry["error"])
