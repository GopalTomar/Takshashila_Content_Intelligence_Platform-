"""Takshashila house style for the Streamlit interface.

Colour, type and layout follow the institution's style guide: two brand colours on a light
surface, Lora for headings, Inter for data and UI, hairline dividers rather than shadows,
and the lighthouse mark in the top-right corner.
"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Optional

import streamlit as st

from config.settings import settings

LLAMA = "#620d3c"       # brand maroon
MARIGOLD = "#f1a222"    # brand gold
MARIGOLD_DARK = "#b8730a"  # a darker gold, for links on pale surfaces
SURFACE = "#ffffff"
SURFACE_ALT = "#fffbe2"
TEXT = "#2a2a2a"
MUTED = "#6b6b6b"
HAIRLINE = "#e6e0d8"

# Chart series: the two brand colours anchor the sequence; the rest are restrained
# derivations of them, used only where a categorical encoding genuinely needs more.
CHART_SEQUENCE = [LLAMA, MARIGOLD, "#8d3a63", "#c98a2e", "#a35d84", "#7a5c2e", "#4a0a2d"]

FONT_IMPORT = (
    "https://fonts.googleapis.com/css2?"
    "family=Lora:wght@400;500;600;700&family=Inter:wght@400;500;600&display=swap"
)


def _logo_data_uri() -> Optional[str]:
    logo_path = Path(settings.assets_dir) / "logo.png"
    if not logo_path.exists():
        return None
    encoded = base64.b64encode(logo_path.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def inject_css() -> None:
    """Apply the house style. Called once per page render."""
    st.markdown(
        f"""
        <style>
        @import url('{FONT_IMPORT}');

        html, body, [class*="css"], .stApp {{
            font-family: 'Inter', 'Lato', system-ui, sans-serif;
            color: {TEXT};
            font-variant-numeric: tabular-nums;
        }}
        .stApp {{ background: {SURFACE}; }}

        h1, h2, h3, h4, .tk-display {{
            font-family: 'Lora', Georgia, serif !important;
            color: {LLAMA};
            font-weight: 600;
            letter-spacing: -0.01em;
        }}
        h1 {{ font-size: 2.4rem; line-height: 1.15; }}
        h2 {{ font-size: 1.7rem; }}
        h3 {{ font-size: 1.3rem; }}

        p, li, span, label, div[data-testid="stMarkdownContainer"] p {{
            font-size: 0.95rem; line-height: 1.6;
        }}

        .tk-eyebrow {{
            font-family: 'Inter', sans-serif;
            font-size: 0.72rem;
            font-weight: 500;
            text-transform: uppercase;
            letter-spacing: 0.08em;
            color: {MUTED};
            margin-bottom: 0.35rem;
        }}
        .tk-code {{
            font-family: 'Inter', sans-serif;
            font-size: 0.72rem;
            font-weight: 600;
            letter-spacing: 0.06em;
            color: {MARIGOLD};
        }}
        .tk-rule {{ border-top: 1px solid {HAIRLINE}; margin: 1.1rem 0; }}
        .tk-muted {{ color: {MUTED}; font-size: 0.85rem; }}
        .tk-open {{ color: {MARIGOLD_DARK}; font-weight: 600; font-size: 0.85rem; text-decoration: none; }}
        .tk-open:hover {{ text-decoration: underline; }}
        .tk-deftable a, .tk-card a {{ color: {MARIGOLD_DARK}; word-break: break-all; }}

        .tk-header {{
            display: flex; align-items: flex-start; justify-content: space-between;
            border-bottom: 1px solid {HAIRLINE}; padding-bottom: 0.9rem; margin-bottom: 1.4rem;
        }}
        .tk-header img {{ height: 54px; width: auto; }}

        .tk-card {{
            border: 1px solid {HAIRLINE};
            border-radius: 2px;
            padding: 1rem 1.1rem;
            background: {SURFACE};
            margin-bottom: 0.75rem;
        }}
        .tk-card-alt {{ background: {SURFACE_ALT}; }}
        .tk-panel {{
            background: {LLAMA}; color: {SURFACE_ALT};
            padding: 1.2rem 1.3rem; border-radius: 2px; margin-bottom: 1rem;
        }}
        .tk-panel h3, .tk-panel h4 {{ color: {SURFACE_ALT} !important; margin-top: 0; }}
        .tk-panel .tk-eyebrow {{ color: {MARIGOLD}; }}

        .tk-kpi {{ border-left: 3px solid {MARIGOLD}; padding: 0.35rem 0 0.35rem 0.8rem; margin-bottom: 0.9rem; }}
        .tk-kpi .value {{ font-size: 1.65rem; font-weight: 600; color: {LLAMA}; line-height: 1.1; }}
        .tk-kpi .label {{ font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.08em; color: {MUTED}; }}
        .tk-kpi .context {{ font-size: 0.78rem; color: {MUTED}; margin-top: 0.15rem; }}

        .tk-deftable {{ width: 100%; border-collapse: collapse; }}
        .tk-deftable td {{ border-bottom: 1px solid {HAIRLINE}; padding: 0.45rem 0; vertical-align: top; }}
        .tk-deftable td:first-child {{
            width: 34%; text-transform: uppercase; font-size: 0.72rem; letter-spacing: 0.07em; color: {MUTED};
        }}

        .tk-badge {{
            display: inline-block; padding: 0.12rem 0.5rem; border: 1px solid {HAIRLINE};
            border-radius: 2px; font-size: 0.7rem; letter-spacing: 0.04em; color: {MUTED};
            background: {SURFACE_ALT}; margin-right: 0.3rem;
        }}
        .tk-badge-critical {{ background: {LLAMA}; color: {SURFACE_ALT}; border-color: {LLAMA}; }}
        .tk-badge-high {{ background: {MARIGOLD}; color: #3a2500; border-color: {MARIGOLD}; }}

        .stButton > button {{
            background: {MARIGOLD}; color: #3a2500; border: 1px solid {MARIGOLD};
            border-radius: 2px; font-weight: 600; font-size: 0.85rem; padding: 0.35rem 0.9rem;
        }}
        .stButton > button:hover {{ background: #dc9317; border-color: #dc9317; color: #3a2500; }}
        .stDownloadButton > button {{ background: {SURFACE_ALT}; color: {LLAMA}; border: 1px solid {HAIRLINE}; }}

        section[data-testid="stSidebar"] {{ background: {SURFACE_ALT}; border-right: 1px solid {HAIRLINE}; }}
        section[data-testid="stSidebar"] h1, section[data-testid="stSidebar"] h2 {{ font-size: 1.05rem; }}

        .stTabs [data-baseweb="tab"] {{ font-size: 0.88rem; }}
        .stTabs [aria-selected="true"] {{ color: {LLAMA}; border-bottom-color: {MARIGOLD}; }}

        div[data-testid="stDataFrame"] {{ border: 1px solid {HAIRLINE}; }}
        .stAlert {{ border-radius: 2px; }}
        #MainMenu, footer {{ visibility: hidden; }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def page_header(title: str, eyebrow: str, description: Optional[str] = None) -> None:
    """Page title block with the lighthouse mark in the top-right corner."""
    logo = _logo_data_uri()
    logo_html = f'<img src="{logo}" alt="Takshashila Institution" />' if logo else ""
    st.markdown(
        f"""
        <div class="tk-header">
            <div>
                <div class="tk-eyebrow">{eyebrow}</div>
                <h1 style="margin:0">{title}</h1>
                {f'<p class="tk-muted" style="margin:0.4rem 0 0 0">{description}</p>' if description else ''}
            </div>
            <div>{logo_html}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def apply_chart_style(figure, height: int = 320, legend: bool = True):
    """Brand styling for Plotly figures: hairline gridlines, no chart junk."""
    figure.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=30, b=10),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, sans-serif", size=12, color=TEXT),
        title_font=dict(family="Lora, serif", size=15, color=LLAMA),
        colorway=CHART_SEQUENCE,
        showlegend=legend,
        legend=dict(font=dict(size=11), bgcolor="rgba(0,0,0,0)"),
        hoverlabel=dict(font_family="Inter, sans-serif", bgcolor=SURFACE_ALT, font_color=TEXT),
    )
    figure.update_xaxes(showgrid=False, linecolor=HAIRLINE, tickfont=dict(size=11, color=MUTED))
    figure.update_yaxes(gridcolor=HAIRLINE, zeroline=False, linecolor=HAIRLINE, tickfont=dict(size=11, color=MUTED))
    # Streamlit renders a literal "undefined" above any Plotly figure whose title is unset.
    # An explicit empty title removes it.
    if not (figure.layout.title and figure.layout.title.text):
        figure.update_layout(title=dict(text="", font=dict(size=1)))
    return figure


def render_chart(figure, height: int = 320, legend: bool = True) -> None:
    """Style and render a Plotly figure, using the current Streamlit width API."""
    import streamlit as st

    st.plotly_chart(
        apply_chart_style(figure, height=height, legend=legend),
        width="stretch",
        config={"displayModeBar": False},
    )
