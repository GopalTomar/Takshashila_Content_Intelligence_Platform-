"""Hybrid retrieval: BM25 lexical search fused with dense vector search.

Lexical search alone misses paraphrase; dense search alone misses rare proper nouns such
as "IN-SPACe" or "NavIC". The two are combined with a configurable weight, after optional
metadata filtering (author, programme, source type, theme, date range).
"""
from __future__ import annotations

import math
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

from config.settings import settings
from database import db
from embeddings.embedder import get_embedder
from knowledge_base.builder import STORE_NAME
from utils.dates import parse_datetime
from utils.logging_utils import get_logger
from utils.text import INSTRUCTION_WORDS, STOPWORDS, snippet, tokenise
from vector_db.faiss_store import VectorStore

log = get_logger(__name__)

# Source-priority weights (Pranay's ordering): Takshashila's own research ranks highest,
# LinkedIn only reinforces, calendar barely counts. Applied as a multiplier on the fused
# semantic score, so relevance still decides within a tier but a policy brief never sits
# below a LinkedIn post of similar wording.
CONTENT_TYPE_WEIGHTS = {
    "policy brief": 0.98,
    "working paper": 0.96,
    "discussion document": 0.95,
    "discussion slidedoc": 0.95,
    "book": 0.94,
    "report": 0.92,
    "issue brief": 0.92,
    "publication": 0.90,
    "opinion": 0.88,
    "oped": 0.88,
    "op-ed": 0.88,
    "blog": 0.82,
    "newsletter": 0.80,
    "podcast": 0.75,
    "event": 0.30,
    "calendar": 0.30,
    "home": 0.55,
    "about": 0.55,
}
SOURCE_TYPE_WEIGHTS = {
    "pdf": 1.00,
    "website": 0.85,
    "news": 0.70,
    "linkedin": 0.65,
    "calendar": 0.30,
}


def source_weight(source_type: Optional[str], content_type: Optional[str] = None) -> float:
    """The retrieval priority weight for a document, from its content and source type.

    Content type is the more specific signal (a PDF that is a policy brief vs a generic page),
    so it is consulted first; the source type is the fallback. A PDF artefact is never scored
    below its own content-type tier."""
    ctype = (content_type or "").strip().lower()
    stype = (source_type or "").strip().lower()
    ct_weight = CONTENT_TYPE_WEIGHTS.get(ctype)
    st_weight = SOURCE_TYPE_WEIGHTS.get(stype, 0.80)
    if ct_weight is not None:
        # PDFs are the citable artefact: keep the stronger of the two signals.
        return max(ct_weight, st_weight) if stype == "pdf" else ct_weight
    return st_weight



@dataclass
class RetrievedChunk:
    """One retrieved chunk.

    `score` is the fused rank score (0-1, comparable within one query only).
    `dense_score` and `lexical_score` are the raw, absolute cosine and BM25 values —
    these, not the fused score, decide whether the chunk counts as real evidence.
    """

    chunk_id: str
    doc_uuid: str
    text: str
    score: float
    dense_score: float
    lexical_score: float
    document: Dict[str, Any] = field(default_factory=dict)

    term_coverage: float = 0.0
    degraded_embeddings: bool = False

    def passes_evidence_gate(self, min_cosine: float = 0.25, min_coverage: float = 0.4) -> bool:
        """Does this chunk actually support an answer?

        Coverage — the share of the question's content words that appear in the chunk —
        is the primary test because it holds for every embedding provider. Dense cosine
        is only trusted when a genuine semantic model produced it; the hashing fallback
        returns an elevated floor for unrelated text, so its cosine is ignored here.
        """
        if self.term_coverage >= min_coverage:
            return True
        return (not self.degraded_embeddings) and self.dense_score >= min_cosine

    @property
    def title(self) -> str:
        return str(self.document.get("title") or "(untitled)")

    @property
    def url(self) -> Optional[str]:
        return self.document.get("url")

    @property
    def source_type(self) -> str:
        return str(self.document.get("source_type") or "unknown")

    def citation(self) -> Dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "doc_uuid": self.doc_uuid,
            "title": self.title,
            "source_type": self.source_type,
            "url": self.url,
            "author": self.document.get("author"),
            "created_at": self.document.get("created_at"),
            "score": round(self.score, 4),
            "cosine": round(self.dense_score, 4),
            "bm25": round(self.lexical_score, 4),
            "term_coverage": round(self.term_coverage, 3),
        }


