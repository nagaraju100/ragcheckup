# ragcheckup

**Eval tools tell you your score dropped. ragcheckup tells you which chunks are broken and why.**

ragcheckup is an open-source CLI and Python library that inspects the index behind a RAG
system (a chunk export file or a live vector database) and reports the structural
problems that make retrieval fail in production: shredded tables, chunks that lost their
context, exact-string lookups that vector search misses, conflicting document versions,
and basic index hygiene. Every finding points at specific chunk IDs and links to a fix.

> **Status:** Alpha (M1–M5 core features implemented, 83 tests passing). See the checks reference below.

## Quick start

```bash
# Install from source (PyPI release coming soon)
git clone https://github.com/nagaraju100/ragcheckup && cd ragcheckup
pip install .

# Scan a JSON/JSONL chunk export
ragcheckup scan corpus/chunks_naive.jsonl

# Full scan with BM25 vs. vector comparison (requires embed extra)
pip install ".[embed]"
ragcheckup scan corpus/chunks_naive.jsonl --embed-model all-MiniLM-L6-v2

# Scan the "good" index (mostly clean) for comparison
ragcheckup scan corpus/chunks_good.jsonl

# Scan a live Chroma collection (requires chroma extra)
pip install ".[chroma]"
ragcheckup scan chroma:///path/to/chroma_db/collection_name

# JSON report for CI
ragcheckup scan chunks.jsonl --format json --output report.json

# HTML report (dark theme, client-side filtering, self-contained)
ragcheckup scan chunks.jsonl --format html --output report.html

# Which documents do your eval questions never retrieve?
ragcheckup coverage corpus/chunks_good.jsonl --questions corpus/evals.jsonl --k 5

# List all available checks
ragcheckup checks
```

## What it finds

| Failure Mode | What it checks (one line each) |
|---|---|
| **Tables** | Are there broken Markdown tables? (missing column separators, inconsistent columns) |
| **Context** | Are chunks split in the middle of sentences? (missing headings, dangling references, orphan chunks, unusually small or large chunks) |
| **Exact** | Can exact identifiers (SKUs, error codes, ticket IDs) be found? Compares keyword (BM25) vs. vector search miss rates — tells you how much value adding vectors actually brings. |
| **Versions** | Is the system serving the latest content? (missing date/version metadata, stale content mixed with new, duplicate files with conflicting dates) |
| **Hygiene** | Is the index clean? (empty chunks, duplicate chunks wasting space, PDF extraction noise like repeated headers) |

### How scores are computed

Each failure mode gets a score from 0 to 100 (higher is better):

- A mode with no findings scores **100**.
- Every chunk flagged in a mode counts once, at the worst severity any check gave it (high = 1.0, medium = 0.5, low = 0.1). The weighted total is divided by the number of chunks in the whole corpus, so 5 bad chunks out of 1,000 cost far less than 5 out of 10.
- A corpus-wide finding (one that names no chunks, such as a high vector miss rate) takes off 20 points if high and 10 if medium. Low corpus-wide findings are advisory and cost nothing.

## Coverage by source

`ragcheckup coverage` runs your eval questions through a retriever and counts how often each
source document appears in the top-k. A document that no question ever retrieves is usually
**broken in the index** (bad extraction, lost headings, weak embeddings), an **eval blind spot**
(no question covers it), or **dead weight**.

```bash
ragcheckup coverage chunks.jsonl --questions evals.jsonl            # BM25 keyword retrieval
ragcheckup coverage chunks.jsonl -q evals.jsonl --embed-model all-MiniLM-L6-v2   # vector
ragcheckup coverage chunks.jsonl -q evals.jsonl --embed-model all-MiniLM-L6-v2 --retriever hybrid
ragcheckup coverage chunks.jsonl -q evals.jsonl --min-hits 3        # also flag rarely retrieved docs
ragcheckup coverage chunks.jsonl -q evals.jsonl --format json -o coverage.json --fail-on high
```

The questions file is JSONL (or a JSON list). Each row is a string, or an object with
`question` and, optionally, `expected_sources`:

```json
{"id": "q01", "question": "How many days do customers have to return an item?", "expected_sources": ["returns-policy-2025.md"]}
```

The report gives, per document: how many questions retrieved it, its share of questions, how
many of its chunks were ever retrieved, and (with expected sources) how often it was found
when expected. Findings use the same severities as `scan`, so `--fail-on` works the same way:

| Finding | Severity | Meaning |
|---|---|---|
| `coverage.expected_not_retrieved` | high | A question named this document as its source, but it was not in the top-k. |
| `coverage.expected_source_missing` | high | An expected source does not exist in the index at all. |
| `coverage.zero_retrieval` | medium | No question retrieved this document. |
| `coverage.low_retrieval` | low | Retrieved by fewer than `--min-hits` questions (off by default). |

Expected sources match exactly, case-insensitively, or by unique file name (`returns.md`
matches `docs/returns.md`). Output formats: terminal, `json`, `html`.

`ragcheckup.yaml` (or `--config`) applies to `coverage` too: `ignore` removes chunks and
sources before retrieval, `metadata_keys` decides which key holds the source, and `fail_on`
is the default gate. `--checks`, `--skip` and `disable` select `scan` checks and do not apply.

## Install extras

```bash
pip install .                          # core checks, JSON/JSONL
pip install ".[chroma]"                # + Chroma connector
pip install ".[embed]"                # + sentence-transformers (exact-string check)
pip install ".[all]"                  # chroma + embed (everything implemented)
```

**Coming soon:** LLM-powered query evaluation (litellm integration).

## CLI options

```bash
# Config file (YAML)
ragcheckup scan chunks.jsonl --config ragcheckup.yaml

# Only run specific checks
ragcheckup scan chunks.jsonl --checks context.dangling_reference,table.flattened_numeric

# Skip checks
ragcheckup scan chunks.jsonl --skip hygiene.exact_duplicate

# CI gate: exit 1 if high-severity findings
ragcheckup scan chunks.jsonl --fail-on high --format json --output report.json
```

`ragcheckup.yaml` in the current directory is picked up automatically (or pass
`--config PATH`). It can disable checks, ignore chunk IDs or source globs,
override a check's severity or thresholds, and map your metadata keys to
title/source/updated. See the example [`ragcheckup.yaml`](ragcheckup.yaml).

Precedence: `--checks` limits the run and re-enables anything the config
disables; `--skip` always wins; `--fail-on` and `--k` override the config.
An unknown check ID in `--checks`, `--skip` or the config is an error (exit 2),
so a typo can't silently leave a check running.

## Examples

- [`examples/rag_basics`](examples/rag_basics) — minimal RAG pipeline (chunk, embed, retrieve) to produce an index to scan.
- [`examples/chroma_streamlit_app`](examples/chroma_streamlit_app) — Streamlit + Chroma + Ollama demo app.
- [`examples/chroma_local_llm_app`](examples/chroma_local_llm_app) — same, with OpenAI-compatible gateway and API-key support.

## Design


- [**All 15 checks — complete reference table**](docs/CHECKS_REFERENCE.md) — what each check does, scope, severity, and why it matters
- [Planted test corpus](corpus/README.md) — 35 documents with problems planted on purpose

## License

[MIT](LICENSE)
