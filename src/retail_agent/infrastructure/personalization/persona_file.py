"""config/persona.yaml, reloaded while the agent runs.

Non-developers change the tone by editing a file, with no restart. Each time
the persona is needed, we check the file's modification time; that's one
``stat`` call, so it's free to do on every question. If it changed, the file
is read again.

A broken edit (bad YAML, a missing tone, text that's far too long) never
takes the agent down. We log what's wrong and keep the last persona that
worked, or the built-in default if there never was one.

In production the file would live in a bucket or Firestore with an admin
page in front of it, and the same check-and-reload would apply.
"""

import logging
from datetime import UTC, date, datetime, time
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from retail_agent.domain.personalization import Persona

logger = logging.getLogger(__name__)


class _PersonaFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    tone: str
    instructions: str = ""
    version: int = Field(default=1, ge=1)
    updated_by: str = ""
    updated_at: date | datetime | None = None


def parse_persona(data: object) -> Persona:
    raw = _PersonaFile.model_validate(data)
    updated_at: datetime | None = None
    if isinstance(raw.updated_at, datetime):
        updated_at = raw.updated_at if raw.updated_at.tzinfo else raw.updated_at.replace(tzinfo=UTC)
    elif isinstance(raw.updated_at, date):
        updated_at = datetime.combine(raw.updated_at, time(), UTC)
    return Persona(
        name=raw.name.strip(),
        tone=raw.tone.strip(),
        instructions=" ".join(raw.instructions.split()),
        version=raw.version,
        updated_by=raw.updated_by,
        updated_at=updated_at,
    )


class PersonaFile:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._persona = Persona.default()
        self._seen: int | None = None
        self.last_error = ""

    @property
    def path(self) -> Path:
        return self._path

    def current(self) -> Persona:
        try:
            modified = self._path.stat().st_mtime_ns
        except FileNotFoundError:
            return self._persona
        if modified != self._seen:
            self._seen = modified
            self._reload()
        return self._persona

    def _reload(self) -> None:
        try:
            data = yaml.safe_load(self._path.read_text(encoding="utf-8"))
            persona = parse_persona(data)
        except Exception as error:
            self.last_error = f"{type(error).__name__}: {error}"
            logger.warning(
                "persona.yaml has a problem, still using version %d: %s",
                self._persona.version,
                self.last_error,
            )
            return
        if persona != self._persona:
            logger.info(
                "persona reloaded",
                extra={"persona": persona.name, "version": persona.version},
            )
        self._persona = persona
        self.last_error = ""
