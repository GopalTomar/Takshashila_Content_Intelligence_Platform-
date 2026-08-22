"""Knowledge-base construction: documents → chunks → embeddings → vector index.

Also exports the knowledge base to Markdown, JSON and (when pandas/pyarrow are present)
Parquet, so it can be inspected or reused outside this application.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from config.settings import settings
from database import db
from embeddings.embedder import get_embedder
from knowledge_base.chunker import chunk_document
from utils.dates import now_local
from utils.logging_utils import get_logger
from utils.text import content_hash
from vector_db.faiss_store import VectorStore

log = get_logger(__name__)
STORE_NAME = "kb"


def rebuild_chunks(source_types: Optional[List[str]] = None) -> Dict[str, int]:
    """Re-chunk documents. Existing chunks for the affected documents are replaced."""
    db.init_db()
    if source_types:
        placeholders = ",".join("?" for _ in source_types)
        rows = db.query(f"SELECT * FROM documents WHERE source_type IN ({placeholders})", source_types)
    else:
        rows = db.query("SELECT * FROM documents")

    written = 0
    for row in rows:
        document = dict(row)
        db.execute("DELETE FROM chunks WHERE doc_uuid = ?", (document["uuid"],))
        chunks = chunk_document(document)
        payload = []
        for chunk in chunks:
            chunk_id = f"{document['uuid']}#{chunk.index:04d}"
            payload.append(
                (
                    chunk_id,
                    document["uuid"],
                    chunk.index,
                    chunk.text,
                    chunk.char_count,
                    chunk.heading,
                    db.dumps(chunk.metadata),
                    now_local().isoformat(),
                )
            )
        db.executemany(
            "INSERT OR REPLACE INTO chunks(chunk_id, doc_uuid, chunk_index, text, char_count, heading, metadata, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            payload,
        )
        written += len(payload)

    log.info("Chunking complete: %s documents, %s chunks", len(rows), written)
    return {"documents": len(rows), "chunks": written}


def build_embeddings(provider: Optional[str] = None, force: bool = False) -> Dict[str, Any]:
    """Embed every chunk and rebuild the vector index."""
    db.init_db()
    embedder = get_embedder(provider)
    chunks = db.query("SELECT chunk_id, text FROM chunks ORDER BY chunk_id")
    if not chunks:
        return {"status": "empty", "vectors": 0, "model": embedder.name}

    store = VectorStore(STORE_NAME)
    if not force and store.size == len(chunks) and store.model == embedder.name:
        return {"status": "up_to_date", "vectors": store.size, "model": embedder.name, "backend": store.backend}

    ids = [row["chunk_id"] for row in chunks]
    texts = [row["text"] for row in chunks]
    vectors: List[np.ndarray] = []
    batch = max(1, settings.embedding_batch_size)
    for start in range(0, len(texts), batch):
        vectors.append(embedder.encode(texts[start : start + batch]))
    matrix = np.vstack(vectors).astype("float32")

    store.rebuild(ids, matrix, embedder.name)
    db.execute("DELETE FROM embeddings")
    db.executemany(
        "INSERT OR REPLACE INTO embeddings(chunk_id, vector_row, model, dim, created_at) VALUES (?,?,?,?,?)",
        [(chunk_id, row, embedder.name, matrix.shape[1], now_local().isoformat()) for row, chunk_id in enumerate(ids)],
    )
    db.set_state("embedding_model", embedder.name)
    db.set_state("embedding_degraded", bool(getattr(embedder, "degraded", False)))
    db.set_state("last_embedding_build", now_local().isoformat())
    db.record_job("build_embeddings", "success", f"{len(ids)} vectors with {embedder.name}")

    return {
        "status": "ok",
        "vectors": len(ids),
        "model": embedder.name,
        "dim": int(matrix.shape[1]),
        "backend": store.backend,
        "degraded": bool(getattr(embedder, "degraded", False)),
    }


def upsert_document(document: Dict[str, Any]) -> str:
    """Insert or update one knowledge-base document and return its uuid."""
    document = dict(document)
    document.setdefault("ingested_at", now_local().isoformat())
    document.setdefault("content_hash", content_hash(str(document.get("body") or "")))
    for key in ("themes", "keywords", "entities", "metadata"):
        value = document.get(key)
        if isinstance(value, (list, dict)):
            document[key] = db.dumps(value)
    db.upsert("documents", document, conflict_key="uuid")
    return str(document["uuid"])


def export_knowledge_base(directory: Optional[Path] = None) -> Dict[str, str]:
    """Write the knowledge base to Markdown, JSON and Parquet for portability."""
    target = Path(directory or settings.kb_dir)
    target.mkdir(parents=True, exist_ok=True)
    rows = db.rows_to_dicts(db.query("SELECT * FROM documents ORDER BY source_type, created_at"))

    json_path = target / "documents.json"
    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    markdown_path = target / "documents.md"
    lines: List[str] = ["# Takshashila Knowledge Base", ""]
    current_source = None
    for row in rows:
        if row["source_type"] != current_source:
            current_source = row["source_type"]
            lines.append(f"\n## Source: {current_source}\n")
        lines.append(f"### {row['title'] or '(untitled)'}")
        lines.append(f"- **UUID:** {row['uuid']}")
        if row.get("url"):
            lines.append(f"- **URL:** {row['url']}")
        if row.get("author"):
            lines.append(f"- **Author:** {row['author']}")
        if row.get("created_at"):
            lines.append(f"- **Created:** {row['created_at']}")
        if row.get("themes"):
            lines.append(f"- **Themes:** {', '.join(db.loads(row['themes'], []))}")
        if row.get("summary"):
            lines.append(f"\n{row['summary']}\n")
    markdown_path.write_text("\n".join(lines), encoding="utf-8")

    outputs = {"json": str(json_path), "markdown": str(markdown_path)}

    try:
        import pandas as pd

        frame = pd.DataFrame(rows)
        parquet_path = target / "documents.parquet"
        frame.to_parquet(parquet_path, index=False)
        outputs["parquet"] = str(parquet_path)
    except Exception as exc:  # pragma: no cover - pyarrow optional
        log.info("Parquet export skipped (%s)", exc)

    db.set_state("last_kb_export", now_local().isoformat())
    return outputs


def kb_status() -> Dict[str, Any]:
    store = VectorStore(STORE_NAME)
    return {
        "documents": int(db.scalar("SELECT COUNT(*) FROM documents")),
        "chunks": int(db.scalar("SELECT COUNT(*) FROM chunks")),
        "vectors": store.size,
        "vector_backend": store.backend,
        "embedding_model": store.model or db.get_state("embedding_model", ""),
        "degraded_embeddings": bool(db.get_state("embedding_degraded", False)),
        "last_build": db.get_state("last_embedding_build", None),
        "by_source": {
            row["source_type"]: row["n"]
            for row in db.query("SELECT source_type, COUNT(*) AS n FROM documents GROUP BY source_type")
        },
    }


def rebuild_all(provider: Optional[str] = None) -> Dict[str, Any]:
    chunk_result = rebuild_chunks()
    embed_result = build_embeddings(provider=provider, force=True)
    export_result = export_knowledge_base()
    return {"chunks": chunk_result, "embeddings": embed_result, "exports": export_result}


if __name__ == "__main__":  # pragma: no cover
    print(rebuild_all())
