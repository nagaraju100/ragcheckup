"""End-to-end tests for ``ragcheckup coverage`` through the CLI."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from ragcheckup.cli import app

runner = CliRunner()

CHUNKS = [
    {"id": "r1", "text": "Refunds are issued within 30 days of purchase.", "source": "returns.md"},
    {"id": "r2", "text": "Return shipping labels are printed at the store.", "source": "returns.md"},
    {"id": "t1", "text": "Tents come with a two year warranty on poles.", "source": "tents.md"},
    {"id": "c1", "text": "The office cafeteria serves breakfast at 8am.", "source": "cafeteria.md"},
]


def _write(tmp_path: Path, questions: list[object]) -> tuple[Path, Path]:
    src = tmp_path / "chunks.jsonl"
    src.write_text("\n".join(json.dumps(c) for c in CHUNKS))
    q = tmp_path / "evals.jsonl"
    q.write_text("\n".join(json.dumps(x) for x in questions))
    return src, q


def test_coverage_json_report(tmp_path: Path) -> None:
    src, q = _write(tmp_path, [
        {"id": "a", "question": "How long until refunds are issued?", "expected_sources": ["returns.md"]},
        {"id": "b", "question": "What warranty do tents have?", "expected_sources": ["tents.md"]},
    ])
    out = tmp_path / "coverage.json"
    result = runner.invoke(app, ["coverage", str(src), "--questions", str(q), "--k", "1",
                                 "--format", "json", "--output", str(out)])
    assert result.exit_code == 0, result.output

    data = json.loads(out.read_text())
    assert data["mode"] == "coverage"
    assert data["retriever"] == "bm25"
    assert data["k"] == 1
    assert data["question_count"] == 2
    assert data["document_count"] == 3
    assert data["zero_coverage"] == ["cafeteria.md"]
    assert data["expected_recall_pct"] == 100.0
    assert [f["check_id"] for f in data["findings"]] == ["coverage.zero_retrieval"]


def test_coverage_fail_on_gate(tmp_path: Path) -> None:
    src, q = _write(tmp_path, [{"question": "cafeteria breakfast", "expected_sources": ["tents.md"]}])
    args = ["coverage", str(src), "-q", str(q), "--k", "1", "--format", "json", "-o", str(tmp_path / "r.json")]
    assert runner.invoke(app, args).exit_code == 0
    assert runner.invoke(app, args + ["--fail-on", "high"]).exit_code == 1  # expected source not retrieved


def test_coverage_terminal_report(tmp_path: Path) -> None:
    src, q = _write(tmp_path, ["refunds issued", "tents warranty"])
    result = runner.invoke(app, ["coverage", str(src), "-q", str(q)])
    assert result.exit_code == 0, result.output
    assert "Never retrieved (1): cafeteria.md" in result.output


def test_coverage_html_escapes_untrusted_content(tmp_path: Path) -> None:
    payload = "<script>alert(1)</script>"
    src = tmp_path / "chunks.jsonl"
    src.write_text(json.dumps({"id": "x", "text": "hello", "source": payload}))
    q = tmp_path / "q.jsonl"
    q.write_text(json.dumps({"question": "unrelated", "expected_sources": [payload + "2"]}))
    out = tmp_path / "r.html"
    result = runner.invoke(app, ["coverage", str(src), "-q", str(q), "--format", "html", "-o", str(out)])
    assert result.exit_code == 0, result.output
    html = out.read_text()
    assert payload not in html
    assert "&lt;script&gt;" in html


def test_coverage_errors(tmp_path: Path) -> None:
    src, q = _write(tmp_path, ["anything"])
    assert runner.invoke(app, ["coverage", str(src), "-q", str(tmp_path / "missing.jsonl")]).exit_code == 3
    assert runner.invoke(app, ["coverage", str(tmp_path / "nope.jsonl"), "-q", str(q)]).exit_code == 3
    assert runner.invoke(app, ["coverage", str(src), "-q", str(q), "--retriever", "vector"]).exit_code == 2
    assert runner.invoke(app, ["coverage", str(src), "-q", str(q), "--retriever", "magic"]).exit_code == 2
    assert runner.invoke(app, ["coverage", str(src), "-q", str(q), "--k", "0"]).exit_code == 2
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert runner.invoke(app, ["coverage", str(src), "-q", str(empty)]).exit_code == 2


def test_coverage_respects_config_ignore_and_fail_on(tmp_path: Path) -> None:
    src, q = _write(tmp_path, ["refunds issued", "tents warranty"])
    cfg = tmp_path / "rc.yaml"
    cfg.write_text("version: 1\nfail_on: medium\nignore:\n  sources:\n    - cafeteria.md\n")
    out = tmp_path / "r.json"
    result = runner.invoke(app, ["coverage", str(src), "-q", str(q), "-c", str(cfg),
                                 "--format", "json", "-o", str(out)])
    assert result.exit_code == 0, result.output  # ignored doc is not flagged, so medium gate passes
    data = json.loads(out.read_text())
    assert data["document_count"] == 2
    assert data["zero_coverage"] == []

    cfg.write_text("version: 1\nfail_on: medium\n")
    result = runner.invoke(app, ["coverage", str(src), "-q", str(q), "-c", str(cfg),
                                 "--format", "json", "-o", str(out)])
    assert result.exit_code == 1  # cafeteria.md never retrieved -> medium finding, gate from config


def test_coverage_missing_config_file(tmp_path: Path) -> None:
    src, q = _write(tmp_path, ["anything"])
    result = runner.invoke(app, ["coverage", str(src), "-q", str(q), "-c", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 2
