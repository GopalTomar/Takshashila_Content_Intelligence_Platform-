"""Database helpers, embeddings, vector store and the evidence gate."""
import numpy as np
import pytest

from database import db
from embeddings.embedder import HashingEmbedder
from rag.retriever import RetrievedChunk, term_coverage
from vector_db.faiss_store import VectorStore


@pytest.fixture()
def temp_db(tmp_path):
    path = tmp_path / "test.sqlite3"
    connection = db.init_db(path)
    yield connection
    connection.close()


def test_schema_and_upsert(temp_db):
    db.upsert(
        "documents",
        {"uuid": "d1", "source_type": "website", "title": "First", "body": "Body"},
        conflict_key="uuid",
        conn=temp_db,
    )
    db.upsert(
        "documents",
        {"uuid": "d1", "source_type": "website", "title": "Updated", "body": "Body"},
        conflict_key="uuid",
        conn=temp_db,
    )
    rows = db.query("SELECT title FROM documents", conn=temp_db)
    assert len(rows) == 1 and rows[0]["title"] == "Updated"


def test_json_helpers():
    assert db.loads(db.dumps(["a", "b"])) == ["a", "b"]
    assert db.loads(None, []) == []
    assert db.loads("not json", ["fallback"]) == ["fallback"]


def test_hashing_embedder_is_deterministic_and_normalised():
    embedder = HashingEmbedder(dim=128)
    first = embedder.encode(["geospatial policy in India"])
    second = embedder.encode(["geospatial policy in India"])
    assert np.allclose(first, second)
    assert pytest.approx(float(np.linalg.norm(first[0])), rel=1e-5) == 1.0


def test_vector_store_round_trip(tmp_path):
    embedder = HashingEmbedder(dim=64)
    vectors = embedder.encode(["semiconductor fabs", "monsoon rainfall", "chip fabrication policy"])
    store = VectorStore("unit", directory=tmp_path)
    store.rebuild(["a", "b", "c"], vectors, embedder.name)
    results = store.search(embedder.encode_one("chip fabrication"), top_k=3)
    assert results[0][0] in {"a", "c"}
    reloaded = VectorStore("unit", directory=tmp_path)
    assert reloaded.size == 3


def test_term_coverage_and_evidence_gate():
    assert term_coverage("geospatial courses", "The geospatial course begins on Monday") == 1.0
    assert term_coverage("melting point tungsten", "A point about policy") < 0.4

    weak = RetrievedChunk(
        chunk_id="c1", doc_uuid="d1", text="", score=1.0, dense_score=0.26,
        lexical_score=1.0, term_coverage=0.1, degraded_embeddings=True,
    )
    assert not weak.passes_evidence_gate()

    strong = RetrievedChunk(
        chunk_id="c2", doc_uuid="d1", text="", score=0.4, dense_score=0.1,
        lexical_score=8.0, term_coverage=0.75, degraded_embeddings=True,
    )
    assert strong.passes_evidence_gate()
