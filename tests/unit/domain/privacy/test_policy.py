import pytest

from retail_agent.domain.analytics import ColumnRef
from retail_agent.domain.privacy import PrivacyPolicy, Sensitivity
from retail_agent.shared.errors import PrivacyViolationError


def col(name: str) -> ColumnRef:
    return ColumnRef.parse(name)


# The rules the client confirmed, applied to the thelook tables.
POLICY = PrivacyPolicy.from_names(
    pii=[
        "users.first_name",
        "users.last_name",
        "users.email",
        "users.street_address",
        "users.postal_code",
        "users.latitude",
        "users.longitude",
    ],
    aggregate_only=[
        "users.city",
        "users.state",
        "users.country",
        "users.age",
        "users.gender",
        "users.traffic_source",
    ],
    pseudonymize=["users.id", "orders.user_id", "order_items.user_id"],
)


# --- Sensitivity ---


@pytest.mark.parametrize(
    ("column", "expected"),
    [
        ("users.email", Sensitivity.PII),
        ("users.latitude", Sensitivity.PII),
        ("users.state", Sensitivity.AGGREGATE_ONLY),
        ("users.age", Sensitivity.AGGREGATE_ONLY),
        ("order_items.user_id", Sensitivity.PSEUDONYMIZE),
        ("products.brand", Sensitivity.PUBLIC),
        ("order_items.sale_price", Sensitivity.PUBLIC),
    ],
)
def test_every_column_has_a_sensitivity(column: str, expected: Sensitivity) -> None:
    assert POLICY.sensitivity(col(column)) is expected


def test_default_minimum_group_size_is_five() -> None:
    assert POLICY.min_group_size == 5


# --- PII is never touched ---


def test_query_touching_only_safe_columns_passes() -> None:
    POLICY.check_referenced([col("products.brand"), col("users.state")])


def test_selecting_pii_is_blocked() -> None:
    with pytest.raises(PrivacyViolationError) as caught:
        POLICY.check_referenced([col("products.brand"), col("users.email")])

    assert "users.email" in caught.value.detail
    # The user gets a friendly message, not column names.
    assert "email" not in caught.value.user_message


def test_filtering_on_pii_is_blocked_too() -> None:
    # "Is there a customer with this email?" leaks as much as showing it.
    with pytest.raises(PrivacyViolationError):
        POLICY.check_referenced([col("users.email")])


def test_all_blocked_columns_are_reported_together() -> None:
    with pytest.raises(PrivacyViolationError) as caught:
        POLICY.check_referenced([col("users.last_name"), col("users.first_name")])

    assert caught.value.detail.endswith("users.first_name, users.last_name")


# --- Demographics only in aggregates ---


def test_demographics_are_fine_in_aggregated_results() -> None:
    POLICY.check_output([col("users.state"), col("users.gender")], aggregated=True)


def test_demographics_listed_per_customer_are_blocked() -> None:
    with pytest.raises(PrivacyViolationError) as caught:
        POLICY.check_output([col("users.id"), col("users.age")], aggregated=False)

    assert "group totals" in caught.value.user_message


def test_pii_is_blocked_even_in_aggregated_output() -> None:
    with pytest.raises(PrivacyViolationError):
        POLICY.check_output([col("users.email")], aggregated=True)


def test_public_columns_can_be_listed_row_by_row() -> None:
    POLICY.check_output([col("products.name"), col("products.brand")], aggregated=False)


# --- Small groups ---


def test_grouping_by_demographics_needs_small_group_suppression() -> None:
    assert POLICY.needs_small_group_suppression([col("products.brand"), col("users.state")])


def test_grouping_by_public_columns_does_not() -> None:
    assert not POLICY.needs_small_group_suppression([col("products.brand")])


@pytest.mark.parametrize(("size", "too_small"), [(1, True), (4, True), (5, False), (50, False)])
def test_groups_below_the_minimum_are_too_small(size: int, too_small: bool) -> None:
    assert POLICY.is_group_too_small(size) is too_small


def test_minimum_group_size_is_configurable() -> None:
    strict = PrivacyPolicy.from_names(pii=["users.email"], min_group_size=20)

    assert strict.is_group_too_small(19)
    assert not strict.is_group_too_small(20)


# --- Pseudonyms ---


def test_user_ids_are_pseudonymized() -> None:
    assert POLICY.should_pseudonymize(col("order_items.user_id"))
    assert not POLICY.should_pseudonymize(col("products.id"))


# --- Config mistakes fail loudly ---


def test_policy_without_any_pii_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least one PII"):
        PrivacyPolicy.from_names(pii=[])


def test_a_column_cannot_be_in_two_buckets() -> None:
    with pytest.raises(ValueError, match=r"users\.state can't be both pii and aggregate_only"):
        PrivacyPolicy.from_names(pii=["users.state"], aggregate_only=["users.state"])


def test_minimum_group_size_below_two_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least 2"):
        PrivacyPolicy.from_names(pii=["users.email"], min_group_size=1)
