"""Finding exactly which reports a delete request means."""

from datetime import UTC, datetime, timedelta

import pytest

from retail_agent.application.reports.delete_reports import DeleteReports
from retail_agent.application.reports.intents import DeleteIntent, DeleteTarget
from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, DeletionStatus, Report
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database
from retail_agent.shared.errors import NotFoundError

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
SAM = User.manager("denim", "Sam", ["Levi's", "Lee"])
PRIYA = User.manager("premium", "Priya", ["Calvin Klein"])
HERE = ConversationId("conv_here")
ELSEWHERE = ConversationId("conv_old")


def add(
    repo: SqliteReportRepository,
    owner: User,
    title: str,
    *,
    body: str = "Numbers.",
    entities: tuple[str, ...] = (),
    conversation: ConversationId = ELSEWHERE,
    minutes: int = 0,
) -> Report:
    report = Report.create(
        owner=owner,
        conversation_id=conversation,
        title=title,
        body=body,
        created_at=NOW + timedelta(minutes=minutes),
        mentioned_entities=entities,
    )
    repo.add(report)
    return report


@pytest.fixture
def repo() -> SqliteReportRepository:
    repo = SqliteReportRepository(open_database(":memory:"))
    add(repo, SAM, "Levi's Q3", entities=("Levi's",), minutes=1)
    add(repo, SAM, "Denim overview", body="Levi's and Lee both grew.", minutes=2)
    add(repo, SAM, "Lee only", entities=("Lee",), conversation=HERE, minutes=3)
    add(repo, SAM, "Leeds stores", body="Sales in Leeds.", minutes=4)
    add(repo, PRIYA, "Priya on Levi's", entities=("Levi's",))
    return repo


def titles(reports: list[Report]) -> list[str]:
    return [r.title for r in reports]


def use_case(repo: SqliteReportRepository) -> DeleteReports:
    return DeleteReports(repo, now=lambda: NOW)


def test_reports_mentioning_an_entity_by_tag_or_by_text(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.MENTIONING, "levi's"), HERE)

    assert titles(found) == ["Levi's Q3", "Denim overview"]


def test_whole_words_only(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Lee"), HERE)

    assert titles(found) == ["Denim overview", "Lee only"]  # not "Leeds stores"


def test_only_reports_from_this_conversation(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.CONVERSATION), HERE)

    assert titles(found) == ["Lee only"]


def test_all_means_all_of_yours_and_never_anyone_elses(repo: SqliteReportRepository) -> None:
    found = use_case(repo).find(SAM, DeleteIntent(DeleteTarget.ALL), HERE)

    assert "Priya on Levi's" not in titles(found)
    assert len(found) == 4


def test_by_id_only_finds_your_own(repo: SqliteReportRepository) -> None:
    priyas = repo.list_for_owner(PRIYA.id)[0]

    with pytest.raises(NotFoundError) as caught:
        use_case(repo).find(SAM, DeleteIntent(DeleteTarget.IDS, ids=(priyas.id,)), HERE)

    assert priyas.id in caught.value.user_message
    assert "nothing was deleted" in caught.value.user_message


def test_preview_lists_exactly_what_would_go_and_deletes_nothing(
    repo: SqliteReportRepository,
) -> None:
    request = use_case(repo).preview(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Levi's"), HERE)

    assert request.status is DeletionStatus.PENDING
    assert request.report_titles == ("Levi's Q3", "Denim overview")
    assert request.criteria == "reports mentioning Levi's"
    assert request.confirmation_phrase == "delete 2 reports"
    assert request.expires_at == NOW + timedelta(minutes=5)
    assert len(repo.list_for_owner(SAM.id)) == 4


def test_nothing_matching_says_so(repo: SqliteReportRepository) -> None:
    with pytest.raises(NotFoundError) as caught:
        use_case(repo).preview(SAM, DeleteIntent(DeleteTarget.MENTIONING, "Nike"), HERE)

    assert caught.value.user_message == (
        "You don't have any reports mentioning Nike, so there's nothing to delete."
    )
