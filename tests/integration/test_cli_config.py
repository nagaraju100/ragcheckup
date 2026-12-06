"""CLI tests: --checks, --skip and ragcheckup.yaml settings reach the scan engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from ragcheckup.cli import app

DUP_TEXT = "Returns are accepted within thirty days of purchase with the original receipt."
DANGLING_TEXT = "It must be signed by a manager before the refund is issued to the customer."

# Chunks chosen so that hygiene.exact_duplicate and context.dangling_reference
# both fire on a default scan.
BASE_ROWS: list[dict[str, Any]] = [
    {"id": "dup-1", "text": DUP_TEXT, "metadata": {"source": "returns.md", "title": "Returns"}},
    {"id": "dup-2", "text": DUP_TEXT, "metadata": {"source": "returns-copy.md", "title": "Returns"}},
    {"id": "dangle-1", "text": DANGLING_TEXT, "metadata": {"source": "refunds.md"}},
]


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run in an empty dir so the repo's own ragcheckup.yaml is not auto-loaded."""
    monkeypatch.chdir(tmp_path)


def _write_chunks(tmp_path: Path, rows: list[dict[str, Any]]) -> Path:
    path = tmp_path / "chunks.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return path


def _scan(tmp_path: Path, rows: list[dict[str, Any]], *args: str,
          config: str | None = None, expect_exit: int = 0) -> dict[str, Any]:
    src = _write_chunks(tmp_path, rows)
    out = tmp_path / "report.json"
    argv = ["scan", str(src), "--format", "json", "--output", str(out), *args]
    if config is not None:
        cfg = tmp_path / "custom.yaml"
        cfg.write_text(config, encoding="utf-8")
        argv += ["--config", str(cfg)]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == expect_exit, result.output
    report: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    return report


def _ran(report: dict[str, Any]) -> set[str]:
    return {r["check_id"] for r in report["results"]}


def _findings(report: dict[str, Any], check_id: str) -> list[dict[str, Any]]:
    return [f for r in report["results"] if r["check_id"] == check_id for f in r["findings"]]


def _flagged_ids(report: dict[str, Any]) -> set[str]:
    return {cid for r in report["results"] for f in r["findings"] for cid in f["chunk_ids"]}


# ---------------------------------------------------------------------------
# Baseline: the fixture triggers what the other tests turn off
# ---------------------------------------------------------------------------

def test_default_scan_runs_every_check(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS)
    assert "hygiene.exact_duplicate" in _ran(report)
    assert _findings(report, "hygiene.exact_duplicate")
    assert _findings(report, "context.dangling_reference")[0]["severity"] == "medium"


# ---------------------------------------------------------------------------
# --checks / --skip
# ---------------------------------------------------------------------------

