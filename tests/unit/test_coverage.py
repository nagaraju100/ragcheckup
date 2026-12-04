"""Unit tests for coverage mode (``ragcheckup coverage``)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ragcheckup.coverage import (
    bm25_search,
    hybrid_search,
    load_questions,
    resolve_expected,
    run_coverage,
)
from ragcheckup.models import Chunk, EvalQuestion, Severity
from ragcheckup.retrieval.bm25 import BM25Retriever
from ragcheckup.textutil import search_terms, search_tokens


def _chunks() -> list[Chunk]:
    return [
        Chunk(id="r1", text="Refunds are issued within 30 days of purchase.", source="docs/returns.md"),
        Chunk(id="r2", text="Return shipping labels are free for members.", source="docs/returns.md"),
        Chunk(id="t1", text="Tents come with a two year warranty.", source="docs/tents.md"),
        Chunk(id="o1", text="Our office cafeteria opens at 8am.", source="docs/cafeteria.md"),
    ]


def _fixed_search(mapping: dict[str, list[str]]):
    """A fake retriever: question -> fixed list of chunk ids."""
    def search(query: str, top_k: int) -> list[tuple[str, float]]:
        return [(cid, 1.0) for cid in mapping.get(query, [])][:top_k]
    return search


# ---------------------------------------------------------------------------
# load_questions
# ---------------------------------------------------------------------------

def test_load_questions_jsonl_with_variants(tmp_path: Path) -> None:
    f = tmp_path / "q.jsonl"
    f.write_text(
        '{"id": "a", "question": "How do refunds work?", "expected_sources": ["returns.md"]}\n'
        '\n'
        '{"query": "Tent warranty?", "expected_source": "docs/tents.md"}\n'
        '"Plain string question"\n'
    )
    qs = load_questions(f)
    assert [q.id for q in qs] == ["a", "q2", "q3"]
    assert qs[0].expected_sources == ["returns.md"]
    assert qs[1].question == "Tent warranty?"
    assert qs[1].expected_sources == ["docs/tents.md"]
    assert qs[2].question == "Plain string question"
    assert qs[2].expected_sources == []


def test_load_questions_json_list(tmp_path: Path) -> None:
    f = tmp_path / "q.json"
    f.write_text(json.dumps([{"question": "one"}, "two"]))
    assert [q.question for q in load_questions(f)] == ["one", "two"]


def test_load_questions_empty_file(tmp_path: Path) -> None:
    f = tmp_path / "q.jsonl"
    f.write_text("   \n")
    assert load_questions(f) == []


@pytest.mark.parametrize(
    "content, match",
    [
        ('{"question": "ok"}\n{not json}\n', "line 2"),
        ('{"answer": "no question key"}\n', "no question text"),
        ("[42]", "string or an object"),
        ('["   "]', "is empty"),
    ],
)
def test_load_questions_rejects_bad_rows(tmp_path: Path, content: str, match: str) -> None:
    f = tmp_path / "q.jsonl"
    f.write_text(content)
    with pytest.raises(ValueError, match=match):
        load_questions(f)


# ---------------------------------------------------------------------------
# resolve_expected
# ---------------------------------------------------------------------------

def test_resolve_expected_matching_rules() -> None:
    sources = ["docs/returns.md", "docs/Tents.md", "a/faq.md", "b/faq.md"]
    assert resolve_expected("docs/returns.md", sources) == "docs/returns.md"  # exact
    assert resolve_expected("./docs/tents.md", sources) == "docs/Tents.md"  # case / ./ insensitive
    assert resolve_expected("returns.md", sources) == "docs/returns.md"  # unique file name
    assert resolve_expected("faq.md", sources) is None  # ambiguous file name
    assert resolve_expected("missing.md", sources) is None


# ---------------------------------------------------------------------------
# run_coverage
# ---------------------------------------------------------------------------

def test_zero_coverage_and_per_document_counts() -> None:
    questions = [
        EvalQuestion(id="q1", question="refund"),
        EvalQuestion(id="q2", question="tent"),
        EvalQuestion(id="q3", question="refund again"),
    ]
    search = _fixed_search({"refund": ["r1", "t1"], "tent": ["t1"], "refund again": ["r1"]})
    report = run_coverage(_chunks(), questions, search, k=5)

    docs = {d.source: d for d in report.documents}
    assert report.document_count == 3
    assert report.question_count == 3
    assert report.zero_coverage == ["docs/cafeteria.md"]
    assert report.coverage_pct == pytest.approx(66.7)
    assert report.expected_recall_pct is None

    returns = docs["docs/returns.md"]
    assert returns.question_hits == 2
    assert returns.retrieval_count == 2
    assert returns.question_share == pytest.approx(2 / 3, abs=1e-4)
    assert returns.chunks_retrieved == 1
    assert returns.unretrieved_chunk_ids == ["r2"]  # chunk-level detail

    assert docs["docs/tents.md"].question_hits == 2
    # Least covered first
    assert report.documents[0].source == "docs/cafeteria.md"

    zero = [f for f in report.findings if f.check_id == "coverage.zero_retrieval"]
    assert len(zero) == 1
    assert zero[0].severity == Severity.MEDIUM
    assert zero[0].chunk_ids == ["o1"]


def test_low_coverage_threshold() -> None:
    questions = [EvalQuestion(id=f"q{i}", question=f"q{i}") for i in range(3)]
    search = _fixed_search({"q0": ["r1", "t1"], "q1": ["r1"], "q2": ["r2", "o1"]})
    report = run_coverage(_chunks(), questions, search, k=5, min_hits=2)
    assert report.zero_coverage == []
    assert sorted(report.low_coverage) == ["docs/cafeteria.md", "docs/tents.md"]
    low = [f for f in report.findings if f.check_id == "coverage.low_retrieval"]
    assert {f.evidence["source"] for f in low} == {"docs/cafeteria.md", "docs/tents.md"}
    assert all(f.severity == Severity.LOW for f in low)

    # Default min_hits=1 flags nothing as low
    assert run_coverage(_chunks(), questions, search, k=5).low_coverage == []


def test_expected_sources_hit_and_miss() -> None:
    questions = [
        EvalQuestion(id="q1", question="refund", expected_sources=["returns.md"]),
        EvalQuestion(id="q2", question="labels", expected_sources=["docs/returns.md"]),
        EvalQuestion(id="q3", question="tent", expected_sources=["tents.md", "ghost.md"]),
    ]
    search = _fixed_search({"refund": ["r1"], "labels": ["o1"], "tent": ["t1"]})
    report = run_coverage(_chunks(), questions, search, k=5)

    docs = {d.source: d for d in report.documents}
    assert docs["docs/returns.md"].expected_by == 2
    assert docs["docs/returns.md"].expected_hits == 1
    assert report.expected_not_retrieved == ["docs/returns.md"]
    assert report.unknown_expected_sources == ["ghost.md"]
    # 3 resolvable (question, source) pairs, 2 found
    assert report.expected_recall_pct == pytest.approx(66.7)

    q2 = next(q for q in report.questions if q.id == "q2")
    assert q2.expected_missed == ["docs/returns.md"]
    assert q2.retrieved_sources == ["docs/cafeteria.md"]

    by_id = {f.check_id: f for f in report.findings}
    assert by_id["coverage.expected_not_retrieved"].severity == Severity.HIGH
    assert by_id["coverage.expected_not_retrieved"].evidence["missed_question_ids"] == ["q2"]
    assert by_id["coverage.expected_source_missing"].evidence["question_ids"] == ["q3"]


def test_top_k_is_respected() -> None:
    questions = [EvalQuestion(id="q1", question="all")]
    search = _fixed_search({"all": ["r1", "r2", "t1", "o1"]})
    report = run_coverage(_chunks(), questions, search, k=2)
    assert report.questions[0].retrieved_chunk_ids == ["r1", "r2"]
    assert sorted(report.zero_coverage) == ["docs/cafeteria.md", "docs/tents.md"]


def test_chunks_without_source_grouped_as_unknown() -> None:
    chunks = [Chunk(id="x", text="no source here")]
    report = run_coverage(chunks, [EvalQuestion(id="q", question="q")], _fixed_search({}), k=5)
    assert report.zero_coverage == ["unknown"]


def test_unknown_chunk_ids_from_retriever_are_ignored() -> None:
    report = run_coverage(
        _chunks(), [EvalQuestion(id="q", question="q")], _fixed_search({"q": ["nope", "r1", "r1"]}), k=5
    )
    assert report.questions[0].retrieved_chunk_ids == ["r1"]
    assert {d.source: d for d in report.documents}["docs/returns.md"].retrieval_count == 1


def test_empty_corpus() -> None:
    report = run_coverage([], [EvalQuestion(id="q", question="q")], _fixed_search({}), k=5)
    assert report.document_count == 0
    assert report.coverage_pct == 0.0
    assert report.findings == []


@pytest.mark.parametrize("kwargs", [{"k": 0}, {"min_hits": 0}])
def test_invalid_parameters(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        run_coverage(_chunks(), [], _fixed_search({}), **kwargs)


# ---------------------------------------------------------------------------
# Retriever adapters and tokenization
# ---------------------------------------------------------------------------

def test_bm25_search_drops_non_matching_padding() -> None:
    chunks = _chunks()
    bm25 = BM25Retriever([c.id for c in chunks], [c.text for c in chunks], tokenizer=search_terms)
    search = bm25_search(bm25)
    assert search("xylophone", 5) == []  # no term overlap: no retrievals, not the first k chunks
    assert [cid for cid, _ in search("When are refunds issued?", 5)][0] == "r1"


def test_bm25_default_tokenizer_unchanged() -> None:
    bm25 = BM25Retriever(["a", "b"], ["ERR-4012 occurred", "nothing here"])
    assert bm25.tokenized_texts == [["ERR-4012", "occurred"], ["nothing", "here"]]


def test_hybrid_search_is_union_without_duplicates() -> None:
    a = _fixed_search({"q": ["r1", "t1"]})
    b = _fixed_search({"q": ["t1", "o1"]})
    assert [cid for cid, _ in hybrid_search(a, b)("q", 5)] == ["r1", "t1", "o1"]


def test_search_tokens_and_terms() -> None:
    assert search_tokens("What is NW-TR-4B? See v1.2.3, docs/a.md.") == [
        "what", "is", "nw-tr-4b", "see", "v1.2.3", "docs/a.md",
    ]
    assert search_terms("What should I do in a fire emergency?") == ["fire", "emergency"]
