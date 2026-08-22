"""Reusable interface pieces built on the house style."""
from __future__ import annotations

import html
from typing import Any, Dict, Iterable, List, Optional

import streamlit as st


def _md(html_text: str) -> None:
    """Render an HTML block with Streamlit markdown, stripping the leading indentation that
    would otherwise make Streamlit treat the HTML as a code block (showing raw tags)."""
    lines = [line.strip() for line in html_text.strip().splitlines()]
    st.markdown("".join(lines), unsafe_allow_html=True)

from dashboard.theme import HAIRLINE, LLAMA, MARIGOLD, MUTED
from utils.dates import humanise


def eyebrow(text: str) -> None:
    st.markdown(f'<div class="tk-eyebrow">{html.escape(text)}</div>', unsafe_allow_html=True)


def rule() -> None:
    st.markdown('<div class="tk-rule"></div>', unsafe_allow_html=True)


def kpi(label: str, value: Any, context: Optional[str] = None) -> None:
    """A single figure with its label and, where it exists, the context that reads it."""
    _md(f"""
        <div class="tk-kpi">
            <div class="label">{html.escape(str(label))}</div>
            <div class="value">{html.escape(str(value))}</div>
            {f'<div class="context">{html.escape(str(context))}</div>' if context else ''}
        </div>
        """)


def kpi_row(items: List[Dict[str, Any]]) -> None:
    columns = st.columns(len(items))
    for column, item in zip(columns, items):
        with column:
            kpi(item.get("label", ""), item.get("value", "—"), item.get("context"))


def _render_value(value: Any) -> str:
    """Render a cell, turning a bare URL into a clickable link."""
    text = str(value)
    if isinstance(value, str) and value.startswith("<"):
        return value  # already HTML
    if isinstance(value, str) and value.startswith(("http://", "https://")):
        safe = html.escape(value, quote=True)
        return f'<a href="{safe}" target="_blank" rel="noopener">{html.escape(value)}</a>'
    return html.escape(text)


def definition_table(rows: Iterable[tuple]) -> None:
    """Label → value rows, the house pattern for metadata. Bare URLs become links."""
    body = "".join(
        f"<tr><td>{html.escape(str(label))}</td><td>{_render_value(value)}</td></tr>"
        for label, value in rows
    )
    st.markdown(f'<table class="tk-deftable">{body}</table>', unsafe_allow_html=True)


def coded_item(
    code: str,
    title: str,
    meta: Optional[str] = None,
    body: Optional[str] = None,
    url: Optional[str] = None,
) -> None:
    """Coded enumeration (M.01, T-02) with a dashed leader — a house convention.

    When `url` is given, the title becomes a link and an "Open source" affordance is added,
    so the user never has to copy a URL out of the page.
    """
    if url:
        safe = html.escape(url, quote=True)
        title_html = f'<a href="{safe}" target="_blank" rel="noopener" style="color:{LLAMA};text-decoration:none">{html.escape(title)}</a>'
        link_html = f'<div style="margin-top:0.4rem"><a href="{safe}" target="_blank" rel="noopener" class="tk-open">Open source ↗</a></div>'
    else:
        title_html = html.escape(title)
        link_html = ""
    # The HTML must not be indented: Streamlit's Markdown renders indented lines as a code
    # block, which is why cards were showing raw <div> tags as literal text.
    card_html = (
        f'<div class="tk-card">'
        f'<div style="display:flex;justify-content:space-between;align-items:baseline;gap:1rem">'
        f'<div class="tk-code">{html.escape(code)}</div>'
        f'<div style="flex:1;border-bottom:1px dashed {HAIRLINE};margin:0 0.4rem 0.35rem 0.4rem"></div>'
        f'<div class="tk-muted">{html.escape(meta or "")}</div>'
        f'</div>'
        f'<div style="font-family:Lora,serif;font-size:1.02rem;color:{LLAMA};font-weight:600;margin-top:0.2rem">'
        f'{title_html}'
        f'</div>'
        + (f'<div class="tk-muted" style="margin-top:0.35rem">{html.escape(body)}</div>' if body else "")
        + link_html
        + '</div>'
    )
    st.markdown(card_html, unsafe_allow_html=True)


