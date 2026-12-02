import pytest

from retail_agent.shared.ids import new_id


def test_ids_have_the_prefix_and_are_unique() -> None:
    first, second = new_id("rpt"), new_id("rpt")

    assert first.startswith("rpt_")
    assert len(first) == len("rpt_") + 12
    assert first != second


@pytest.mark.parametrize("prefix", ["", "R", "toolongprefix", "rp1"])
def test_bad_prefixes_are_rejected(prefix: str) -> None:
    with pytest.raises(ValueError, match="prefix"):
        new_id(prefix)
