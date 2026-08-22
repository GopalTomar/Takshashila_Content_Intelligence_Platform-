"""The pipeline must refuse when the evidence does not support an answer."""
from rag.pipeline import NO_EVIDENCE, RAGAnswer, answer_question, build_context, extractive_answer
from rag.retriever import RetrievedChunk


class StubRetriever:
    def __init__(self, chunks):
        self._chunks = chunks

    def retrieve(self, query, top_k=None, filters=None, alpha=None):
        return self._chunks


def _chunk(coverage: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id="c1",
        doc_uuid="d1",
        text="The National Geospatial Policy 2022 liberalised access to satellite imagery.",
        score=1.0,
        dense_score=0.3,
        lexical_score=6.0,
        term_coverage=coverage,
        degraded_embeddings=True,
        document={"title": "Geospatial note", "source_type": "website", "url": "https://example.org", "created_at": None},
    )


def test_refusal_when_no_chunk_clears_the_gate():
    result = answer_question("melting point of tungsten", retriever=StubRetriever([_chunk(0.1)]))
    assert result.answer == NO_EVIDENCE
    assert result.grounded is False
    assert result.citations == []


def test_answer_returns_citations_when_evidence_exists():
    result = answer_question("geospatial policy", retriever=StubRetriever([_chunk(0.9)]))
    assert result.grounded is True
    assert result.citations and result.citations[0]["marker"] == "S1"


def test_context_blocks_are_numbered_and_carry_provenance():
    context = build_context([_chunk(0.9)])
    assert context.startswith("[S1]")
    assert "source=website" in context and "url=https://example.org" in context


def test_extractive_fallback_quotes_rather_than_synthesises():
    text = extractive_answer("geospatial", [_chunk(0.9)])
    assert "[S1]" in text
    assert "without synthesis" in text
