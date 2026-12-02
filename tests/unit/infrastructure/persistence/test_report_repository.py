"""Saving, listing and hard-deleting reports in SQLite."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.reports import ConversationId, DeletionRequest, Report
from retail_agent.infrastructure.persistence.report_repository import SqliteReportRepository
from retail_agent.infrastructure.persistence.sqlite import open_database

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
SAM = User.manager("denim", "Sam", ["Levi's"])
PRIYA = User.manager("premium", "Priya", ["Calvin Klein"])


def report(owner: User, title: str, minutes: int = 0, entities: tuple[str, ...] = ()) -> Report:
    return Report.create(
        owner=owner,
        conversation_id=ConversationId("conv_1"),
        title=title,
        body=f"Body of {title}",
        created_at=NOW + timedelta(minutes=minutes),
        mentioned_entities=entities,
    )


@pytest.fixture
def repo() -> SqliteReportRepository:
    return SqliteReportRepository(open_database(":memory:"))


def confirmed(user: User, reports: list[Report]) -> DeletionRequest:
    request = DeletionRequest.preview(user=user, criteria="test", matches=reports, now=NOW)
    return request.confirm(user=user, typed=request.confirmation_phrase, now=NOW)


def test_a_saved_report_comes_back_exactly(repo: SqliteReportRepository) -> None:
    original = report(SAM, "Levi's Q3", entities=("Levi's", "Jeans"))

    repo.add(original)

    assert repo.get(original.id) == original


def test_unknown_ids_return_none(repo: SqliteReportRepository) -> None:
    assert repo.get(report(SAM, "x").id) is None


def test_listing_only_shows_your_own_reports_oldest_first(repo: SqliteReportRepository) -> None:
    later = report(SAM, "Later", minutes=5)
    earlier = report(SAM, "Earlier")
    repo.add(later)
    repo.add(earlier)
    repo.add(report(PRIYA, "Not Sam's"))

    assert [r.title for r in repo.list_for_owner(SAM.id)] == ["Earlier", "Later"]


def test_confirmed_deletion_removes_the_reports_for_good(repo: SqliteReportRepository) -> None:
    keep, gone = report(SAM, "Keep"), report(SAM, "Gone", entities=("Levi's",))
    repo.add(keep)
    repo.add(gone)

    deleted = repo.delete_confirmed(confirmed(SAM, [gone]), at=NOW)

    assert deleted == 1
    assert repo.get(gone.id) is None
    assert repo.get(keep.id) == keep


def test_deletions_are_logged_without_any_report_content(repo: SqliteReportRepository) -> None:
    gone = report(SAM, "Secret plans")
    repo.add(gone)
    request = confirmed(SAM, [gone])

    repo.delete_confirmed(request, at=NOW)

    row = repo._db.execute("SELECT * FROM deletion_log").fetchone()
    assert row["requested_by"] == "denim"
    assert json.loads(row["report_ids"]) == [gone.id]
    assert row["deleted"] == 1
    assert "Secret plans" not in " ".join(str(v) for v in tuple(row))


def test_unconfirmed_requests_delete_nothing(repo: SqliteReportRepository) -> None:
    mine = report(SAM, "Mine")
    repo.add(mine)
    pending = DeletionRequest.preview(user=SAM, criteria="x", matches=[mine], now=NOW)

    with pytest.raises(ValueError, match="hasn't been confirmed"):
        repo.delete_confirmed(pending, at=NOW)

    assert repo.get(mine.id) is not None


def test_someone_elses_reports_are_never_deleted(repo: SqliteReportRepository) -> None:
    theirs = report(PRIYA, "Priya's")
    repo.add(theirs)
    # Build a request that names Priya's report but comes from Sam. The domain
    # would refuse this; the database check is the second line of defence.
    request = DeletionRequest.preview(user=PRIYA, criteria="x", matches=[theirs], now=NOW)
    forged = request.confirm(user=PRIYA, typed=request.confirmation_phrase, now=NOW)
    object.__setattr__(forged, "requested_by", SAM.id)

    assert repo.delete_confirmed(forged, at=NOW) == 0
    assert repo.get(theirs.id) is not None


def test_reports_already_gone_are_counted_honestly(repo: SqliteReportRepository) -> None:
    a, b = report(SAM, "A"), report(SAM, "B")
    repo.add(a)
    repo.add(b)
    request = confirmed(SAM, [a, b])
    repo.delete_confirmed(confirmed(SAM, [a]), at=NOW)

    assert repo.delete_confirmed(request, at=NOW) == 1
