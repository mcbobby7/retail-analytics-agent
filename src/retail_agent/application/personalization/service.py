"""Preferences: remembered per person, and learned from how they use the agent.

There are three ways a preference changes, from strongest to weakest:

1. **Saying so.** "From now on, use bullet points" applies immediately.
2. **Feedback.** "/bad too long" applies immediately too, since it's direct.
   "/good" with no comment just records that the answer worked.
3. **Habits.** Asking for "as a table" in a single question changes nothing.
   Asking that way in ``HABIT_THRESHOLD`` questions makes it the default, so
   people don't have to keep repeating themselves.

Every bit of feedback is stored with its trace id. That's what ties a "this
was wrong" back to exactly what the agent did, and it feeds the quality
numbers and the Golden Bucket review.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from retail_agent.application.personalization.cues import (
    Cues,
    StandingRequest,
    read_cues,
)
from retail_agent.domain.access import UserId
from retail_agent.domain.personalization import UserPreferences
from retail_agent.shared.ids import new_id

logger = logging.getLogger(__name__)

HABIT_THRESHOLD = 3


class Rating(StrEnum):
    GOOD = "good"
    BAD = "bad"


@dataclass(frozen=True, slots=True)
class Feedback:
    id: str
    user_id: UserId
    trace_id: str | None
    rating: Rating
    comment: str
    created_at: datetime


class PreferenceStore(Protocol):
    def get(self, user_id: UserId) -> UserPreferences | None: ...

    def save(self, preferences: UserPreferences) -> None: ...

    def habits(self, user_id: UserId) -> dict[str, int]: ...

    def save_habits(self, user_id: UserId, habits: dict[str, int]) -> None: ...

    def add_feedback(self, feedback: Feedback) -> None: ...


def apply_cues(preferences: UserPreferences, cues: Cues) -> UserPreferences:
    if cues.answer_format is not None:
        preferences = preferences.with_format(cues.answer_format)
    if cues.depth is not None:
        preferences = preferences.with_depth(cues.depth)
    if cues.visuals is not None:
        preferences = preferences.with_visuals(cues.visuals)
    return preferences


def _now() -> datetime:
    return datetime.now().astimezone()


class Preferences:
    def __init__(self, store: PreferenceStore, *, now: Callable[[], datetime] = _now) -> None:
        self._store = store
        self._now = now

    def for_user(self, user_id: UserId) -> UserPreferences:
        return self._store.get(user_id) or UserPreferences.defaults_for(user_id)

    def reset(self, user_id: UserId) -> UserPreferences:
        fresh = UserPreferences.defaults_for(user_id)
        self._store.save(fresh)
        self._store.save_habits(user_id, {})
        return fresh

    def apply(self, user_id: UserId, request: StandingRequest) -> UserPreferences:
        """A standing request: "from now on...", or "remember that..."."""
        updated = apply_cues(self.for_user(user_id), request.cues)
        if request.note:
            updated = updated.remember(request.note)
        self._store.save(updated)
        return updated

    def feedback(
        self, user_id: UserId, trace_id: str | None, rating: Rating, comment: str = ""
    ) -> UserPreferences:
        self._store.add_feedback(
            Feedback(new_id("fb"), user_id, trace_id, rating, comment.strip(), self._now())
        )
        cues = read_cues(comment)
        if cues.empty:
            return self.for_user(user_id)
        updated = apply_cues(self.for_user(user_id), cues)
        self._store.save(updated)
        return updated

    def observe(self, user_id: UserId, question: str) -> list[str]:
        """Count the hints in an ordinary question. Returns anything that became a habit."""
        cues = read_cues(question)
        if cues.empty:
            return []
        current = self.for_user(user_id)
        habits = dict(self._store.habits(user_id))
        learned: list[Cues] = []
        for setting, hint in _split(cues):
            if hint is None or apply_cues(current, hint) == current:
                continue  # already the default, nothing to learn
            key = f"{setting}={hint.describe()[0]}"
            habits[key] = habits.get(key, 0) + 1
            if habits[key] >= HABIT_THRESHOLD:
                learned.append(hint)
                # Start counting again for this setting, whichever way it goes next.
                habits = {k: v for k, v in habits.items() if not k.startswith(f"{setting}=")}
        self._store.save_habits(user_id, habits)
        if not learned:
            return []
        updated = current
        for hint in learned:
            updated = apply_cues(updated, hint)
        self._store.save(updated)
        described = [d for hint in learned for d in hint.describe()]
        logger.info("learned a preference", extra={"user": user_id, "learned": described})
        return described


def _split(cues: Cues) -> list[tuple[str, Cues | None]]:
    """One Cues per setting, so each is counted on its own."""
    return [
        ("format", Cues(answer_format=cues.answer_format) if cues.answer_format else None),
        ("depth", Cues(depth=cues.depth) if cues.depth else None),
        ("visuals", Cues(visuals=cues.visuals) if cues.visuals else None),
    ]
