# Changelog

## Unreleased
- New `ragcheckup coverage` command: runs eval questions through BM25, vector or hybrid
  retrieval and flags source documents that are never (or rarely) retrieved, plus expected
  sources that were not retrieved or are missing from the index. Terminal, JSON and HTML
  reports; `--fail-on` CI gate (#1).
- Sample eval questions for the planted corpus: `corpus/evals.jsonl`.
- `BM25Retriever` accepts an optional `tokenizer`; the default (whitespace split) is unchanged.
- Scores: a failure mode with no findings now scores 100 (was 0), and scores are
  relative to corpus size. Each flagged chunk counts once at its worst severity;
  corpus-wide findings take a fixed penalty (high 20, medium 10, low 0).
- Terminal report: the Findings column counts every check in a mode (it showed only
  the last check's count). The CLI now uses the shared terminal reporter.
- `duration_ms` now measures the whole scan (load, index, checks); it was always ~0.
- `--checks`, `--skip` and `ragcheckup.yaml` (`disable`, `ignore`, per-check
  `severity` and `numeric_ratio`, `exact.vector_miss_rate` `k`/`sample`,
  `metadata_keys`, `fail_on`) now take effect. Before, they were parsed and dropped.
- Unknown check IDs and invalid severities in flags or config exit with code 2.
- The `updated` metadata key (and keys mapped to it) now counts as freshness
  metadata for version checks.

## 0.1.0a0 — unreleased
- Core engine with 15 checks: tables, context, exact-string, versions, hygiene.
- JSON/JSONL and Chroma connectors.
- Terminal, JSON and self-contained HTML reporters.
- YAML config, `--fail-on` CI gate, BM25 vs. vector comparison (`embed` extra).
