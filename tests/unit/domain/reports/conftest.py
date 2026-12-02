from datetime import UTC, datetime

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, Report

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
CONVERSATION = ConversationId("conv_1")


@pytest.fixture
def sam() -> User:
    return User.manager("mgr_denim", "Sam", ["Levi's", "Wrangler"])


@pytest.fixture
def alex() -> User:
    return User.manager("mgr_sport", "Alex", ["Nike"])


def make_report(
    owner: User,
    *,
    title: str = "Q3 denim review",
    body: str = "Revenue grew 12% quarter on quarter.",
    mentioned: tuple[str, ...] = (),
    conversation: ConversationId = CONVERSATION,
) -> Report:
    return Report.create(
        owner=owner,
        conversation_id=conversation,
        title=title,
        body=body,
        created_at=NOW,
        mentioned_entities=mentioned,
    )
