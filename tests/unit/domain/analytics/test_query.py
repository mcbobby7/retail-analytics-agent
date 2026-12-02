from datetime import date

import pytest

from retail_agent.domain.analytics import (
    DateRange,
    Filter,
    FilterOp,
    InvalidQuerySpecError,
    OrderBy,
    QuerySpec,
    RelativeRange,
    TimeGrain,
    TimeWindow,
)

# --- A realistic spec ---


def test_revenue_by_category_in_california_last_quarter() -> None:
    spec = QuerySpec(
        metrics=("revenue",),
        dimensions=("products.category",),
        filters=(Filter("users.state", FilterOp.EQ, ("California",)),),
        time=TimeWindow("orders.created_at", range=RelativeRange.LAST_QUARTER),
        order_by=(OrderBy("revenue"),),
        limit=50,
    )

    assert spec.outputs == {"revenue", "products.category"}
    assert spec.referenced_dimensions == {
        "products.category",
        "users.state",
        "orders.created_at",
    }


def test_time_grain_adds_the_date_column_to_the_output() -> None:
    spec = QuerySpec(
        metrics=("revenue",),
        time=TimeWindow("orders.created_at", grain=TimeGrain.MONTH),
        order_by=(OrderBy("orders.created_at", descending=False),),
    )

    assert spec.outputs == {"revenue", "orders.created_at"}


def test_defaults() -> None:
    spec = QuerySpec(metrics=("revenue",))

    assert spec.limit == 100
    assert spec.dimensions == ()
    assert spec.time is None


# --- Metrics and dimensions ---


def test_needs_at_least_one_metric() -> None:
    with pytest.raises(InvalidQuerySpecError, match="at least one metric"):
        QuerySpec(metrics=())


def test_rejects_duplicate_metrics() -> None:
    with pytest.raises(InvalidQuerySpecError, match="more than once"):
        QuerySpec(metrics=("revenue", "revenue"))


def test_rejects_too_many_metrics() -> None:
    with pytest.raises(InvalidQuerySpecError, match="at most 10 metrics"):
        QuerySpec(metrics=tuple(f"m{i}" for i in range(11)))


def test_rejects_metric_names_that_look_like_sql() -> None:
    with pytest.raises(InvalidQuerySpecError, match="valid metric name"):
        QuerySpec(metrics=("SUM(sale_price)",))


def test_rejects_badly_shaped_dimensions() -> None:
    with pytest.raises(InvalidQuerySpecError, match=r"entity\.column"):
        QuerySpec(metrics=("revenue",), dimensions=("category",))


def test_rejects_duplicate_dimensions() -> None:
    with pytest.raises(InvalidQuerySpecError, match="more than once"):
        QuerySpec(metrics=("revenue",), dimensions=("users.state", "users.state"))


def test_rejects_too_many_dimensions() -> None:
    with pytest.raises(InvalidQuerySpecError, match="at most 5 dimensions"):
        QuerySpec(metrics=("revenue",), dimensions=tuple(f"users.d{i}" for i in range(6)))


def test_time_column_must_use_the_grain_not_the_dimension_list() -> None:
    with pytest.raises(InvalidQuerySpecError, match="time grain"):
        QuerySpec(
            metrics=("revenue",),
            dimensions=("orders.created_at",),
            time=TimeWindow("orders.created_at", grain=TimeGrain.MONTH),
        )


# --- Filters ---


def test_in_filter_takes_several_values() -> None:
    f = Filter("users.state", FilterOp.IN, ("California", "Texas"))

    assert f.values == ("California", "Texas")


def test_single_value_operators_take_exactly_one_value() -> None:
    with pytest.raises(InvalidQuerySpecError, match="exactly one value"):
        Filter("users.state", FilterOp.EQ, ("California", "Texas"))


def test_filter_needs_a_value() -> None:
    with pytest.raises(InvalidQuerySpecError, match="at least one value"):
        Filter("users.state", FilterOp.IN, ())


def test_filter_value_list_is_capped() -> None:
    with pytest.raises(InvalidQuerySpecError, match="more than 100"):
        Filter("products.brand", FilterOp.IN, tuple(str(i) for i in range(101)))


