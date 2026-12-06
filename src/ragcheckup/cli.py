"""CLI interface for ragcheckup.

Usage:
    ragcheckup scan SOURCE [--format terminal|json] [--output PATH]
                         [--fail-on high|medium|low|never] [--verbose]
    ragcheckup checks                  # list all checks
    ragcheckup version
"""

from __future__ import annotations

import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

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
):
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
        from ragcheckup.reporters.terminal import print_terminal_report
        print_terminal_report(report, verbose)

    # Determine exit code
    if fail_on != "never":
        severity_order = {"low": 0, "medium": 1, "high": 2}
        threshold = severity_order.get(fail_on, 0)
        for result in report.results:
            for finding in result.findings:
                if severity_order.get(finding.severity.value, 0) >= threshold:
                    sys.exit(1)

    sys.exit(0)


@app.command()
def checks():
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
def version():
    """Show version."""
    from ragcheckup import __version__
    console.print(f"ragcheckup {__version__}")


# ---------------------------------------------------------------------------
# Report formatters
# ---------------------------------------------------------------------------

def _write_json_report(report, output: str | None) -> None:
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
