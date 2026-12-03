"""Recognising report requests in plain English, without an LLM call.

"Save that as a report" and "delete all reports mentioning Levi's" are
handled by plain rules, not the model. That's cheaper, but the bigger reason
is safety: what gets deleted should never depend on how a model read a
sentence. If a delete request doesn't match a pattern we understand, we ask
the person to rephrase instead of guessing.
"""

import re
from dataclasses import dataclass
from enum import StrEnum

_SAVE = re.compile(
    r"^(?:please\s+)?(?:can\s+you\s+)?(?:save|keep|store)\s+"
    r"(?:this|that|it|the\s+(?:last\s+)?(?:answer|analysis|result))"
    r"(?:\s+(?:as|in|to)\s+(?:a\s+|my\s+)?reports?)?"
    r"(?:\s+(?:called|titled|named|as)\s+[\"']?(?P<title>.+?)[\"']?)?"
    r"\s*(?:,?\s*please)?[.!?]?$",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class SaveIntent:
    title: str | None = None


def parse_save(text: str) -> SaveIntent | None:
    match = _SAVE.match(" ".join(text.split()))
    if not match:
        return None
    title = (match.group("title") or "").strip()
    return SaveIntent(title or None)


# --- Deleting ---


class DeleteTarget(StrEnum):
    MENTIONING = "mentioning"  # reports about an entity, e.g. a brand
    CONVERSATION = "conversation"  # reports saved in this chat
    ALL = "all"  # every report you own
    IDS = "ids"  # specific report ids


@dataclass(frozen=True, slots=True)
class DeleteIntent:
    target: DeleteTarget
    entity: str = ""
    ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UnclearDelete:
    """Looks like a delete request, but we can't tell exactly what. We ask; we never guess."""


_DELETE_VERB = r"(?:please\s+)?(?:can\s+you\s+)?(?:delete|remove|erase|get\s+rid\s+of|wipe)\s+"
_REPORTS = r"(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+|our\s+)?(?:saved\s+)?reports?"
_END = r"\s*(?:,?\s*please)?[.!?]?$"

_DELETE_MENTIONING = re.compile(
    rf"^{_DELETE_VERB}{_REPORTS}\s+(?:that\s+|which\s+)?"
    r"(?:about|mentioning|mention|mentions|on|for|regarding|related\s+to|referring\s+to|"
    r"that\s+mention|which\s+mention|with)\s+"
    rf"(?P<entity>.+?){_END}",
    re.IGNORECASE,
)
_DELETE_CONVERSATION = re.compile(
    rf"^{_DELETE_VERB}{_REPORTS}\s+(?:that\s+|which\s+)?(?:(?:i|we|you)\s+)?(?:have\s+)?"
    r"(?:saved\s+|made\s+|created\s+|wrote\s+|written\s+)?(?:from|in|during)\s+"
    rf"this\s+(?:conversation|chat|session){_END}",
    re.IGNORECASE,
)
_DELETE_ALL = re.compile(
    rf"^{_DELETE_VERB}(?:all\s+(?:of\s+)?)(?:my\s+|the\s+)?reports{_END}",
    re.IGNORECASE,
)
_REPORT_ID = re.compile(r"\brpt_[0-9a-f]{12}\b")
_LOOKS_LIKE_DELETE = re.compile(
    r"\b(?:delete|remove|erase|get\s+rid\s+of|wipe)\b.*\breports?\b", re.IGNORECASE
)


# Straight and curly quotes, which phones and Macs like to swap in.
_QUOTES = "\"'\u2018\u2019\u201c\u201d"


def _clean_entity(raw: str) -> str:
    entity = raw.strip().strip(_QUOTES).strip()
    # "Client X" is how the brief describes it, so people may well type it.
    return re.sub(r"^(?:the\s+)?(?:client|brand|category)\s+", "", entity, flags=re.IGNORECASE)


def parse_delete(text: str) -> DeleteIntent | UnclearDelete | None:
    line = " ".join(text.split())
    if not _LOOKS_LIKE_DELETE.search(line):
        return None
    ids = tuple(dict.fromkeys(_REPORT_ID.findall(line)))
    if ids:
        return DeleteIntent(DeleteTarget.IDS, ids=ids)
    if _DELETE_CONVERSATION.match(line):
        return DeleteIntent(DeleteTarget.CONVERSATION)
    if _DELETE_ALL.match(line):
        return DeleteIntent(DeleteTarget.ALL)
    match = _DELETE_MENTIONING.match(line)
    if match:
        entity = _clean_entity(match.group("entity"))
        if entity:
            return DeleteIntent(DeleteTarget.MENTIONING, entity=entity)
    return UnclearDelete()
