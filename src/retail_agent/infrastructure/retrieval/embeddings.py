"""Embedding retrieval, for when wording varies more than TF-IDF can handle.

"Which shoppers stopped coming back?" and "Why did churn spike?" share no
words, but their embeddings are close. Trio embeddings are computed once, on
first use; each question costs one embedding call (not an LLM call, so it
doesn't count against the per-question budget).

If the embedding API fails, ``FallbackRetriever`` quietly uses TF-IDF for
that question, so a hiccup at Google never stops the agent answering.
"""

import logging
import math
from collections.abc import Callable, Iterable, Sequence

from google import genai

from retail_agent.application.ports import TrioRetriever
from retail_agent.domain.knowledge import ScoredTrio, Trio

logger = logging.getLogger(__name__)

# Embeddings score higher overall than TF-IDF, so the bar is higher too.
MIN_SCORE = 0.55
EMBEDDING_MODEL = "gemini-embedding-001"

Embed = Callable[[Sequence[str]], list[list[float]]]


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class EmbeddingRetriever:
    def __init__(
        self, trios: Iterable[Trio], embed: Embed, *, min_score: float = MIN_SCORE
    ) -> None:
        self._trios = [t for t in trios if t.is_usable]
        self._embed = embed
        self._min_score = min_score
        self._vectors: list[list[float]] | None = None

    def similar(self, question: str, k: int = 3) -> list[ScoredTrio]:
        if not self._trios:
            return []
        if self._vectors is None:
            self._vectors = self._embed([self._document(t) for t in self._trios])
        (query,) = self._embed([question])
        scored = [
            ScoredTrio(trio, round(_cosine(query, vector), 4))
            for trio, vector in zip(self._trios, self._vectors, strict=True)
        ]
        good = [s for s in scored if s.score >= self._min_score]
        return sorted(good, key=lambda s: (-s.score, s.trio.id))[:k]

    @staticmethod
    def _document(trio: Trio) -> str:
        return f"{trio.search_text}\n{trio.interpretation}"


class FallbackRetriever:
    """Try the first retriever; if it raises, use the second."""

    def __init__(self, primary: TrioRetriever, fallback: TrioRetriever) -> None:
        self._primary = primary
        self._fallback = fallback

    def similar(self, question: str, k: int = 3) -> list[ScoredTrio]:
        try:
            return self._primary.similar(question, k)
        except Exception as error:
            logger.warning("trio retrieval fell back to TF-IDF: %s", error)
            return self._fallback.similar(question, k)


def gemini_embedder(api_key: str, model: str = EMBEDDING_MODEL) -> Embed:
    client = genai.Client(api_key=api_key)

    def embed(texts: Sequence[str]) -> list[list[float]]:
        result = client.models.embed_content(model=model, contents=list(texts))
        return [list(e.values or []) for e in result.embeddings or []]

    return embed
