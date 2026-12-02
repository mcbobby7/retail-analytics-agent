from pathlib import Path

import pytest

from retail_agent.domain.analytics import ColumnRef
from retail_agent.domain.privacy import Sensitivity
from retail_agent.infrastructure.privacy.policy_loader import load_privacy_policy
from retail_agent.shared.errors import ConfigurationError

REAL = Path(__file__).parents[4] / "config" / "privacy.yaml"


def test_loads_the_agreed_policy() -> None:
    policy = load_privacy_policy(REAL)

    assert policy.min_group_size == 5
    assert policy.sensitivity(ColumnRef.parse("users.email")) is Sensitivity.PII
    assert policy.sensitivity(ColumnRef.parse("users.user_geom")) is Sensitivity.PII
    assert policy.sensitivity(ColumnRef.parse("users.state")) is Sensitivity.AGGREGATE_ONLY
    assert policy.sensitivity(ColumnRef.parse("order_items.user_id")) is Sensitivity.PSEUDONYMIZE


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="not found"):
        load_privacy_policy(tmp_path / "nope.yaml")


def test_policy_needs_pii_columns(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("pii: []\n")

    with pytest.raises(ConfigurationError, match="wrong structure"):
        load_privacy_policy(path)


def test_overlapping_buckets_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("pii: [users.state]\naggregate_only: [users.state]\n")

    with pytest.raises(ConfigurationError, match="can't be both"):
        load_privacy_policy(path)
