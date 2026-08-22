"""Weekly content planner.

The plan is assembled by rules from four evidence sources — the calendar, correlated news,
knowledge-base coverage and LinkedIn performance — and only then, optionally, handed to the
language model to phrase. If an item has no evidence it is not created; empty days say so.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from analytics import linkedin_analytics as la
from config.settings import settings
from database import db
from llm import groq_client
from news.correlate import CorrelationResult, assess_policy_relevance, policy_triage, top_correlated_news
from planner import editorial as ed
from rag.retriever import Retriever
from utils.dates import iso_week, now_local, parse_datetime, week_bounds
from utils.logging_utils import get_logger
from utils.text import dedupe_preserve_order

log = get_logger(__name__)
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# The editorial calendar runs Monday–Friday only; the marketing team does not schedule
# weekend publishing. WEEKDAYS drives the plan while DAYS is kept for backward compatibility.
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]


@dataclass
class PlanItem:
    day: str
    date: str
    topic: str
    content_type: str
    reason: str
    priority: str
    audience: str
    suggested_author: str
    related_publication: Optional[str] = None
    related_event: Optional[str] = None
    estimated_impact: str = "Not estimated — no comparable history"
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    source: str = "rules"
    # --- editorial layer (v13); all optional, default-empty for backward compatibility ---
    bucket: Optional[str] = None
    editorial_score: Optional[float] = None
    editorial_components: Dict[str, float] = field(default_factory=dict)
    why_now: Optional[str] = None
    why_takshashila: Optional[str] = None
    supporting_articles: List[Dict[str, Any]] = field(default_factory=list)
    supporting_linkedin: List[Dict[str, Any]] = field(default_factory=list)
    supporting_oped: List[Dict[str, Any]] = field(default_factory=list)
    suggested_expert: Optional[str] = None
    suggested_format: Optional[str] = None
    suggested_cta: Optional[str] = None
    estimated_effort: Optional[str] = None
    confidence: Optional[str] = None
    publishing_deadline: Optional[str] = None
    mission_area: Optional[str] = None
    keywords: List[str] = field(default_factory=list)
    evidence_summary: Optional[str] = None
    # --- v17: explainable confidence, editorial angle, priority, marketing brief ---
    editorial_priority: Optional[str] = None
    editorial_angle: Optional[str] = None
    confidence_breakdown: Dict[str, int] = field(default_factory=dict)
    overall_confidence: Optional[int] = None
    expert_reason: Optional[str] = None
    marketing_brief: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _is_publishable_event(event: Dict[str, Any]) -> bool:
    """Whether a calendar event belongs in a *content* pipeline.

    Internal meetings — stand-ups, syncs, 1:1s, "red scrub" and the like — are operational,
    not publishable, and polluted the weekly plan. An event qualifies only if it is a
    publishable type or has an external audience, and never if its title matches the
    configurable noise blocklist. Controlled by PLANNER_EXCLUDE_INTERNAL (default on).
    """
    if not settings.planner_exclude_internal:
        return True
    title = str(event.get("title") or "").lower()
    for marker in settings.planner_event_noise:
        marker = marker.strip().lower()
        if marker and marker in title:
            return False
    event_type = str(event.get("event_type") or "").strip()
    audience = str(event.get("audience") or "").strip().lower()
    programme = str(event.get("programme") or "").strip()
    # Internal and internal-facing research meetings are never publishable content.
    if event_type in {"Internal", "Research Meeting"}:
        return False
    if event_type in set(settings.planner_publishable_event_types):
        return True
    # A programme-tagged event (an ECC/GCPP/PGP cohort session, a Geospatial workshop, a
    # public lecture) is public-facing and marketing-relevant even when its title is generic
    # and the calendar records no external attendees — which is why the public Policy School
    # calendar previously contributed nothing. Programme detection needs strong title evidence,
    # so internal stand-ups never acquire one and cannot slip through here.
    if programme:
        return True
    return audience == "external"


def _upcoming_events(start: datetime, end: datetime, horizon_days: int = 21) -> List[Dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM events WHERE start_at IS NOT NULL AND start_at >= ? AND start_at <= ? ORDER BY start_at",
        (start.isoformat(), (end + timedelta(days=horizon_days)).isoformat()),
    )
    events = db.rows_to_dicts(rows)
    return [event for event in events if _is_publishable_event(event)]


def _event_lead_days(event: Dict[str, Any]) -> int:
    """Recommended promotional lead time for an event, by type, from settings."""
    etype = str(event.get("event_type") or "").strip()
    by_type = getattr(settings, "promote_lead_days_by_type", {}) or {}
    if etype in by_type:
        try:
            return int(by_type[etype])
        except (TypeError, ValueError):
            pass
    return int(getattr(settings, "promote_lead_days", 7))


def _event_why_it_matters(event: Dict[str, Any]) -> str:
    """A plain, non-invented reason the event matters for marketing, by type."""
    etype = str(event.get("event_type") or "").strip().lower()
    programme = str(event.get("programme") or "").strip()
    title = str(event.get("title") or "this event").strip()
    if "course" in etype or "workshop" in etype or programme:
        return (
            f"A Takshashila programme session ({programme or etype or 'course'}) — promotion "
            f"drives applications and fills the cohort. Register/apply links should go out early."
        )
    if "podcast" in etype:
        return "A new podcast episode — a timely promo post drives listens while the topic is fresh."
    if "webinar" in etype or "talk" in etype or "lecture" in etype or "public" in etype:
        return "A public-facing event — promotion drives registrations, live attendance and reach."
    return f"An upcoming public-facing item ({title}) worth promoting to the institution's audience."


def build_event_items(
    events: List[Dict[str, Any]],
    start: datetime,
    end: datetime,
    dates_by_day: Dict[str, str],
    analytics: Dict[str, Any],
) -> Dict[str, List["PlanItem"]]:
    """Turn upcoming publishable events into first-class promotion items, keyed by weekday.

    An event is placed on the day the marketing team should *act*:
      * if the event falls inside this plan week (Mon–Sun), it is surfaced on its own day —
        this is what makes weekend events appear on Saturday/Sunday;
      * if the event is later (next week, within the promotion horizon), a "prepare promotion"
        reminder is placed `lead_days` before it, when that lead day lands inside this week.

    Only publishable events reach here (internal meetings are already filtered upstream), so
    genuine programmes, workshops, public events, talks, webinars and podcasts surface while
    "red scrub"/stand-up noise never does. Each item carries the event title, date/time, why
    it matters for marketing, and the recommended promotional lead time. Nothing is invented:
    if there are no publishable events, no items are produced.
    """
    week_days = list(dates_by_day.keys())  # Monday..Sunday for this plan
    day_index = {dates_by_day[day]: day for day in week_days}  # isodate -> weekday name
    per_day: Dict[str, List[PlanItem]] = {day: [] for day in week_days}

    max_total = int(getattr(settings, "planner_max_events", 6))
    max_per_day = int(getattr(settings, "planner_max_events_per_day", 2))
    urgent_days = int(getattr(settings, "promote_urgent_days", 3))
    soon_days = int(getattr(settings, "promote_soon_days", 7))

    week_start_date = start.date()
    week_end_date = (end - timedelta(days=1)).date()  # Sunday of this plan week
    today = now_local().date()

    seen: set = set()
    produced = 0

    for event in events:
        if produced >= max_total:
            break
        parsed = parse_datetime(event.get("start_at"))
        if not parsed:
            continue
        ev_date = parsed.date()
        if ev_date < today:
            continue  # already past
        # De-duplicate by event identity so an event is never placed twice.
        key = str(event.get("uid") or event.get("id") or event.get("url") or (event.get("title"), event.get("start_at")))
        if key in seen:
            continue

        lead_days = _event_lead_days(event)
        ideal_start = ev_date - timedelta(days=lead_days)  # day promotion should begin
        # Decide the action day and how the item reads:
        #   * event in this week            -> surface on the event's own day (incl. weekend)
        #   * promo should start this week  -> a "prepare promotion" reminder on the start day
        #   * event further out (in horizon)-> a "plan ahead" heads-up at the top of the week
        if week_start_date <= ev_date <= week_end_date:
            action_date, mode = ev_date, "event_day"
        elif ideal_start <= week_end_date:
            # Promotion should begin within this week (clamp into the week if we are already past
            # the ideal start, so it surfaces now rather than being missed).
            action_date, mode = max(ideal_start, week_start_date), "reminder"
        else:
            # The event is beyond this week and its promo window has not opened yet, but it is
            # within the horizon — surface a low-priority heads-up so marketing can plan ahead
            # rather than leaving the week blank with a real event pending.
            action_date, mode = week_start_date, "headsup"

        action_iso = action_date.isoformat()
        day_name = day_index.get(action_iso)
        if not day_name:
            continue
        is_reminder = mode in {"reminder", "headsup"}
        # If the preferred day is full, a reminder/heads-up may spill to a later day in the week
        # so distinct upcoming events are all surfaced rather than silently capped. An event that
        # falls *on* its own day is never moved.
        if len(per_day[day_name]) >= max_per_day:
            if mode == "event_day":
                continue
            start_idx = week_days.index(day_name)
            spilled = False
            for later in week_days[start_idx + 1:]:
                if len(per_day[later]) < max_per_day:
                    day_name, action_iso = later, dates_by_day[later]
                    spilled = True
                    break
            if not spilled:
                continue

        days_out = (ev_date - today).days
        if mode == "headsup":
            priority, epriority = "Medium", "P2 — plan promotion"
        elif days_out <= urgent_days:
            priority, epriority = "Critical", "P0 — promote now"
        elif days_out <= soon_days:
            priority, epriority = "High", "P1 — schedule promotion"
        else:
            priority, epriority = "Medium", "P2 — plan promotion"

        when_str = parsed.strftime("%a %d %b %Y, %H:%M") if (parsed.hour or parsed.minute) else parsed.strftime("%a %d %b %Y")
        title = str(event.get("title") or "Untitled event").strip()
        why = _event_why_it_matters(event)
        lead_note = (
            f"Recommended lead time: start promoting ~{lead_days} day(s) before "
            f"({(ev_date - timedelta(days=lead_days)).isoformat()})."
        )
        topic = (f"Prepare promotion: {title}" if is_reminder else f"Promote: {title}")
        themes = db.loads(event.get("themes"), []) if event.get("themes") else []
        mission_area = themes[0] if themes else None

        item = PlanItem(
            day=day_name,
            date=action_iso,
            topic=topic,
            content_type="Event promotion",
            reason=(
                f"Upcoming Takshashila event on {when_str}. {why} "
                + ("Prepare promotion now so it goes out with enough runway. " if is_reminder else "")
                + lead_note
            ),
            priority=priority,
            audience="Policy and media audience",
            suggested_author=event.get("organizer") or event.get("speaker") or "Marketing team",
            related_event=f"{title} — {when_str}",
            related_publication=None,
            estimated_impact=_impact_estimate(mission_area, "Event promotion", analytics),
            evidence=[
                {
                    "title": f"{title} ({when_str})",
                    "url": event.get("url") or event.get("html_link"),
                    "type": "calendar event",
                    "source_type": "calendar",
                }
            ],
            source="calendar",
            bucket="Event Promotion",
            editorial_priority=epriority,
            why_now=(
                f"The event is {days_out} day(s) away"
                + (" — promote immediately." if days_out <= soon_days else " — schedule promotion.")
            ),
            why_takshashila=why,
            mission_area=mission_area,
            keywords=themes,
            suggested_format="Event promo carousel" if not is_reminder else "Save-the-date post",
            suggested_cta="Register / apply / listen — drive action before the date.",
            estimated_effort="Low — promote existing event; no drafting from scratch.",
            publishing_deadline=action_iso,
            evidence_summary="1 calendar event · promotion opportunity (no external news required).",
            marketing_brief={
                "editorial_hook": f"{title} is coming up on {when_str}. {why}",
                "evidence_to_cite": [f"{title} ({when_str})"],
                "recommended_format": "Event promo carousel" if not is_reminder else "Save-the-date post",
                "target_audience": "Prospective participants, policy and media audience",
                "why_now": lead_note,
            },
        )
        per_day[day_name].append(item)
        seen.add(key)
        produced += 1

    return per_day


def _impact_estimate(theme: Optional[str], content_type: Optional[str], analytics: Dict[str, Any]) -> str:
    """Impact expressed as observed history, never as a forecast."""
    themes = {row["theme"]: row for row in analytics.get("themes", [])}
    formats = {row["format"]: row for row in analytics.get("by_format", [])}
    if theme and theme in themes and themes[theme].get("measured", 0) >= 3:
        row = themes[theme]
        return (
            f"Past posts on {theme}: median {int(row['median_impressions'])} impressions, "
            f"engagement rate {row['median_engagement_rate']:.3f} (n={row['measured']})"
        )
    if content_type and content_type in formats and formats[content_type].get("measured", 0) >= 5:
        row = formats[content_type]
        return (
            f"Past {content_type} posts: median {int(row['median_impressions'])} impressions, "
            f"engagement rate {row['median_engagement_rate']:.3f} (n={row['measured']})"
        )
    return "Not estimated — no comparable history in the analytics export"


def _speaker_or_author(event: Optional[Dict[str, Any]], evidence: List[Dict[str, Any]]) -> str:
    if event:
        speakers = db.loads(event.get("speakers"), [])
        if speakers:
            return speakers[0]
        if event.get("organizer") and "@" in str(event["organizer"]) and "group.calendar" not in str(event["organizer"]):
            return str(event["organizer"]).split("@")[0].replace(".", " ").title()
    for item in evidence:
        if item.get("author"):
            return str(item["author"])
    return "Unassigned — no author recorded in the evidence"


_FORMAT_BY_MISSION = {
    "Geospatial": "Map or data explainer thread",
    "Semiconductors": "Explainer thread",
    "Artificial Intelligence": "Explainer thread",
    "Space": "Explainer thread with visual",
    "Defence & Military": "Analysis thread",
    "China Studies": "Analysis thread",
    "Economic Policy": "Data-led explainer",
    "Climate & Energy": "Infographic explainer",
}

# A rotation of publishable formats, so the week is not "three explainers a day". The planner
# draws from this pool to diversify content type across the calendar while still respecting
# any mission-preferred format.
_FORMAT_ROTATION = [
    "LinkedIn carousel", "Research thread", "Policy explainer", "Podcast clip",
    "Newsletter note", "Infographic / data card", "Blog post", "Research summary",
]


def _suggested_format(mission_area: Optional[str]) -> str:
    return _FORMAT_BY_MISSION.get(mission_area or "", "Thread or short explainer")


def _diverse_format(mission_area: Optional[str], used: Dict[str, int]) -> str:
    """Choose a format that keeps the week varied: prefer the mission's natural format, but if
    it (or any format) is already used a lot this week, rotate to the least-used alternative."""
    preferred = _FORMAT_BY_MISSION.get(mission_area or "")
    if preferred and used.get(preferred, 0) == 0:
        used[preferred] = used.get(preferred, 0) + 1
        return preferred
    choice = min(_FORMAT_ROTATION, key=lambda fmt: (used.get(fmt, 0), _FORMAT_ROTATION.index(fmt)))
    used[choice] = used.get(choice, 0) + 1
    return choice


def _freshness_note(pubs: Sequence[Dict[str, Any]]) -> Optional[str]:
    """If the best supporting publication is old, advise an update/refresh rather than a
    straight republish — a two-year-old brief is a 'revisit', not fresh content."""
    for pub in pubs:
        created = parse_datetime(pub.get("created_at"))
        if created:
            age_days = (now_local() - created).days
            if age_days > 540:
                return f"Closest publication is ~{age_days // 365} year(s) old — frame as an update/refresh, not a fresh publish."
            return None
    return None


def _suggested_cta(bucket: str) -> str:
    if bucket == ed.BUCKET_STRONG:
        return "Publish this week; link to the cited Takshashila work."
    if bucket == ed.BUCKET_CONSIDER:
        return "Assign for editorial review, then draft from the cited work."
    return "Keep tracking; revisit if the story develops."


def _split_related(retriever: Retriever, headline: str, top_k: int = 8):
    """Retrieve internal matches for an article and split them by evidence kind.

    Returns (related, research, opeds, linked, events). Calendar events and internal
    operational chatter (TankScrub, Office Holiday, PGP logistics, …) are dropped entirely —
    they are never valid evidence for a *content* recommendation. Each citation is enriched
    with the document's themes and author so relevance and expertise can be judged. Crucially,
    calendar events and LinkedIn posts are never placed in `research`, so they can no longer be
    surfaced as the "supporting publication".
    """
    related = retriever.similar_documents(headline, top_k=top_k)
    uuids = [item.doc_uuid for item in related]
    oped_uuids: set = set()
    meta: Dict[str, Dict[str, Any]] = {}
    if uuids:
        placeholders = ",".join("?" for _ in uuids)
        for row in db.query(
            f"SELECT uuid, themes, keywords, author, department, content_type FROM documents WHERE uuid IN ({placeholders})",
            uuids,
        ):
            meta[row["uuid"]] = {
                "themes": db.loads(row["themes"], []),
                "keywords": db.loads(row["keywords"], []),
                "author": row["author"],
                "department": row["department"],
            }
            # An op-ed is recognised whether it was tagged via department='OpEd' (the op-ed
            # ingester) or content_type='OpEd' (crawled op-ed listing pages classified by URL).
            # Keying off only one column meant crawled op-eds were never counted as op-ed
            # evidence — the retrieval half of Pranay's op-ed fix.
            if (row["department"] or "") == "OpEd" or (row["content_type"] or "") == "OpEd":
                oped_uuids.add(row["uuid"])

    research, opeds, linked, events = [], [], [], []
    noise = settings.planner_event_noise
    for item in related:
        citation = item.citation()
        info = meta.get(item.doc_uuid, {})
        citation["themes"] = info.get("themes", [])
        citation["keywords"] = info.get("keywords", [])
        citation["author"] = info.get("author") or citation.get("author")
        citation["rerank_score"] = item.score
        title = citation.get("title") or ""
        kind = ed.evidence_kind(citation, oped_uuids)
        # Internal operational noise never counts as evidence.
        if ed.is_internal_noise_text(title, noise):
            continue
        if kind == "event":
            continue  # calendar events are not content evidence
        if kind == "linkedin":
            linked.append(citation)
        elif kind == "oped":
            opeds.append(citation)
        elif kind == "publication":
            research.append(citation)
    return related, research, opeds, linked, events


def _policy_for(article: Dict[str, Any], research_evidence, analytics) -> Dict[str, Any]:
    """Reuse the existing policy-fit scorer over *research* evidence only — never LinkedIn or
    calendar — so research_match and internal_depth reflect genuine internal work."""
    documents = [
        {**cit, "rerank_score": cit.get("rerank_score", cit.get("score", 0.0))}
        for cit in research_evidence
    ]
    shim = CorrelationResult(article=article, documents=documents)
    return assess_policy_relevance(article, shim)


def _news_candidates(limit: int = 30) -> List[Dict[str, Any]]:
    """The pool of recent, correlated articles to run through the editorial engine.

    Broader than before (min band 'Monitor') because the editorial engine — not the policy
    band — now decides what is publishable, and it needs to see the weak items in order to
    reject them with a reason.
    """
    triaged = policy_triage(limit=limit, min_band=None)
    pool = triaged or top_correlated_news(limit=limit)
    fresh: List[Dict[str, Any]] = []
    seen: set = set()
    for article in pool:
        if article["id"] in seen:
            continue
        seen.add(article["id"])
        published = parse_datetime(article.get("published_at"))
        if published and (now_local() - published).days > 14:
            continue
        fresh.append(article)
    return fresh


def _recently_recommended(reference: datetime, cooldown_weeks: int) -> Dict[str, Any]:
    """News IDs, story URLs and lead-topic keys recommended as Strong/Worth in the prior
    `cooldown_weeks` weeks, so the same story is not re-recommended week after week.

    Pranay flagged the W32→W33 roadmaps repeating the same items. The recent-news pool spans
    ~14 days, so an article naturally survives into the next week's pool; without this memory
    it would be recommended again. Returns three sets the scheduler consults before placing an
    item. Reads the persisted `planner_runs`, so it is self-contained and needs no new state.
    """
    empty = {"news_ids": set(), "urls": set(), "topics": set()}
    if cooldown_weeks <= 0:
        return empty
    prior_weeks = {
        iso_week(week_bounds(reference - timedelta(weeks=offset))[0])
        for offset in range(1, cooldown_weeks + 1)
    }
    if not prior_weeks:
        return empty
    news_ids: set = set()
    urls: set = set()
    topics: set = set()
    placeholders = ",".join("?" for _ in prior_weeks)
    rows = db.query(
        f"SELECT payload FROM planner_runs WHERE week IN ({placeholders}) ORDER BY generated_at DESC",
        list(prior_weeks),
    )
    seen_weeks: set = set()
    for row in rows:
        payload = db.loads(row["payload"], None)
        if not payload:
            continue
        week_id = payload.get("week")
        if week_id in seen_weeks:  # only the latest run per prior week
            continue
        seen_weeks.add(week_id)
        for day in payload.get("days", []):
            for item in day.get("items", []):
                if item.get("bucket") not in (ed.BUCKET_STRONG, ed.BUCKET_CONSIDER):
                    continue
                for ev in item.get("evidence", []):
                    if ev.get("type") == "news":
                        if ev.get("id"):
                            news_ids.add(ev["id"])
                        if ev.get("url"):
                            urls.add(ev["url"])
    return {"news_ids": news_ids, "urls": urls, "topics": topics}


def build_week_plan(reference: Optional[datetime] = None, use_llm: bool = False, model: Optional[str] = None) -> Dict[str, Any]:
    """Build the plan for the week containing `reference` (default: this week)."""
    db.init_db()
    start, end = week_bounds(reference)
    analytics = la.cached_analytics()
    retriever = Retriever()
    # Stories recommended in recent prior weeks, so the same item is not repeated week to week.
    recent = _recently_recommended(reference or now_local(), settings.planner_repeat_cooldown_weeks)

    dates = {DAYS[index]: (start + timedelta(days=index)).date().isoformat() for index in range(7)}
    slots: Dict[str, List[PlanItem]] = {day: [] for day in DAYS}

    # ------------------------------------------------------------ calendar --
    # Calendar ingestion stays fully working and events are still counted, but this content
    # planner no longer emits standalone "Promote:"/"Recap:" event items (hackathons, course
    # weeks, West Asia promos, internal sessions). Per Pranay's review these are marketing
    # logistics, not research-and-news editorial opportunities, and cluttered the plan. An
    # event now only matters if it coincides with a genuine research + current-news angle, which
    # the news pathway below already surfaces on the merits; the raw event is not itself content.
    events = _upcoming_events(start, end)

    # ---------------------------------------------------------------- news --
    # The editorial engine — not a raw similarity score — now decides what is publishable.
    # Candidates are clustered (so one event is recommended once, with supporting sources),
    # each is assessed on the full editorial rubric, and only Strong/Worth/Monitor items are
    # scheduled. Ignored items are kept, with the reason, for the roadmap's rejected appendix.
    ignored: List[Dict[str, Any]] = []
    monitor_scheduled = 0
    clusters = ed.cluster_candidates(_news_candidates(limit=30))
    # Assess each cluster by its strongest article; rank clusters by editorial score.
    assessed: List[Dict[str, Any]] = []
    for cluster in clusters:
        lead = max(cluster, key=lambda a: float(a.get("policy_score") or 0.0))
        # NOTE: _split_related returns its own (always-empty) events list as the 5th value.
        # Binding it to `events` here previously clobbered the calendar events list computed
        # above, which is why the roadmap reported "Events considered: 0". Bind to a throwaway.
        related, research, opeds, linked, _corr_events = _split_related(retriever, lead["headline"])
        # Only *topically relevant* publications count as a research base.
        qualifying = ed.qualifying_publications(lead, research, min_score=settings.min_evidence_score)
        research_docs = qualifying + opeds
        has_pub = bool(qualifying) or bool(opeds)
        if not related:
            assessment = ed.editorial_assessment(lead, {}, [], analytics, has_publication_evidence=False, research_docs=[])
        else:
            policy = _policy_for(lead, research_docs or research, analytics)
            assessment = ed.editorial_assessment(
                lead, policy, research_docs + linked, analytics,
                has_publication_evidence=has_pub, research_docs=research_docs,
            )
        assessed.append(
            {
                "lead": lead,
                "cluster": cluster,
                "related": related,
                "pubs": qualifying,
                "opeds": opeds,
                "linked": linked,
                "assessment": assessment,
            }
        )
    assessed.sort(key=lambda entry: entry["assessment"].score, reverse=True)

    # Week-level diversity trackers: keep format varied and avoid the same mission/expert on
    # consecutive days, so the output reads like a real editorial calendar rather than a list.
    format_used: Dict[str, int] = {}
    day_mission: Dict[str, Optional[str]] = {}
    day_expert: Dict[str, Optional[str]] = {}

    for entry in assessed:
        lead = entry["lead"]
        assessment = entry["assessment"]
        if assessment.bucket == ed.BUCKET_IGNORE:
            ignored.append(
                {
                    "headline": lead["headline"],
                    "url": lead.get("url"),
                    "source": lead.get("source"),
                    "bucket": assessment.bucket,
                    "reason": assessment.rejection_reason or "Did not meet the editorial threshold.",
                    "category": assessment.category,
                    "score": assessment.score,
                }
            )
            continue
        if assessment.bucket == ed.BUCKET_MONITOR:
            if monitor_scheduled >= 3:  # keep Monitor from flooding the schedule
                ignored.append(
                    {
                        "headline": lead["headline"],
                        "url": lead.get("url"),
                        "source": lead.get("source"),
                        "bucket": ed.BUCKET_MONITOR,
                        "reason": "Monitor bucket; capacity for the week already met.",
                        "category": assessment.category,
                        "score": assessment.score,
                    }
                )
                continue
            monitor_scheduled += 1

        # Cross-week de-duplication: only the *same article* (by id or URL) recommended in a
        # recent week is held back. Topic-prefix matching was dropped — it wrongly suppressed
        # distinct stories that merely shared a leading word, which emptied the following week.
        already = (
            lead["id"] in recent["news_ids"]
            or (lead.get("url") and lead["url"] in recent["urls"])
        )
        if already and assessment.bucket in (ed.BUCKET_STRONG, ed.BUCKET_CONSIDER):
            ignored.append(
                {
                    "headline": lead["headline"],
                    "url": lead.get("url"),
                    "source": lead.get("source"),
                    "bucket": assessment.bucket,
                    "reason": (
                        "Already recommended last week; held back to avoid repeating the same "
                        "story in consecutive plans."
                    ),
                    "category": assessment.category,
                    "score": assessment.score,
                }
            )
            continue

        priority = {
            ed.BUCKET_STRONG: "Critical",
            ed.BUCKET_CONSIDER: "High",
            ed.BUCKET_MONITOR: "Medium",
        }.get(assessment.bucket, "Medium")
        target_day = _diverse_day(slots, day_mission, day_expert, assessment.mission_area,
                                   assessment.suggested_expert, preferred=_best_day(analytics))
        pubs, linked, opeds = entry["pubs"], entry["linked"], entry["opeds"]
        supporting_articles = [
            {"headline": other["headline"], "url": other.get("url"), "source": other.get("source")}
            for other in entry["cluster"]
            if other["id"] != lead["id"]
        ]
        reason = (
            f"Editorial bucket: {assessment.bucket} (score {assessment.score}). "
            f"{assessment.why_takshashila}"
        )
        # Evidence ordered by internal-knowledge priority: the news trigger, then Takshashila
        # publications, then op-eds, then (last) LinkedIn. Calendar/noise is already excluded.
        evidence = [
            {"type": "news", "id": lead["id"], "title": lead["headline"], "url": lead.get("url"),
             "policy_band": lead.get("policy_band")},
            *pubs[:3],
            *opeds[:1],
            *linked[:1],
        ]
        # The "best supporting publication" is only ever a real publication or op-ed, and
        # never a junk auto-extracted title like "PowerPoint Presentation".
        clean_pubs = [p for p in pubs if not ed.is_junk_title(p.get("title"))]
        best_pool = clean_pubs or pubs
        best_publication = None
        if best_pool:
            best_publication = best_pool[0].get("title")
        elif opeds:
            best_publication = opeds[0].get("title")
        evidence_summary = (
            f"{len(pubs)} relevant publication(s), {len(opeds)} op-ed(s), {len(linked)} LinkedIn post(s), "
            f"{len(supporting_articles)} corroborating article(s)."
        )
        chosen_format = _diverse_format(assessment.mission_area, format_used)
        freshness = _freshness_note(pubs)
        why_now = assessment.why_now + (f" {freshness}" if freshness else "")
        # Complete the marketing brief the assessment started (format is the planner's call).
        brief = dict(assessment.marketing_brief or {})
        if brief:
            brief["recommended_format"] = chosen_format
            if freshness:
                brief["freshness"] = freshness
        day_mission[target_day] = assessment.mission_area
        day_expert[target_day] = assessment.suggested_expert
        slots[target_day].append(
            PlanItem(
                day=target_day,
                date=dates[target_day],
                topic=f"Explainer: {lead['headline'][:110]}",
                content_type=chosen_format,
                reason=reason,
                priority=priority,
                audience="Policy and media audience",
                suggested_author=assessment.suggested_expert,
                related_publication=best_publication,
                estimated_impact=_impact_estimate(assessment.mission_area, "Thread or short explainer", analytics),
                evidence=evidence,
                bucket=assessment.bucket,
                editorial_score=assessment.score,
                editorial_components=assessment.components,
                why_now=why_now,
                why_takshashila=assessment.why_takshashila,
                supporting_articles=supporting_articles[:4],
                supporting_linkedin=linked[:2],
                supporting_oped=opeds[:2],
                suggested_expert=assessment.suggested_expert,
                suggested_format=chosen_format,
                suggested_cta=_suggested_cta(assessment.bucket),
                estimated_effort=ed.estimate_effort(assessment.bucket, pubs + opeds),
                confidence=assessment.confidence,
                publishing_deadline=dates[target_day],
                mission_area=assessment.mission_area,
                keywords=assessment.keywords,
                evidence_summary=evidence_summary,
                editorial_priority=assessment.editorial_priority,
                editorial_angle=assessment.editorial_angle,
                confidence_breakdown=assessment.confidence_breakdown,
                overall_confidence=assessment.overall_confidence,
                expert_reason=assessment.expert_reason,
                marketing_brief=brief,
            )
        )

    # ------------------------------------------------------ event promotion --
    # Calendar events are a first-class planner input. Publishable upcoming events (never
    # internal meetings — those were filtered by _is_publishable_event) become promotion
    # items on the day marketing should act, including weekend events, even when no external
    # news matches. This is separate from the news pathway above and is what makes a day with
    # a real event non-empty. The raw `events` list feeds both this and the events_considered
    # count, and is no longer clobbered by the news loop.
    event_slots = build_event_items(events, start, end, dates, analytics)
    for _day, _items in event_slots.items():
        # Time-sensitive event promotions lead the day, then news-driven recommendations.
        slots[_day] = _items + slots[_day]
    events_promoted = sum(len(_items) for _items in event_slots.values())

    # Which days are emitted. Weekends are included by default so weekend events surface;
    # set PLANNER_INCLUDE_WEEKEND=false to restore the Monday–Friday-only view.
    output_days = DAYS if settings.planner_include_weekend else WEEKDAYS

    # ----------------------------------------------------------- analytics --
    # Engagement analytics are a *secondary* factor: they inform format and timing, never the
    # reason to select a topic. The old "Revisit <theme>: published work" filler was a pure
    # analytics pick with no current-news trigger — exactly the generic content Pranay flagged
    # in W33 — so it is no longer generated. A day with no news-and-research opportunity is
    # left honestly empty rather than filled with an evergreen "revisit".

    plan = {
        "week": iso_week(start),
        "week_start": start.date().isoformat(),
        "week_end": (end - timedelta(days=1)).date().isoformat(),
        "generated_at": now_local().isoformat(),
        "engine": "rules",
        "days": [
            {
                "day": day,
                "date": dates[day],
                "items": [item.to_dict() for item in slots[day]],
                "note": None if slots[day] else (
                    "No event or evidence-backed item for this day. Nothing has been invented to fill it."
                ),
            }
            for day in output_days
        ],
        "ignored": ignored,
        "inputs": {
            "events_considered": len(events),
            "events_promoted": events_promoted,
            "correlated_articles": len(top_correlated_news(limit=12)),
            "candidates_assessed": len(assessed),
            "recommended": sum(len(slots[day]) for day in output_days),
            "ignored_count": len(ignored),
            "analytics_computed_at": analytics.get("computed_at"),
            "knowledge_base_documents": int(db.scalar("SELECT COUNT(*) FROM documents")),
        },
    }

    if use_llm and groq_client.available():
        plan = _polish_with_llm(plan, model=model)

    db.execute(
        "INSERT INTO planner_runs(week, generated_at, engine, payload) VALUES (?,?,?,?)",
        (plan["week"], plan["generated_at"], plan["engine"], db.dumps(plan)),
    )
    return plan


def _best_day(analytics: Dict[str, Any]) -> str:
    days = [row for row in analytics.get("by_day", []) if row.get("measured", 0) >= 3]
    if not days:
        return "Tuesday"
    return max(days, key=lambda row: row["median_engagement_rate"])["day"]


def _least_loaded_day(slots: Dict[str, List[PlanItem]], preferred: str) -> str:
    if len(slots.get(preferred, [])) == 0:
        return preferred
    weekdays = WEEKDAYS
    return min(weekdays, key=lambda day: len(slots[day]))


def _diverse_day(
    slots: Dict[str, List["PlanItem"]],
    day_mission: Dict[str, Optional[str]],
    day_expert: Dict[str, Optional[str]],
    mission: Optional[str],
    expert: Optional[str],
    preferred: str,
) -> str:
    """Place an item on the weekday that keeps the calendar varied: fewest items first, then
    avoid repeating the same mission or expert already placed that day. Falls back gracefully
    once the week fills up, so nothing is ever dropped for lack of a 'perfect' day."""
    candidates = sorted(WEEKDAYS, key=lambda day: (len(slots[day]), 0 if day == preferred else 1))
    # First choice: a day that clashes on neither mission nor expert.
    for day in candidates:
        if day_mission.get(day) in (None, mission) and day_expert.get(day) in (None, expert):
            if day_mission.get(day) is None and day_expert.get(day) is None:
                return day
    # Second: any day that differs on both mission and expert.
    for day in candidates:
        if day_mission.get(day) != mission and day_expert.get(day) != expert:
            return day
    return candidates[0]


def _polish_with_llm(plan: Dict[str, Any], model: Optional[str] = None) -> Dict[str, Any]:
    """Lightly tighten the wording of topics and reasons, preserving every specific.

    The model must not strip the action ("Promote:", "Explainer:", "Recap:"), the concrete
    facts (dates, invitee counts, policy-fit scores, the named related publication), or make
    the entry vaguer. Earlier this rewrote good, specific entries into bland ones like
    "Upcoming research meeting"; the instructions below forbid exactly that, and the
    rules-based text is kept whenever the rewrite is shorter or drops a specific.
    """
    system = (
        "You lightly copy-edit content-plan entries for a policy think tank. For each entry you may tighten the "
        "wording of 'topic' and 'reason' ONLY. You MUST: keep the leading action word if present "
        "(Promote / Explainer / Recap / Revisit) exactly; keep every concrete fact given (dates, times, invitee "
        "counts, policy-fit band and score, the named related publication, engagement figures); keep the full "
        "subject of the item. You MUST NOT: remove specifics, generalise (never output vague phrases like "
        "'upcoming research meeting', 'scheduled event' or 'relevant policy fit'), add facts, or make the entry "
        "shorter than the original if that loses information. If you cannot improve an entry without losing "
        "detail, return it unchanged. "
        'Return JSON: {"items": [{"index": 0, "topic": "…", "reason": "…"}]}.'
    )
    flat = []
    for day in plan["days"]:
        for item in day["items"]:
            flat.append(
                {
                    "index": len(flat),
                    "topic": item["topic"],
                    "reason": item["reason"],
                    "type": item["content_type"],
                    "must_keep": {
                        "related_publication": item.get("related_publication"),
                        "related_event": item.get("related_event"),
                    },
                }
            )
    if not flat:
        return plan
    try:
        payload = groq_client.complete_json(db.dumps({"items": flat}), system=system, model=model)
        rewrites = {int(item["index"]): item for item in payload.get("items", []) if "index" in item}
        position = 0
        for day in plan["days"]:
            for item in day["items"]:
                rewrite = rewrites.get(position)
                if rewrite:
                    item["topic"] = _accept_rewrite(item["topic"], rewrite.get("topic", ""))
                    item["reason"] = _accept_rewrite(item["reason"], rewrite.get("reason", ""))
                    item["source"] = "rules+llm"
                position += 1
        plan["engine"] = "rules+llm"
    except Exception as exc:
        log.warning("LLM polishing skipped: %s", exc)
    return plan


# Action prefixes and vague phrases the polish must never introduce.
_ACTION_PREFIXES = ("Promote:", "Explainer:", "Recap:", "Revisit:")
_VAGUE_PHRASES = (
    "upcoming research meeting", "scheduled event", "relevant policy fit", "upcoming discussion",
    "upcoming event", "internal meeting", "a meeting", "an event",
)


def _accept_rewrite(original: str, candidate: str) -> str:
    """Keep the rewrite only if it preserves the action prefix and does not go vague.

    This is the guardrail that stops the model turning "Promote: [Research++] Brainstorming
    India's leverage options against China" into "India's leverage options against China" or a
    reason into "Upcoming research meeting". When in doubt, the original wins.
    """
    original = (original or "").strip()
    candidate = (candidate or "").strip()
    if not candidate:
        return original
    lowered = candidate.lower()
    # Reject if it introduces a vague placeholder phrase.
    if any(phrase in lowered for phrase in _VAGUE_PHRASES) and not any(p in lowered for p in ("http", "score", "invitee")):
        return original
    # If the original carried an action prefix, the rewrite must keep it.
    for prefix in _ACTION_PREFIXES:
        if original.startswith(prefix) and not candidate.startswith(prefix):
            return original
    # Reject a rewrite that is much shorter (likely dropped specifics).
    if len(candidate) < 0.6 * len(original):
        return original
    return candidate


def latest_plan(week: Optional[str] = None) -> Optional[Dict[str, Any]]:
    if week:
        row = db.query_one("SELECT payload FROM planner_runs WHERE week = ? ORDER BY generated_at DESC LIMIT 1", (week,))
    else:
        row = db.query_one("SELECT payload FROM planner_runs ORDER BY generated_at DESC LIMIT 1")
    return db.loads(row["payload"], None) if row else None


def content_opportunities(limit: int = 12) -> List[Dict[str, Any]]:
    """Under-covered, over-posted and uncovered themes, each with its counts."""
    analytics = la.cached_analytics()
    theme_rows = {row["theme"]: row for row in analytics.get("themes", [])}

    research_counts: Dict[str, int] = {}
    for row in db.query("SELECT themes FROM documents WHERE source_type IN ('website','pdf')"):
        for theme in db.loads(row["themes"], []):
            research_counts[theme] = research_counts.get(theme, 0) + 1

    event_counts: Dict[str, int] = {}
    for row in db.query("SELECT themes FROM events"):
        for theme in db.loads(row["themes"], []):
            event_counts[theme] = event_counts.get(theme, 0) + 1

    news_counts: Dict[str, int] = {}
    for row in db.query("SELECT themes FROM news_articles"):
        for theme in db.loads(row["themes"], []):
            news_counts[theme] = news_counts.get(theme, 0) + 1

    themes = dedupe_preserve_order(
        list(theme_rows) + list(research_counts) + list(event_counts) + list(news_counts)
    )
    opportunities: List[Dict[str, Any]] = []
    for theme in themes:
        posts = theme_rows.get(theme, {}).get("posts", 0)
        engagement = theme_rows.get(theme, {}).get("median_engagement_rate", 0.0)
        research = research_counts.get(theme, 0)
        events = event_counts.get(theme, 0)
        news = news_counts.get(theme, 0)

        if research and posts == 0:
            label, reading = "Under-promoted", f"{research} research items, no posts recorded"
        elif posts and research == 0:
            label, reading = "Unsupported by research", f"{posts} posts, no research document in the knowledge base"
        elif news and posts == 0:
            label, reading = "Live in the news, silent on the page", f"{news} recent articles, no posts recorded"
        elif posts >= 20 and engagement < 0.04:
            label, reading = "Over-posted", f"{posts} posts at a median engagement rate of {engagement:.3f}"
        elif events and posts < events:
            label, reading = "Events outpacing promotion", f"{events} events, {posts} posts"
        else:
            continue
        opportunities.append(
            {
                "theme": theme,
                "signal": label,
                "reading": reading,
                "posts": posts,
                "research_items": research,
                "events": events,
                "news_articles": news,
                "median_engagement_rate": engagement,
            }
        )
    return sorted(opportunities, key=lambda row: (-row["research_items"], -row["news_articles"]))[:limit]
