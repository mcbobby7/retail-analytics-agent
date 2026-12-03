"""TF-IDF retrieval over trios. The default: free, instant and predictable.

Each trio's question and tags become a weighted bag of words; a new question
does too, and we rank trios by cosine similarity. Words that show up in every
trio ("what", "our") count for little, and rare ones ("churn", "Texas") for a lot.

Its weak spot is synonyms, so a short list maps common business words onto
each other ("sales" and "revenue") and tags fill in the rest. Embeddings handle
synonyms properly; see ``embeddings.py``.
"""

import math
import re
from collections import Counter
from collections.abc import Iterable

from retail_agent.domain.knowledge import ScoredTrio, Trio

# Below this a match is more likely to mislead than help, so nothing is returned.
MIN_SCORE = 0.12

_WORD = re.compile(r"[a-z0-9]+")
_STOP_WORDS = (
    "a an and are as at be by did do does for from has have how i in is it its last me of "
    "on or our show tell than that the their them there these they this to us was we were "
    "what which who why will with you"
)
_STOP = frozenset(_STOP_WORDS.split())
# Words that mean the same thing in this business. Both sides map to the right-hand word.
_SYNONYMS = {
    "sales": "revenue",
    "sale": "revenue",
    "income": "revenue",
    "turnover": "revenue",
    "earnings": "revenue",
    "buyers": "customers",
    "buyer": "customers",
    "shoppers": "customers",
    "clients": "customers",
    "users": "customers",
    "spending": "spend",
    "spent": "spend",
    "underspending": "spend",
    "retention": "churn",
    "churned": "churn",
    "refunds": "returns",
    "returned": "returns",
    "channel": "source",
    "channels": "source",
    "aov": "average order value",
    "biggest": "top",
    "largest": "top",
    "best": "top",
}


def _stem(word: str) -> str:
    """Just enough stemming to match plurals and simple verb forms."""
    for suffix in ("ies", "ing", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return word


def tokens(text: str) -> list[str]:
    out: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word in _STOP or len(word) < 2:
            continue
        for part in _SYNONYMS.get(word, word).split():
            out.append(_stem(part))
    return out


Vector = dict[str, float]


def _cosine(a: Vector, b: Vector) -> float:
    if not a or not b:
        return 0.0
    dot = sum(weight * b.get(term, 0.0) for term, weight in a.items())
    norm = math.sqrt(sum(w * w for w in a.values())) * math.sqrt(sum(w * w for w in b.values()))
    return dot / norm if norm else 0.0


class TfidfRetriever:
    def __init__(self, trios: Iterable[Trio], *, min_score: float = MIN_SCORE) -> None:
        # Only approved trios are ever indexed, so drafts and retired ones can't leak through.
        self._trios = [t for t in trios if t.is_usable]
        self._min_score = min_score
        documents = [Counter(tokens(t.search_text)) for t in self._trios]
        frequency = Counter(term for doc in documents for term in doc)
        n = len(documents)
        self._idf = {term: math.log((1 + n) / (1 + df)) + 1 for term, df in frequency.items()}
        self._vectors = [self._weigh(doc) for doc in documents]

    def __len__(self) -> int:
        return len(self._trios)

    def _weigh(self, counts: Counter[str]) -> Vector:
        # Terms the bucket has never seen can't match anything, so they're dropped.
        return {
            term: (1 + math.log(count)) * self._idf[term]
            for term, count in counts.items()
            if term in self._idf
        }

    def similar(self, question: str, k: int = 3) -> list[ScoredTrio]:
        query = self._weigh(Counter(tokens(question)))
        scored = [
            ScoredTrio(trio, round(_cosine(query, vector), 4))
            for trio, vector in zip(self._trios, self._vectors, strict=True)
        ]
        good = [s for s in scored if s.score >= self._min_score]
        return sorted(good, key=lambda s: (-s.score, s.trio.id))[:k]
