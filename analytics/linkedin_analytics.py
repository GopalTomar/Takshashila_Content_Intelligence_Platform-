"""LinkedIn analytics: what has worked, what has not, and what that implies.

Every figure is computed from the ingested exports. Where the export does not carry a
field — posting time is absent from the official page export, for instance — the metric
reports the sample it could actually use rather than filling the gap.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any, Dict, List, Optional

from database import db
from utils.dates import now_local, parse_datetime
from utils.logging_utils import get_logger
from utils.text import weighted_themes

log = get_logger(__name__)
DAY_ORDER = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _posts(where: str = "", params: tuple = ()) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM linkedin_posts"
    if where:
        sql += f" WHERE {where}"
    return db.rows_to_dicts(db.query(sql, params))


def _mean(values: List[float]) -> float:
    clean = [value for value in values if value is not None]
    return round(statistics.fmean(clean), 4) if clean else 0.0


def _median(values: List[float]) -> float:
    clean = [value for value in values if value is not None]
    return round(statistics.median(clean), 4) if clean else 0.0


def summary() -> Dict[str, Any]:
    posts = _posts()
    with_metrics = [post for post in posts if post.get("impressions") is not None]
    dates = [parse_datetime(post["posted_at"]) for post in posts if post.get("posted_at")]
    dates = [date for date in dates if date]
    return {
        "posts_total": len(posts),
        "posts_with_metrics": len(with_metrics),
        "impressions_total": round(sum(post["impressions"] or 0 for post in with_metrics)),
        "clicks_total": round(sum(post["clicks"] or 0 for post in with_metrics)),
        "reactions_total": round(sum(post["likes"] or 0 for post in with_metrics)),
        "comments_total": round(sum(post["comments"] or 0 for post in with_metrics)),
        "median_impressions": _median([post["impressions"] for post in with_metrics]),
        "median_engagement_rate": _median([post["engagement_rate"] for post in with_metrics]),
        "first_post": min(dates).date().isoformat() if dates else None,
        "last_post": max(dates).date().isoformat() if dates else None,
        "authors": len({post["author"] for post in posts if post.get("author")}),
    }


def by_day_of_week() -> List[Dict[str, Any]]:
    """Median engagement by weekday. Median resists the pull of one viral post."""
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for post in _posts("posted_at IS NOT NULL"):
        posted = parse_datetime(post["posted_at"])
        if posted:
            buckets[posted.strftime("%A")].append(post)
    rows = []
    for day in DAY_ORDER:
        items = buckets.get(day, [])
        measured = [item for item in items if item.get("engagement_rate") is not None]
        rows.append(
            {
                "day": day,
                "posts": len(items),
                "measured": len(measured),
                "median_impressions": _median([item["impressions"] for item in items]),
                "median_engagement_rate": _median([item["engagement_rate"] for item in items]),
                "mean_reactions": _mean([item["likes"] for item in items]),
            }
        )
    return rows


def by_hour() -> Dict[str, Any]:
    """Engagement by posting hour, using only posts that carry a timestamp."""
    buckets: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    sample = 0
    for post in _posts("posted_at IS NOT NULL"):
        posted = parse_datetime(post["posted_at"])
        if not posted or (posted.hour == 0 and posted.minute == 0):
            continue  # date-only rows from the page export carry no real hour
        buckets[posted.hour].append(post)
        sample += 1
    rows = [
        {
            "hour": hour,
            "posts": len(items),
            "median_impressions": _median([item["impressions"] for item in items]),
            "median_engagement_rate": _median([item["engagement_rate"] for item in items]),
            "mean_reactions": _mean([item["likes"] for item in items]),
        }
        for hour, items in sorted(buckets.items())
    ]
    return {
        "rows": rows,
        "sample_size": sample,
        "note": (
            "Computed from posts whose export carried a timestamp. The official page export "
            "records dates only, so this view uses the scraped inventory."
        ),
    }


def by_author(min_posts: int = 3) -> List[Dict[str, Any]]:
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for post in _posts("author IS NOT NULL AND author != ''"):
        buckets[post["author"]].append(post)
    rows = [
        {
            "author": author,
            "posts": len(items),
            "median_impressions": _median([item["impressions"] for item in items]),
            "median_engagement_rate": _median([item["engagement_rate"] for item in items]),
            "total_impressions": round(sum(item["impressions"] or 0 for item in items)),
        }
        for author, items in buckets.items()
        if len(items) >= min_posts
    ]
    return sorted(rows, key=lambda row: -row["median_engagement_rate"])


MEDIA_FORMATS = {"image", "video", "document", "text", "article", "poll", "carousel"}


def format_label(post: Dict[str, Any]) -> str:
    """Resolve a post's format.

    The page export stores sponsorship ("Organic") in `post_type` and only sometimes fills
    `content_type`; the scraped inventory stores the real media type. Image and document
    counts are the last resort.
    """
    content_type = (post.get("content_type") or "").strip().lower()
    if content_type in MEDIA_FORMATS:
        return content_type.title()
    post_type = (post.get("post_type") or "").strip().lower()
    if post_type in MEDIA_FORMATS:
        return post_type.title()
    if (post.get("n_documents") or 0) > 0:
        return "Document"
    if (post.get("n_images") or 0) > 0:
        return "Image"
    # A post with no media and no recorded type is a plain text post, not "unclassified".
    return "Text post"


def by_format() -> List[Dict[str, Any]]:
    """Format performance. `measured` counts the posts that carry engagement metrics."""
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for post in _posts():
        buckets[format_label(post)].append(post)
    rows = []
    for label, items in buckets.items():
        measured = [item for item in items if item.get("engagement_rate") is not None]
        rows.append(
            {
                "format": label,
                "posts": len(items),
                "measured": len(measured),
                "median_impressions": _median([item["impressions"] for item in measured]),
                "median_engagement_rate": _median([item["engagement_rate"] for item in measured]),
                "median_clicks": _median([item["clicks"] for item in measured]),
            }
        )
    return sorted(rows, key=lambda row: -row["posts"])


def theme_performance(min_posts: int = 2) -> List[Dict[str, Any]]:
    """Engagement by research theme — the bridge between marketing and research."""
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for post in _posts():
        themes = db.loads(post.get("themes"), [])
        if not themes and post.get("title"):
            themes = weighted_themes(post["title"], "")
        for theme in themes or ["Unclassified"]:
            buckets[theme].append(post)
    rows = [
        {
            "theme": theme,
            "posts": len(items),
            "measured": len([item for item in items if item.get("engagement_rate") is not None]),
            "median_impressions": _median([item["impressions"] for item in items]),
            "median_engagement_rate": _median([item["engagement_rate"] for item in items]),
            "total_impressions": round(sum(item["impressions"] or 0 for item in items)),
        }
        for theme, items in buckets.items()
        if len(items) >= min_posts
    ]
    return sorted(rows, key=lambda row: -row["median_engagement_rate"])


def growth_trend(window_days: int = 30) -> List[Dict[str, Any]]:
    """Daily page metrics, from the Metrics sheet of the page export."""
    rows = db.rows_to_dicts(db.query("SELECT * FROM linkedin_daily ORDER BY metric_date"))
    return rows[-window_days:] if window_days else rows


def content_decay(recent_days: int = 90) -> Dict[str, Any]:
    """Compare the recent window against everything before it."""
    cutoff = (now_local() - timedelta(days=recent_days)).isoformat()
    recent = _posts("posted_at >= ?", (cutoff,))
    earlier = _posts("posted_at < ?", (cutoff,))
    recent_engagement = _median([post["engagement_rate"] for post in recent])
    earlier_engagement = _median([post["engagement_rate"] for post in earlier])
    change = None
    if earlier_engagement:
        change = round((recent_engagement - earlier_engagement) / earlier_engagement * 100, 1)
    return {
        "window_days": recent_days,
        "recent_posts": len(recent),
        "earlier_posts": len(earlier),
        "recent_median_engagement": recent_engagement,
        "earlier_median_engagement": earlier_engagement,
        "change_percent": change,
        "recent_median_impressions": _median([post["impressions"] for post in recent]),
        "earlier_median_impressions": _median([post["impressions"] for post in earlier]),
    }


def top_posts(limit: int = 10, metric: str = "engagement_rate") -> List[Dict[str, Any]]:
    column = metric if metric in {"engagement_rate", "impressions", "clicks", "likes"} else "engagement_rate"
    rows = db.query(
        f"SELECT * FROM linkedin_posts WHERE {column} IS NOT NULL AND title IS NOT NULL ORDER BY {column} DESC LIMIT ?",
        (limit,),
    )
    return db.rows_to_dicts(rows)


def underperforming_themes(min_posts: int = 3) -> List[Dict[str, Any]]:
    rows = theme_performance(min_posts=min_posts)
    if not rows:
        return []
    overall = _median([row["median_engagement_rate"] for row in rows])
    return [row for row in rows if row["median_engagement_rate"] < overall * 0.7]


def posting_frequency(weeks: int = 12) -> List[Dict[str, Any]]:
    cutoff = (now_local() - timedelta(weeks=weeks)).isoformat()
    counter: Counter = Counter()
    for post in _posts("posted_at >= ?", (cutoff,)):
        posted = parse_datetime(post["posted_at"])
        if posted:
            year, week, _ = posted.isocalendar()
            counter[f"{year}-W{week:02d}"] += 1
    return [{"week": week, "posts": count} for week, count in sorted(counter.items())]


def recommendations() -> List[Dict[str, Any]]:
    """Recommendations expressed as observations with the numbers that produced them."""
    output: List[Dict[str, Any]] = []
    days = [row for row in by_day_of_week() if row["posts"] >= 3]
    if days:
        best = max(days, key=lambda row: row["median_engagement_rate"])
        worst = min(days, key=lambda row: row["median_engagement_rate"])
        output.append(
            {
                "area": "Posting day",
                "observation": (
                    f"{best['day']} carries the highest median engagement rate "
                    f"({best['median_engagement_rate']:.3f} across {best['posts']} posts); "
                    f"{worst['day']} the lowest ({worst['median_engagement_rate']:.3f})."
                ),
                "implication": f"Scheduling flagship items on {best['day']} may lift reach, though the sample is small.",
                "evidence": {"best": best, "worst": worst},
            }
        )

    formats = [row for row in by_format() if row["measured"] >= 5]
    if formats:
        best_format = max(formats, key=lambda row: row["median_engagement_rate"])
        output.append(
            {
                "area": "Format",
                "observation": (
                    f"{best_format['format']} posts show the highest median engagement rate "
                    f"({best_format['median_engagement_rate']:.3f} across {best_format['measured']} measured posts)."
                ),
                "implication": f"{best_format['format']} appears to suit this audience; other formats may need reworking.",
                "evidence": best_format,
            }
        )

    themes = theme_performance(min_posts=3)
    if themes:
        strongest = themes[0]
        output.append(
            {
                "area": "Theme",
                "observation": (
                    f"{strongest['theme']} leads on median engagement "
                    f"({strongest['median_engagement_rate']:.3f} across {strongest['posts']} posts)."
                ),
                "implication": "Research output on this theme has an audience already primed for it.",
                "evidence": strongest,
            }
        )
        weak = underperforming_themes()
        if weak:
            output.append(
                {
                    "area": "Under-performing themes",
                    "observation": "Themes below 70% of the median engagement rate: "
                    + ", ".join(f"{row['theme']} ({row['median_engagement_rate']:.3f})" for row in weak[:5]),
                    "implication": "Either the framing or the format may need to change before posting more on these.",
                    "evidence": weak[:5],
                }
            )

    decay = content_decay()
    if decay["change_percent"] is not None:
        direction = "higher" if decay["change_percent"] >= 0 else "lower"
        output.append(
            {
                "area": "Trend",
                "observation": (
                    f"Median engagement over the last {decay['window_days']} days is "
                    f"{abs(decay['change_percent'])}% {direction} than the earlier period "
                    f"({decay['recent_posts']} recent posts against {decay['earlier_posts']})."
                ),
                "implication": "Treat as directional: posting mix and volume also changed over the period.",
                "evidence": decay,
            }
        )

    authors = by_author()
    if authors:
        output.append(
            {
                "area": "Author",
                "observation": (
                    f"{authors[0]['author']} records the highest median engagement rate "
                    f"({authors[0]['median_engagement_rate']:.3f} across {authors[0]['posts']} posts)."
                ),
                "implication": "Author here means the account that published, not necessarily the researcher who wrote the work.",
                "evidence": authors[0],
            }
        )
    return output


def refresh_analytics_cache() -> Dict[str, Any]:
    """Compute everything once and cache it in app_state for the dashboard."""
    payload = {
        "summary": summary(),
        "by_day": by_day_of_week(),
        "by_hour": by_hour(),
        "by_author": by_author(),
        "by_format": by_format(),
        "themes": theme_performance(),
        "decay": content_decay(),
        "frequency": posting_frequency(),
        "recommendations": recommendations(),
        "computed_at": now_local().isoformat(),
    }
    db.set_state("analytics_cache", payload)
    return payload


def cached_analytics(max_age_minutes: int = 120) -> Dict[str, Any]:
    cached = db.get_state("analytics_cache", None)
    if cached:
        computed = parse_datetime(cached.get("computed_at"))
        if computed and (now_local() - computed).total_seconds() < max_age_minutes * 60:
            return cached
    return refresh_analytics_cache()
