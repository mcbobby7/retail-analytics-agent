import pytest

from retail_agent.domain.access import DataScope, Role, User, UserId
from retail_agent.shared.errors import AccessDeniedError

# --- DataScope ---


def test_all_brands_scope_allows_any_brand() -> None:
    scope = DataScope.all_brands()

    assert scope.unrestricted
    assert scope.allows("Levi's")
    assert scope.allows("Anything At All")


def test_restricted_scope_only_allows_its_own_brands() -> None:
    scope = DataScope.only(["Levi's", "Calvin Klein"])

    assert scope.allows("Levi's")
    assert scope.allows("Calvin Klein")
    assert not scope.allows("Nike")


def test_brand_check_ignores_case_and_spaces() -> None:
    scope = DataScope.only(["Levi's"])

    assert scope.allows("levi's")
    assert scope.allows("  LEVI'S ")


def test_original_brand_spelling_is_kept_for_queries() -> None:
    scope = DataScope.only(["  Levi's", "Calvin Klein "])

    assert scope.sorted_brands() == ("Calvin Klein", "Levi's")


def test_require_passes_silently_for_an_allowed_brand() -> None:
    DataScope.only(["Levi's"]).require("levi's")


def test_require_raises_a_friendly_error_for_another_brand() -> None:
    scope = DataScope.only(["Levi's"])

    with pytest.raises(AccessDeniedError) as caught:
        scope.require("Nike")

    assert caught.value.user_message == "Nike isn't one of the brands you have access to."
    # The user isn't told which brands they do have; that stays in the log detail.
    assert "Levi's" not in caught.value.user_message
    assert "Levi's" in caught.value.detail


def test_restricted_scope_without_brands_is_rejected() -> None:
    with pytest.raises(ValueError, match="at least one brand"):
        DataScope.only([])


def test_blank_brand_names_are_rejected() -> None:
    with pytest.raises(ValueError, match="blank"):
        DataScope.only(["Levi's", "   "])


def test_unrestricted_scope_cannot_also_list_brands() -> None:
    with pytest.raises(ValueError, match="unrestricted"):
        DataScope(unrestricted=True, brands=frozenset({"Levi's"}))


# --- User ---


def test_ceo_sees_every_brand() -> None:
    ceo = User.ceo("ceo", "Dana")

    assert ceo.role is Role.CEO
    assert ceo.can_see_brand("Levi's")
    assert ceo.can_see_brand("Nike")


def test_manager_sees_only_their_brands() -> None:
    manager = User.manager("mgr_denim", "Sam", ["Levi's", "Wrangler"])

    assert manager.role is Role.MANAGER
    assert manager.can_see_brand("Wrangler")
    assert not manager.can_see_brand("Nike")


def test_ceo_cannot_be_given_a_restricted_scope() -> None:
    with pytest.raises(ValueError, match="CEO"):
        User(UserId("ceo"), "Dana", Role.CEO, DataScope.only(["Levi's"]))


def test_manager_cannot_be_given_every_brand() -> None:
    with pytest.raises(ValueError, match="Managers"):
        User(UserId("mgr_denim"), "Sam", Role.MANAGER, DataScope.all_brands())


def test_user_id_cannot_be_blank() -> None:
    with pytest.raises(ValueError, match="blank"):
        User.manager("  ", "Sam", ["Levi's"])


def test_users_are_immutable() -> None:
    manager = User.manager("mgr_denim", "Sam", ["Levi's"])

    with pytest.raises(AttributeError):
        manager.role = Role.CEO  # type: ignore[misc]  # writing to it is the point of the test
