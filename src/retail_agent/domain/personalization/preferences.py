"""How each person likes their answers: tables or bullets, short or deep, charts or text.

Preferences start at sensible defaults and get updated as the agent learns,
either from an explicit request ("always give me tables") or from patterns in
feedback. Free-text notes cover anything the fixed options don't, like "always
compare against last year".
"""

from dataclasses import dataclass, replace
from enum import StrEnum

from retail_agent.domain.access import UserId

MAX_NOTES = 10
MAX_NOTE_LENGTH = 200


class AnswerFormat(StrEnum):
    AUTO = "auto"
    TABLE = "table"
    BULLETS = "bullets"
    PROSE = "prose"


class AnalysisDepth(StrEnum):
    BRIEF = "brief"
    STANDARD = "standard"
    DETAILED = "detailed"


class VisualStyle(StrEnum):
    AUTO = "auto"
    CHARTS = "charts"
    TEXT = "text"


_FORMAT_HINTS = {
    AnswerFormat.TABLE: "Present numbers in tables where possible.",
    AnswerFormat.BULLETS: "Use short bullet points rather than paragraphs or tables.",
    AnswerFormat.PROSE: "Write in short paragraphs rather than lists or tables.",
}
_DEPTH_HINTS = {
    AnalysisDepth.BRIEF: "Keep it brief: the headline numbers and one takeaway.",
    AnalysisDepth.STANDARD: "Give the key numbers and a short explanation of what drives them.",
    AnalysisDepth.DETAILED: (
        "Go deep: break down the drivers, compare segments and call out anything unusual."
    ),
}
_VISUAL_HINTS = {
    VisualStyle.CHARTS: "Suggest a chart when it would make a trend clearer.",
    VisualStyle.TEXT: "Stick to text; don't suggest charts.",
}


def _clean_note(note: str) -> str:
    cleaned = " ".join(note.split())
    if not cleaned:
        raise ValueError("A preference note can't be blank.")
    if len(cleaned) > MAX_NOTE_LENGTH:
        raise ValueError(f"Preference notes are limited to {MAX_NOTE_LENGTH} characters.")
    return cleaned


@dataclass(frozen=True, slots=True)
class UserPreferences:
    user_id: UserId
    answer_format: AnswerFormat = AnswerFormat.AUTO
    depth: AnalysisDepth = AnalysisDepth.STANDARD
    visuals: VisualStyle = VisualStyle.AUTO
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.notes) > MAX_NOTES:
            raise ValueError(f"Keep at most {MAX_NOTES} preference notes.")

    @classmethod
    def defaults_for(cls, user_id: UserId) -> "UserPreferences":
        return cls(user_id=user_id)

    def with_format(self, answer_format: AnswerFormat) -> "UserPreferences":
        return replace(self, answer_format=answer_format)

    def with_depth(self, depth: AnalysisDepth) -> "UserPreferences":
        return replace(self, depth=depth)

    def with_visuals(self, visuals: VisualStyle) -> "UserPreferences":
        return replace(self, visuals=visuals)

    def remember(self, note: str) -> "UserPreferences":
        """Add a note. Repeats move to the end; the oldest notes drop off past the limit."""
        cleaned = _clean_note(note)
        kept = [n for n in self.notes if n.casefold() != cleaned.casefold()]
        kept.append(cleaned)
        return replace(self, notes=tuple(kept[-MAX_NOTES:]))

    def forget(self, note: str) -> "UserPreferences":
        wanted = " ".join(note.split()).casefold()
        return replace(self, notes=tuple(n for n in self.notes if n.casefold() != wanted))

    def as_instructions(self) -> str:
        """Short guidance for the model. Empty when everything is on defaults."""
        lines = []
        if hint := _FORMAT_HINTS.get(self.answer_format):
            lines.append(hint)
        if self.depth is not AnalysisDepth.STANDARD:
            lines.append(_DEPTH_HINTS[self.depth])
        if hint := _VISUAL_HINTS.get(self.visuals):
            lines.append(hint)
        lines.extend(self.notes)
        return "\n".join(f"- {line}" for line in lines)