class BM25Index:
    """Compact BM25 implementation over the chunk table."""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.chunk_ids: List[str] = []
        self.doc_tokens: List[List[str]] = []
        self.term_frequencies: List[Counter] = []
        self.document_frequency: Counter = Counter()
        self.average_length: float = 0.0
        self.built_at: float = 0.0
        self.signature: str = ""

    def build(self, rows: Sequence[Any]) -> None:
        self.chunk_ids = [row["chunk_id"] for row in rows]
        self.doc_tokens = [
            [_stem(token) for token in tokenise(row["text"]) if token not in STOPWORDS] for row in rows
        ]
        self.term_frequencies = [Counter(tokens) for tokens in self.doc_tokens]
        self.document_frequency = Counter()
        for tokens in self.doc_tokens:
            for term in set(tokens):
                self.document_frequency[term] += 1
        lengths = [len(tokens) for tokens in self.doc_tokens] or [0]
        self.average_length = sum(lengths) / max(1, len(lengths))
        self.built_at = time.time()

    def idf_weights(self, query: str) -> Dict[str, float]:
        """Inverse document frequency per query stem, for weighting evidence coverage."""
        total_documents = max(1, len(self.chunk_ids))
        weights: Dict[str, float] = {}
        # The index is already keyed by stem, so document frequency maps across directly.
        stem_frequency: Dict[str, int] = dict(self.document_frequency)
        for term in tokenise(query):
            if term in STOPWORDS or term in INSTRUCTION_WORDS:
                continue
            stem = _stem(term)
            frequency = stem_frequency.get(stem, 0)
            # An unmatched term is treated as maximally rare: it should still count in the
            # denominator, so a question full of unknown terms cannot be satisfied cheaply.
            weights[stem] = math.log(1 + (total_documents - frequency + 0.5) / (frequency + 0.5))
        return weights

    def search(self, query: str, top_k: int = 40, allowed: Optional[set[str]] = None) -> List[tuple[str, float]]:
        # Instruction words are dropped from the query: they are rare in the corpus, so
        # BM25 rewards them heavily and lets "show me everything on China" rank documents
        # containing "show" above documents about China.
        terms = [
            _stem(token)
            for token in tokenise(query)
            if token not in STOPWORDS and token not in INSTRUCTION_WORDS
        ]
        if not terms:
            terms = [_stem(token) for token in tokenise(query) if token not in STOPWORDS]
        if not terms or not self.chunk_ids:
            return []
        total_documents = len(self.chunk_ids)
        scores: Dict[int, float] = {}
        for term in terms:
            frequency = self.document_frequency.get(term, 0)
            if frequency == 0:
                continue
            idf = math.log(1 + (total_documents - frequency + 0.5) / (frequency + 0.5))
            for index, counts in enumerate(self.term_frequencies):
                term_count = counts.get(term)
                if not term_count:
                    continue
                if allowed is not None and self.chunk_ids[index] not in allowed:
                    continue
                length = len(self.doc_tokens[index]) or 1
                denominator = term_count + self.k1 * (1 - self.b + self.b * length / (self.average_length or 1))
                scores[index] = scores.get(index, 0.0) + idf * (term_count * (self.k1 + 1)) / denominator
        ranked = sorted(scores.items(), key=lambda item: -item[1])[:top_k]
        return [(self.chunk_ids[index], score) for index, score in ranked]