def policy_gauge(policy: Dict[str, Any]) -> None:
    """Render the policy-relevance assessment as a labelled bar with its components shown."""
    if not policy:
        return
    band = policy.get("band", "—")
    score = policy.get("score", 0.0)
    colour = {
        "Strong candidate": "#1f7a44",
        "Worth considering": "#b8860b",
        "Monitor": "#8a6d1f",
        "Not a fit": "#8a2f2f",
    }.get(band, MUTED)
    pct = int(round(float(score) * 100))
    _md(f"""
        <div class="tk-card" style="border-left:4px solid {colour}">
            <div style="display:flex;justify-content:space-between;align-items:baseline">
                <div style="font-family:Lora,serif;font-size:1.1rem;color:{colour};font-weight:600">{html.escape(band)}</div>
                <div class="tk-muted">policy-fit score {score:.2f} / 1.00</div>
            </div>
            <div style="background:{HAIRLINE};border-radius:4px;height:8px;margin:0.6rem 0">
                <div style="width:{pct}%;background:{colour};height:8px;border-radius:4px"></div>
            </div>
            <div style="margin-top:0.3rem">{html.escape(policy.get('verdict',''))}</div>
            <div class="tk-muted" style="margin-top:0.35rem">Because: {html.escape(policy.get('reasoning',''))}</div>
        </div>
        """)


def badge(text: str, level: str = "default") -> str:
    css = {"Critical": "tk-badge tk-badge-critical", "High": "tk-badge tk-badge-high"}.get(level, "tk-badge")
    return f'<span class="{css}">{html.escape(str(text))}</span>'


def panel(title: str, body_html: str, eyebrow_text: Optional[str] = None) -> None:
    _md(f"""
        <div class="tk-panel">
            {f'<div class="tk-eyebrow">{html.escape(eyebrow_text)}</div>' if eyebrow_text else ''}
            <h3>{html.escape(title)}</h3>
            <div>{body_html}</div>
        </div>
        """)


def evidence_block(citations: List[Dict[str, Any]], caption: str = "Evidence") -> None:
    """Every recommendation in this platform is expected to show its sources."""
    if not citations:
        st.markdown('<div class="tk-muted">No supporting evidence found.</div>', unsafe_allow_html=True)
        return
    with st.expander(f"{caption} ({len(citations)})", expanded=False):
        for index, citation in enumerate(citations, start=1):
            title = citation.get("title") or citation.get("text") or citation.get("headline") or citation.get("type", "item")
            marker = citation.get("marker") or f"S{index}"
            bits = []
            if citation.get("source_type") or citation.get("type"):
                bits.append(str(citation.get("source_type") or citation.get("type")))
            if citation.get("author"):
                bits.append(str(citation["author"]))
            if citation.get("created_at") or citation.get("start"):
                bits.append(humanise(citation.get("created_at") or citation.get("start"), "%d %b %Y"))
            if citation.get("score") is not None:
                bits.append(f"score {citation['score']}")
            st.markdown(
                f"**[{marker}]** {title}  \n"
                f"<span class='tk-muted'>{' · '.join(bits)}</span>",
                unsafe_allow_html=True,
            )
            if citation.get("snippet"):
                st.markdown(f"<div class='tk-muted'>{html.escape(citation['snippet'])}</div>", unsafe_allow_html=True)
            if citation.get("url"):
                st.markdown(f"[Open source]({citation['url']})")


def empty_state(message: str, action_hint: Optional[str] = None) -> None:
    _md(f"""
        <div class="tk-card tk-card-alt">
            <div class="tk-eyebrow">Nothing to show</div>
            <div>{html.escape(message)}</div>
            {f'<div class="tk-muted" style="margin-top:0.4rem">{html.escape(action_hint)}</div>' if action_hint else ''}
        </div>
        """)


def data_quality_note(text: str) -> None:
    st.markdown(
        f'<div class="tk-card tk-card-alt"><div class="tk-eyebrow">Data note</div>{html.escape(text)}</div>',
        unsafe_allow_html=True,
    )
