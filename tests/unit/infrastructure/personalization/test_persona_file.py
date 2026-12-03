"""The persona file reloads on edit, and a broken edit never breaks the agent."""

import os
from pathlib import Path

import pytest
import yaml

from retail_agent.domain.personalization import Persona
from retail_agent.infrastructure.personalization.persona_file import PersonaFile, parse_persona

ROOT = Path(__file__).parents[4]
GOOD = {"name": "Exec", "tone": "upbeat", "instructions": "Be  brief.", "version": 2}


def write(path: Path, data: object, *, bump: int = 0) -> None:
    path.write_text(yaml.safe_dump(data) if not isinstance(data, str) else data)
    # Make sure the modification time moves even on fast filesystems.
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + bump * 1_000_000_000))


def test_the_shipped_persona_loads() -> None:
    persona = PersonaFile(ROOT / "config" / "persona.yaml").current()

    assert persona.name == "Weekly exec tone"
    assert persona.updated_at is not None


def test_no_file_means_the_default() -> None:
    assert PersonaFile(Path("/nowhere/persona.yaml")).current() == Persona.default()


def test_an_edit_shows_up_on_the_next_call_without_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "persona.yaml"
    write(path, GOOD)
    source = PersonaFile(path)
    assert source.current().tone == "upbeat"

    write(path, {**GOOD, "tone": "calm and measured", "version": 3}, bump=1)

    assert source.current().tone == "calm and measured"
    assert source.current().version == 3


@pytest.mark.parametrize(
    "broken",
    [
        "name: [unclosed",
        {"name": "Exec"},  # no tone
        {**GOOD, "instructions": "x" * 5000},
        {**GOOD, "surprise": True},
    ],
)
def test_a_broken_edit_keeps_the_last_good_persona(tmp_path: Path, broken: object) -> None:
    path = tmp_path / "persona.yaml"
    write(path, GOOD)
    source = PersonaFile(path)
    source.current()

    write(path, broken, bump=1)

    assert source.current().tone == "upbeat"
    assert source.last_error


def test_fixing_the_file_clears_the_error(tmp_path: Path) -> None:
    path = tmp_path / "persona.yaml"
    write(path, "name: [unclosed")
    source = PersonaFile(path)
    assert source.current() == Persona.default()

    write(path, GOOD, bump=1)

    assert source.current().name == "Exec"
    assert source.last_error == ""


def test_whitespace_in_instructions_is_tidied() -> None:
    assert parse_persona(GOOD).instructions == "Be brief."
