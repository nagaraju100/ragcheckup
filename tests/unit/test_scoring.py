"""Tests for failure-mode scoring, terminal finding counts and scan duration."""

from __future__ import annotations

import io
import json
import time
from datetime import datetime
from pathlib import Path

from rich.console import Console

from ragcheckup.engine import Engine, compute_scores
from ragcheckup.models import CheckResult, FailureMode, Finding, Report, Severity
from ragcheckup.reporters import terminal
from ragcheckup.reporters.terminal import count_findings_by_mode


def _finding(check_id: str, severity: Severity, *chunk_ids: str) -> Finding:
    return Finding(check_id=check_id, severity=severity, chunk_ids=list(chunk_ids), message="m")


def _result(mode: FailureMode, check_id: str, findings: list[Finding]) -> CheckResult:
    return CheckResult(check_id=check_id, failure_mode=mode, findings=findings)


# ---------------------------------------------------------------------------
# compute_scores
# ---------------------------------------------------------------------------

def test_mode_without_findings_scores_100() -> None:
    scores = compute_scores([], total_chunks=50)
    assert set(scores) == {m.value for m in FailureMode}
    assert all(score == 100 for score in scores.values())


def test_mode_with_only_empty_checks_scores_100() -> None:
    results = [_result(FailureMode.TABLES, "table.a", []), _result(FailureMode.TABLES, "table.b", [])]
    assert compute_scores(results, total_chunks=10)["tables"] == 100


def test_score_accounts_for_corpus_size() -> None:
    results = [_result(FailureMode.CONTEXT, "context.x", [_finding("context.x", Severity.HIGH, "c1")])]
    small = compute_scores(results, total_chunks=2)["context"]
    large = compute_scores(results, total_chunks=1000)["context"]
    assert small == 50
    assert large == 100  # 1 bad chunk in 1,000 rounds to 100
    assert compute_scores(results, total_chunks=100)["context"] == 99


def test_severity_weights() -> None:
    results = [
        _result(FailureMode.HYGIENE, "hygiene.a", [
            _finding("hygiene.a", Severity.HIGH, "c1"),    # 1.0
            _finding("hygiene.a", Severity.MEDIUM, "c2"),  # 0.5
            _finding("hygiene.a", Severity.LOW, "c3"),     # 0.1
        ]),
    ]
    # 1.6 weighted out of 10 chunks -> 84
    assert compute_scores(results, total_chunks=10)["hygiene"] == 84


def test_chunk_counted_once_at_worst_severity() -> None:
    # Low finding comes first; the later high finding on the same chunk must win.
    results = [
        _result(FailureMode.CONTEXT, "context.a", [_finding("context.a", Severity.LOW, "c1")]),
        _result(FailureMode.CONTEXT, "context.b", [_finding("context.b", Severity.HIGH, "c1")]),
        _result(FailureMode.CONTEXT, "context.c", [_finding("context.c", Severity.MEDIUM, "c1")]),
    ]
    assert compute_scores(results, total_chunks=4)["context"] == 75


def test_every_chunk_high_scores_0() -> None:
    results = [_result(FailureMode.TABLES, "table.a", [_finding("table.a", Severity.HIGH, "c1", "c2")])]
    assert compute_scores(results, total_chunks=2)["tables"] == 0


def test_corpus_wide_findings_penalty() -> None:
    def score(sev: Severity) -> int:
        results = [_result(FailureMode.EXACT, "exact.v", [_finding("exact.v", sev)])]
        return compute_scores(results, total_chunks=100)["exact"]

    assert score(Severity.HIGH) == 80
    assert score(Severity.MEDIUM) == 90
    assert score(Severity.LOW) == 100  # advisory note, no penalty


def test_score_clamped_and_safe_with_zero_corpus_size() -> None:
    results = [
        _result(FailureMode.VERSIONS, "version.a", [_finding("version.a", Severity.HIGH, "c1")]),
        _result(FailureMode.VERSIONS, "version.b", [_finding("version.b", Severity.HIGH)] * 10),
    ]
    assert compute_scores(results, total_chunks=0)["versions"] == 0


