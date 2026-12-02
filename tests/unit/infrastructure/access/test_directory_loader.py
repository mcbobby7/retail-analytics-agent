"""Loading users and their brands from config/access.yaml."""

from pathlib import Path

import pytest

from retail_agent.domain.access import Role
from retail_agent.infrastructure.access.directory_loader import load_user_directory
from retail_agent.shared.errors import ConfigurationError, NotFoundError

CONFIG = Path(__file__).parents[4] / "config"


def test_the_shipped_access_file_loads() -> None:
    directory = load_user_directory(CONFIG / "access.yaml")

    ceo = directory.get("ceo")
    assert ceo.role is Role.CEO
    assert ceo.scope.unrestricted
    denim = directory.get("denim")
    assert denim.can_see_brand("levi's")
    assert not denim.can_see_brand("Calvin Klein")


def test_lookup_ignores_case_and_lists_users_when_unknown() -> None:
    directory = load_user_directory(CONFIG / "access.yaml")

    assert directory.get(" DENIM ").id == "denim"
    with pytest.raises(NotFoundError) as caught:
        directory.get("bob")
    assert "ceo, denim" in caught.value.user_message


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "access.yaml"
    path.write_text(text)
    return path


@pytest.mark.parametrize(
    ("text", "complaint"),
    [
        ("users:\n  a:\n    name: A\n    role: manager\n", "at least one brand"),
        ("users:\n  a:\n    name: A\n    role: ceo\n    brands: [X]\n", "every brand"),
        ("users:\n  a:\n    name: A\n    role: intern\n", "wrong structure"),
        ("users: {}\n", "wrong structure"),
        ("users: [\n", "valid YAML"),
    ],
)
def test_mistakes_in_the_file_are_reported_clearly(
    tmp_path: Path, text: str, complaint: str
) -> None:
    with pytest.raises(ConfigurationError, match=complaint):
        load_user_directory(write(tmp_path, text))


def test_a_missing_file_is_a_setup_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="not found"):
        load_user_directory(tmp_path / "nope.yaml")
