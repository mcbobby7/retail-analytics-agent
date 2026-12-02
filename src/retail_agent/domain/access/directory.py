"""The list of people who can use the agent."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from retail_agent.domain.access.models import User, UserId
from retail_agent.shared.errors import NotFoundError


@dataclass(frozen=True, slots=True)
class UserDirectory:
    users: tuple[User, ...]

    def __post_init__(self) -> None:
        if not self.users:
            raise ValueError("At least one user is needed.")
        ids = [u.id for u in self.users]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"User ids must be unique: {', '.join(duplicates)}")

    @classmethod
    def of(cls, users: Iterable[User]) -> "UserDirectory":
        return cls(tuple(users))

    def get(self, user_id: str) -> User:
        wanted = user_id.strip().casefold()
        for user in self.users:
            if user.id.casefold() == wanted:
                return user
        known = ", ".join(self.ids())
        raise NotFoundError(
            f"unknown user {user_id!r}",
            user_message=f"There's no user called '{user_id}'. Try one of: {known}.",
        )

    def ids(self) -> list[UserId]:
        return [u.id for u in self.users]

    def __iter__(self) -> Iterator[User]:
        return iter(self.users)