class Retriever:
    """Hybrid retriever with metadata filtering. Safe to construct per Streamlit rerun."""

    _bm25: Optional[BM25Index] = None
    _bm25_signature: str = ""

    def __init__(self, store_name: str = STORE_NAME):
        self.store = VectorStore(store_name)
        self.embedder = get_embedder()

    # ------------------------------------------------------------ indexes --
    def _chunk_rows(self) -> List[Any]:
        return db.query("SELECT chunk_id, text FROM chunks ORDER BY chunk_id")

    def _signature(self) -> str:
        count = db.scalar("SELECT COUNT(*) FROM chunks")
        latest = db.scalar("SELECT MAX(created_at) FROM chunks", default="")
        return f"{count}:{latest}"

    def bm25(self) -> BM25Index:
        signature = self._signature()
        if Retriever._bm25 is None or Retriever._bm25_signature != signature:
            index = BM25Index()
            index.build(self._chunk_rows())
            Retriever._bm25 = index
            Retriever._bm25_signature = signature
            log.info("BM25 index built over %s chunks", len(index.chunk_ids))
        return Retriever._bm25

    # ------------------------------------------------------------ filters --
    def _allowed_chunk_ids(self, filters: Optional[Dict[str, Any]]) -> Optional[set[str]]:
        if not filters:
            return None
        clauses: List[str] = []
        params: List[Any] = []

        if filters.get("source_types"):
            placeholders = ",".join("?" for _ in filters["source_types"])
            clauses.append(f"d.source_type IN ({placeholders})")
            params.extend(filters["source_types"])
        if filters.get("authors"):
            placeholders = ",".join("?" for _ in filters["authors"])
            clauses.append(f"d.author IN ({placeholders})")
            params.extend(filters["authors"])
        if filters.get("programmes"):
            placeholders = ",".join("?" for _ in filters["programmes"])
            clauses.append(f"d.programme IN ({placeholders})")
            params.extend(filters["programmes"])
        if filters.get("content_types"):
            placeholders = ",".join("?" for _ in filters["content_types"])
            clauses.append(f"d.content_type IN ({placeholders})")
            params.extend(filters["content_types"])
        if filters.get("date_from"):
            clauses.append("d.created_at >= ?")
            params.append(str(filters["date_from"]))
        if filters.get("date_to"):
            clauses.append("d.created_at <= ?")
            params.append(str(filters["date_to"]))
        if filters.get("themes"):
            theme_clauses = []
            for theme in filters["themes"]:
                theme_clauses.append("d.themes LIKE ?")
                params.append(f"%{theme}%")
            clauses.append("(" + " OR ".join(theme_clauses) + ")")
        if filters.get("query_like"):
            clauses.append("(d.title LIKE ? OR c.text LIKE ?)")
            params.extend([f"%{filters['query_like']}%"] * 2)

        if not clauses:
            return None
        sql = (
            "SELECT c.chunk_id FROM chunks c JOIN documents d ON d.uuid = c.doc_uuid WHERE "
            + " AND ".join(clauses)
        )
        return {row["chunk_id"] for row in db.query(sql, params)}

    # ------------------------------------------------------------- search --
    def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        filters: Optional[Dict[str, Any]] = None,
        alpha: Optional[float] = None,
    ) -> List[RetrievedChunk]:
        """Return the best chunks for `query`, fusing dense and lexical scores."""
        if not (query or "").strip():
            return []
        limit = top_k or settings.retrieval_top_k
        candidates = max(limit * 4, settings.retrieval_candidates)
        weight = settings.hybrid_alpha if alpha is None else alpha
        allowed = self._allowed_chunk_ids(filters)

        dense: Dict[str, float] = {}
        if self.store.size:
            query_vector = self.embedder.encode_one(query)
            for chunk_id, score in self.store.search(query_vector, top_k=candidates * 2):
                if allowed is None or chunk_id in allowed:
                    dense[chunk_id] = float(score)

        lexical = dict(self.bm25().search(query, top_k=candidates * 2, allowed=allowed))

        fused: Dict[str, float] = {}
        dense_norm = _normalise_scores(dense)
        lexical_norm = _normalise_scores(lexical)
        for chunk_id in set(dense_norm) | set(lexical_norm):
            fused[chunk_id] = weight * dense_norm.get(chunk_id, 0.0) + (1 - weight) * lexical_norm.get(chunk_id, 0.0)

        ranked = sorted(fused.items(), key=lambda item: -item[1])[:limit]
        if settings.retrieval_source_weighting:
            ranked = self._apply_source_weighting(fused, limit, candidates)
        if not ranked:
            return []

        placeholders = ",".join("?" for _ in ranked)
        rows = db.query(
            f"""SELECT c.chunk_id, c.doc_uuid, c.text, d.title, d.url, d.source_type, d.author,
                       d.programme, d.created_at, d.summary, d.themes, d.metadata,
                       d.content_type, d.quality
                FROM chunks c JOIN documents d ON d.uuid = c.doc_uuid
                WHERE c.chunk_id IN ({placeholders})""",
            [chunk_id for chunk_id, _ in ranked],
        )
        by_id = {row["chunk_id"]: dict(row) for row in rows}
        coverage_weights = self.bm25().idf_weights(query)

        results: List[RetrievedChunk] = []
        for chunk_id, score in ranked:
            record = by_id.get(chunk_id)
            if not record:
                continue
            results.append(
                RetrievedChunk(
                    chunk_id=chunk_id,
                    doc_uuid=record["doc_uuid"],
                    text=record["text"],
                    score=float(score),
                    dense_score=float(dense.get(chunk_id, 0.0)),
                    lexical_score=float(lexical.get(chunk_id, 0.0)),
                    term_coverage=term_coverage(query, record["text"], weights=coverage_weights),
                    degraded_embeddings=bool(getattr(self.embedder, "degraded", False)),
                    document={
                        "title": record["title"],
                        "url": record["url"],
                        "source_type": record["source_type"],
                        "author": record["author"],
                        "programme": record["programme"],
                        "content_type": record["content_type"],
                        "quality": record["quality"],
                        "created_at": record["created_at"],
                        "summary": record["summary"],
                        "themes": db.loads(record["themes"], []),
                        "metadata": db.loads(record["metadata"], {}),
                    },
                )
            )
        return results

    def _apply_source_weighting(self, fused: Dict[str, float], limit: int, candidates: int) -> List:
        """Re-rank fused candidates so Takshashila's own research outranks blogs, LinkedIn and
        calendar of similar semantic proximity. This implements the retrieval priority the
        marketing team needs: a relevant policy brief should never sit below a LinkedIn post
        that merely shares wording. Semantic fusion still decides *within* a source tier.
        """
        prelim = sorted(fused.items(), key=lambda kv: -kv[1])[: max(limit * 5, candidates)]
        if not prelim:
            return []
        placeholders = ",".join("?" for _ in prelim)
        rows = db.query(
            f"""SELECT c.chunk_id, d.source_type, d.content_type, d.url
                FROM chunks c JOIN documents d ON d.uuid = c.doc_uuid
                WHERE c.chunk_id IN ({placeholders})""",
            [chunk_id for chunk_id, _ in prelim],
        )
        info = {row["chunk_id"]: row for row in rows}
        weighted = []
        for chunk_id, score in prelim:
            row = info.get(chunk_id)
            weight = source_weight(row["source_type"], row["content_type"]) if row else 0.80
            weighted.append((chunk_id, score * weight))
        return sorted(weighted, key=lambda kv: -kv[1])[:limit]

    def retrieve_original(self, *a, **k):  # retained for compatibility with any external caller
        return self.retrieve(*a, **k)

    def similar_documents(self, text: str, top_k: int = 8, exclude_uuid: Optional[str] = None) -> List[RetrievedChunk]:
        results = self.retrieve(text, top_k=top_k * 2)
        seen: set[str] = set()
        unique: List[RetrievedChunk] = []
        for item in results:
            if item.doc_uuid == exclude_uuid or item.doc_uuid in seen:
                continue
            seen.add(item.doc_uuid)
            unique.append(item)
            if len(unique) >= top_k:
                break
        return unique

    def evidence_snippets(self, query: str, results: Sequence[RetrievedChunk], width: int = 260) -> List[Dict[str, Any]]:
        return [
            {**item.citation(), "snippet": snippet(item.text, query, width=width)}
            for item in results
        ]


