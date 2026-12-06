"""Main engine: loads chunks, runs checks, produces reports."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

# Import all check modules to register them with the registry.
from ragcheckup import checks  # noqa: F401
from ragcheckup.checks import (
    context,  # noqa: F401
    exact,  # noqa: F401
    hygiene,  # noqa: F401
    tables,  # noqa: F401
    versions,  # noqa: F401
)
from ragcheckup.checks.base import CheckContext, get_checks, list_check_info
from ragcheckup.config import Config
from ragcheckup.connectors.base import Connector, parse_uri
from ragcheckup.connectors.jsonfile import JsonFileConnector
from ragcheckup.models import (
    CheckResult,
    CheckStatus,
    Chunk,
    ChunkSet,
    CorpusStats,
    FailureMode,
    Finding,
    Report,
    Severity,
)
from ragcheckup.normalize import build_key_mappings
from ragcheckup.retrieval.bm25 import BM25Retriever

_SEVERITIES = {s.value for s in Severity}

# Mapping from check module import path -> function name
_CHECK_MODULES: dict[str, str] = {}


def register_module(module_path: str, fn_name: str) -> None:
    """Register a check function by module path and name (for engine dispatch)."""
    _CHECK_MODULES[fn_name] = module_path


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class Engine:
    """Orchestrates loading, checking, and reporting."""

    def __init__(
        self,
        source: str | Path,
        embed_model: str | None = None,
        k: int | None = None,
        sample: int | None = None,
        seed: int = 42,
        fail_on: str = "never",
        config: Config | None = None,
        only_checks: list[str] | None = None,
        skip_checks: list[str] | None = None,
    ) -> None:
        """Create an engine.

        ``config`` carries ragcheckup.yaml settings (disable, ignore,
        per-check overrides, metadata_keys).  ``only_checks`` and
        ``skip_checks`` come from ``--checks`` / ``--skip``.  ``k`` and
        ``sample`` fall back to ``checks.exact.vector_miss_rate`` in the
        config, then to 5 and 300.
        """
        self.source = str(source)
        self.embed_model = embed_model
        self.config = config or Config()
        self.only_checks = list(only_checks) if only_checks else None
        self.skip_checks = list(skip_checks) if skip_checks else []
        exact_cfg = self.config.get_check_overrides("exact.vector_miss_rate")
        self.k = int(k if k is not None else exact_cfg.get("k", 5))
        self.sample = int(sample if sample is not None else exact_cfg.get("sample", 300))
        self.seed = seed
        self.fail_on = fail_on
        self.ignored_chunk_count = 0
        self._connector: Connector | None = None
        self._chunks: list[Chunk] = []
        self._stats: CorpusStats | None = None
        self._bm25: BM25Retriever | None = None
        self._embedding_retriever: Any | None = None

    @property
    def chunks(self) -> list[Chunk]:
        """Chunks loaded by :meth:`load` (empty before loading)."""
        return self._chunks

    @property
    def vector_retriever(self) -> Any | None:
        """Embedding retriever built by :meth:`load` when ``embed_model`` is set."""
        return self._embedding_retriever

    def load(self) -> ChunkSet:
        """Load chunks from the source using the appropriate connector."""
        self._connector = self._create_connector(self.source)
        if self._connector is None:
            raise FileNotFoundError(
                f"Could not create a connector for '{self.source}'. "
                f"Supported formats: JSON/JSONL files, Chroma collections."
            )
        chunk_set = self._connector.load()
        kept = [
            c for c in chunk_set.chunks
            if not self.config.should_ignore_chunk(c.id, c.source)
        ]
        self.ignored_chunk_count = len(chunk_set.chunks) - len(kept)
        chunk_set = ChunkSet(chunks=kept, origin=chunk_set.origin)
        self._chunks = kept
        self._stats = self._compute_stats(self._chunks)

        # Build BM25 index for keyword baseline (used by exact-string check)
        # Only build if we have chunks (empty corpus → skip)
        if self._chunks:
            self._bm25 = BM25Retriever(
                chunk_ids=[c.id for c in self._chunks],
                chunk_texts=[c.text for c in self._chunks],
            )

            # Also build embedding retriever if embed_model is specified
            if self.embed_model:
                from ragcheckup.retrieval.embedding import build_embedding_retriever
                self._embedding_retriever = build_embedding_retriever(
                    self._chunks, model_name=self.embed_model,
                )
        else:
            self._bm25 = None

        return chunk_set

    def _create_connector(self, source: str) -> Connector | None:
        """Parse URI and return the appropriate connector."""
        scheme, path, _ = parse_uri(source)
        key_mappings = build_key_mappings(self.config.metadata_keys)

        if scheme == "file":
            p = Path(source)
            if not p.exists():
                return None
            return JsonFileConnector(p, key_mappings=key_mappings)

        if scheme in ("chroma", "chroma+http"):
            try:
                from ragcheckup.connectors.chroma import ChromaConnector
                if scheme == "chroma+http":
                    return ChromaConnector(collection_name=path, http_url=source, key_mappings=key_mappings)
                # Local: "persist/dir/collection" -> ("persist/dir", "collection");
                # a bare "collection" uses Chroma's default persist directory.
                persist_dir, _, collection = path.rpartition("/")
                return ChromaConnector(
                    persist_dir=persist_dir or None, collection_name=collection, key_mappings=key_mappings,
                )
            except ImportError:
                print("Warning: chromadb not installed. Install with: pip install 'ragcheckup[chroma]'")
                return None

        return None

    def _compute_stats(self, chunks: list[Chunk]) -> CorpusStats:
        """Compute corpus-wide statistics in a single pass."""
        word_counts = [c.word_count for c in chunks]
        if not word_counts:
            return CorpusStats()

        word_counts_sorted = sorted(word_counts)
        n = len(word_counts_sorted)

        def percentile(data: list[int], p: float) -> float:
            if not data:
                return 0.0
            k = (len(data) - 1) * (p / 100)
            f = int(k)
            c = f + 1
            if c >= len(data):
                return float(data[f])
            return data[f] + (k - f) * (data[c] - data[f])

        # Unique sources (rough document count)
        sources = set()
        for c in chunks:
            if c.source:
                sources.add(c.source)

        return CorpusStats(
            total_chunks=n,
            total_documents=len(sources),
            word_count_mean=sum(word_counts) / n,
            word_count_median=percentile(word_counts_sorted, 50),
            word_count_p5=percentile(word_counts_sorted, 5),
            word_count_p95=percentile(word_counts_sorted, 95),
            word_count_min=min(word_counts),
            word_count_max=max(word_counts),
        )

    def validate_settings(self) -> None:
        """Raise ``ValueError`` for unknown check IDs or bad severity overrides.

        A typo in ``--skip`` or ``disable`` would otherwise silently run the
        check the user meant to turn off.
        """
        known = set(get_checks())

        def _check_ids(ids: list[str], where: str) -> None:
            unknown = sorted(set(ids) - known)
            if unknown:
                raise ValueError(
                    f"Unknown check ID(s) in {where}: {', '.join(unknown)}. "
                    f"Run 'ragcheckup checks' to list valid IDs."
                )

        _check_ids(self.only_checks or [], "--checks")
        _check_ids(self.skip_checks, "--skip")
        _check_ids(self.config.disable, "config 'disable'")
        overrides = self.config.checks
        _check_ids(list(overrides), "config 'checks'")
        for check_id, settings in overrides.items():
            sev = settings.get("severity")
            if sev is not None and str(sev).lower() not in _SEVERITIES:
                raise ValueError(
                    f"Invalid severity {sev!r} for {check_id} in config; "
                    f"use one of: high, medium, low."
                )

    def selected_check_ids(self) -> list[str]:
        """Return the IDs of checks that will run, in execution order.

        ``--checks`` limits the set (and re-enables anything the config
        disables); otherwise every check runs except those in the config's
        ``disable`` list.  ``--skip`` is always removed last.
        """
        self.validate_settings()
        all_ids = sorted(get_checks())
        if self.only_checks:
            wanted = set(self.only_checks)
        else:
            wanted = set(all_ids) - set(self.config.disable)
        wanted -= set(self.skip_checks)
        return [cid for cid in all_ids if cid in wanted]

    def run_checks(self) -> list[CheckResult]:
        """Run the selected checks and return results."""
        selected = self.selected_check_ids()
        if not self._chunks:
            self.load()

        _check_registry = get_checks()
        overrides = self.config.checks
        ctx = CheckContext(
            stats=self._stats,
            config=overrides,
            seed=self.seed,
        )

        results: list[CheckResult] = []
        for check_id in selected:
            fn, meta = _check_registry[check_id]
            scope = meta["scope"]
            failure_mode = FailureMode(meta["failure_mode"])

            try:
                if scope == "chunk":
                    # Run per-chunk, aggregate findings
                    all_findings: list[Finding] = []
                    for chunk in self._chunks:
                        findings = fn(chunk, ctx)
                        all_findings.extend(findings)
                    result = CheckResult(
                        check_id=check_id,
                        failure_mode=failure_mode,
                        findings=all_findings,
                    )

                elif scope == "corpus":
                    # Check if this is the exact-string check that needs BM25
                    if check_id == "exact.vector_miss_rate":
                        from ragcheckup.checks.exact import run_exact_check
                        findings = run_exact_check(
                            self._chunks, ctx,
                            bm25_retriever=self._bm25,
                            vector_retriever=self._embedding_retriever,
                            k=self.k, sample=self.sample,
                        )
                    else:
                        findings = fn(self._chunks, ctx)
                    result = CheckResult(
                        check_id=check_id,
                        failure_mode=failure_mode,
                        findings=findings,
                    )

                else:  # retrieval scope — skip for now (requires embeddings)
                    result = CheckResult(
                        check_id=check_id,
                        failure_mode=failure_mode,
                        status=CheckStatus.SKIPPED,
                        skipped_reason="Retrieval checks require embedding model (not implemented in v0.1)",
                    )

            except Exception as e:
                result = CheckResult(
                    check_id=check_id,
                    failure_mode=failure_mode,
                    status=CheckStatus.ERROR,
                    findings=[],
                    summary={"error": str(e)},
                )

            sev = overrides.get(check_id, {}).get("severity")
            if sev is not None:
                severity = Severity(str(sev).lower())
                for finding in result.findings:
                    finding.severity = severity

            results.append(result)

        return results

    def build_report(
        self,
        results: list[CheckResult],
    ) -> Report:
        """Build and return a final Report object."""
        started_at = datetime.now()
        import time
        start = time.time()

        # Compute scores by failure mode
        score_by_mode: dict[str, int] = {}
        mode_findings: dict[str, list[Finding]] = {
            "tables": [],
            "context": [],
            "exact": [],
            "versions": [],
            "hygiene": [],
        }

        for result in results:
            mode_str = result.failure_mode.value
            mode_findings[mode_str].extend(result.findings)

        for mode_str, findings in mode_findings.items():
            if not findings:
                score_by_mode[mode_str] = 0  # 0 if no findings
                continue

            # Weighted affected share: high=1.0, medium=0.5, low=0.1
            weighted = 0.0
            total = 0
            seen_chunks: set[str] = set()

            for f in findings:
                for cid in f.chunk_ids:
                    if cid not in seen_chunks:
                        seen_chunks.add(cid)
                        total += 1
                        if f.severity == Severity.HIGH:
                            weighted += 1.0
                        elif f.severity == Severity.MEDIUM:
                            weighted += 0.5
                        else:
                            weighted += 0.1

            score = max(0, round(100 * (1 - weighted / max(total, 1))))
            score_by_mode[mode_str] = score

        elapsed_ms = int((time.time() - start) * 1000)

        return Report(
            tool_version="ragcheckup " + __import__("ragcheckup").__version__,
            origin=self.source,
            chunk_count=self._stats.total_chunks if self._stats else 0,
            started_at=started_at,
            duration_ms=elapsed_ms,
            results=results,
            score_by_failure_mode=score_by_mode,
        )

    def run(self) -> Report:
        """Execute a full scan: load, check, report."""
        self.validate_settings()
        self.load()
        results = self.run_checks()
        return self.build_report(results)

    @staticmethod
    def list_checks() -> list[dict[str, Any]]:
        """List all registered checks with their metadata."""
        return list_check_info()
