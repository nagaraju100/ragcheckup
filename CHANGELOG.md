# Changelog

## Unreleased
- Scores: a failure mode with no findings now scores 100 (was 0), and scores are
  relative to corpus size. Each flagged chunk counts once at its worst severity;
  corpus-wide findings take a fixed penalty (high 20, medium 10, low 0).
- Terminal report: the Findings column counts every check in a mode (it showed only
  the last check's count). The CLI now uses the shared terminal reporter.
- `duration_ms` now measures the whole scan (load, index, checks); it was always ~0.

## 0.1.0a0 — unreleased
- Core engine with 15 checks: tables, context, exact-string, versions, hygiene.
- JSON/JSONL and Chroma connectors.
- Terminal, JSON and self-contained HTML reporters.
- YAML config, `--fail-on` CI gate, BM25 vs. vector comparison (`embed` extra).
