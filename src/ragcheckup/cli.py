"""CLI interface for ragcheckup.

Usage:
    ragcheckup scan SOURCE [--format terminal|json] [--output PATH]
                         [--fail-on high|medium|low|never] [--verbose]
    ragcheckup coverage SOURCE --questions evals.jsonl [--k 5] [--retriever auto|bm25|vector|hybrid]
                         [--min-hits N] [--format terminal|json|html] [--output PATH] [--fail-on ...]
    ragcheckup checks                  # list all checks
    ragcheckup version
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

if TYPE_CHECKING:
    from ragcheckup.models import Finding, Report

app = typer.Typer(
    name="ragcheckup",
    help="Inspect RAG indices for structural problems that make retrieval fail.",
    add_completion=False,
)

console = Console()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

@app.command()
def scan(
    source: str = typer.Argument(..., help="Source to scan: path to JSON/JSONL, or chroma URI."),
    format: str = typer.Option("terminal", "--format", help="Output format: terminal, json, html."),
    output: str | None = typer.Option(None, "--output", "-o", help="Write report to file."),
    fail_on: str | None = typer.Option(
        None, "--fail-on",
        help="Exit with code 1 if findings at or above this severity (high, medium, low, never). "
             "Defaults to the config's fail_on, else never.",
    ),
    config: str | None = typer.Option(None, "--config", "-c", help="Path to config YAML file."),
    checks: str | None = typer.Option(None, "--checks", help="Only run these check IDs (comma-separated)."),
    skip: str | None = typer.Option(None, "--skip", help="Skip these check IDs (comma-separated)."),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show all findings, not just top 10."),
    k: int | None = typer.Option(
        None, "--k", help="Number of top results for retrieval checks (default: config, else 5)."
    ),
    seed: int = typer.Option(42, "--seed", help="Random seed for reproducible sampling."),
    embed_model: str | None = typer.Option(
        None, "--embed-model", help="Embedding model name (for exact-string check)."
    ),
    version: bool = typer.Option(False, "--version", help="Show version and exit."),
) -> None:
    """Scan a chunk source (JSONL file or Chroma collection) for structural problems."""
    from ragcheckup import __version__
    from ragcheckup.engine import Engine

    if version:
        console.print(f"ragcheckup {__version__}")
        return

    # Load config file (CLI args override config)
    from ragcheckup.config import load_config, merge_cli_config
    try:
        cfg = load_config(config)
    except FileNotFoundError:
        console.print(f"[red]Error: Config file not found: {config}[/red]")
        sys.exit(2)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(2)
    fail_on, only_checks, skip_checks = merge_cli_config(fail_on, checks, skip, cfg)
    fail_on = str(fail_on).lower()
    if fail_on not in ("high", "medium", "low", "never"):
        console.print(f"[red]Error: Invalid fail_on value '{fail_on}'; use high, medium, low or never.[/red]")
        sys.exit(2)

    try:
        engine = Engine(
            source=source,
            embed_model=embed_model,
            k=k,
            seed=seed,
            fail_on=fail_on,
            config=cfg,
            only_checks=only_checks,
            skip_checks=skip_checks,
        )
        report = engine.run()
    except FileNotFoundError:
        console.print(f"[red]Error: Source not found: {source}[/red]")
        sys.exit(3)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(2)

    if format == "json":
        from ragcheckup.reporters.jsonreport import write_json_report
        write_json_report(report, output)
    elif format == "html":
        from ragcheckup.reporters.htmlreport import write_html_report
        write_html_report(report, output)
    else:
        _print_terminal_report(report, verbose)

    sys.exit(_exit_code([f for r in report.results for f in r.findings], fail_on))


@app.command()
def coverage(
    source: str = typer.Argument(..., help="Source to check: path to JSON/JSONL, or chroma URI."),
    questions: str = typer.Option(
        ..., "--questions", "-q",
        help="Eval questions as JSONL/JSON: strings, or objects with 'question' and optional 'expected_sources'.",
    ),
    k: int = typer.Option(5, "--k", help="Top-k results counted per question."),
    retriever: str = typer.Option(
        "auto", "--retriever",
        help="bm25, vector, hybrid (union of both), or auto (vector if --embed-model is set, else bm25).",
    ),
    embed_model: str | None = typer.Option(
        None, "--embed-model", help="Embedding model name for vector/hybrid retrieval (needs the embed extra)."
    ),
    min_hits: int = typer.Option(
        1, "--min-hits",
        help="Flag documents retrieved by fewer than this many questions as low coverage (1 = only never-retrieved).",
    ),
    format: str = typer.Option("terminal", "--format", help="Output format: terminal, json, html."),
    output: str | None = typer.Option(None, "--output", "-o", help="Write report to file."),
    fail_on: str = typer.Option("never", "--fail-on", help="Exit with code 1 if findings at or above this severity."),
    config: str | None = typer.Option(
        None, "--config", "-c",
        help="Config YAML (default: ./ragcheckup.yaml). Applies ignore, metadata_keys and fail_on.",
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Show every document and finding."),
) -> None:
    """Flag documents that no eval question ever retrieves (coverage by source).

    ragcheckup.yaml applies here as in ``scan``: ``ignore`` drops chunks and
    sources before retrieval, ``metadata_keys`` maps the source key, and
    ``fail_on`` is used when ``--fail-on`` is not given. Check selection
    (``--checks``, ``--skip``, ``disable``) is a ``scan`` concept and does not apply.
    """
    from ragcheckup import __version__
    from ragcheckup.config import load_config
    from ragcheckup.coverage import (
        RETRIEVERS,
        bm25_search,
        hybrid_search,
        load_questions,
        run_coverage,
        vector_search,
    )
    from ragcheckup.engine import Engine
    from ragcheckup.retrieval.bm25 import BM25Retriever
    from ragcheckup.textutil import search_terms

    try:
        cfg = load_config(config)
    except FileNotFoundError:
        console.print(f"[red]Error: Config file not found: {config}[/red]")
        sys.exit(2)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(2)
    if fail_on == "never":
        fail_on = str(cfg.fail_on).lower()
    if fail_on not in ("high", "medium", "low", "never"):
        console.print(f"[red]Error: Invalid fail_on value '{fail_on}'; use high, medium, low or never.[/red]")
        sys.exit(2)

    if retriever not in RETRIEVERS:
        console.print(f"[red]Error: --retriever must be one of {', '.join(RETRIEVERS)}[/red]")
        sys.exit(2)
    if retriever == "auto":
        retriever = "vector" if embed_model else "bm25"
    if retriever in ("vector", "hybrid") and not embed_model:
        console.print(f"[red]Error: --retriever {retriever} needs --embed-model[/red]")
        sys.exit(2)

    try:
        eval_questions = load_questions(questions)
    except FileNotFoundError:
        console.print(f"[red]Error: Questions file not found: {questions}[/red]")
        sys.exit(3)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(2)
    if not eval_questions:
        console.print(f"[red]Error: No questions found in {questions}[/red]")
        sys.exit(2)

    try:
        # Only build the embedding index when it will be used.
        engine = Engine(
            source=source, embed_model=embed_model if retriever != "bm25" else None, k=k, config=cfg,
        )
        engine.load()
        chunks = engine.chunks

        search = None
        if chunks:
            bm25 = bm25_search(BM25Retriever(
                chunk_ids=[c.id for c in chunks],
                chunk_texts=[c.text for c in chunks],
                tokenizer=search_terms,
            ))
            if retriever == "bm25":
                search = bm25
            else:
                if engine.vector_retriever is None:
                    console.print(f"[red]Error: Could not load embedding model '{embed_model}'[/red]")
                    sys.exit(2)
                vec = vector_search(engine.vector_retriever)
                search = vec if retriever == "vector" else hybrid_search(vec, bm25)

        report = run_coverage(
            chunks,
            eval_questions,
            search or (lambda query, top_k: []),
            k=k,
            min_hits=min_hits,
            retriever_name=retriever,
            origin=source,
            questions_path=questions,
            tool_version=f"ragcheckup {__version__}",
        )
    except FileNotFoundError:
        console.print(f"[red]Error: Source not found: {source}[/red]")
        sys.exit(3)
    except ValueError as e:
        console.print(f"[red]Error: {e}[/red]")
        sys.exit(2)

    if format == "json":
        from ragcheckup.reporters.coverage import write_coverage_json
        write_coverage_json(report, output)
    elif format == "html":
        from ragcheckup.reporters.coverage import write_coverage_html
        write_coverage_html(report, output)
    else:
        from ragcheckup.reporters.coverage import print_coverage_terminal
        print_coverage_terminal(report, verbose)

    sys.exit(_exit_code(report.findings, fail_on))


def _exit_code(findings: list[Finding], fail_on: str) -> int:
    """1 if any finding is at or above the ``fail_on`` severity, else 0."""
    if fail_on == "never":
        return 0
    severity_order = {"low": 0, "medium": 1, "high": 2}
    threshold = severity_order.get(fail_on, 0)
    return 1 if any(severity_order.get(f.severity.value, 0) >= threshold for f in findings) else 0


@app.command()
def checks() -> None:
    """List all registered checks with IDs, failure modes, and severity."""
    from ragcheckup.engine import Engine

    check_info = Engine.list_checks()
    table = Table(title="Registered Checks")
    table.add_column("Check ID", style="cyan")
    table.add_column("Failure Mode", style="magenta")
    table.add_column("Severity", style="yellow")
    table.add_column("Scope", style="green")
    table.add_column("Description", style="white")

    for info in check_info:
        table.add_row(
            info["id"],
            info["failure_mode"],
            info["default_severity"],
            info["scope"],
            info["description"],
        )

    console.print(table)


@app.command()
def version() -> None:
    """Show version."""
    from ragcheckup import __version__
    console.print(f"ragcheckup {__version__}")


# ---------------------------------------------------------------------------
# Report formatters
# ---------------------------------------------------------------------------

def _print_terminal_report(report: Report, verbose: bool = False) -> None:
    """Print a human-readable terminal report."""

    # Summary header
    console.print()
    console.print(Panel(
        f"[bold]Source:[/bold] {report.origin}  |  "
        f"[bold]{report.chunk_count}[/bold] chunks  |  "
        f"[bold]{report.duration_ms}ms[/bold]",
        subtitle=f"ragcheckup {report.tool_version}",
    ))
    console.print()

    # Score table
    score_table = Table(title="Failure Mode Scores (0-100, higher = better)")
    score_table.add_column("Mode", style="cyan")
    score_table.add_column("Score", justify="right", style="green")
    score_table.add_column("Findings", justify="right")

    for mode in ["tables", "context", "exact", "versions", "hygiene"]:
        score = report.score_by_failure_mode.get(mode, 0)
        finding_count = 0
        for r in report.results:
            if r.failure_mode.value == mode:
                finding_count = len(r.findings)
        score_table.add_row(mode, str(score), str(finding_count))

    console.print(score_table)
    console.print()

    # Findings
    if verbose:
        all_findings = _all_findings_with_mode(report)
    else:
        all_findings = _top_findings(report, n=10)

    if not all_findings:
        console.print("[green]No findings. Your index looks clean.[/green]")
        return

    # Group by failure mode
    findings_by_mode: dict[str, list[Finding]] = {}
    for mode in sorted(report.score_by_failure_mode):
        for r in report.results:
            if r.failure_mode.value == mode:
                findings_by_mode.setdefault(mode, []).extend(r.findings)

    for mode in ["tables", "context", "exact", "versions", "hygiene"]:
        findings = findings_by_mode.get(mode, [])
        if not findings:
            continue

        console.print(f"\n[bold cyan]{mode.upper()}[/bold cyan]")
        for f in findings:
            severity_label = f.severity.value.upper()
            console.print(
                f"  [{severity_label}] {f.message}"
            )
            if f.chunk_ids:
                console.print(f"    Chunks: {', '.join(f.chunk_ids[:5])}"
                              f"{'...' if len(f.chunk_ids) > 5 else ''}")
        console.print()


def _all_findings_with_mode(report: Report) -> list[tuple[str, Finding]]:
    """Flatten all findings, tagged with their failure mode."""
    all_f: list[tuple[str, Finding]] = []
    for r in report.results:
        for f in r.findings:
            all_f.append((r.failure_mode.value, f))
    return all_f


def _top_findings(report: Report, n: int = 10) -> list[tuple[str, Finding]]:
    """Return top-N findings across all modes, ordered by severity."""
    from ragcheckup.models import Severity

    all_f: list[tuple[str, Finding]] = []
    for r in report.results:
        for f in r.findings:
            all_f.append((r.failure_mode.value, f))

    severity_order = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}
    all_f.sort(key=lambda x: (severity_order.get(x[1].severity, 2), x[0]))

    return all_f[:n]


def _write_json_report(report: Report, output: str | None) -> None:
    """Write the report as JSON."""
    json_str = report.model_dump_json(indent=2, exclude_none=True)

    if output:
        Path(output).write_text(json_str, encoding="utf-8")
        console.print(f"[green]Report written to {output}[/green]")
    else:
        # Filter out None values for cleaner output
        import json as _json
        parsed = _json.loads(json_str)
        console.print(_json.dumps(parsed, indent=2, default=str))


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """CLI entry point."""
    app()


if __name__ == "__main__":
    main()
