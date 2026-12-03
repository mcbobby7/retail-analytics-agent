"""The trace id: one id for everything that happens while answering a question.

Every log line, LLM call and query made for a question carries the same id,
so when something goes wrong you can pull up the whole story with one search.
It lives in a context variable, so nothing has to pass it around by hand.

Scopes nest. If the chat loop has already opened one, the agent joins it
instead of starting a new id, so a crash in the chat loop and the agent's own
logs still line up.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from retail_agent.shared.ids import new_id

_current: ContextVar[str | None] = ContextVar("trace_id", default=None)


def current_trace_id() -> str | None:
    return _current.get()


def new_trace_id() -> str:
    return new_id("trc")


@contextmanager
def trace_scope(trace_id: str | None = None) -> Iterator[str]:
    """Run a block under a trace id. Reuses the active one unless you pass your own."""
    chosen = trace_id or _current.get() or new_trace_id()
    token = _current.set(chosen)
    try:
        yield chosen
    finally:
        _current.reset(token)
