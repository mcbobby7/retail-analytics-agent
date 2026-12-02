"""Recognising report requests in plain English, without an LLM call.

"Save that as a report" and "delete all reports mentioning Levi's" are
handled by plain rules, not the model. That's cheaper, but the bigger reason
is safety: what gets deleted should never depend on how a model read a
sentence. If a delete request doesn't match a pattern we understand, we ask
the person to rephrase instead of guessing.
"""

import re
from dataclasses import dataclass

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
