"""Masking results before they reach the model."""

from retail_agent.domain.analytics import OutputColumn
from retail_agent.domain.analytics.sql import QueryResult
from retail_agent.domain.privacy import (
    PrivacyPolicy,
    Pseudonymizer,
    PseudonymVault,
    ResultMasker,
    scrub_text,
)

POLICY = PrivacyPolicy.from_names(
    pii=["users.email", "users.first_name"],
    pseudonymize=["order_items.user_id"],
)
KEY = b"k" * 32

TOP_CUSTOMERS = QueryResult(
    columns=("user_id", "revenue"),
    rows=((101, 950.0), (202, 720.5), (None, 10.0)),
)
COLUMNS = (
    OutputColumn("user_id", "order_items.user_id", "dimension", pseudonymize=True),
    OutputColumn("revenue", "revenue", "metric"),
)


def mask(result: QueryResult, vault: PseudonymVault | None = None) -> QueryResult:
    return ResultMasker(POLICY, Pseudonymizer(KEY)).mask(
        result, COLUMNS, vault if vault is not None else PseudonymVault()
    )


# --- Pseudonyms ---


def test_customer_ids_are_swapped_for_pseudonyms() -> None:
    masked = mask(TOP_CUSTOMERS)

    ids = [row[0] for row in masked.rows]
    assert all(isinstance(i, str) and i.startswith("C-") and len(i) == 12 for i in ids[:2])
    assert 101 not in ids
    assert ids[2] is None  # nothing to hide
    assert [row[1] for row in masked.rows] == [950.0, 720.5, 10.0]


def test_the_same_id_always_gets_the_same_pseudonym() -> None:
    first = Pseudonymizer(KEY)

    assert first.pseudonym(101) == first.pseudonym(101)
    assert first.pseudonym(101) == Pseudonymizer(KEY).pseudonym(101)
    assert first.pseudonym(101) != first.pseudonym(102)


def test_a_different_key_gives_different_pseudonyms() -> None:
    assert Pseudonymizer(KEY).pseudonym(101) != Pseudonymizer(b"x" * 32).pseudonym(101)


def test_without_a_key_pseudonyms_are_still_stable_within_the_run() -> None:
    p = Pseudonymizer()

    assert p.pseudonym(5) == p.pseudonym(5)


def test_the_vault_can_map_pseudonyms_back_for_follow_ups() -> None:
    vault = PseudonymVault()
    masked = mask(TOP_CUSTOMERS, vault)
    pseudonym = str(masked.rows[0][0])

    assert vault.reveal(pseudonym) == 101
    assert vault.find_in(f"What did {pseudonym} buy? And C-0000000000?") == [pseudonym]
    assert len(vault) == 2


# --- Safety nets ---


def test_pii_columns_are_dropped_if_they_ever_show_up() -> None:
    leaked = QueryResult(columns=("Email", "revenue"), rows=(("a@b.com", 1.0),))

    masked = mask(leaked)

    assert masked.columns == ("revenue",)
    assert masked.rows == ((1.0,),)


def test_email_addresses_are_blanked_in_text() -> None:
    result = QueryResult(columns=("note",), rows=(("contact jane.doe+x@mail.example.org",),))

    assert mask(result).rows == (("contact [email hidden]",),)


def test_scrub_text_leaves_normal_text_alone() -> None:
    assert scrub_text("Revenue grew 12% @ Levi's") == "Revenue grew 12% @ Levi's"


def test_masking_keeps_the_result_metadata() -> None:
    result = QueryResult(columns=("n",), rows=((1,),), bytes_processed=99, truncated=True)

    masked = mask(result)

    assert masked.bytes_processed == 99
    assert masked.truncated