def _stem(token: str) -> str:
    """Very light suffix stripping so "courses" matches "course".

    The rules are applied in sequence rather than as alternatives. Returning early after
    the plural rule made the stemmer asymmetric — "recordings" became "recording" while
    "recording" became "record" — so a query and the passage answering it failed to match.
    """
    if token.endswith("'s") or token.endswith("’s"):
        token = token[:-2]
    token = token.strip("'’")
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        token = token[:-3] + "y"
    elif token.endswith("sses"):
        token = token[:-2]
    elif token.endswith("s") and not token.endswith("ss"):
        token = token[:-1]
    if token.endswith("ing") and len(token) > 5:
        token = token[:-3]
    elif token.endswith("ed") and len(token) > 4:
        token = token[:-2]
    return token


def term_coverage(query: str, text: str, weights: Optional[Dict[str, float]] = None) -> float:
    """How much of the question this chunk actually addresses.

    The plain share of matched content words treats every word alike, which refuses good
    evidence: "which geospatial work has been done?" carries one term that identifies the
    subject and three that carry no information, so matching the subject scores only 0.33.

    When `weights` are supplied — inverse document frequencies from the BM25 index — each
    term counts in proportion to how much it narrows the corpus. Matching "geospatial"
    then satisfies the gate, while matching only "work" and "done" does not.
    """
    query_terms = {_stem(t) for t in tokenise(query) if t not in STOPWORDS and t not in INSTRUCTION_WORDS}
    if not query_terms:
        # A question made entirely of instruction words narrows nothing, so fall back to
        # the unfiltered reading rather than declaring perfect coverage.
        query_terms = {_stem(t) for t in tokenise(query) if t not in STOPWORDS}
    if not query_terms:
        return 0.0
    text_terms = {_stem(t) for t in tokenise(text)}
    matched = query_terms & text_terms
    if not weights:
        return len(matched) / len(query_terms)
    total = sum(weights.get(term, 1.0) for term in query_terms)
    if total <= 0:
        return len(matched) / len(query_terms)
    return sum(weights.get(term, 1.0) for term in matched) / total


def _normalise_scores(scores: Dict[str, float]) -> Dict[str, float]:
    if not scores:
        return {}
    values = list(scores.values())
    lowest, highest = min(values), max(values)
    if math.isclose(highest, lowest):
        return {key: 1.0 for key in scores}
    span = highest - lowest
    return {key: (value - lowest) / span for key, value in scores.items()}
