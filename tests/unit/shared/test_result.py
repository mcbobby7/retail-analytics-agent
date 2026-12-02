import pytest

from retail_agent.shared.errors import QueryRejectedError
from retail_agent.shared.result import Err, Ok, Result, UnwrapError


def parse_positive(text: str) -> Result[int, str]:
    number = int(text)
    return Ok(number) if number > 0 else Err(f"{number} is not positive")


def test_ok_holds_a_value() -> None:
    result = parse_positive("3")

    assert result.is_ok()
    assert not result.is_err()
    assert result.unwrap() == 3
    assert result.unwrap_or(0) == 3


def test_err_holds_an_error() -> None:
    result = parse_positive("-1")

    assert result.is_err()
    assert not result.is_ok()
    assert result.unwrap_or(0) == 0


def test_unwrapping_an_err_raises() -> None:
    with pytest.raises(UnwrapError, match="not positive"):
        parse_positive("-1").unwrap()


def test_unwrapping_an_err_keeps_the_original_exception_as_cause() -> None:
    original = QueryRejectedError("DELETE is not allowed")

    with pytest.raises(UnwrapError) as caught:
        Err(original).unwrap()

    assert caught.value.__cause__ is original


def test_map_transforms_ok_and_leaves_err_untouched() -> None:
    assert parse_positive("4").map(lambda n: n * 10) == Ok(40)
    assert parse_positive("-4").map(lambda n: n * 10) == Err("-4 is not positive")


def test_works_with_pattern_matching() -> None:
    def describe(result: Result[int, str]) -> str:
        match result:
            case Ok(value):
                return f"got {value}"
            case Err(problem):
                return f"failed: {problem}"

    assert describe(parse_positive("2")) == "got 2"
    assert describe(parse_positive("0")) == "failed: 0 is not positive"


def test_results_are_immutable() -> None:
    result = Ok(1)

    with pytest.raises(AttributeError):
        result.value = 2  # type: ignore[misc]  # writing to it is the point of the test
