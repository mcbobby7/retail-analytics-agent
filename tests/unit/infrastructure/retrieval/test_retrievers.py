"""Finding the trios closest to a question."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

from retail_agent.domain.knowledge import Trio
from retail_agent.infrastructure.knowledge.trio_files import load_trios
from retail_agent.infrastructure.retrieval.embeddings import EmbeddingRetriever, FallbackRetriever
from retail_agent.infrastructure.retrieval.tfidf import TfidfRetriever, tokens

SEED = load_trios(Path(__file__).parents[4] / "golden" / "trios")
WHEN = datetime(2026, 1, 1, tzinfo=UTC)


def trio(question: str, tags: Sequence[str] = ()) -> Trio:
    return Trio.from_analyst(
        question=question, sql="SELECT 1", report="r", author="a", created_at=WHEN, tags=tags
    )


# --- TF-IDF on the seed bucket ---


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("What's driving churn this month?", "trio_churn_last_month"),
        (
            "Why are customers in Ohio underspending compared to New York?",
            "trio_state_spend_comparison",
        ),
        ("Which categories get returned the most?", "trio_return_rate_by_category"),
        ("Who are our biggest customers by spend?", "trio_top_customers_by_spend"),
        ("Compare Wrangler and Diesel performance", "trio_brand_comparison"),
        ("Write a Q3 report with insights and action items for Q4", "trio_quarterly_report"),
        ("Show monthly sales for the past year", "trio_monthly_revenue_trend"),
        ("Which marketing channel brings the biggest baskets?", "trio_traffic_source_order_value"),
    ],
)
def test_questions_find_the_trio_an_analyst_would_pick(question: str, expected: str) -> None:
    found = TfidfRetriever(SEED).similar(question, k=1)

    assert [s.trio.id for s in found] == [expected]


def test_unrelated_questions_find_nothing() -> None:
    assert TfidfRetriever(SEED).similar("What's the capital of France?") == []


def test_results_are_best_first_and_capped_at_k() -> None:
    found = TfidfRetriever(SEED).similar("revenue by category and month", k=2)

    assert len(found) == 2
    assert found[0].score >= found[1].score


def test_only_approved_trios_are_used() -> None:
    draft = Trio.from_agent(
        question="churn churn churn", sql="SELECT 1", report="r", created_at=WHEN
    )
    retired = trio("churn churn churn").retire("old definition")

    assert TfidfRetriever([draft, retired]).similar("churn") == []
    assert len(TfidfRetriever([draft, retired, trio("x")])) == 1


def test_an_empty_bucket_is_fine() -> None:
    assert TfidfRetriever([]).similar("revenue") == []


def test_tokens_drop_filler_and_line_up_synonyms() -> None:
    assert tokens("What were our sales?") == ["revenue"]
    assert tokens("shoppers") == tokens("customers")
    assert tokens("categories") == tokens("category")


# --- Embeddings, with a fake embedding function ---


def fake_embed(texts: Sequence[str]) -> list[list[float]]:
    # Two made-up dimensions: "about leaving" and "about money".
    def vector(text: str) -> list[float]:
        t = text.lower()
        return [
            float(any(w in t for w in ("churn", "stopped", "leav"))),
            float(any(w in t for w in ("revenue", "money", "spend"))),
        ]

    return [vector(t) for t in texts]


def test_embeddings_match_meaning_not_words() -> None:
    bucket = [trio("Why did churn spike?"), trio("Monthly revenue")]
    retriever = EmbeddingRetriever(bucket, fake_embed)

    found = retriever.similar("Which shoppers stopped coming back?")

    assert [s.trio.question for s in found] == ["Why did churn spike?"]


def test_trio_embeddings_are_computed_once() -> None:
    calls: list[int] = []

    def counting(texts: Sequence[str]) -> list[list[float]]:
        calls.append(len(texts))
        return fake_embed(texts)

    retriever = EmbeddingRetriever([trio("churn"), trio("revenue")], counting)
    retriever.similar("churn")
    retriever.similar("revenue")

    assert calls == [2, 1, 1]


def test_a_failing_embedding_api_falls_back_to_tfidf() -> None:
    def down(_: Sequence[str]) -> list[list[float]]:
        raise ConnectionError("embedding API down")

    retriever = FallbackRetriever(EmbeddingRetriever(SEED, down), TfidfRetriever(SEED))

    assert retriever.similar("churn spike", k=1)[0].trio.id == "trio_churn_last_month"
