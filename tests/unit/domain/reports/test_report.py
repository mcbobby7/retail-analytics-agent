from datetime import datetime

import pytest

from retail_agent.domain.access import User, UserId
from retail_agent.domain.reports import ConversationId, Report, ReportId
from retail_agent.shared.errors import AccessDeniedError
from tests.unit.domain.reports.conftest import CONVERSATION, NOW, make_report


def test_create_gives_the_report_an_id_and_owner(sam: User) -> None:
    report = make_report(sam, title="  Q3 denim review  ")

    assert report.id.startswith("rpt_")
    assert report.owner_id == sam.id
    assert report.title == "Q3 denim review"
    assert report.created_at == NOW


def test_every_report_gets_its_own_id(sam: User) -> None:
    assert make_report(sam).id != make_report(sam).id


# --- Ownership ---


def test_owner_can_manage_their_report(sam: User) -> None:
    report = make_report(sam)

    assert report.is_owned_by(sam)
    report.ensure_owned_by(sam)


def test_someone_else_cannot_manage_it(sam: User, alex: User) -> None:
    report = make_report(sam)

    assert not report.is_owned_by(alex)
    with pytest.raises(AccessDeniedError, match="mgr_sport") as caught:
        report.ensure_owned_by(alex)
    assert caught.value.user_message == "You can only manage reports you created."


def test_even_the_ceo_cannot_manage_someone_elses_report(sam: User) -> None:
    # The brief says users delete their own reports. Seeing all data doesn't change that.
    with pytest.raises(AccessDeniedError):
        make_report(sam).ensure_owned_by(User.ceo("ceo", "Dana"))


# --- Mentions ---


def test_mentions_recorded_entities_ignoring_case(sam: User) -> None:
    report = make_report(sam, mentioned=("Levi's", "Jeans"))

    assert report.mentions("levi's")
    assert report.mentions("  JEANS ")
    assert not report.mentions("Nike")


def test_mentions_falls_back_to_title_and_body(sam: User) -> None:
    report = make_report(sam, title="Wrangler vs Levi's", body="Lee jeans sold well too.")

    assert report.mentions("wrangler")
    assert report.mentions("Lee")


def test_mentions_matches_whole_words_only(sam: User) -> None:
    report = make_report(sam, body="Most sales came from Leeds.")

    assert not report.mentions("Lee")


def test_mentions_ignores_extra_spaces_inside_names(sam: User) -> None:
    report = make_report(sam, body="Calvin   Klein had a strong month.")

    assert report.mentions("calvin klein")


def test_blank_name_never_matches(sam: User) -> None:
    assert not make_report(sam).mentions("   ")


def test_blank_mentioned_entities_are_dropped(sam: User) -> None:
    report = make_report(sam, mentioned=("Levi's", "  ", ""))

    assert report.mentioned_entities == {"Levi's"}


# --- Conversation ---


def test_knows_which_conversation_it_came_from(sam: User) -> None:
    report = make_report(sam)

    assert report.belongs_to(CONVERSATION)
    assert not report.belongs_to(ConversationId("conv_other"))


# --- Invariants ---


def _report(**overrides: object) -> Report:
    fields: dict[str, object] = {
        "id": ReportId("rpt_1"),
        "owner_id": UserId("mgr_denim"),
        "conversation_id": CONVERSATION,
        "title": "Title",
        "body": "Body",
        "created_at": NOW,
    }
    fields.update(overrides)
    return Report(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"title": "  "}, "needs a title"),
        ({"title": "x" * 201}, "limited to 200"),
        ({"body": ""}, "can't be empty"),
        ({"created_at": datetime(2026, 12, 2, 10, 0)}, "timezone"),
    ],
)
def test_invalid_reports_are_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _report(**overrides)
