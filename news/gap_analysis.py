"""Coverage-gap analysis: what the outside world is discussing that Takshashila is not.

The correlation engine answers "does this news connect to our work?". This module answers
the harder, institution-facing question: across everything we are ingesting, which topics
are live in the wider conversation but thin or absent in Takshashila's own knowledge base —
and, given the institution's mission, which of those gaps are worth closing.

Every number is derived from stored data. The "why it matters" is grounded in an explicit
mission statement (config/mission.py), not asserted by a language model, so the output can
be shown to the institution's leadership and defended.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from config.mission import MISSION, mission_theme_priority
from database import db
from utils.dates import now_local
from utils.logging_utils import get_logger

log = get_logger(__name__)


@dataclass
class ThemeCoverage:
    theme: str
    external_items: int = 0                 # how much the ingested sources discuss it
    external_sources: int = 0               # how many distinct sources
    trusted_external: int = 0               # items from primary/established/research sources
    internal_documents: int = 0             # Takshashila research on it
    internal_recent: int = 0                # research in the last ~18 months
    mission_priority: float = 0.0           # 0..1, from the mission statement
    gap_score: float = 0.0                  # 0..1, higher = more worth closing
    external_share: float = 0.0             # this theme's slice of the external conversation
    internal_share: float = 0.0             # this theme's slice of internal coverage
    attention_deficit: float = 0.0          # external_share - internal_share, floored at 0
    band: str = "Covered"
    rationale: str = ""
    example_sources: List[Dict[str, Any]] = field(default_factory=list)


def _external_theme_counts() -> Dict[str, Dict[str, Any]]:
    """Per-theme external footprint, from the ingested articles across all sources."""
    counts: Dict[str, Dict[str, Any]] = {}
    rows = db.query("SELECT id, headline, url, source, source_type, trust_tier, themes FROM news_articles")
    for row in rows:
        trusted = (row["trust_tier"] or "other") in ("primary", "established", "research")
        for theme in db.loads(row["themes"], []):
            bucket = counts.setdefault(theme, {"items": 0, "sources": set(), "trusted": 0, "examples": []})
            bucket["items"] += 1
            if row["source"]:
                bucket["sources"].add(row["source"])
            if trusted:
                bucket["trusted"] += 1
            if len(bucket["examples"]) < 3:
                bucket["examples"].append(
                    {"headline": row["headline"], "url": row["url"], "source": row["source"], "source_type": row["source_type"]}
                )
    return counts


def _internal_theme_counts() -> Dict[str, Dict[str, int]]:
    """Per-theme internal footprint, from Takshashila's own research documents."""
    counts: Dict[str, Dict[str, int]] = {}
    cutoff = (now_local().replace(microsecond=0)).fromordinal(now_local().toordinal() - 550).isoformat()
    rows = db.query("SELECT created_at, themes FROM documents WHERE source_type IN ('website','pdf')")
    for row in rows:
        recent = bool(row["created_at"]) and str(row["created_at"]) >= cutoff
        for theme in db.loads(row["themes"], []):
            bucket = counts.setdefault(theme, {"documents": 0, "recent": 0})
            bucket["documents"] += 1
            if recent:
                bucket["recent"] += 1
    return counts


