from datetime import timedelta

import pytest

from retail_agent.domain.access import User
from retail_agent.domain.reports import (
    ConfirmationMismatchError,
    DeletionNotPendingError,
    DeletionRequest,
    DeletionStatus,
    Report,
)
from retail_agent.shared.errors import AccessDeniedError, NotFoundError
from tests.unit.domain.reports.conftest import NOW, make_report


def levis_reports(owner: User) -> list[Report]:
    return [
        make_report(owner, title="Levi's Q2", mentioned=("Levi's",)),
        make_report(owner, title="Levi's Q3", mentioned=("Levi's",)),
        make_report(owner, title="Levi's vs Wrangler", mentioned=("Levi's", "Wrangler")),
    ]


def preview(user: User, matches: list[Report]) -> DeletionRequest:
    return DeletionRequest.preview(
        user=user, criteria="reports mentioning Levi's", matches=matches, now=NOW
    )


# --- Preview ---


def test_preview_lists_exactly_the_matched_reports(sam: User) -> None:
    reports = levis_reports(sam)

    request = preview(sam, reports)

    assert request.status is DeletionStatus.PENDING
    assert request.count == 3
    assert set(request.report_ids) == {r.id for r in reports}
    assert set(request.report_titles) == {"Levi's Q2", "Levi's Q3", "Levi's vs Wrangler"}
    assert request.id.startswith("del_")


def test_confirmation_phrase_includes_the_count(sam: User) -> None:
    assert preview(sam, levis_reports(sam)).confirmation_phrase == "delete 3 reports"
    assert preview(sam, levis_reports(sam)[:1]).confirmation_phrase == "delete 1 report"


def test_preview_with_no_matches_says_so(sam: User) -> None:
    with pytest.raises(NotFoundError) as caught:
        preview(sam, [])

    assert caught.value.user_message == "I couldn't find any of your reports matching that."


def test_preview_refuses_reports_owned_by_someone_else(sam: User, alex: User) -> None:
    mixed = [*levis_reports(sam), make_report(alex, title="Nike Q3")]

    with pytest.raises(AccessDeniedError):
        preview(sam, mixed)


def test_request_expires_after_five_minutes_by_default(sam: User) -> None:
    request = preview(sam, levis_reports(sam))

    assert request.expires_at == NOW + timedelta(minutes=5)


# --- Confirm ---


def test_typing_the_phrase_confirms(sam: User) -> None:
    request = preview(sam, levis_reports(sam))

    confirmed = request.confirm(user=sam, typed="delete 3 reports", now=NOW)

    assert confirmed.status is DeletionStatus.CONFIRMED
    assert confirmed.report_ids == request.report_ids
    # The original request is untouched; each step returns a new one.
    assert request.status is DeletionStatus.PENDING


def test_phrase_ignores_case_and_extra_spaces(sam: User) -> None:
    request = preview(sam, levis_reports(sam))

    assert request.confirm(user=sam, typed="  Delete   3 REPORTS ", now=NOW).status is (
        DeletionStatus.CONFIRMED
    )


@pytest.mark.parametrize("typed", ["yes", "y", "confirm", "delete", "delete 2 reports", ""])
def test_anything_else_deletes_nothing(sam: User, typed: str) -> None:
    request = preview(sam, levis_reports(sam))

    with pytest.raises(ConfirmationMismatchError) as caught:
        request.confirm(user=sam, typed=typed, now=NOW)

    assert "delete 3 reports" in caught.value.user_message


def test_only_the_requester_can_confirm(sam: User, alex: User) -> None:
    request = preview(sam, levis_reports(sam))

    with pytest.raises(AccessDeniedError):
        request.confirm(user=alex, typed="delete 3 reports", now=NOW)


def test_cannot_confirm_after_it_expires(sam: User) -> None:
    request = preview(sam, levis_reports(sam))

    with pytest.raises(DeletionNotPendingError):
        request.confirm(user=sam, typed="delete 3 reports", now=NOW + timedelta(minutes=5))


def test_cannot_confirm_twice(sam: User) -> None:
    confirmed = preview(sam, levis_reports(sam)).confirm(
        user=sam, typed="delete 3 reports", now=NOW
    )

    with pytest.raises(DeletionNotPendingError):
        confirmed.confirm(user=sam, typed="delete 3 reports", now=NOW)


# --- Cancel and expire ---


def test_user_can_cancel(sam: User) -> None:
    cancelled = preview(sam, levis_reports(sam)).cancel(user=sam, now=NOW)

    assert cancelled.status is DeletionStatus.CANCELLED


def test_cancelled_request_cannot_be_confirmed(sam: User) -> None:
    cancelled = preview(sam, levis_reports(sam)).cancel(user=sam, now=NOW)

    with pytest.raises(DeletionNotPendingError):
        cancelled.confirm(user=sam, typed="delete 3 reports", now=NOW)


def test_expire_marks_old_pending_requests(sam: User) -> None:
    request = preview(sam, levis_reports(sam))

    assert request.expire(NOW + timedelta(minutes=1)).status is DeletionStatus.PENDING
    assert request.expire(NOW + timedelta(minutes=6)).status is DeletionStatus.EXPIRED


def test_expire_leaves_finished_requests_alone(sam: User) -> None:
    confirmed = preview(sam, levis_reports(sam)).confirm(
        user=sam, typed="delete 3 reports", now=NOW
    )

    assert confirmed.expire(NOW + timedelta(hours=1)).status is DeletionStatus.CONFIRMED


# --- Invariants ---


def test_same_report_cannot_be_listed_twice(sam: User) -> None:
    report = make_report(sam)

    with pytest.raises(ValueError, match="only be listed once"):
        preview(sam, [report, report])
