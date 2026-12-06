"""Configuration file support for ragcheckup.

Loads a ``ragcheckup.yaml`` (or ``--config PATH``) and merges it with
CLI defaults.

Example ``ragcheckup.yaml``::

    version: 1
    fail_on: high
    metadata_keys:
      title: [title, heading, section]
      updated: [updated_at, effective_date]
    checks:
      context.dangling_reference:
        severity: low
      table.flattened_numeric:
        numeric_ratio: 0.45
      exact.vector_miss_rate:
        k: 5
        sample: 300
    disable:
      - context.size_outlier
    ignore:
      chunk_ids: [faq-001]
      sources: ["legacy/*"]
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG_PATH = "ragcheckup.yaml"


class Config:
    """Parsed configuration from a YAML file."""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = data or {}

    @property
    def version(self) -> int:
        return int(self.data.get("version", 1))

    @property
    def fail_on(self) -> str:
        return str(self.data.get("fail_on", "never"))

    @property
    def metadata_keys(self) -> dict[str, list[str]]:
        keys: dict[str, list[str]] = self.data.get("metadata_keys", {})
        return keys

    @property
    def checks(self) -> dict[str, dict[str, Any]]:
        """Per-check overrides: {check_id: {severity, numeric_ratio, ...}}.

        Overrides may sit under ``checks:`` or, for backwards compatibility
        with older example files, as a top-level key named after the check
        (e.g. ``exact.vector_miss_rate: {k: 5}``).  Entries under
        ``checks:`` win when both are present.
        """
        merged: dict[str, dict[str, Any]] = {}
        for key, value in self.data.items():
            if "." in str(key) and isinstance(value, dict):
                merged[str(key)] = dict(value)
        nested = self.data.get("checks") or {}
        if not isinstance(nested, dict):
            raise ValueError("'checks' in the config must be a mapping of check ID to settings")
        for key, value in nested.items():
            if not isinstance(value, dict):
                raise ValueError(f"checks.{key} in the config must be a mapping, got {value!r}")
            merged.setdefault(str(key), {}).update(value)
        return merged

    @property
    def disable(self) -> list[str]:
        """Checks to disable (by ID)."""
        value = self.data.get("disable") or []
        if isinstance(value, str):
            value = [value]
        return [str(v) for v in value]

    @property
    def ignore(self) -> dict[str, list[str]]:
        """Chunk IDs or sources to ignore."""
        value = self.data.get("ignore") or {}
        ignore: dict[str, list[str]] = value if isinstance(value, dict) else {}
        return ignore

    def is_check_disabled(self, check_id: str) -> bool:
        return check_id in self.disable

    def get_check_overrides(self, check_id: str) -> dict[str, Any]:
        return self.checks.get(check_id, {})

    def should_ignore_chunk(self, chunk_id: str, source: str | None) -> bool:
        ignore_ids = self.ignore.get("chunk_ids") or []
        if chunk_id in ignore_ids:
            return True
        ignore_sources = self.ignore.get("sources") or []
        if source:
            import fnmatch
            for pattern in ignore_sources:
                if fnmatch.fnmatch(source, pattern):
                    return True
        return False


def load_config(path: str | Path | None = None) -> Config:
    """Load configuration from a YAML file.

    If *path* is ``None``, looks for ``ragcheckup.yaml`` in the
    current working directory.  Returns a :class:`Config` with sensible
    defaults when no file is found.
    """
    if path is None:
        candidate = Path(DEFAULT_CONFIG_PATH)
        if not candidate.exists():
            return Config()
        path = candidate

    text = Path(path).read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"Could not parse config file {path}: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a mapping at the top level")
    return Config(data)


def _split_ids(value: str | None) -> list[str] | None:
    if not value:
        return None
    ids = [c.strip() for c in value.split(",") if c.strip()]
    return ids or None


def merge_cli_config(cli_fail_on: str | None, cli_checks: str | None, cli_skip: str | None,
                     config: Config) -> tuple[str, list[str] | None, list[str] | None]:
    """Merge CLI arguments with config file settings.

    Returns ``(fail_on, only_checks, skip_checks)``.  ``fail_on`` from the
    CLI wins over the config's when given.  ``only_checks`` and
    ``skip_checks`` are the parsed ``--checks`` / ``--skip`` lists; the
    config's ``disable`` list is applied by the engine, so that an
    explicit ``--checks`` can re-enable a check the config disables.
    """
    fail_on = cli_fail_on if cli_fail_on is not None else config.fail_on
    return fail_on, _split_ids(cli_checks), _split_ids(cli_skip)
