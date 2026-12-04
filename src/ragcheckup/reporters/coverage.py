"""Reporters for ``ragcheckup coverage``: terminal, JSON and HTML."""

from __future__ import annotations

from pathlib import Path

from jinja2 import Environment, FileSystemLoader
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from ragcheckup.models import CoverageReport

console = Console()


def print_coverage_terminal(report: CoverageReport, verbose: bool = False) -> None:
    """Print a human-readable coverage report."""
    recall = (
        f"  |  expected-source recall [bold]{report.expected_recall_pct}%[/bold]"
        if report.expected_recall_pct is not None else ""
    )
    console.print()
    console.print(Panel(
        f"[bold]Source:[/bold] {escape(report.origin)}  |  "
        f"[bold]{report.document_count}[/bold] documents, [bold]{report.chunk_count}[/bold] chunks  |  "
        f"[bold]{report.question_count}[/bold] questions  |  retriever {escape(report.retriever)}, k={report.k}\n"
        f"[bold]{report.coverage_pct}%[/bold] of documents retrieved by at least one question{recall}",
        title="Coverage",
        subtitle=escape(report.tool_version),
    ))

    rows = report.documents if verbose else report.documents[:20]
    table = Table(title="Retrieval by document (least covered first)")
    table.add_column("Document", style="cyan")
    table.add_column("Questions", justify="right")
    table.add_column("Share", justify="right")
    table.add_column("Chunks hit", justify="right")
    table.add_column("Expected hit", justify="right")
    for d in rows:
        style = "red" if d.question_hits == 0 else ("yellow" if d.source in report.low_coverage else "")
        table.add_row(
            escape(d.source),
            str(d.question_hits),
            f"{d.question_share:.0%}",
            f"{d.chunks_retrieved}/{d.chunk_count}",
            f"{d.expected_hits}/{d.expected_by}" if d.expected_by else "-",
            style=style,
        )
    console.print(table)
    if not verbose and len(report.documents) > len(rows):
        console.print(f"[dim]... {len(report.documents) - len(rows)} more (use --verbose to show all)[/dim]")
    console.print()

    if not report.findings:
        console.print("[green]Every document was retrieved by at least one question.[/green]")
        return

    # Expected-source problems are listed one by one; zero/low coverage as compact lists.
    expected = [f for f in report.findings if f.check_id.startswith("coverage.expected_")]
    shown = expected if verbose else expected[:15]
    for f in shown:
        console.print(f"  [{f.severity.value.upper()}] {escape(f.message)}")
    if len(expected) > len(shown):
        console.print(f"[dim]  ... {len(expected) - len(shown)} more (use --verbose)[/dim]")
    if expected:
        console.print()

    for label, sources, severity in (
        ("Never retrieved", report.zero_coverage, "MEDIUM"),
        (f"Retrieved by fewer than {report.min_hits} questions", report.low_coverage, "LOW"),
    ):
        if sources:
            console.print(f"  [{severity}] {label} ({len(sources)}): {escape(', '.join(sources))}")
    console.print()


def write_coverage_json(report: CoverageReport, output: str | None) -> None:
    """Write the coverage report as JSON."""
    json_str = report.model_dump_json(indent=2)
    if output:
        Path(output).write_text(json_str, encoding="utf-8")
        print(f"Report written to {output}")
    else:
        print(json_str)


def render_coverage_html(report: CoverageReport) -> str:
    """Render the coverage report as a self-contained HTML page (autoescaped)."""
    env = Environment(loader=FileSystemLoader(str(Path(__file__).parent)), autoescape=True)
    template = env.get_template("coverage.html.j2")
    return template.render(r=report, started_at=report.started_at.isoformat())


def write_coverage_html(report: CoverageReport, output: str | None) -> None:
    html = render_coverage_html(report)
    if output:
        Path(output).write_text(html, encoding="utf-8")
        print(f"Report written to {output}")
    else:
        print(html)
