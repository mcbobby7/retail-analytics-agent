"""Preferences, learned habits and feedback in SQLite."""

import json
import sqlite3
from datetime import UTC, datetime

from retail_agent.application.personalization.service import Feedback
from retail_agent.domain.access import UserId
from retail_agent.domain.personalization import (
    AnalysisDepth,
    AnswerFormat,
    UserPreferences,
    VisualStyle,
)
from retail_agent.infrastructure.persistence.sqlite import transaction


class SqlitePreferenceStore:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._db = connection

    def get(self, user_id: UserId) -> UserPreferences | None:
        row = self._db.execute("SELECT * FROM preferences WHERE user_id = ?", (user_id,)).fetchone()
        if row is None:
            return None
        return UserPreferences(
            user_id=UserId(row["user_id"]),
            answer_format=AnswerFormat(row["answer_format"]),
            depth=AnalysisDepth(row["depth"]),
            visuals=VisualStyle(row["visuals"]),
            notes=tuple(json.loads(row["notes"])),
        )

    def save(self, preferences: UserPreferences) -> None:
        with transaction(self._db):
            self._ensure_row(preferences.user_id)
            self._db.execute(
                "UPDATE preferences SET answer_format = ?, depth = ?, visuals = ?, notes = ?,"
                " updated_at = ? WHERE user_id = ?",
                (
                    preferences.answer_format.value,
                    preferences.depth.value,
                    preferences.visuals.value,
                    json.dumps(list(preferences.notes)),
                    _now(),
                    preferences.user_id,
                ),
            )

    def habits(self, user_id: UserId) -> dict[str, int]:
        row = self._db.execute(
            "SELECT habits FROM preferences WHERE user_id = ?", (user_id,)
        ).fetchone()
        return {str(k): int(v) for k, v in json.loads(row["habits"]).items()} if row else {}

    def save_habits(self, user_id: UserId, habits: dict[str, int]) -> None:
        with transaction(self._db):
            self._ensure_row(user_id)
            self._db.execute(
                "UPDATE preferences SET habits = ? WHERE user_id = ?",
                (json.dumps(habits, sort_keys=True), user_id),
            )

    def add_feedback(self, feedback: Feedback) -> None:
        self._db.execute(
            "INSERT INTO feedback (id, user_id, trace_id, rating, comment, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                feedback.id,
                feedback.user_id,
                feedback.trace_id,
                feedback.rating.value,
                feedback.comment,
                feedback.created_at.isoformat(),
            ),
        )

    def _ensure_row(self, user_id: UserId) -> None:
        defaults = UserPreferences.defaults_for(user_id)
        self._db.execute(
            "INSERT OR IGNORE INTO preferences (user_id, answer_format, depth, visuals, notes,"
            " habits, updated_at) VALUES (?, ?, ?, ?, '[]', '{}', ?)",
            (
                user_id,
                defaults.answer_format.value,
                defaults.depth.value,
                defaults.visuals.value,
                _now(),
            ),
        )


def _now() -> str:
    return datetime.now(UTC).isoformat()
