"""Tests for the Chroma connector against a real local persistent collection."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest

from ragcheckup.connectors.base import parse_uri

chromadb = pytest.importorskip("chromadb", reason="needs the chroma extra")

from ragcheckup.connectors.chroma import ChromaConnector, _http_client_args  # noqa: E402
from ragcheckup.engine import Engine  # noqa: E402


def _make_collection(persist_dir: Path, name: str = "docs", n: int = 3) -> None:
    client = chromadb.PersistentClient(path=str(persist_dir))
    col = client.create_collection(name)
    # Explicit embeddings so no embedding model is downloaded.
    col.add(
        ids=[f"c{i}" for i in range(n)],
        documents=[f"Chunk number {i} about returns." for i in range(n)],
        metadatas=[{"source": f"doc{i % 2}.md", "position": i, "title": f"Doc {i % 2}"} for i in range(n)],
        embeddings=[[float(i), 1.0, 0.5] for i in range(n)],
    )


def test_load_reads_documents_metadata_and_vectors(tmp_path: Path) -> None:
    _make_collection(tmp_path)
    chunk_set = ChromaConnector(persist_dir=str(tmp_path), collection_name="docs").load()

    chunks = sorted(chunk_set.chunks, key=lambda c: c.id)
    assert [c.id for c in chunks] == ["c0", "c1", "c2"]
    assert chunks[1].text == "Chunk number 1 about returns."
    assert chunks[1].source == "doc1.md"
    assert chunks[1].position == 1
    assert chunks[1].title == "Doc 1"
    # Chroma returns embeddings as a numpy array; they must come back as plain floats.
    assert chunks[2].vector == pytest.approx([2.0, 1.0, 0.5])
    assert all(isinstance(x, float) for x in chunks[2].vector or [])
    assert chunk_set.origin == "chroma://docs"


def test_load_pages_through_large_collections(tmp_path: Path) -> None:
    _make_collection(tmp_path, n=5)
    connector = ChromaConnector(persist_dir=str(tmp_path), collection_name="docs")
    connector.page_size = 2  # 3 pages: 2 + 2 + 1
    chunk_set = connector.load()
    assert sorted(c.id for c in chunk_set.chunks) == ["c0", "c1", "c2", "c3", "c4"]


def test_load_handles_missing_documents_and_metadata(tmp_path: Path) -> None:
    client = chromadb.PersistentClient(path=str(tmp_path))
    col = client.create_collection("bare")
    col.add(ids=["x"], embeddings=[[0.1, 0.2, 0.3]])
    chunk = ChromaConnector(persist_dir=str(tmp_path), collection_name="bare").load().chunks[0]
    assert chunk.id == "x"
    assert chunk.text == ""
    assert chunk.source is None


def test_native_retriever_and_stored_embedder(tmp_path: Path) -> None:
    _make_collection(tmp_path)
    connector = ChromaConnector(persist_dir=str(tmp_path), collection_name="docs")
    assert connector.native_retriever() is None
    assert connector.stored_embedder() is None
    connector.load()
    assert connector.native_retriever() is not None
    assert connector.native_retriever().name == "docs"


def test_engine_scans_chroma_uri_absolute_path(tmp_path: Path) -> None:
    persist = tmp_path / "chroma_db"
    _make_collection(persist)
    uri = f"chroma://{persist}/docs"  # chroma:///abs/path/docs
    assert uri.startswith("chroma:///")
    report = Engine(source=uri).run()
    assert report.chunk_count == 3


def test_engine_scans_chroma_uri_relative_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _make_collection(tmp_path / "nested" / "db")
    monkeypatch.chdir(tmp_path)
    report = Engine(source="chroma://nested/db/docs").run()
    assert report.chunk_count == 3


def test_cli_coverage_on_chroma(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from ragcheckup.cli import app

    _make_collection(tmp_path / "db")
    q = tmp_path / "q.jsonl"
    q.write_text(json.dumps({"question": "returns chunk number 1", "expected_sources": ["doc1.md"]}))
    out = tmp_path / "cov.json"
    result = CliRunner().invoke(app, ["coverage", f"chroma://{tmp_path}/db/docs", "-q", str(q),
                                      "--format", "json", "-o", str(out)])
    assert result.exit_code == 0, result.output
    data = json.loads(out.read_text())
    assert data["document_count"] == 2
    assert data["expected_recall_pct"] == 100.0


def test_parse_uri_chroma_keeps_full_path() -> None:
    assert parse_uri("chroma:///data/chroma_db/docs") == ("chroma", "/data/chroma_db/docs", {})
    assert parse_uri("chroma://db/docs") == ("chroma", "db/docs", {})
    assert parse_uri("chroma+http://localhost:8000/docs") == ("chroma+http", "docs", {})


@pytest.mark.parametrize(
    "url, expected",
    [
        ("chroma+http://localhost:8000/docs", {"host": "localhost", "port": 8000, "ssl": False}),
        ("chroma+http://chroma.internal/docs", {"host": "chroma.internal", "port": 8000, "ssl": False}),
        ("https://chroma.example.com/docs", {"host": "chroma.example.com", "port": 443, "ssl": True}),
    ],
)
def test_http_client_args(url: str, expected: dict[str, object]) -> None:
    assert _http_client_args(url) == expected


def test_http_connector_uses_host_and_port() -> None:
    fake_client = mock.MagicMock()
    fake_client.get_collection.return_value.get.return_value = {"ids": []}
    with mock.patch.object(chromadb, "HttpClient", return_value=fake_client) as http:
        chunk_set = ChromaConnector(collection_name="docs", http_url="chroma+http://localhost:9000/docs").load()
    http.assert_called_once_with(host="localhost", port=9000, ssl=False)
    fake_client.get_collection.assert_called_once_with("docs")
    assert chunk_set.chunks == []
