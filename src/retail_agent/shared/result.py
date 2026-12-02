"""A tiny Result type for failures we expect and want to handle, not crash on.

Rule of thumb in this codebase:

- Return a ``Result`` when failing is a normal outcome the caller should deal
  with. A generated query failing validation is the main example: the agent
  reads the error and asks the model to fix the query.
- Raise an exception (see ``errors.py``) when something is genuinely wrong,
  like missing credentials or a service outage.

Works nicely with pattern matching::

    match validate(sql):
        case Ok(query):
            run(query)
        case Err(problem):
            ask_model_to_fix(problem)
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, Literal, NoReturn, TypeAlias, TypeVar

T = TypeVar("T")
E = TypeVar("E")
U = TypeVar("U")


class UnwrapError(Exception):
    """Raised when you unwrap an Err as if it were an Ok."""


@dataclass(frozen=True, slots=True)
class Ok(Generic[T]):
    value: T

    def is_ok(self) -> Literal[True]:
        return True

    def is_err(self) -> Literal[False]:
        return False

    def unwrap(self) -> T:
        return self.value

    def unwrap_or(self, default: U) -> T | U:
        return self.value

    def map(self, fn: Callable[[T], U]) -> "Ok[U]":
        return Ok(fn(self.value))


@dataclass(frozen=True, slots=True)
class Err(Generic[E]):
    error: E

    def is_ok(self) -> Literal[False]:
        return False

    def is_err(self) -> Literal[True]:
        return True

    def unwrap(self) -> NoReturn:
        cause = self.error if isinstance(self.error, BaseException) else None
        raise UnwrapError(f"Called unwrap() on an Err: {self.error!r}") from cause

    def unwrap_or(self, default: U) -> U:
        return default

    # Any, so a function written for the Ok value type-checks on a Result too.
    def map(self, fn: Callable[[Any], object]) -> "Err[E]":
        return self


Result: TypeAlias = Ok[T] | Err[E]
