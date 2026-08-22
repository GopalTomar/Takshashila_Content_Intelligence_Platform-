"""Multi-source ingestion connectors.

Each connector discovers items from one kind of source (RSS, a REST API, arXiv, GitHub
releases, a think tank, a government portal) and normalises them into the same SourceItem
shape. The rest of the pipeline — validation, dedup, entity and topic extraction,
summarisation, embedding, indexing, correlation — is unchanged and source-agnostic.

Adding a source is configuration plus, at most, one small connector class. The ingestion
pipeline never changes.
"""
from news.sources.base import Connector, SourceItem, SourceSpec
from news.sources import connectors as _connectors  # noqa: F401 - registers connector types
from news.sources.registry import build_connectors, load_source_specs

__all__ = ["Connector", "SourceItem", "SourceSpec", "build_connectors", "load_source_specs"]