def test_modes_are_scored_independently() -> None:
    results = [_result(FailureMode.TABLES, "table.a", [_finding("table.a", Severity.HIGH, "c1")])]
    scores = compute_scores(results, total_chunks=4)
    assert scores["tables"] == 75
    assert scores["context"] == scores["exact"] == scores["versions"] == scores["hygiene"] == 100


# ---------------------------------------------------------------------------
# Terminal Findings column
# ---------------------------------------------------------------------------

def _report(results: list[CheckResult], **kw) -> Report:
    return Report(
        tool_version="ragcheckup test",
        origin="test",
        chunk_count=10,
        started_at=datetime.now(),
        duration_ms=kw.get("duration_ms", 5),
        results=results,
        score_by_failure_mode=compute_scores(results, 10),
    )


def test_count_findings_sums_all_checks_in_mode() -> None:
    results = [
        _result(FailureMode.CONTEXT, "context.a", [_finding("context.a", Severity.LOW, "c1")] * 3),
        _result(FailureMode.CONTEXT, "context.b", [_finding("context.b", Severity.LOW, "c2")] * 2),
        _result(FailureMode.CONTEXT, "context.c", []),  # last check empty: used to zero the column
        _result(FailureMode.TABLES, "table.a", [_finding("table.a", Severity.HIGH, "c3")]),
    ]
    counts = count_findings_by_mode(_report(results))
    assert counts == {"context": 5, "tables": 1}


def test_terminal_table_shows_total_findings(monkeypatch) -> None:
    results = [
        _result(FailureMode.CONTEXT, "context.a", [_finding("context.a", Severity.LOW, "c1")] * 3),
        _result(FailureMode.CONTEXT, "context.b", [_finding("context.b", Severity.LOW, "c2")] * 4),
        _result(FailureMode.CONTEXT, "context.c", []),
    ]
    buf = io.StringIO()
    monkeypatch.setattr(terminal, "console", Console(file=buf, width=200, color_system=None))
    terminal.print_terminal_report(_report(results))
    row = next(line for line in buf.getvalue().splitlines() if "│ context" in line)
    cells = [c.strip() for c in row.split("│") if c.strip()]
    assert cells == ["context", "98", "7"]  # 2 low chunks of 10


# ---------------------------------------------------------------------------
# Scan duration
# ---------------------------------------------------------------------------

def _chunk_file(tmp_path: Path) -> Path:
    path = tmp_path / "chunks.json"
    path.write_text(json.dumps([
        {"id": f"c{i}", "text": f"Chunk number {i} talks about tents.", "metadata": {"source": "doc.md"}}
        for i in range(5)
    ]))
    return path


def test_duration_covers_whole_scan(tmp_path: Path, monkeypatch) -> None:
    engine = Engine(source=_chunk_file(tmp_path))
    real_run_checks = engine.run_checks

    def slow_run_checks():
        time.sleep(0.05)
        return real_run_checks()

    monkeypatch.setattr(engine, "run_checks", slow_run_checks)
    report = engine.run()
    assert report.duration_ms >= 50


def test_started_at_is_scan_start(tmp_path: Path) -> None:
    before = datetime.now()
    engine = Engine(source=_chunk_file(tmp_path))
    engine.load()
    time.sleep(0.02)
    report = engine.build_report(engine.run_checks())
    assert before <= report.started_at
    assert (datetime.now() - report.started_at).total_seconds() >= 0.02
    assert report.duration_ms >= 20


def test_clean_corpus_scores_100_end_to_end(tmp_path: Path) -> None:
    report = Engine(source=_chunk_file(tmp_path)).run()
    for mode, score in report.score_by_failure_mode.items():
        mode_findings = [f for r in report.results if r.failure_mode.value == mode for f in r.findings]
        if not mode_findings:
            assert score == 100, mode