def test_skip_removes_check(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--skip", "hygiene.exact_duplicate")
    assert "hygiene.exact_duplicate" not in _ran(report)
    assert "context.dangling_reference" in _ran(report)


def test_skip_accepts_comma_separated_list(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--skip", "hygiene.exact_duplicate, context.dangling_reference")
    assert not _ran(report) & {"hygiene.exact_duplicate", "context.dangling_reference"}
    assert "table.flattened_numeric" in _ran(report)


def test_checks_runs_only_listed(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--checks", "hygiene.exact_duplicate,context.dangling_reference")
    assert _ran(report) == {"hygiene.exact_duplicate", "context.dangling_reference"}


def test_skip_wins_over_checks(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--checks", "hygiene.exact_duplicate,context.dangling_reference",
                   "--skip", "hygiene.exact_duplicate")
    assert _ran(report) == {"context.dangling_reference"}


@pytest.mark.parametrize("flag", ["--skip", "--checks"])
def test_unknown_check_id_is_an_error(tmp_path: Path, flag: str) -> None:
    src = _write_chunks(tmp_path, BASE_ROWS)
    result = CliRunner().invoke(app, ["scan", str(src), flag, "hygiene.exact_duplicat"])
    assert result.exit_code == 2
    assert "Unknown check ID" in result.output
    assert "hygiene.exact_duplicat" in result.output


def test_skipped_findings_do_not_trip_fail_on(tmp_path: Path) -> None:
    rows = BASE_ROWS[:2]  # only the duplicate pair
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate", "--fail-on", "medium", expect_exit=1)
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate,context.dangling_reference",
          "--skip", "hygiene.exact_duplicate", "--fail-on", "medium")


# ---------------------------------------------------------------------------
# ragcheckup.yaml: disable
# ---------------------------------------------------------------------------

def test_config_disable(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, config="disable:\n  - hygiene.exact_duplicate\n")
    assert "hygiene.exact_duplicate" not in _ran(report)
    assert "context.dangling_reference" in _ran(report)


def test_config_disable_combines_with_skip(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--skip", "context.dangling_reference",
                   config="disable:\n  - hygiene.exact_duplicate\n")
    assert not _ran(report) & {"hygiene.exact_duplicate", "context.dangling_reference"}


def test_explicit_checks_overrides_config_disable(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, "--checks", "hygiene.exact_duplicate",
                   config="disable:\n  - hygiene.exact_duplicate\n")
    assert _ran(report) == {"hygiene.exact_duplicate"}


def test_config_auto_loaded_from_cwd(tmp_path: Path) -> None:
    (tmp_path / "ragcheckup.yaml").write_text("disable: [hygiene.exact_duplicate]\n", encoding="utf-8")
    report = _scan(tmp_path, BASE_ROWS)
    assert "hygiene.exact_duplicate" not in _ran(report)


def test_config_unknown_disable_id_is_an_error(tmp_path: Path) -> None:
    src = _write_chunks(tmp_path, BASE_ROWS)
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("disable: [no.such_check]\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["scan", str(src), "--config", str(cfg)])
    assert result.exit_code == 2
    assert "no.such_check" in result.output


def test_missing_config_file_is_an_error(tmp_path: Path) -> None:
    src = _write_chunks(tmp_path, BASE_ROWS)
    result = CliRunner().invoke(app, ["scan", str(src), "--config", str(tmp_path / "nope.yaml")])
    assert result.exit_code == 2
    assert "Config file not found" in result.output


# ---------------------------------------------------------------------------
# ragcheckup.yaml: ignore
# ---------------------------------------------------------------------------

def test_config_ignore_chunk_ids(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, config="ignore:\n  chunk_ids: [dangle-1]\n")
    assert report["chunk_count"] == 2
    assert "dangle-1" not in _flagged_ids(report)
    assert not _findings(report, "context.dangling_reference")


def test_config_ignore_sources_glob(tmp_path: Path) -> None:
    rows = BASE_ROWS + [
        {"id": "legacy-1", "text": DANGLING_TEXT, "metadata": {"source": "legacy/old-refunds.md"}},
    ]
    report = _scan(tmp_path, rows, config='ignore:\n  sources: ["legacy/*"]\n')
    assert report["chunk_count"] == 3
    assert "legacy-1" not in _flagged_ids(report)
    assert "dangle-1" in _flagged_ids(report)


# ---------------------------------------------------------------------------
# ragcheckup.yaml: per-check overrides
# ---------------------------------------------------------------------------

def test_config_severity_override(tmp_path: Path) -> None:
    report = _scan(tmp_path, BASE_ROWS, config="checks:\n  context.dangling_reference:\n    severity: low\n")
    findings = _findings(report, "context.dangling_reference")
    assert findings and all(f["severity"] == "low" for f in findings)
    # Other checks keep their defaults
    assert all(f["severity"] == "medium" for f in _findings(report, "hygiene.exact_duplicate"))


def test_severity_override_affects_fail_on(tmp_path: Path) -> None:
    rows = BASE_ROWS[:2]
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate", "--fail-on", "medium",
          config="checks:\n  hygiene.exact_duplicate:\n    severity: low\n")
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate", "--fail-on", "high", expect_exit=1,
          config="checks:\n  hygiene.exact_duplicate:\n    severity: high\n")


def test_config_invalid_severity_is_an_error(tmp_path: Path) -> None:
    src = _write_chunks(tmp_path, BASE_ROWS)
    cfg = tmp_path / "bad.yaml"
    cfg.write_text("checks:\n  hygiene.exact_duplicate:\n    severity: critical\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["scan", str(src), "--config", str(cfg)])
    assert result.exit_code == 2
    assert "critical" in result.output


def test_config_numeric_ratio_override(tmp_path: Path) -> None:
    # Numeric ratio ~0.43 with few labels: flagged at the default 0.4 threshold
    text = " ".join(str(100 + i) for i in range(20)) + " " + " ".join(["alpha"] * 10)
    rows = [{"id": "num-1", "text": text, "metadata": {"source": "t.md", "title": "T"}}]
    default = _scan(tmp_path, rows, "--checks", "table.flattened_numeric")
    stricter = _scan(tmp_path, rows, "--checks", "table.flattened_numeric",
                     config="checks:\n  table.flattened_numeric:\n    numeric_ratio: 0.9\n")
    assert _findings(default, "table.flattened_numeric")
    assert not _findings(stricter, "table.flattened_numeric")


def test_config_fail_on_used_when_flag_absent(tmp_path: Path) -> None:
    rows = BASE_ROWS[:2]
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate", expect_exit=1, config="fail_on: medium\n")
    # An explicit --fail-on never beats the config
    _scan(tmp_path, rows, "--checks", "hygiene.exact_duplicate", "--fail-on", "never",
          config="fail_on: medium\n")


# ---------------------------------------------------------------------------
# ragcheckup.yaml: metadata_keys
# ---------------------------------------------------------------------------

def test_config_metadata_keys_title(tmp_path: Path) -> None:
    rows = [{"id": "c1", "text": "returns are accepted within thirty days of purchase",
             "metadata": {"source": "r.md", "doc_name": "Returns policy"}}]
    without = _scan(tmp_path, rows, "--checks", "context.missing_heading")
    with_keys = _scan(tmp_path, rows, "--checks", "context.missing_heading",
                      config="metadata_keys:\n  title: [doc_name]\n")
    assert _findings(without, "context.missing_heading")
    assert not _findings(with_keys, "context.missing_heading")


def test_config_metadata_keys_source(tmp_path: Path) -> None:
    rows = [{"id": "c1", "text": "Returns policy\n\nreturns are accepted within thirty days.",
             "metadata": {"origin_path": "docs/returns.md", "title": "Returns"}}]
    without = _scan(tmp_path, rows, "--checks", "hygiene.missing_id_or_source")
    with_keys = _scan(tmp_path, rows, "--checks", "hygiene.missing_id_or_source",
                      config="metadata_keys:\n  source: [origin_path]\n")
    assert _findings(without, "hygiene.missing_id_or_source")
    assert not _findings(with_keys, "hygiene.missing_id_or_source")


def test_config_metadata_keys_updated(tmp_path: Path) -> None:
    rows = [
        {"id": "v1", "text": "Leave policy\n\nEmployees get 20 days.",
         "metadata": {"source": "leave.md", "title": "Leave policy", "published": "2023-01-01"}},
        {"id": "v2", "text": "Leave policy\n\nEmployees get 25 days.",
         "metadata": {"source": "leave.md", "title": "Leave policy", "published": "2025-01-01"}},
    ]
    without = _scan(tmp_path, rows, "--checks", "version.same_title_multiple_dates")
    with_keys = _scan(tmp_path, rows, "--checks", "version.same_title_multiple_dates",
                      config="metadata_keys:\n  updated: [published]\n")
    assert not _findings(without, "version.same_title_multiple_dates")
    assert _findings(with_keys, "version.same_title_multiple_dates")


def test_example_config_in_repo_is_valid(tmp_path: Path) -> None:
    """The ragcheckup.yaml shipped at the repo root must load and scan cleanly."""
    repo_cfg = Path(__file__).resolve().parents[2] / "ragcheckup.yaml"
    src = _write_chunks(tmp_path, BASE_ROWS)
    result = CliRunner().invoke(app, ["scan", str(src), "--config", str(repo_cfg)])
    assert result.exit_code == 0, result.output
