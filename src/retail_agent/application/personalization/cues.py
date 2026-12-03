"""Spotting what someone says about how they want answers, without an LLM call.

Three kinds of text get read here:

- **Standing requests** like "from now on, use tables" or "I prefer short
  answers". These change the preference straight away.
- **Feedback comments** like "/bad too long" or "/good, love the table".
- **Ordinary questions** like "revenue by month as a table". These don't
  change anything on their own, but each one counts as a hint, and enough
  hints in the same direction do (see ``service.py``).

Rules rather than the model, so it's free, instant and testable. If a
sentence isn't clear, nothing changes: a wrong preference is more annoying
than a missed one.
"""

import re
from dataclasses import dataclass

from retail_agent.domain.personalization import AnalysisDepth, AnswerFormat, VisualStyle


@dataclass(frozen=True, slots=True)
class Cues:
    """What a piece of text says about format, depth and visuals. None means "didn't say"."""

    answer_format: AnswerFormat | None = None
    depth: AnalysisDepth | None = None
    visuals: VisualStyle | None = None

    @property
    def empty(self) -> bool:
        return self.answer_format is None and self.depth is None and self.visuals is None

    def describe(self) -> list[str]:
        out: list[str] = []
        if self.answer_format is not None:
            out.append(f"{self.answer_format.value} format")
        if self.depth is not None:
            out.append(f"{self.depth.value} answers")
        if self.visuals is not None:
            out.append("charts" if self.visuals is VisualStyle.CHARTS else "no charts")
        return out


@dataclass(frozen=True, slots=True)
class StandingRequest:
    cues: Cues
    note: str = ""


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_FORMATS = (
    (_rx(r"\btables?\b|\btabular\b"), AnswerFormat.TABLE),
    (_rx(r"\bbullets?(\s+points?)?\b|\bbullet-points?\b|\blists?\b"), AnswerFormat.BULLETS),
    (_rx(r"\bparagraphs?\b|\bprose\b|\bnarrative\b|\bfull\s+sentences\b"), AnswerFormat.PROSE),
)
_BRIEF = _rx(
    r"\b(brief|briefer|short|shorter|concise|succinct|to the point|less detail|too long|"
    r"too much detail|tl;?dr)\b"
)
_DETAILED = _rx(
    r"\b(detailed|more detail|in depth|in-depth|deeper|deep dive|thorough|too short|"
    r"too shallow|more depth|dig deeper)\b"
)
_CHARTS = _rx(r"\b(charts?|graphs?|plots?|visuals?|visuali[sz]ations?)\b")
_NEGATION = _rx(r"\b(no|not|don'?t|never|without|stop|skip|fewer)\b[^.]{0,25}$")

# What makes a sentence a standing request rather than a one-off.
_STANDING = _rx(
    r"\b(always|from now on|going forward|in future|in the future|by default|every time|"
    r"i prefer|i'd prefer|i would prefer|i like|please stop|don'?t ever|never)\b"
)
# A standing request can come with a real question attached ("from now on use tables,
# and show revenue by month"). Those still go to the agent after the preference is saved.
_DATA_WORDS = _rx(
    r"\b(revenue|sales|orders?|customers?|products?|brands?|categor(y|ies)|margin|returns?|"
    r"churn|spend|traffic|users?|items?|price|profit|growth|by (day|week|month|quarter|year))\b"
)
_NOTE = _rx(r"^(?:please\s+)?remember(?:\s+that)?\s+(?P<note>.{3,200}?)[.!]?$")


def read_cues(text: str) -> Cues:
    """Whatever the text says about format, depth or charts."""
    clean = " ".join(text.split())
    answer_format = next((f for pattern, f in _FORMATS if pattern.search(clean)), None)
    depth: AnalysisDepth | None = None
    if _BRIEF.search(clean):
        depth = AnalysisDepth.BRIEF
    elif _DETAILED.search(clean):
        depth = AnalysisDepth.DETAILED
    visuals: VisualStyle | None = None
    chart = _CHARTS.search(clean)
    if chart:
        before = clean[: chart.start()]
        visuals = VisualStyle.TEXT if _NEGATION.search(before) else VisualStyle.CHARTS
    return Cues(answer_format, depth, visuals)


_SPLIT = _rx(r"[,;.]\s*(?:and\s+|then\s+)?|\s+and\s+then\s+")


def trailing_question(text: str) -> str:
    """The question tacked onto a standing request, if there is one.

    "From now on use tables, and show revenue by month" -> "show revenue by month".
    "Always show revenue in tables" -> "" (that's all one preference).
    """
    parts = [p.strip() for p in _SPLIT.split(" ".join(text.split())) if p and p.strip()]
    for part in parts[1:]:
        if _DATA_WORDS.search(part) and not _STANDING.search(part):
            return part
    return ""


def parse_standing_request(text: str) -> StandingRequest | None:
    """ "From now on use tables" -> a request. "Revenue as a table" -> None (just a hint)."""
    clean = " ".join(text.split())
    note = _NOTE.match(clean)
    if note:
        return StandingRequest(Cues(), note.group("note").strip())
    if not _STANDING.search(clean) or clean.endswith("?"):
        return None
    cues = read_cues(clean)
    return None if cues.empty else StandingRequest(cues)
