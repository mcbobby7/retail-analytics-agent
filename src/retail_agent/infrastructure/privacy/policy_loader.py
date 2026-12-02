"""Reads config/privacy.yaml into a domain PrivacyPolicy."""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from retail_agent.domain.privacy import DEFAULT_MIN_GROUP_SIZE, PrivacyPolicy
from retail_agent.shared.errors import ConfigurationError


class _PrivacyFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pii: list[str] = Field(min_length=1)
    aggregate_only: list[str] = []
    pseudonymize: list[str] = []
    min_group_size: int = DEFAULT_MIN_GROUP_SIZE


def load_privacy_policy(path: Path) -> PrivacyPolicy:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigurationError(f"privacy policy file not found: {path}") from None
    except yaml.YAMLError as error:
        raise ConfigurationError(f"{path} isn't valid YAML: {error}") from error

    try:
        raw = _PrivacyFile.model_validate(data)
        return PrivacyPolicy.from_names(
            pii=raw.pii,
            aggregate_only=raw.aggregate_only,
            pseudonymize=raw.pseudonymize,
            min_group_size=raw.min_group_size,
        )
    except ValidationError as error:
        raise ConfigurationError(f"{path} has the wrong structure:\n{error}") from error
    except ValueError as error:
        raise ConfigurationError(f"{path}: {error}") from error
