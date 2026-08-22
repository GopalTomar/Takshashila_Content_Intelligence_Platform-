"""Chunking behaviour."""
from knowledge_base.chunker import chunk_document, chunk_text


def test_chunks_respect_the_maximum():
    body = "\n\n".join(f"Paragraph {index} about geospatial policy in India. " * 12 for index in range(12))
    chunks = chunk_text(body, target_chars=600, max_chars=900, overlap_chars=50)
    assert chunks
    assert all(chunk.char_count <= 900 for chunk in chunks)
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))


def test_headings_are_carried_onto_chunks():
    body = "# Policy background\n\nThe 2022 policy liberalised access.\n\n# Capacity\n\nProcurement is the constraint."
    chunks = chunk_text(body, target_chars=50, max_chars=120)
    headings = {chunk.heading for chunk in chunks}
    assert "Policy background" in headings


def test_short_document_yields_one_chunk_with_metadata():
    chunks = chunk_document({"title": "Geospatial note", "body": "A short body.", "source_type": "website", "url": "u"})
    assert len(chunks) == 1
    assert chunks[0].metadata["title"] == "Geospatial note"
    assert chunks[0].text.startswith("Geospatial note")
