"""Correlation engine: link external news to internal Takshashila work.

For each article the engine retrieves the closest knowledge-base chunks, calendar events
and past LinkedIn posts, optionally reranks them with a cross-encoder, and stores the
result with its score and method. Every downstream recommendation carries these records
as evidence; nothing is asserted without one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from config.settings import settings
from database import db
from llm import groq_client
from rag.pipeline import SYSTEM_PROMPT, build_context
from rag.retriever import RetrievedChunk, Retriever, term_coverage
from utils.dates import humanise, now_local
from utils.logging_utils import get_logger
from utils.text import jaccard, snippet

log = get_logger(__name__)
_CROSS_ENCODER = None
_CROSS_ENCODER_TRIED = False


def _cross_encoder():
    """Load a cross-encoder reranker if the library and model are available."""
    global _CROSS_ENCODER, _CROSS_ENCODER_TRIED
    if _CROSS_ENCODER_TRIED:
        return _CROSS_ENCODER
    _CROSS_ENCODER_TRIED = True
    try:
        from sentence_transformers import CrossEncoder

        _CROSS_ENCODER = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
        log.info("Cross-encoder reranker loaded")
    except Exception as exc:
        log.info("Cross-encoder unavailable (%s); ranking on hybrid retrieval scores alone", exc)
        _CROSS_ENCODER = None
    return _CROSS_ENCODER


@dataclass
class CorrelationResult:
    article: Dict[str, Any]
    documents: List[Dict[str, Any]] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)
    linkedin_posts: List[Dict[str, Any]] = field(default_factory=list)
    suggestions: List[Dict[str, Any]] = field(default_factory=list)
    narrative: Optional[str] = None
    engine: str = "retrieval-only"
    policy: Optional[Dict[str, Any]] = None

    @property
    def has_evidence(self) -> bool:
        return bool(self.documents or self.events or self.linkedin_posts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "article": self.article,
            "documents": self.documents,
            "events": self.events,
            "linkedin_posts": self.linkedin_posts,
            "suggestions": self.suggestions,
            "narrative": self.narrative,
            "engine": self.engine,
            "policy": self.policy,
        }


def _query_from_article(article: Dict[str, Any]) -> str:
    return f"{article.get('headline', '')}. {article.get('summary', '') or ''}".strip()


def _rerank(query: str, chunks: Sequence[RetrievedChunk]) -> List[tuple[RetrievedChunk, float, str]]:
    """Rerank retrieved chunks. Uses a cross-encoder when present, hybrid scores otherwise."""
    model = _cross_encoder()
    if model is None or not chunks:
        return [(chunk, chunk.score, "hybrid-retrieval") for chunk in chunks]
    pairs = [(query, chunk.text[:1200]) for chunk in chunks]
    try:
        scores = model.predict(pairs)
    except Exception as exc:
        log.warning("Cross-encoder scoring failed (%s); falling back to hybrid scores", exc)
        return [(chunk, chunk.score, "hybrid-retrieval") for chunk in chunks]
    ranked = sorted(zip(chunks, [float(s) for s in scores]), key=lambda item: -item[1])
    return [(chunk, score, "cross-encoder") for chunk, score in ranked]


def correlate_article(
    article: Dict[str, Any],
    retriever: Optional[Retriever] = None,
    top_k: int = 6,
    min_score: float = 0.25,
    persist: bool = True,
) -> CorrelationResult:
    """Find the internal work an article relates to."""
    engine = retriever or Retriever()
    query = _query_from_article(article)
    result = CorrelationResult(article=article)
    if not query.strip():
        return result

    article_themes = set(db.loads(article.get("themes"), []))

    chunks = engine.retrieve(query, top_k=top_k * 4)
    for chunk, score, method in _rerank(query, chunks):
        coverage = chunk.term_coverage
        theme_overlap = jaccard(list(article_themes), chunk.document.get("themes") or [])
        if coverage < 0.15 and theme_overlap == 0:
            continue
        record = {
            **chunk.citation(),
            "rerank_score": round(float(score), 4),
            "method": method,
            "theme_overlap": round(theme_overlap, 3),
            "snippet": snippet(chunk.text, query, width=260),
            "source_type": chunk.source_type,
        }
        if chunk.source_type == "calendar":
            result.events.append(record)
        elif chunk.source_type == "linkedin":
            result.linkedin_posts.append(record)
        else:
            result.documents.append(record)

    result.documents = result.documents[:top_k]
    result.events = result.events[:4]
    result.linkedin_posts = result.linkedin_posts[:4]
    result.policy = assess_policy_relevance(article, result)
    result.suggestions = suggest_actions(article, result)

    if persist:
        _persist(article, result)
        if result.policy:
            db.execute(
                "UPDATE news_articles SET policy_score = ?, policy_band = ? WHERE id = ?",
                (result.policy["score"], result.policy["band"], article["id"]),
            )
    return result


# A small, transparent set of source reputations. This is not a ranking of quality; it
# records whether a source is a primary/official record, an established outlet, or an
# aggregator, because policy work should rest on primary sources where possible.
# A small, transparent set of source reputations. This is not a ranking of quality; it
# records whether a source is a primary/official record, a flagship masthead, an
# established outlet, or an aggregator, because policy work should rest on primary and
# highly-reliable sources where possible.
PRIMARY_SOURCE_MARKERS = (
    "pib.gov.in", "prsindia.org", "gov.in", "rbi.org.in", "sebi.gov.in", "trai.gov.in",
    "meity.gov.in", "niti.gov.in", "sansad.in", "egazette", "supremecourt", ".nic.in",
)
# Tier A in Pranay's framing: premium global/national mastheads and top research houses.
FLAGSHIP_OUTLETS = (
    "nytimes.com", "washingtonpost.com", "wsj.com", "ft.com", "reuters.com", "apnews.com",
    "bbc.co.uk", "bbc.com", "economist.com", "thehindu.com", "brookings.edu", "rand.org",
    "csis.org", "carnegieendowment.org", "carnegieindia.org",
)
ESTABLISHED_OUTLETS = (
    "indianexpress.com", "livemint.com", "business-standard.com", "bloomberg.com",
    "hindustantimes.com", "moneycontrol.com", "scroll.in", "theprint.in", "orfonline.org",
)


# Tier weights are the single knob for source influence and are read from settings so the
# whole hierarchy is configurable (SOURCE_TIER_WEIGHTS) rather than hardcoded here. The
# fallback preserves the historical defaults if settings is unavailable for any reason.
_TIER_WEIGHT_FALLBACK = {
    "primary": 1.0, "flagship": 0.92, "established": 0.8, "research": 0.85,
    "aggregator": 0.6, "other": 0.55, "low": 0.4,
}


def _tier_weights() -> Dict[str, float]:
    from config.settings import settings

    weights = dict(_TIER_WEIGHT_FALLBACK)
    configured = getattr(settings, "source_tier_weights", None)
    if isinstance(configured, dict):
        weights.update({k: float(v) for k, v in configured.items()})
    return weights


# Kept as a module-level name for backward compatibility (tests and other imports read it),
# but the live weight always comes from _tier_weights() so an env override takes effect.
TIER_WEIGHT = _tier_weights()
TIER_NOTE = {
    "primary": "an official or primary source",
    "flagship": "a flagship, highly-reliable source",
    "established": "an established news outlet",
    "research": "a research or think-tank source",
    "aggregator": "an aggregator; verify against the original",
    "other": "an unclassified source",
    "low": "a low-signal source (e.g. imagery); heavily de-weighted",
}


def _source_tier(article: Dict[str, Any]) -> Dict[str, Any]:
    weights = _tier_weights()
    # A connector may already have assigned a trust tier (think tank, research, government);
    # trust it. Otherwise infer from the URL, as before.
    stored = (article.get("trust_tier") or "").strip().lower()
    if stored in weights:
        return {"tier": stored, "weight": weights[stored], "note": TIER_NOTE.get(stored, TIER_NOTE["other"])}
    url = (article.get("url") or "").lower()
    source = (article.get("source") or "").lower()
    blob = f"{url} {source}"
    if any(marker in blob for marker in PRIMARY_SOURCE_MARKERS):
        return {"tier": "primary", "weight": weights["primary"], "note": TIER_NOTE["primary"]}
    if any(marker in blob for marker in FLAGSHIP_OUTLETS):
        return {"tier": "flagship", "weight": weights["flagship"], "note": TIER_NOTE["flagship"]}
    if any(marker in blob for marker in ESTABLISHED_OUTLETS):
        return {"tier": "established", "weight": weights["established"], "note": TIER_NOTE["established"]}
    if "news.google" in blob or "rss" in blob:
        return {"tier": "aggregator", "weight": weights["aggregator"], "note": TIER_NOTE["aggregator"]}
    return {"tier": "other", "weight": weights["other"], "note": TIER_NOTE["other"]}


# Themes Takshashila actively researches carry more policy weight; this is read from the
# themes already detected on the institution's own documents, so it adapts to the corpus.
def _institutional_theme_weights() -> Dict[str, float]:
    counts: Dict[str, float] = {}
    for row in db.query("SELECT themes FROM documents WHERE source_type IN ('website','pdf')"):
        for theme in db.loads(row["themes"], []):
            counts[theme] = counts.get(theme, 0.0) + 1.0
    if not counts:
        return {}
    peak = max(counts.values())
    return {theme: value / peak for theme, value in counts.items()}


def assess_policy_relevance(article: Dict[str, Any], correlation: CorrelationResult) -> Dict[str, Any]:
    """Judge how suitable an article is as a basis for policy work, and show the working.

    The score is a weighted sum of five transparent components, each in [0, 1]:

    * internal_depth  — how much existing Takshashila research the article connects to.
      Policy work is strongest where the institution already has a body of analysis to
      build on, so this is the heaviest component.
    * research_match  — the single best match is to published research (not a LinkedIn
      post or a calendar entry), because research is what a policy position rests on.
    * theme_fit       — whether the article's themes are ones the institution researches,
      weighted by how much it has published on each.
    * source_quality  — primary/official sources score highest, aggregators lowest.
    * recency         — recent developments are more actionable.

    Nothing here is hidden or model-generated: every number is derived from stored data,
    so the recommendation can be audited and defended.
    """
    documents = correlation.documents
    best_doc = max((doc.get("rerank_score", doc.get("score", 0)) for doc in documents), default=0.0)
    # Rerank/cosine scores are roughly [-12, 12] for a cross-encoder or [0, 1] for hybrid.
    # Squash to [0, 1] with a logistic so the component is comparable across methods.
    import math

    def squash(value: float) -> float:
        return 1.0 / (1.0 + math.exp(-value)) if abs(value) > 1.2 else max(0.0, min(1.0, value))

    internal_depth = min(1.0, len(documents) / 4.0)
    research_match = squash(best_doc)

    # Theme fit blends two signals: how much the institution has *published* on the theme
    # (corpus weight) and how *central the theme is to the mission* (mission priority). A
    # peripheral theme that happens to have a few documents (e.g. Urban & Infrastructure)
    # therefore scores lower than a mission-central theme (Geospatial, Semiconductors, AI,
    # China), which is exactly the mission-aware correlation Pranay asked for.
    from config.mission import mission_theme_priority

    theme_weights = _institutional_theme_weights()
    article_themes = db.loads(article.get("themes"), [])

    def _fit(theme: str) -> float:
        return 0.5 * theme_weights.get(theme, 0.0) + 0.5 * mission_theme_priority(theme)

    theme_fit = max((_fit(theme) for theme in article_themes), default=0.0)

    tier = _source_tier(article)
    source_quality = tier["weight"]

    published = article.get("published_at")
    recency = 0.5
    if published:
        try:
            from utils.dates import parse_datetime

            age_days = (now_local() - parse_datetime(published)).days
            recency = 1.0 if age_days <= 3 else 0.8 if age_days <= 10 else 0.6 if age_days <= 30 else 0.4
        except Exception:
            recency = 0.5

    # Source quality carries more weight than before: Pranay asked that highly-reliable
    # sources (NYT, Reuters, AP, The Hindu, Brookings, RAND, CSIS) influence ranking more
    # strongly. internal_depth and research_match still dominate, because policy work rests
    # first on the institution's own body of research. The table is read from settings
    # (CORRELATION_WEIGHTS) so it is configurable, and renormalised so a partial override
    # cannot silently distort the total.
    from config.settings import settings as _settings

    _default_w = {"internal_depth": 0.30, "research_match": 0.28, "theme_fit": 0.16, "source_quality": 0.16, "recency": 0.10}
    weights = dict(_default_w)
    configured = getattr(_settings, "correlation_weights", None)
    if isinstance(configured, dict) and configured:
        for key in weights:
            if key in configured:
                try:
                    weights[key] = float(configured[key])
                except (TypeError, ValueError):
                    pass
    total = sum(weights.values()) or 1.0
    weights = {key: value / total for key, value in weights.items()}
    components = {
        "internal_depth": round(internal_depth, 3),
        "research_match": round(research_match, 3),
        "theme_fit": round(theme_fit, 3),
        "source_quality": round(source_quality, 3),
        "recency": round(recency, 3),
    }
    score = sum(weights[key] * components[key] for key in weights)

    if score >= 0.62 and documents:
        band, verdict = "Strong candidate", "Build on this — the institution already has a research base to extend."
    elif score >= 0.42 and documents:
        band, verdict = "Worth considering", "A credible fit; a short explainer or commentary could cite existing work."
    elif documents:
        band, verdict = "Monitor", "Loosely related to existing work; watch rather than commit."
    else:
        band, verdict = "Not a fit", "No existing Takshashila research connects to this; not a basis for policy work now."

    reasons = []
    if internal_depth > 0:
        reasons.append(f"connects to {len(documents)} existing research item(s)")
    else:
        reasons.append("no existing research connects to it")
    if theme_fit >= 0.5:
        strong_themes = [t for t in article_themes if theme_weights.get(t, 0) >= 0.5]
        reasons.append("sits in an active research theme" + (f" ({', '.join(strong_themes[:2])})" if strong_themes else ""))
    reasons.append(f"the source is {tier['note']}")

    return {
        "score": round(score, 3),
        "band": band,
        "verdict": verdict,
        "components": components,
        "weights": weights,
        "source_tier": tier["tier"],
        "reasoning": "; ".join(reasons) + ".",
        "best_research_score": round(best_doc, 4),
    }


def suggest_actions(article: Dict[str, Any], correlation: CorrelationResult) -> List[Dict[str, Any]]:
    """Rule-based, evidence-bound content suggestions.

    Each suggestion names the internal item it depends on. Where no internal item exists,
    the engine says so rather than inventing an angle.
    """
    suggestions: List[Dict[str, Any]] = []
    themes = db.loads(article.get("themes"), [])
    headline = article.get("headline", "")

    if correlation.documents:
        top = correlation.documents[0]
        suggestions.append(
            {
                "format": "Explainer thread",
                "action": f"Thread linking the news to existing work: {top['title']}",
                "reason": "Published research already covers this ground, so a thread can carry a citation rather than a fresh claim.",
                "evidence": [top],
                "confidence": "high" if top.get("rerank_score", 0) > 0.5 else "medium",
            }
        )
    if correlation.events:
        event = correlation.events[0]
        suggestions.append(
            {
                "format": "Event promotion",
                "action": f"Promote the related calendar item: {event['title']}",
                "reason": "A scheduled session covers the same theme, so news interest can be pointed at it.",
                "evidence": [event],
                "confidence": "medium",
            }
        )
    if correlation.linkedin_posts:
        post = correlation.linkedin_posts[0]
        suggestions.append(
            {
                "format": "Repost or update",
                "action": f"Revisit the earlier post: {post['title'][:90]}",
                "reason": "A previous post on this theme can be updated instead of written from scratch.",
                "evidence": [post],
                "confidence": "medium",
            }
        )
    if not correlation.has_evidence:
        suggestions.append(
            {
                "format": "None",
                "action": "No supporting evidence found.",
                "reason": "Nothing in the knowledge base matches this article"
                + (" (themes: " + ", ".join(themes) + ")." if themes else "."),
                "evidence": [],
                "confidence": "none",
            }
        )
    elif len(correlation.documents) == 0 and themes:
        suggestions.append(
            {
                "format": "Coverage gap",
                "action": f"Theme covered on social media but not in published research: {', '.join(themes[:3])}",
                "reason": "The knowledge base returned posts or events but no research document for this theme.",
                "evidence": correlation.linkedin_posts[:1] + correlation.events[:1],
                "confidence": "medium",
            }
        )
    return suggestions


def narrate_correlation(correlation: CorrelationResult, model: Optional[str] = None) -> CorrelationResult:
    """Optional LLM pass. Runs only over retrieved context and is skipped without a key."""
    if not correlation.has_evidence or not groq_client.available():
        return correlation

    engine = Retriever()
    chunk_ids = [item["chunk_id"] for item in correlation.documents + correlation.events + correlation.linkedin_posts]
    if not chunk_ids:
        return correlation
    placeholders = ",".join("?" for _ in chunk_ids)
    rows = db.query(
        f"""SELECT c.chunk_id, c.doc_uuid, c.text, d.title, d.url, d.source_type, d.author, d.created_at
            FROM chunks c JOIN documents d ON d.uuid = c.doc_uuid WHERE c.chunk_id IN ({placeholders})""",
        chunk_ids,
    )
    contexts = [
        RetrievedChunk(
            chunk_id=row["chunk_id"],
            doc_uuid=row["doc_uuid"],
            text=row["text"],
            score=1.0,
            dense_score=1.0,
            lexical_score=1.0,
            document={
                "title": row["title"],
                "url": row["url"],
                "source_type": row["source_type"],
                "author": row["author"],
                "created_at": row["created_at"],
            },
        )
        for row in rows
    ]
    prompt = (
        f"News headline: {correlation.article.get('headline')}\n"
        f"News summary: {correlation.article.get('summary')}\n\n"
        f"Context blocks from the Takshashila knowledge base:\n\n{build_context(contexts)}\n\n"
        "In no more than 120 words, state what internal work this news connects to and what could "
        "be published in response. Cite blocks as [S1], [S2]. If the connection is weak, say so plainly."
    )
    try:
        response = groq_client.complete(prompt, system=SYSTEM_PROMPT, model=model)
        correlation.narrative = response.text.strip()
        correlation.engine = "rag+groq"
    except groq_client.LLMUnavailable as exc:
        log.info("Narration skipped: %s", exc)
    return correlation


def _persist(article: Dict[str, Any], correlation: CorrelationResult) -> None:
    timestamp = now_local().isoformat()
    rows = []
    for target_type, items in (
        ("document", correlation.documents),
        ("event", correlation.events),
        ("linkedin", correlation.linkedin_posts),
    ):
        for item in items:
            rows.append(
                (
                    article["id"],
                    target_type,
                    item["doc_uuid"],
                    float(item.get("rerank_score") or item.get("score") or 0.0),
                    item.get("method", "hybrid-retrieval"),
                    db.dumps({"snippet": item.get("snippet"), "title": item.get("title"), "url": item.get("url")}),
                    timestamp,
                )
            )
    if rows:
        db.executemany(
            """INSERT INTO correlations(news_id, target_type, target_id, score, method, evidence, computed_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(news_id, target_type, target_id) DO UPDATE SET
                 score=excluded.score, method=excluded.method, evidence=excluded.evidence, computed_at=excluded.computed_at""",
            rows,
        )


def correlate_recent_news(limit: int = 40, min_score: float = 0.25) -> Dict[str, Any]:
    """Correlate the most recent articles. Used by the daily scheduler job."""
    db.init_db()
    articles = db.rows_to_dicts(db.query("SELECT * FROM news_articles ORDER BY published_at DESC LIMIT ?", (limit,)))
    engine = Retriever()
    correlated, without_evidence = 0, 0
    for article in articles:
        result = correlate_article(article, retriever=engine, min_score=min_score)
        if result.has_evidence:
            correlated += 1
        else:
            without_evidence += 1
    db.set_state("last_correlation_run", now_local().isoformat())
    return {"articles": len(articles), "with_evidence": correlated, "without_evidence": without_evidence}


def correlations_for(news_id: str) -> List[Dict[str, Any]]:
    return db.rows_to_dicts(
        db.query("SELECT * FROM correlations WHERE news_id = ? ORDER BY score DESC", (news_id,))
    )


def explain_policy_fit(news_id: str) -> Dict[str, Any]:
    """Explain an article's policy-fit band by comparing it with existing internal work.

    Returns the band, the component scores, the internal Takshashila documents on the same
    themes (with how many and how recent), and a plain-language account of why the rating
    is what it is. This is what lets a user see *why* "Strong candidate" or "Worth
    considering" was assigned, set against what the institution has already published.
    """
    article = db.query_one("SELECT * FROM news_articles WHERE id = ?", (news_id,))
    if not article:
        return {}
    article = dict(article)
    themes = db.loads(article.get("themes"), [])

    # Re-run the correlation so the specific, semantically-matched documents are available.
    # These are the same matches the Correlation Engine shows — ranked by how closely the
    # document's content relates to *this* article, not merely sharing a theme tag.
    result = correlate_article(article, persist=False)
    correlated = result.documents

    # The "existing work" shown is the set of semantically-matched documents, in rank order.
    # This is what makes the references genuinely relevant to the selected news, rather than
    # any document that happens to carry an overlapping theme label.
    internal: List[Dict[str, Any]] = []
    seen_titles: set = set()
    for match in correlated:
        title = match.get("title")
        if not title or title in seen_titles:
            continue
        seen_titles.add(title)
        internal.append(
            {
                "title": title,
                "url": match.get("url"),
                "source_type": match.get("source_type") or match.get("type"),
                "score": match.get("rerank_score", match.get("score")),
                "snippet": match.get("snippet", ""),
                "created_at": match.get("created_at"),
            }
        )
    internal = internal[:6]

    policy = article.get("policy_band") and {
        "band": article.get("policy_band"),
        "score": article.get("policy_score"),
    } or {}
    fresh = result.policy or assess_policy_relevance(article, result)
    policy = {**fresh, **{k: v for k, v in policy.items() if v is not None}}

    theme_weights = _institutional_theme_weights()
    active_themes = [t for t in themes if theme_weights.get(t, 0) >= 0.5]

    best_score = internal[0]["score"] if internal else 0
    if not internal:
        comparison = (
            "No indexed Takshashila research matches this article closely enough to cite, so it would open "
            "new ground rather than extend existing work. That is why the rating is lower."
        )
    else:
        strong = [d for d in internal if float(d.get("score") or 0) >= 0.4]
        comparison = (
            f"{len(internal)} indexed document(s) match this article by content (not just a shared topic label). "
            f"The closest, \u201c{internal[0]['title'][:70]}\u201d, scored {best_score:.2f}. "
            + (
                "Because these are genuine content matches, an explainer can cite them directly."
                if strong
                else "The matches are moderate, so treat them as background rather than a direct basis."
            )
        )

    return {
        "article": article,
        "band": policy.get("band"),
        "score": policy.get("score"),
        "components": policy.get("components", {}),
        "weights": policy.get("weights", {}),
        "reasoning": policy.get("reasoning", ""),
        "verdict": policy.get("verdict", ""),
        "themes": themes,
        "active_themes": active_themes,
        "internal_documents": internal,
        "correlated_documents": correlated,
        "comparison": comparison,
    }


def _eighteen_months_ago() -> str:
    return (now_local().fromordinal(now_local().toordinal() - 550)).isoformat()


def policy_triage(limit: int = 40, min_band: Optional[str] = None) -> List[Dict[str, Any]]:
    """Rank held articles by their policy-fit score.

    This is the institution-facing view: at a glance, which news is a sound basis for
    Takshashila's work, which is worth considering, and which to leave alone. Scores come
    from `assess_policy_relevance`, computed at correlation time and stored on the article.
    """
    rows = db.rows_to_dicts(
        db.query(
            """SELECT n.id, n.headline, n.source, n.url, n.published_at, n.themes,
                      n.policy_score, n.policy_band,
                      COUNT(c.id) AS links, COALESCE(MAX(c.score), 0) AS best_score
               FROM news_articles n LEFT JOIN correlations c ON c.news_id = n.id
               WHERE n.policy_score IS NOT NULL
               GROUP BY n.id
               ORDER BY n.policy_score DESC, links DESC, n.published_at DESC
               LIMIT ?""",
            (limit,),
        )
    )
    if min_band:
        order = {"Strong candidate": 4, "Worth considering": 3, "Monitor": 2, "Not a fit": 1}
        floor = order.get(min_band, 0)
        rows = [row for row in rows if order.get(row.get("policy_band"), 0) >= floor]
    return rows


def triage_summary() -> Dict[str, int]:
    """How many held articles fall in each policy-fit band."""
    rows = db.query(
        "SELECT policy_band, COUNT(*) AS count FROM news_articles WHERE policy_band IS NOT NULL GROUP BY policy_band"
    )
    return {row["policy_band"]: row["count"] for row in rows}


def top_correlated_news(limit: int = 15) -> List[Dict[str, Any]]:
    """Articles with the strongest internal footprint — the ones worth acting on first."""
    rows = db.query(
        """SELECT n.id, n.headline, n.source, n.url, n.published_at, n.themes,
                  COUNT(c.id) AS links, COALESCE(MAX(c.score), 0) AS best_score
           FROM news_articles n LEFT JOIN correlations c ON c.news_id = n.id
           GROUP BY n.id ORDER BY links DESC, best_score DESC, n.published_at DESC LIMIT ?""",
        (limit,),
    )
    return db.rows_to_dicts(rows)
