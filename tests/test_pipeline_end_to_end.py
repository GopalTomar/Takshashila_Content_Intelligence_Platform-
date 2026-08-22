"""Crawl → chunk → embed → retrieve → answer, in one pass.

This is the test that matters most: it proves that material crawled from a site becomes
retrievable evidence, that answers cite the page they came from, and that a question the
site does not answer is refused rather than improvised.
"""
from __future__ import annotations

import pytest

from database import db
from tests.test_crawler_end_to_end import fixture_site, temp_database  # noqa: F401 - pytest fixtures


@pytest.fixture()
def crawled_site(fixture_site, temp_database):  # noqa: F811 - fixture injection
    from crawler.crawler import SiteCrawler
    from knowledge_base.builder import build_embeddings, rebuild_chunks

    SiteCrawler(root=fixture_site, max_pages=100).crawl(mode="full")
    chunks = rebuild_chunks()
    embeddings = build_embeddings(force=True, provider="hashing")
    assert chunks["chunks"] > 0
    assert embeddings["vectors"] > 0
    return fixture_site


def test_crawled_pages_become_retrievable_evidence(crawled_site):
    from rag.retriever import Retriever

    results = Retriever().retrieve("semiconductor export controls and legacy chips", top_k=5)
    assert results, "the crawled blog post should be retrievable"

    top = results[0]
    assert top.passes_evidence_gate()
    assert top.document["source_type"] == "website"
    assert "Nexperia" in (top.document["title"] or "") or "Nexperia" in top.text


def test_an_answer_cites_the_page_it_came_from(crawled_site):
    from rag.pipeline import NO_EVIDENCE, answer_question

    result = answer_question("What does the Biological Weapons Convention lack?")
    assert result.answer != NO_EVIDENCE
    assert result.grounded is True
    assert result.citations

    citation = result.citations[0]
    assert citation["source_type"] in ("website", "pdf")
    assert citation["url"].startswith(crawled_site)
    assert "Convention" in (citation["title"] or "")


def test_a_question_the_site_does_not_answer_is_refused(crawled_site):
    from rag.pipeline import NO_EVIDENCE, answer_question

    result = answer_question("What is the melting point of tungsten in kelvin?")
    assert result.answer == NO_EVIDENCE
    assert result.grounded is False
    assert result.citations == []


def test_filters_narrow_retrieval_to_a_content_type(crawled_site):
    from rag.retriever import Retriever

    retriever = Retriever()
    publications = retriever.retrieve("verification and compliance", top_k=5, filters={"content_types": ["Publication"]})
    assert publications
    for item in publications:
        assert item.document["content_type"] == "Publication"

    blogs = retriever.retrieve("verification and compliance", top_k=5, filters={"content_types": ["Blog"]})
    for item in blogs:
        assert item.document["content_type"] == "Blog"


def test_the_knowledge_base_carries_provenance_for_every_chunk(crawled_site):
    rows = db.query(
        """SELECT c.chunk_id, c.doc_uuid, d.url, d.source_type, d.created_at, d.content_type
           FROM chunks c JOIN documents d ON d.uuid = c.doc_uuid
           WHERE d.source_type = 'website'"""
    )
    assert rows
    for row in rows:
        assert row["url"], "every chunk must trace back to a URL"
        assert row["source_type"] == "website"
    dated = [row for row in rows if row["created_at"]]
    assert dated, "dates recovered from URL slugs should reach the knowledge base"
