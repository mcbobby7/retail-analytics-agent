"""Trio YAML files <-> Trio entities. The format is described in docs/golden-bucket.md.

A file that doesn't follow the rules fails loudly with the file name and what's
wrong, instead of being skipped. A broken trio sitting in the bucket unnoticed
is worse than a startup error that says exactly which file to fix.
"""

from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retail_agent.domain.knowledge import Trio, TrioId, TrioSource, TrioStatus
from retail_agent.shared.errors import ConfigurationError


class _TrioFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^trio_[a-z0-9_]+$")
    question: str
    tags: list[str] = []
    author: str = Field(min_length=1)
    created_at: date | datetime
    status: Literal["approved", "draft", "retired"]
    interpretation: str = ""
    sql: str
    report: str
    reviewed_by: str = ""
    retired_reason: str = ""


def _when(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.combine(value, time(), UTC)


def parse_trio(data: object, *, source: str = "trio") -> Trio:
    try:
        raw = _TrioFile.model_validate(data)
        return Trio(
            id=TrioId(raw.id),
            question=raw.question.strip(),
            sql=raw.sql.strip(),
            report=raw.report.strip(),
            source=TrioSource.AGENT if raw.author == "agent" else TrioSource.ANALYST,
            status=TrioStatus(raw.status),
            created_at=_when(raw.created_at),
            tags=frozenset(t.strip().casefold() for t in raw.tags if t.strip()),
            interpretation=raw.interpretation.strip(),
            author=raw.author,
            reviewed_by=raw.reviewed_by,
            retired_reason=raw.retired_reason,
        )
    except ValidationError as error:
        raise ConfigurationError(f"{source} has the wrong structure:\n{error}") from error
    except ValueError as error:
        raise ConfigurationError(f"{source}: {error}") from error


def load_trios(folder: Path) -> list[Trio]:
    """Every trio in a folder, sorted by id. A missing folder just means no trios."""
    if not folder.is_dir():
        return []
    trios: list[Trio] = []
    for path in sorted(folder.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            raise ConfigurationError(f"{path} isn't valid YAML: {error}") from error
        trios.append(parse_trio(data, source=str(path)))
    ids = [t.id for t in trios]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ConfigurationError(f"Trio ids must be unique; repeated in {folder}: {duplicates}")
    return sorted(trios, key=lambda t: t.id)


def dump_trio(trio: Trio) -> str:
    """A trio as YAML, in the same layout analysts write by hand."""
    data: dict[str, object] = {
        "id": trio.id,
        "question": trio.question,
        "tags": sorted(trio.tags),
        "author": trio.author or trio.source.value,
        "created_at": trio.created_at.date().isoformat(),
        "status": trio.status.value,
        "interpretation": trio.interpretation,
        "sql": trio.sql + "\n",
        "report": trio.report + "\n",
    }
    if trio.reviewed_by:
        data["reviewed_by"] = trio.reviewed_by
    if trio.retired_reason:
        data["retired_reason"] = trio.retired_reason
    return yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)


class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper: yaml.SafeDumper, value: str) -> yaml.Node:
    style: Literal["|"] | None = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


class FolderDraftStore:
    """Drafts as YAML files in golden/drafts, ready for an analyst to review in a PR."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def add(self, trio: Trio) -> None:
        self._folder.mkdir(parents=True, exist_ok=True)
        (self._folder / f"{trio.id}.yaml").write_text(dump_trio(trio), encoding="utf-8")
