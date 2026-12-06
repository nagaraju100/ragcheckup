"""Chroma vector database connector (read-only)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ragcheckup.connectors.base import Connector
from ragcheckup.models import Chunk, ChunkSet
from ragcheckup.normalize import normalize_metadata


def _as_list(value: Any) -> list[Any]:
    """Turn a Chroma result field (list, numpy array or None) into a list."""
    if value is None:
        return []
    return list(value)


def _http_client_args(url: str) -> dict[str, Any]:
    """``chroma+http://host:port/collection`` -> HttpClient keyword arguments.

    An ``https://`` URL turns on SSL.
    """
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    ssl = parts.scheme.endswith("https")
    return {
        "host": parts.hostname or "localhost",
        "port": parts.port or (443 if ssl else 8000),
        "ssl": ssl,
    }


class ChromaConnector(Connector):
    """Read-only connector for a Chroma persistent or HTTP collection.

    Supports URIs like:
    - ``chroma:///path/to/persist/dir/collection_name`` (local)
    - ``chroma+http://host:port/collection_name`` (HTTP)
    """

    page_size = 1000

    def __init__(self, persist_dir: str | None = None, collection_name: str | None = None,
                 http_url: str | None = None,
                 key_mappings: dict[str, list[str]] | None = None) -> None:
        self.key_mappings = key_mappings
        self.persist_dir = persist_dir
        self.collection_name = collection_name
        self.http_url = http_url
        self._client: Any = None
        self._collection: Any = None

    def load(self) -> ChunkSet:
        import chromadb

        if self.http_url:
            self._client = chromadb.HttpClient(**_http_client_args(self.http_url))
        elif self.persist_dir:
            self._client = chromadb.PersistentClient(path=self.persist_dir)
        else:
            self._client = chromadb.PersistentClient()

        self._collection = self._client.get_collection(self.collection_name)

        chunks: list[Chunk] = []
        offset = 0
        limit = self.page_size

        while True:
            result = self._collection.get(
                offset=offset,
                limit=limit,
                include=["documents", "metadatas", "embeddings"],
            )

            ids = result.get("ids", [])
            if not ids:
                break

            # Chroma >= 0.5 returns embeddings as a numpy array, which cannot be
            # used in a boolean context ("x or []" raises), so test for None.
            docs = _as_list(result.get("documents"))
            metadatas = _as_list(result.get("metadatas"))
            embeddings = _as_list(result.get("embeddings"))

            for i, chunk_id in enumerate(ids):
                metadata = (metadatas[i] if i < len(metadatas) else None) or {}
                normalized = normalize_metadata(metadata, self.key_mappings)
                text = (docs[i] if i < len(docs) else None) or ""

                vector = None
                if i < len(embeddings) and embeddings[i] is not None:
                    vector = [float(x) for x in embeddings[i]]

                chunk = Chunk(
                    id=str(chunk_id),
                    text=text,
                    metadata=normalized,
                    source=normalized.get("source"),
                    title=normalized.get("title"),
                    position=normalized.get("position"),
                    vector=vector,
                )
                chunks.append(chunk)

            offset += len(ids)
            if len(ids) < limit:
                break

        return ChunkSet(
            chunks=chunks,
            origin=f"chroma://{self.collection_name}",
        )

    def native_retriever(self) -> Any | None:
        """Return the Chroma collection for native vector queries."""
        return self._collection

    def stored_embedder(self) -> Any | None:
        """Attempt to discover the stored embedding function.

        Newer Chroma versions persist the embedding function config on
        the collection.  We return it if discoverable.
        """
        if self._collection is None:
            return None
        try:
            return self._collection.metadata.get("embedding_function")
        except Exception:
            return None