def analyse_gaps(min_external: int = 2) -> List[ThemeCoverage]:
    """Rank themes by how much closing the gap would serve the mission.

    gap_score combines four transparent factors, each in [0, 1]:
      * external_pressure — how much the wider conversation is discussing the theme
      * internal_scarcity — how little Takshashila has published on it
      * mission_priority  — how central the theme is to the institution's stated agenda
      * source_quality    — whether the external interest comes from trusted sources
    A theme scores high only when the outside world is discussing it (from good sources),
    the institution has little on it, and it matters to the mission.
    """
    external = _external_theme_counts()
    internal = _internal_theme_counts()
    if not external:
        return []

    # Totals for share-of-attention vs share-of-coverage. Comparing shares (not raw counts)
    # makes the analysis scale-independent: with thousands of internal documents a raw ratio
    # would always look "covered", but a theme that is 20% of the external conversation and
    # only 3% of internal coverage is clearly under-served regardless of corpus size.
    total_external = sum(data["items"] for data in external.values()) or 1
    total_internal = sum(data["documents"] for data in internal.values()) or 1

    results: List[ThemeCoverage] = []
    for theme, data in external.items():
        if data["items"] < min_external:
            continue
        internal_docs = internal.get(theme, {}).get("documents", 0)
        internal_recent = internal.get(theme, {}).get("recent", 0)

        external_share = data["items"] / total_external      # this theme's slice of the outside conversation
        internal_share = internal_docs / total_internal      # this theme's slice of our own output
        # Deficit: how much more attention the theme gets outside than inside, 0..1.
        attention_deficit = max(0.0, external_share - internal_share)
        mission_priority = mission_theme_priority(theme)
        source_quality = (data["trusted"] / data["items"]) if data["items"] else 0.0

        gap_score = (
            0.34 * min(1.0, attention_deficit * 5)     # scaled: a 20% deficit saturates the term
            + 0.24 * min(1.0, external_share * 5)       # absolute external interest still matters
            + 0.30 * mission_priority
            + 0.12 * source_quality
        )

        coverage = ThemeCoverage(
            theme=theme,
            external_items=data["items"],
            external_sources=len(data["sources"]),
            trusted_external=data["trusted"],
            internal_documents=internal_docs,
            internal_recent=internal_recent,
            mission_priority=round(mission_priority, 3),
            gap_score=round(gap_score, 3),
            example_sources=data["examples"],
        )
        coverage.external_share = round(external_share, 4)
        coverage.internal_share = round(internal_share, 4)
        coverage.attention_deficit = round(attention_deficit, 4)
        coverage.band, coverage.rationale = _band_and_rationale(coverage)
        results.append(coverage)

    results.sort(key=lambda item: -item.gap_score)
    return results


def _band_and_rationale(coverage: "ThemeCoverage") -> tuple[str, str]:
    """A plain-language verdict, grounded in the mission and the counts.

    The bands are decided on the *balance* between outside attention and internal coverage,
    weighted by mission priority — not on whether internal coverage is literally zero. With a
    large knowledge base almost every theme has some coverage, so a purely zero-based test
    would never flag a gap. Here a theme is a priority when external interest clearly
    outweighs internal depth on a topic central to the mission.
    """
    mission_line = ""
    if coverage.mission_priority >= 0.66:
        mission_line = " It is central to Takshashila's stated agenda."
    elif coverage.mission_priority >= 0.33:
        mission_line = " It is adjacent to the institution's agenda."

    external = coverage.external_items
    internal = coverage.internal_documents
    ext_pct = coverage.external_share * 100
    int_pct = coverage.internal_share * 100
    deficit_pct = coverage.attention_deficit * 100
    central = coverage.mission_priority >= 0.6
    adjacent = coverage.mission_priority >= 0.33

    # A theme is a gap when it takes a meaningfully larger share of the external conversation
    # than of our own coverage. Thresholds are on *shares*, so they hold at any corpus size.
    if external >= 3 and central and (internal == 0 or coverage.attention_deficit >= 0.05):
        band = "Priority gap"
        why = (
            f"{coverage.theme} is {ext_pct:.0f}% of the external conversation but only {int_pct:.0f}% of "
            f"Takshashila's own coverage ({external} external item(s) vs {internal} document(s)) — a "
            f"{deficit_pct:.0f}-point attention deficit.{mission_line} This is a clear candidate for new work."
        )
    elif external >= 3 and adjacent and (internal <= 2 or coverage.attention_deficit >= 0.03):
        band = "Under-covered"
        why = (
            f"The wider conversation gives {coverage.theme} more attention ({ext_pct:.0f}%) than the institution "
            f"does ({int_pct:.0f}%)"
            + (", and none of our work on it is recent" if coverage.internal_recent == 0 and internal else "")
            + f".{mission_line}"
        )
    elif coverage.internal_recent == 0 and internal > 0 and external >= 3:
        band = "Stale"
        why = (
            f"Takshashila has {internal} document(s) on {coverage.theme} but none in the last ~18 months, while "
            f"external interest continues ({external} item(s)). A refresh may be due."
        )
    else:
        band = "Covered"
        why = (
            f"{coverage.theme} is {int_pct:.0f}% of our coverage against {ext_pct:.0f}% of the external "
            f"conversation ({internal} internal vs {external} external); coverage is broadly proportionate."
        )
    return band, why


def gap_report(min_external: int = 2) -> Dict[str, Any]:
    """A serialisable summary for the dashboard and the CLI."""
    gaps = analyse_gaps(min_external=min_external)
    bands: Dict[str, int] = {}
    for coverage in gaps:
        bands[coverage.band] = bands.get(coverage.band, 0) + 1
    return {
        "mission": MISSION["summary"],
        "generated_at": now_local().isoformat(),
        "themes_analysed": len(gaps),
        "bands": bands,
        "gaps": [coverage.__dict__ for coverage in gaps],
    }
