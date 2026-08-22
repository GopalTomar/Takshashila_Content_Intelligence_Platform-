"""Analytics helpers and planner rules that must not invent anything."""
from analytics.linkedin_analytics import format_label
from news.correlate import CorrelationResult, suggest_actions
from planner.priority_engine import _band


def test_format_label_prefers_media_type_over_sponsorship():
    assert format_label({"post_type": "Organic", "content_type": "Video"}) == "Video"
    assert format_label({"post_type": "image"}) == "Image"
    assert format_label({"post_type": "Organic", "n_documents": 1}) == "Document"
    assert format_label({"post_type": "Organic"}) == "Text post"


def test_priority_bands():
    assert _band(9.0) == "Critical"
    assert _band(6.0) == "High"
    assert _band(3.5) == "Medium"
    assert _band(0.5) == "Low"


def test_suggestions_refuse_without_evidence():
    article = {"id": "n1", "headline": "Unrelated headline", "themes": "[]"}
    result = CorrelationResult(article=article)
    suggestions = suggest_actions(article, result)
    assert suggestions[0]["action"] == "No supporting evidence found."
    assert suggestions[0]["confidence"] == "none"


def test_suggestions_cite_the_document_they_rest_on():
    article = {"id": "n1", "headline": "India signs semiconductor pact", "themes": '["Semiconductors"]'}
    result = CorrelationResult(article=article)
    result.documents = [{"doc_uuid": "d1", "title": "Chip policy brief", "rerank_score": 0.8, "chunk_id": "d1#0"}]
    suggestions = suggest_actions(article, result)
    assert suggestions[0]["evidence"][0]["title"] == "Chip policy brief"
