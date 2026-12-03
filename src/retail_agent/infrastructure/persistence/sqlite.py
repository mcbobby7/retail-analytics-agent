"""The local SQLite database and its schema migrations.

SQLite is enough for the prototype (agreed with the client): one file, no
server, works on any laptop. The HLD covers what production would use.

Migrations are numbered and applied in order, once each, inside a
transaction, so a half-applied migration can't leave the file broken. The
``schema_migrations`` table records what has run. To change the schema, add a
new migration at the end; never edit one that has already shipped.

``secure_delete`` is switched on, so deleted reports are overwritten on disk
instead of lingering in free pages. The client asked for hard deletes with no
recovery, and this is what makes that true at the file level.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        1,
        "create reports",
        """
        CREATE TABLE reports (
            id              TEXT PRIMARY KEY,
            owner_id        TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            title           TEXT NOT NULL,
            body            TEXT NOT NULL,
            created_at      TEXT NOT NULL
        );
        CREATE INDEX reports_by_owner ON reports (owner_id, created_at);

        -- The brands, categories etc. a report is about. Used to find
        -- "reports mentioning X" without scanning every report body.
        CREATE TABLE report_entities (
            report_id TEXT NOT NULL REFERENCES reports (id) ON DELETE CASCADE,
            entity    TEXT NOT NULL,
            PRIMARY KEY (report_id, entity)
        );
        """,
    ),
    Migration(
        2,
        "create deletion audit log",
        """
        -- Who deleted how many reports, when, and why. Deliberately no titles
        -- or content: the reports are gone for good, and this shouldn't keep
        -- a copy of them.
        CREATE TABLE deletion_log (
            id           TEXT PRIMARY KEY,
            requested_by TEXT NOT NULL,
            criteria     TEXT NOT NULL,
            report_ids   TEXT NOT NULL,
            deleted      INTEGER NOT NULL,
            deleted_at   TEXT NOT NULL
        );
        """,
    ),
    Migration(
        3,
        "create traces",
        """
        -- One row per question. The totals are copied out of the spans so
        -- metrics are a cheap query instead of a walk over every span.
        CREATE TABLE traces (
            id              TEXT PRIMARY KEY,
            user_id         TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            question        TEXT NOT NULL,
            answer          TEXT NOT NULL,
            status          TEXT NOT NULL,
            error           TEXT NOT NULL,
            started_at      TEXT NOT NULL,
            duration_ms     REAL NOT NULL,
            llm_calls       INTEGER NOT NULL,
            input_tokens    INTEGER NOT NULL,
            output_tokens   INTEGER NOT NULL,
            cost_usd        REAL NOT NULL,
            queries         INTEGER NOT NULL,
            bytes_processed INTEGER NOT NULL,
            repairs         INTEGER NOT NULL,
            fallback_used   INTEGER NOT NULL
        );
        CREATE INDEX traces_by_time ON traces (started_at);
        CREATE INDEX traces_by_user ON traces (user_id, started_at);

        CREATE TABLE spans (
            trace_id    TEXT NOT NULL REFERENCES traces (id) ON DELETE CASCADE,
            seq         INTEGER NOT NULL,
            kind        TEXT NOT NULL,
            name        TEXT NOT NULL,
            started_at  TEXT NOT NULL,
            duration_ms REAL NOT NULL,
            ok          INTEGER NOT NULL,
            error       TEXT NOT NULL,
            attributes  TEXT NOT NULL,
            PRIMARY KEY (trace_id, seq)
        );
        """,
    ),
    Migration(
        4,
        "create preferences and feedback",
        """
        CREATE TABLE preferences (
            user_id       TEXT PRIMARY KEY,
            answer_format TEXT NOT NULL,
            depth         TEXT NOT NULL,
            visuals       TEXT NOT NULL,
            notes         TEXT NOT NULL,
            -- Hints counted from ordinary questions, e.g. {"answer_format=table": 2}.
            habits        TEXT NOT NULL DEFAULT '{}',
            updated_at    TEXT NOT NULL
        );

        -- No foreign key to traces: feedback is worth keeping even after old
        -- traces are cleaned up.
        CREATE TABLE feedback (
            id         TEXT PRIMARY KEY,
            user_id    TEXT NOT NULL,
            trace_id   TEXT,
            rating     TEXT NOT NULL,
            comment    TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX feedback_by_time ON feedback (created_at);
        """,
    ),
)


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database, creating the folder if needed, with the settings we rely on."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, isolation_level=None)  # we manage transactions
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA secure_delete = ON")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    """BEGIN / COMMIT, or ROLLBACK if anything inside fails."""
    connection.execute("BEGIN")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


def applied_versions(connection: sqlite3.Connection) -> list[int]:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        " version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    rows = connection.execute("SELECT version FROM schema_migrations ORDER BY version")
    return [int(row["version"]) for row in rows]


def migrate(
    connection: sqlite3.Connection, migrations: tuple[Migration, ...] = MIGRATIONS
) -> list[int]:
    """Apply every migration that hasn't run yet. Returns the versions applied now."""
    versions = [m.version for m in migrations]
    if versions != sorted(set(versions)):
        raise ValueError("Migration versions must be unique and in increasing order.")

    done = set(applied_versions(connection))
    applied: list[int] = []
    for migration in migrations:
        if migration.version in done:
            continue
        connection.execute("BEGIN")
        try:
            for statement in _statements(migration.sql):
                connection.execute(statement)
            connection.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.name, datetime.now(UTC).isoformat()),
            )
        except Exception:
            connection.execute("ROLLBACK")
            raise
        connection.execute("COMMIT")
        applied.append(migration.version)
    return applied


def _statements(sql: str) -> list[str]:
    # executescript() would commit on its own, which breaks the transaction, so we
    # split statements ourselves. Our migrations don't contain semicolons in strings.
    lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def open_database(path: Path | str) -> sqlite3.Connection:
    connection = connect(path)
    migrate(connection)
    return connection
