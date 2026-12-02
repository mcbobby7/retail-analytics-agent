"""Who is asking, and which brands they're allowed to look at.

Access is by brand only. Managers see the brands they're responsible for and
the CEO sees everything. The dataset doesn't say which manager owns which brand,
so that mapping comes from config and gets turned into these objects.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import NewType

from retail_agent.shared.errors import AccessDeniedError

UserId = NewType("UserId", str)


class Role(StrEnum):
    CEO = "ceo"
    MANAGER = "manager"


def _clean_brand(brand: str) -> str:
    cleaned = brand.strip()
    if not cleaned:
        raise ValueError("Brand names can't be blank.")
    return cleaned


@dataclass(frozen=True, slots=True)
class DataScope:
    """The brands a user may analyse. Either every brand, or a fixed list.

    Brand checks ignore case and surrounding spaces, so "levi's" matches "Levi's",
    but the original spelling is kept because that's what the SQL filter needs.
    """

    unrestricted: bool
    brands: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.unrestricted and self.brands:
            raise ValueError("An unrestricted scope can't also list specific brands.")
        if not self.unrestricted and not self.brands:
            # An empty list almost always means a config mistake, so fail loudly
            # rather than quietly giving someone access to nothing (or everything).
            raise ValueError("A restricted scope needs at least one brand.")

    @classmethod
    def all_brands(cls) -> "DataScope":
        return cls(unrestricted=True)

    @classmethod
    def only(cls, brands: Iterable[str]) -> "DataScope":
        return cls(unrestricted=False, brands=frozenset(_clean_brand(b) for b in brands))

    def allows(self, brand: str) -> bool:
        if self.unrestricted:
            return True
        wanted = brand.strip().casefold()
        return any(own.casefold() == wanted for own in self.brands)

    def require(self, brand: str) -> None:
        """Raise if the brand is outside this scope."""
        if not self.allows(brand):
            raise AccessDeniedError(
                f"brand {brand!r} is outside scope {sorted(self.brands)}",
                user_message=f"{brand.strip()} isn't one of the brands you have access to.",
            )

    def sorted_brands(self) -> tuple[str, ...]:
        """Brands in a stable order, handy for SQL filters and test snapshots."""
        return tuple(sorted(self.brands))


@dataclass(frozen=True, slots=True)
class User:
    id: UserId
    display_name: str
    role: Role
    scope: DataScope

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("User id can't be blank.")
        if self.role is Role.CEO and not self.scope.unrestricted:
            raise ValueError("The CEO always sees every brand.")
        if self.role is Role.MANAGER and self.scope.unrestricted:
            raise ValueError("Managers can only be given specific brands.")

    @classmethod
    def ceo(cls, user_id: str, display_name: str) -> "User":
        return cls(UserId(user_id), display_name, Role.CEO, DataScope.all_brands())

    @classmethod
    def manager(cls, user_id: str, display_name: str, brands: Iterable[str]) -> "User":
        return cls(UserId(user_id), display_name, Role.MANAGER, DataScope.only(brands))

    def can_see_brand(self, brand: str) -> bool:
        return self.scope.allows(brand)
