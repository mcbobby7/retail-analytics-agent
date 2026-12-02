"""Reads config/access.yaml into a UserDirectory."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retail_agent.domain.access import User, UserDirectory
from retail_agent.shared.errors import ConfigurationError


class _UserEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    role: Literal["ceo", "manager"]
    brands: list[str] = []


class _AccessFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    users: dict[str, _UserEntry] = Field(min_length=1)


def _to_user(user_id: str, entry: _UserEntry) -> User:
    if entry.role == "ceo":
        if entry.brands:
            raise ValueError(f"{user_id}: the CEO sees every brand, so don't list any.")
        return User.ceo(user_id, entry.name)
    if not entry.brands:
        raise ValueError(f"{user_id}: a manager needs at least one brand.")
    return User.manager(user_id, entry.name, entry.brands)


def load_user_directory(path: Path) -> UserDirectory:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigurationError(f"access file not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigurationError(f"{path} isn't valid YAML: {error}") from error
    try:
        raw = _AccessFile.model_validate(data)
        return UserDirectory.of(_to_user(uid, entry) for uid, entry in raw.users.items())
    except ValidationError as error:
        raise ConfigurationError(f"{path} has the wrong structure:\n{error}") from error
    except ValueError as error:
        raise ConfigurationError(f"{path}: {error}") from error
