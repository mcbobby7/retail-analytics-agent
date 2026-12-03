"""Trace scopes: one id per question, shared by nested scopes."""

from retail_agent.shared.tracing import current_trace_id, new_trace_id, trace_scope


def test_no_trace_outside_a_scope() -> None:
    assert current_trace_id() is None


def test_a_scope_makes_a_new_id_and_clears_it_after() -> None:
    with trace_scope() as trace_id:
        assert trace_id.startswith("trc_")
        assert current_trace_id() == trace_id
    assert current_trace_id() is None


def test_nested_scopes_join_the_outer_one() -> None:
    with trace_scope() as outer, trace_scope() as inner:
        assert inner == outer


def test_an_explicit_id_wins() -> None:
    with trace_scope("trc_mine00000000") as trace_id:
        assert trace_id == "trc_mine00000000"


def test_ids_are_unique() -> None:
    assert new_trace_id() != new_trace_id()
