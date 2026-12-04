"""Coverage mode: which source documents do eval questions actually retrieve?

Runs every eval question through a retriever (BM25, vector, or both) and
counts how often each source document shows up in the top-k results.
Documents that are never retrieved are either broken in the index (bad
extraction, lost headings, weak embeddings), an eval blind spot (no question
covers them) or dead weight. When questions name the sources they expect,
documents that were expected but not retrieved are flagged too.

Usage::

    ragcheckup coverage chunks.jsonl --questions evals.jsonl --k 5
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from ragcheckup.models import (
    Chunk,
    CoverageReport,
    DocumentCoverage,
    EvalQuestion,
    Finding,
    QuestionCoverage,
    Severity,
)

UNKNOWN_SOURCE = "unknown"

RETRIEVERS = ("auto", "bm25", "vector", "hybrid")

_QUESTION_KEYS = ("question", "query", "q", "input", "text")
_EXPECTED_KEYS = ("expected_sources", "expected_source", "sources", "expected_docs")

# A search function: (query, top_k) -> [(chunk_id, score), ...]
SearchFn = Callable[[str, int], list[tuple[str, float]]]


# ---------------------------------------------------------------------------
# Loading questions
# ---------------------------------------------------------------------------

def load_questions(path: str | Path) -> list[EvalQuestion]:
    """Load eval questions from a JSONL file or a JSON list.

    Each row may be a plain string or an object with a question under
    ``question`` (or ``query``, ``q``, ``input``, ``text``) and, optionally,
    the expected source document(s) under ``expected_sources`` (or
    ``expected_source``, ``sources``, ``expected_docs``)
    as a string or a list. An ``id`` is used when present.
    """
    p = Path(path)
    raw = p.read_text(encoding="utf-8").strip()
    if not raw:
        return []

    rows: list[Any]
    try:
        data = json.loads(raw)
        rows = data if isinstance(data, list) else [data]
    except json.JSONDecodeError:
        rows = []
        for lineno, line in enumerate(raw.splitlines(), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise ValueError(f"{p}: line {lineno} is not valid JSON ({e.msg})") from e

    questions: list[EvalQuestion] = []
    for i, row in enumerate(rows, start=1):
        questions.append(_to_question(row, i, p))
    return questions


def _to_question(row: Any, index: int, path: Path) -> EvalQuestion:
    text: str | None
    expected: list[str] = []
    qid: Any = None
    if isinstance(row, str):
        text = row
    elif isinstance(row, dict):
        text = next((row[k] for k in _QUESTION_KEYS if isinstance(row.get(k), str) and row[k].strip()), None)
        if text is None:
            raise ValueError(
                f"{path}: question {index} has no question text "
                f"(expected one of: {', '.join(_QUESTION_KEYS)})"
            )
        expected_raw: Any = next((row[k] for k in _EXPECTED_KEYS if row.get(k)), [])
        if isinstance(expected_raw, (list, tuple)):
            expected = [str(s) for s in expected_raw]
        else:
            expected = [str(expected_raw)]
        qid = row.get("id")
    else:
        raise ValueError(f"{path}: question {index} must be a string or an object")
    if not text.strip():
        raise ValueError(f"{path}: question {index} is empty")

    return EvalQuestion(
        id=str(qid) if qid not in (None, "") else f"q{index}",
        question=text.strip(),
        expected_sources=[s for s in expected if s],
    )


# ---------------------------------------------------------------------------
# Source matching
# ---------------------------------------------------------------------------

def _norm_path(s: str) -> str:
    s = s.strip().replace("\\", "/").lower()
    while s.startswith("./"):
        s = s[2:]
    return s


def resolve_expected(expected: str, sources: Iterable[str]) -> str | None:
    """Map an expected source name onto a source in the index.

    Tries an exact match, then a case/slash-insensitive match, then a unique
    match on the file name alone (so ``returns.md`` finds ``docs/returns.md``).
    Returns ``None`` when nothing (or more than one file name) matches.
    """
    sources = list(sources)
    if expected in sources:
        return expected
    want = _norm_path(expected)
    for s in sources:
        if _norm_path(s) == want:
            return s
    name = PurePosixPath(want).name
    by_name = [s for s in sources if PurePosixPath(_norm_path(s)).name == name]
    return by_name[0] if len(by_name) == 1 else None


# ---------------------------------------------------------------------------
# Retrievers
# ---------------------------------------------------------------------------

def bm25_search(retriever: Any) -> SearchFn:
    """Wrap a BM25 retriever, dropping results that share no term with the query.

    BM25 always returns *some* top-k, even when no query term occurs anywhere;
    those rows are padding, not retrievals, and would inflate coverage. (A score
    threshold is not a reliable test: Okapi BM25 can give real matches a score
    of zero or below when their terms occur in most chunks.)
    """
    terms_by_chunk = {cid: set(toks) for cid, toks in zip(retriever.chunk_ids, retriever.tokenized_texts)}

    def search(query: str, top_k: int) -> list[tuple[str, float]]:
        query_terms = set(retriever.tokenizer(query))
        return [
            (cid, s) for cid, s in retriever.search(query, top_k=top_k)
            if terms_by_chunk.get(cid, set()) & query_terms
        ]
    return search


def vector_search(retriever: Any) -> SearchFn:
    def search(query: str, top_k: int) -> list[tuple[str, float]]:
        return list(retriever.search(query, top_k=top_k))
    return search


def hybrid_search(first: SearchFn, second: SearchFn) -> SearchFn:
    """Union of two retrievers' top-k, the way a hybrid index would surface them."""
    def search(query: str, top_k: int) -> list[tuple[str, float]]:
        seen: dict[str, float] = {}
        for cid, s in first(query, top_k) + second(query, top_k):
            seen.setdefault(cid, s)
        return list(seen.items())
    return search