def test_filter_values_are_kept_as_data_even_if_they_look_like_sql() -> None:
    # Nothing is rejected here; the compiler passes values as query parameters,
    # so this string can never become part of the SQL itself.
    f = Filter("products.brand", FilterOp.EQ, ("x' OR '1'='1",))

    assert f.values == ("x' OR '1'='1",)


def test_rejects_too_many_filters() -> None:
    filters = tuple(Filter("users.state", FilterOp.EQ, (str(i),)) for i in range(11))

    with pytest.raises(InvalidQuerySpecError, match="at most 10 filters"):
        QuerySpec(metrics=("revenue",), filters=filters)


# --- Sorting and limit ---


def test_can_only_sort_by_selected_columns() -> None:
    with pytest.raises(InvalidQuerySpecError, match="isn't selected") as caught:
        QuerySpec(metrics=("revenue",), order_by=(OrderBy("customers"),))

    # The message tells the model what it could sort by, so it can fix the spec.
    assert "revenue" in str(caught.value)


def test_rejects_sorting_by_the_same_field_twice() -> None:
    with pytest.raises(InvalidQuerySpecError, match="more than once"):
        QuerySpec(metrics=("revenue",), order_by=(OrderBy("revenue"), OrderBy("revenue")))


@pytest.mark.parametrize("limit", [0, 1001])
def test_limit_must_be_in_range(limit: int) -> None:
    with pytest.raises(InvalidQuerySpecError, match="Limit"):
        QuerySpec(metrics=("revenue",), limit=limit)


# --- Date ranges ---


def test_date_range_start_must_be_before_end() -> None:
    with pytest.raises(InvalidQuerySpecError, match="before end"):
        DateRange(date(2026, 3, 1), date(2026, 3, 1))


TODAY = date(2026, 12, 2)


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        (RelativeRange.LAST_7_DAYS, DateRange(date(2026, 11, 26), date(2026, 12, 3))),
        (RelativeRange.LAST_30_DAYS, DateRange(date(2026, 11, 3), date(2026, 12, 3))),
        (RelativeRange.LAST_90_DAYS, DateRange(date(2026, 9, 4), date(2026, 12, 3))),
        (RelativeRange.LAST_MONTH, DateRange(date(2026, 11, 1), date(2026, 12, 1))),
        (RelativeRange.LAST_QUARTER, DateRange(date(2026, 7, 1), date(2026, 10, 1))),
        (RelativeRange.LAST_YEAR, DateRange(date(2025, 1, 1), date(2026, 1, 1))),
        (RelativeRange.MONTH_TO_DATE, DateRange(date(2026, 12, 1), date(2026, 12, 3))),
        (RelativeRange.QUARTER_TO_DATE, DateRange(date(2026, 10, 1), date(2026, 12, 3))),
        (RelativeRange.YEAR_TO_DATE, DateRange(date(2026, 1, 1), date(2026, 12, 3))),
    ],
)
def test_relative_ranges_resolve_to_dates(relative: RelativeRange, expected: DateRange) -> None:
    assert relative.resolve(TODAY) == expected


def test_all_time_means_no_date_filter() -> None:
    assert RelativeRange.ALL_TIME.resolve(TODAY) is None


def test_last_quarter_in_q1_goes_back_to_previous_year() -> None:
    assert RelativeRange.LAST_QUARTER.resolve(date(2026, 2, 15)) == DateRange(
        date(2025, 10, 1), date(2026, 1, 1)
    )


def test_last_month_in_january_goes_back_to_previous_year() -> None:
    assert RelativeRange.LAST_MONTH.resolve(date(2026, 1, 10)) == DateRange(
        date(2025, 12, 1), date(2026, 1, 1)
    )


def test_time_window_with_fixed_dates() -> None:
    q1 = DateRange(date(2026, 1, 1), date(2026, 4, 1))
    window = TimeWindow("orders.created_at", range=q1)

    assert window.resolve(TODAY) == q1


def test_time_window_with_relative_range() -> None:
    window = TimeWindow("orders.created_at", range=RelativeRange.LAST_MONTH)

    assert window.resolve(TODAY) == DateRange(date(2026, 11, 1), date(2026, 12, 1))
