"""Correlation engine: which internal work each news item touches, and whether it is a
sound basis for policy work."""
from __future__ import annotations

import streamlit as st

from dashboard import components as ui
from dashboard.theme import page_header
from database import db
from llm import groq_client
from news.correlate import correlate_article, narrate_correlation, top_correlated_news
from news.ingest import recent_articles
from utils.dates import humanise
from utils.text import fix_mojibake


def render() -> None:
    page_header(
        "Correlation Engine",
        "News → internal work → policy fit",
        "Each match records its score and method. The engine also judges whether an article is a sound basis "
        "for policy work, and shows exactly how that judgement was reached.",
    )

    articles = recent_articles(limit=200)
    if not articles:
        ui.empty_state("No news articles held.", "Refresh the feeds from the Current News section first.")
        return

    ranked = {item["id"]: item for item in top_correlated_news(limit=200)}
    options = sorted(
        articles,
        key=lambda article: (-(ranked.get(article["id"], {}).get("links") or 0), article.get("published_at") or ""),
    )
    labels = {
        article["id"]: f"{fix_mojibake(article['headline'])[:90]} · {humanise(article.get('published_at'), '%d %b')} · "
        f"{(ranked.get(article['id'], {}).get('links') or 0)} link(s)"
        for article in options
    }
    selected_id = st.selectbox("Article", list(labels.keys()), format_func=lambda key: labels[key])
    article = next(item for item in articles if item["id"] == selected_id)

    ui.definition_table(
        [
            ("Headline", fix_mojibake(article["headline"])),
            ("Source", article.get("source") or "—"),
            ("Published", humanise(article.get("published_at"), "%d %b %Y, %H:%M")),
            ("Themes", ", ".join(db.loads(article.get("themes"), [])) or "—"),
            ("URL", article.get("url") or "—"),
        ]
    )
    if article.get("summary"):
        st.markdown(f"<div class='tk-muted'>{fix_mojibake(article['summary'])}</div>", unsafe_allow_html=True)

    ui.rule()
    use_llm = st.toggle("Add a written reading of the correlation (uses the language model)", value=False, disabled=not groq_client.available())
    with st.spinner("Correlating against the knowledge base…"):
        result = correlate_article(article)
        if use_llm and groq_client.available():
            result = narrate_correlation(result)

    # The policy judgement leads, because it is what the institution actually needs to decide.
    ui.eyebrow("Should this inform Takshashila's work?")
    ui.policy_gauge(result.policy)
    if result.policy:
        with st.expander("How this score was calculated", expanded=False):
            weights = result.policy["weights"]
            components = result.policy["components"]
            ui.definition_table(
                [
                    ("Internal research depth", f"{components['internal_depth']:.2f}  ×  weight {weights['internal_depth']:.2f}"),
                    ("Best research match", f"{components['research_match']:.2f}  ×  weight {weights['research_match']:.2f}"),
                    ("Theme fit with the corpus", f"{components['theme_fit']:.2f}  ×  weight {weights['theme_fit']:.2f}"),
                    ("Source quality", f"{components['source_quality']:.2f}  ×  weight {weights['source_quality']:.2f}  ({result.policy['source_tier']})"),
                    ("Recency", f"{components['recency']:.2f}  ×  weight {weights['recency']:.2f}"),
                    ("Weighted total", f"{result.policy['score']:.3f} / 1.00"),
                ]
            )
            st.caption(
                "Each component is derived from stored data, not from the language model, so the recommendation "
                "can be audited. Internal depth and research match are weighted most heavily because policy work "
                "rests on a body of existing analysis, not on a single news item."
            )

    if not result.has_evidence:
        ui.rule()
        st.warning("No supporting evidence found.")
        st.caption("Nothing in the knowledge base matches this article closely enough to be cited.")
        return

    if result.narrative:
        ui.panel("Reading", fix_mojibake(result.narrative).replace("\n", "<br>"), eyebrow_text=f"Generated · {result.engine}")

    ui.rule()
    columns = st.columns(3, gap="large")
    for column, (title, items, code) in zip(
        columns,
        [
            ("Research documents", result.documents, "R"),
            ("Calendar events", result.events, "E"),
            ("Past LinkedIn posts", result.linkedin_posts, "L"),
        ],
    ):
        with column:
            ui.eyebrow(title)
            if not items:
                ui.empty_state("No match above the threshold.")
            for index, item in enumerate(items, start=1):
                ui.coded_item(
                    code=f"{code}.{index:02d}",
                    title=fix_mojibake(item.get("title") or "(untitled)")[:90],
                    meta=f"score {item.get('rerank_score', item.get('score'))} · {item.get('method')}",
                    body=fix_mojibake(item.get("snippet", ""))[:240],
                    url=item.get("url"),
                )

    ui.rule()
    ui.eyebrow("Suggested actions")
    st.caption("Each suggestion is tied to the evidence beneath it; nothing here is generated without a source.")
    for index, suggestion in enumerate(result.suggestions, start=1):
        ui.coded_item(
            code=f"S.{index:02d}",
            title=fix_mojibake(suggestion["action"]),
            meta=f"{suggestion['format']} · confidence {suggestion['confidence']}",
            body=suggestion["reason"],
        )
        ui.evidence_block(suggestion.get("evidence", []), caption="Evidence for this suggestion")