# ---------------------------------------------------------------------------
# Coverage computation
# ---------------------------------------------------------------------------

def run_coverage(
    chunks: list[Chunk],
    questions: list[EvalQuestion],
    search: SearchFn,
    *,
    k: int = 5,
    min_hits: int = 1,
    retriever_name: str = "bm25",
    origin: str = "",
    questions_path: str = "",
    tool_version: str = "",
) -> CoverageReport:
    """Run every question through ``search`` and aggregate retrieval by document.

    Parameters
    ----------
    chunks :
        All chunks in the index.
    questions :
        Eval questions, optionally with expected sources.
    search :
        ``(query, top_k) -> [(chunk_id, score)]``.
    k :
        Top-k results counted per question.
    min_hits :
        A document retrieved by at least one but fewer than ``min_hits``
        questions is flagged as low coverage. The default of 1 flags only
        documents that are never retrieved.
    """
    if k < 1:
        raise ValueError("--k must be at least 1")
    if min_hits < 1:
        raise ValueError("--min-hits must be at least 1")

    started_at = datetime.now()
    start = time.perf_counter()

    chunk_source: dict[str, str] = {c.id: (c.source or UNKNOWN_SOURCE) for c in chunks}
    chunks_by_source: dict[str, list[str]] = {}
    for c in chunks:
        chunks_by_source.setdefault(chunk_source[c.id], []).append(c.id)

    docs: dict[str, DocumentCoverage] = {
        src: DocumentCoverage(source=src, chunk_count=len(ids)) for src, ids in chunks_by_source.items()
    }
    retrieved_chunks: dict[str, set[str]] = {src: set() for src in docs}

    question_results: list[QuestionCoverage] = []
    unknown_expected: dict[str, list[str]] = {}  # expected name -> question ids
    expected_pairs = 0
    expected_found = 0

    for q in questions:
        results = search(q.question, k) if chunks else []
        hits = list(dict.fromkeys(cid for cid, _ in results if cid in chunk_source))
        hit_sources = list(dict.fromkeys(chunk_source[cid] for cid in hits))

        for cid in hits:
            src = chunk_source[cid]
            docs[src].retrieval_count += 1
            retrieved_chunks[src].add(cid)
        for src in hit_sources:
            docs[src].question_hits += 1

        resolved_expected: list[str] = []
        for name in q.expected_sources:
            match = resolve_expected(name, docs)
            if match is None:
                unknown_expected.setdefault(name, []).append(q.id)
            elif match not in resolved_expected:
                resolved_expected.append(match)

        missed: list[str] = []
        for src in resolved_expected:
            expected_pairs += 1
            docs[src].expected_by += 1
            if src in hit_sources:
                expected_found += 1
                docs[src].expected_hits += 1
            else:
                missed.append(src)

        question_results.append(QuestionCoverage(
            id=q.id,
            question=q.question,
            retrieved_chunk_ids=hits,
            retrieved_sources=hit_sources,
            expected_sources=resolved_expected,
            expected_missed=missed,
        ))

    n_questions = len(questions)
    for src, doc in docs.items():
        doc.chunks_retrieved = len(retrieved_chunks[src])
        doc.unretrieved_chunk_ids = [cid for cid in chunks_by_source[src] if cid not in retrieved_chunks[src]]
        doc.question_share = round(doc.question_hits / n_questions, 4) if n_questions else 0.0

    # Least-covered documents first, then by name for stable output.
    documents = sorted(docs.values(), key=lambda d: (d.question_hits, d.retrieval_count, d.source))

    zero = [d.source for d in documents if d.question_hits == 0]
    low = [d.source for d in documents if 0 < d.question_hits < min_hits]
    expected_not_retrieved = [d.source for d in documents if d.expected_by and d.expected_hits < d.expected_by]

    findings = _build_findings(
        documents=documents,
        zero=zero,
        low=low,
        unknown_expected=unknown_expected,
        question_results=question_results,
        n_questions=n_questions,
        k=k,
        min_hits=min_hits,
    )

    coverage_pct = round(100 * (len(documents) - len(zero)) / len(documents), 1) if documents else 0.0
    expected_recall = round(100 * expected_found / expected_pairs, 1) if expected_pairs else None

    return CoverageReport(
        tool_version=tool_version,
        origin=origin,
        questions_path=questions_path,
        retriever=retriever_name,
        k=k,
        min_hits=min_hits,
        chunk_count=len(chunks),
        document_count=len(documents),
        question_count=n_questions,
        started_at=started_at,
        duration_ms=int((time.perf_counter() - start) * 1000),
        coverage_pct=coverage_pct,
        expected_recall_pct=expected_recall,
        documents=documents,
        zero_coverage=zero,
        low_coverage=low,
        expected_not_retrieved=expected_not_retrieved,
        unknown_expected_sources=sorted(unknown_expected),
        questions=question_results,
        findings=findings,
    )


