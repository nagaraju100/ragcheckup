"""Metadata key normalization for ragcheckup."""

from __future__ import annotations

from datetime import datetime
from typing import Any

# Default key-mapping lists, in lookup priority order.
# Users can extend these via config.

DEFAULT_KEY_MAPPINGS: dict[str, list[str]] = {
    "id": ["id", "chunk_id", "doc_id", "_id", "node_id"],
    "source": ["source", "file_path", "file_name", "url", "document_id", "doc_id"],
    "title": [
        "title", "heading", "section", "header",
        "heading_path", "document_title", "h1", "h2", "h3",
    ],
    "position": ["position", "chunk_index", "seq_num"],
    "updated": [
        "updated", "updated_at", "last_modified", "modified", "date",
        "version_date", "effective_date",
    ],
    "version": ["version", "revision"],
}


def build_key_mappings(extra: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    """Merge user-configured metadata keys (``metadata_keys`` in the config)
    with the defaults.

    User keys for a canonical field are tried first, then the defaults.
    A single string is accepted in place of a list.
    """
    mappings = {canonical: list(keys) for canonical, keys in DEFAULT_KEY_MAPPINGS.items()}
    for canonical, keys in (extra or {}).items():
        if isinstance(keys, str):
            keys = [keys]
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            raise ValueError(
                f"metadata_keys.{canonical} must be a list of key names, got {keys!r}"
            )
        merged = list(keys) + [k for k in mappings.get(canonical, []) if k not in keys]
        mappings[canonical] = merged
    return mappings


def normalize_metadata(
    raw: dict[str, Any],
    key_mappings: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Map known metadata keys to ragcheckup's canonical names.

    Parameters
    ----------
    raw :
        The raw metadata dict from a connector (Chroma, JSONL, etc.).
    key_mappings :
        Canonical name -> candidate keys, in priority order. Defaults to
        :data:`DEFAULT_KEY_MAPPINGS`; see :func:`build_key_mappings`.

    Returns
    -------
    dict
        A dict with canonical keys: ``id``, ``source``, ``title``,
        ``position``, ``updated``, ``version``.  Unknown keys are left
        untouched under ``_raw`` so users can still access them.
    """

    mappings = key_mappings or DEFAULT_KEY_MAPPINGS
    result: dict[str, Any] = {}

    for canonical, keys in mappings.items():
        for key in keys:
            if key in raw:
                value = raw[key]
                # Parse dates if they look like ISO strings
                if canonical == "updated" and isinstance(value, str):
                    value = _parse_date(value) or value
                result[canonical] = value
                break

    # Always preserve a raw copy for debugging
    result["_raw"] = {k: v for k, v in raw.items() if k not in mappings}

    return result


def _parse_date(value: str) -> datetime | None:
    """Try to parse an ISO-date string; return None on failure."""
    for fmt in (
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%m/%d/%Y",
        "%b %d, %Y",
    ):
        try:
            return datetime.strptime(value.strip(), fmt)
        except (ValueError, AttributeError):
            continue
    return None
