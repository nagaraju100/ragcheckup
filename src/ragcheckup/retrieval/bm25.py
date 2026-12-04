"""BM25 keyword retrieval baseline (pure Python, no server)."""

from __future__ import annotations

from collections.abc import Callable

from rank_bm25 import BM25Okapi


class BM25Retriever:
    """BM25 keyword search over chunk texts.

    Built from a list of chunk texts; provides top-K query.

    ``tokenizer`` defaults to a plain whitespace split. Pass a normalising
    tokenizer (e.g. :func:`ragcheckup.textutil.search_tokens`) when queries are
    natural-language questions, so that case and trailing punctuation do not
    prevent matches.
    """

    def __init__(
        self,
        chunk_ids: list[str],
        chunk_texts: list[str],
        tokenizer: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.chunk_ids = chunk_ids
        self.tokenizer: Callable[[str], list[str]] = tokenizer or str.split
        self.tokenized_texts = [self.tokenizer(text) for text in chunk_texts]
        self.bm25 = BM25Okapi(self.tokenized_texts)

    def search(self, query: str, top_k: int = 5) -> list[tuple[str, float]]:
        """Return top-K (chunk_id, score) for a query string."""
        query_tokens = self.tokenizer(query)
        scores = self.bm25.get_scores(query_tokens)

        indexed_scores = list(enumerate(scores))
        indexed_scores.sort(key=lambda x: x[1], reverse=True)

        results: list[tuple[str, float]] = []
        for idx, score in indexed_scores[:top_k]:
            results.append((self.chunk_ids[idx], score))

        return results