def _build_findings(
    *,
    documents: list[DocumentCoverage],
    zero: list[str],
    low: list[str],
    unknown_expected: dict[str, list[str]],
    question_results: list[QuestionCoverage],
    n_questions: int,
    k: int,
    min_hits: int,
) -> list[Finding]:
    """One finding per flagged document, using the same Finding shape as ``scan``."""
    by_source = {d.source: d for d in documents}
    findings: list[Finding] = []

    # Expected but not retrieved: the strongest signal, because the eval set says
    # this document holds the answer and the retriever still did not surface it.
    for d in documents:
        if not d.expected_by or d.expected_hits >= d.expected_by:
            continue
        missed_q = [q.id for q in question_results if d.source in q.expected_missed]
        findings.append(Finding(
            check_id="coverage.expected_not_retrieved",
            severity=Severity.HIGH,
            chunk_ids=d.unretrieved_chunk_ids[:50],
            message=(
                f"{d.source} was expected by {d.expected_by} question(s) but retrieved in the top-{k} "
                f"for only {d.expected_hits}. Check its extraction, chunk headings and embeddings."
            ),
            evidence={
                "source": d.source,
                "expected_by": d.expected_by,
                "expected_hits": d.expected_hits,
                "missed_question_ids": missed_q[:20],
            },
            fix_url="/checks/coverage.expected_not_retrieved.html",
        ))

    for name, qids in sorted(unknown_expected.items()):
        findings.append(Finding(
            check_id="coverage.expected_source_missing",
            severity=Severity.HIGH,
            chunk_ids=[],
            message=(
                f"{name} is listed as an expected source by {len(qids)} question(s) "
                f"but no chunk in the index has that source."
            ),
            evidence={"expected_source": name, "question_ids": qids[:20]},
            fix_url="/checks/coverage.expected_source_missing.html",
        ))

    for src in zero:
        d = by_source[src]
        findings.append(Finding(
            check_id="coverage.zero_retrieval",
            severity=Severity.MEDIUM,
            chunk_ids=d.unretrieved_chunk_ids[:50],
            message=(
                f"{src} ({d.chunk_count} chunk(s)) was never retrieved in the top-{k} by any of "
                f"{n_questions} eval question(s). It is broken in the index, an eval blind spot, or dead weight."
            ),
            evidence={"source": src, "chunk_count": d.chunk_count, "question_hits": 0},
            fix_url="/checks/coverage.zero_retrieval.html",
        ))

    for src in low:
        d = by_source[src]
        findings.append(Finding(
            check_id="coverage.low_retrieval",
            severity=Severity.LOW,
            chunk_ids=d.unretrieved_chunk_ids[:50],
            message=(
                f"{src} was retrieved by only {d.question_hits} of {n_questions} question(s) "
                f"(threshold: {min_hits})."
            ),
            evidence={
                "source": src,
                "question_hits": d.question_hits,
                "chunks_retrieved": d.chunks_retrieved,
                "chunk_count": d.chunk_count,
            },
            fix_url="/checks/coverage.low_retrieval.html",
        ))

    return findings
