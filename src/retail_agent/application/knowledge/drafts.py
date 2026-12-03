"""Turning answers people liked into draft trios for analysts to review.

This is the system-level learning loop. When someone marks an answer /good,
its question, SQL and answer become a ``draft`` trio. Drafts are never used
by the agent: an analyst reviews them, fills in how the question should be
read, and approves the good ones into the bucket (see docs/golden-bucket.md).
So the agent learns from real usage, but only through a person.
"""

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from retail_agent.application.agent.graph import AgentReply, ReplyStatus
from retail_agent.domain.knowledge import Trio

logger = logging.getLogger(__name__)


class DraftStore(Protocol):
    def add(self, trio: Trio) -> None: ...


def _now() -> datetime:
    return datetime.now().astimezone()


class DraftTrios:
    def __init__(self, store: DraftStore, *, now: Callable[[], datetime] = _now) -> None:
        self._store = store
        self._now = now

    def from_reply(self, question: str, reply: AgentReply) -> Trio | None:
        """Save a draft if the answer was backed by a query. Returns it, or None if not."""
        if reply.status is not ReplyStatus.ANSWERED or not reply.sql or not question.strip():
            return None
        sql = "\n\n-- next step\n".join(s.strip().rstrip(";") for s in reply.sql)
        tags = [o.tool for o in reply.outcomes if o.sql]
        try:
            trio = Trio.from_agent(
                question=question,
                sql=sql,
                report=reply.text,
                created_at=self._now(),
                tags=tags,
            )
            self._store.add(trio)
        except (ValueError, OSError) as error:
            # A draft is a nice extra. Never worth an error in the chat.
            logger.warning("couldn't save a draft trio: %s", error)
            return None
        logger.info("saved draft trio %s", trio.id, extra={"trace_id": reply.trace_id})
        return trio
