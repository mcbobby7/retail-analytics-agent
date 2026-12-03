"""SQLite connection settings and schema migrations."""

import sqlite3
from pathlib import Path

import pytest

from retail_agent.infrastructure.persistence.sqlite import (
    MIGRATIONS,
    Migration,
    applied_versions,
    connect,
    migrate,
    open_database,
)


def tables(path: Path | str) -> set[str]:
    connection = connect(path)
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {row["name"] for row in rows}


def test_a_new_database_gets_every_migration(tmp_path: Path) -> None:
    path = tmp_path / "data" / "agent.db"

    open_database(path)

    assert {
        "reports",
        "report_entities",
        "deletion_log",
        "traces",
        "spans",
        "schema_migrations",
    } <= tables(path)
    assert applied_versions(connect(path)) == [m.version for m in MIGRATIONS]


def test_migrations_only_run_once(tmp_path: Path) -> None:
    path = tmp_path / "agent.db"
    first = migrate(connect(path))

    second = migrate(connect(path))

    assert first == [m.version for m in MIGRATIONS]
    assert second == []


def test_new_migrations_are_picked_up_later(tmp_path: Path) -> None:
    connection = connect(tmp_path / "agent.db")
    migrate(connection)
    next_version = len(MIGRATIONS) + 1
    extra = (*MIGRATIONS, Migration(next_version, "add notes", "CREATE TABLE notes (id TEXT)"))

    assert migrate(connection, extra) == [next_version]


def test_a_failing_migration_leaves_nothing_behind(tmp_path: Path) -> None:
    connection = connect(tmp_path / "agent.db")
    broken = (Migration(1, "half", "CREATE TABLE a (id TEXT); CREATE TABLE oops ("),)

    with pytest.raises(sqlite3.OperationalError):
        migrate(connection, broken)

    assert applied_versions(connection) == []
    assert "a" not in {r["name"] for r in connection.execute("SELECT name FROM sqlite_master")}


def test_versions_must_be_in_order(tmp_path: Path) -> None:
    out_of_order = (Migration(2, "b", "SELECT 1"), Migration(1, "a", "SELECT 1"))

    with pytest.raises(ValueError, match="increasing order"):
        migrate(connect(tmp_path / "x.db"), out_of_order)


def test_foreign_keys_and_secure_delete_are_on() -> None:
    connection = connect(":memory:")

    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("PRAGMA secure_delete").fetchone()[0] == 1


def test_deleting_a_report_removes_its_entities() -> None:
    connection = open_database(":memory:")
    connection.execute("INSERT INTO reports VALUES ('r1', 'u', 'c', 't', 'b', 'now')")
    connection.execute("INSERT INTO report_entities VALUES ('r1', 'Levi''s')")

    connection.execute("DELETE FROM reports WHERE id = 'r1'")

    assert connection.execute("SELECT COUNT(*) FROM report_entities").fetchone()[0] == 0
