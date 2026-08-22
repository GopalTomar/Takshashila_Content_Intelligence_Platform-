"""Render a week's content plan as a branded PDF roadmap.

The PDF is a self-contained briefing a content lead can circulate: a cover with the week's
figures, a day-by-day schedule, the evidence behind each item, and the content
opportunities the planner identified. It follows the Takshashila house style — Llama maroon,
Marigold gold, Lora headings — using reportlab's Platypus document model.
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

from utils.dates import humanise
from utils.text import fix_mojibake
from planner import editorial as _ed

LLAMA = "#620d3c"
MARIGOLD = "#f1a222"
CREAM = "#fffbe2"
TEXT = "#2a2a2a"
MUTED = "#6b6b6b"
HAIRLINE = "#e6e0d8"

PRIORITY_COLOUR = {"Critical": "#8a2f2f", "High": "#b8730a", "Medium": "#6b6b6b", "Low": "#9a9a9a"}
BUCKET_COLOUR = {
    "Strong Recommendation": "#2e7d32",
    "Worth Considering": "#b8730a",
    "Monitor": "#6b6b6b",
    "Ignore": "#9a9a9a",
    "Event Promotion": "#620d3c",  # Takshashila wine — event items read as a distinct track
}


def build_roadmap_pdf(plan: Dict[str, Any], opportunities: Optional[List[Dict[str, Any]]] = None) -> bytes:
    """Return the plan as PDF bytes, ready for a Streamlit download button."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        HRFlowable,
        ListFlowable,
        ListItem,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        title=f"Takshashila Content Roadmap {plan.get('week', '')}",
        author="Takshashila Content Intelligence Platform",
    )

    styles = getSampleStyleSheet()
    base = styles["Normal"]
    base.fontName = "Helvetica"
    base.fontSize = 9.5
    base.textColor = colors.HexColor(TEXT)
    base.leading = 14

    def style(name, **kwargs):
        return ParagraphStyle(name, parent=base, **kwargs)

    h_title = style("h_title", fontName="Helvetica-Bold", fontSize=22, textColor=colors.HexColor(LLAMA), leading=26, spaceAfter=2)
    h_sub = style("h_sub", fontSize=10.5, textColor=colors.HexColor(MUTED), leading=14, spaceAfter=10)
    h_day = style("h_day", fontName="Helvetica-Bold", fontSize=13, textColor=colors.HexColor(LLAMA), spaceBefore=10, spaceAfter=4)
    h_item = style("h_item", fontName="Helvetica-Bold", fontSize=10.5, textColor=colors.HexColor(TEXT), spaceBefore=4, leading=14)
    muted = style("muted", fontSize=8.6, textColor=colors.HexColor(MUTED), leading=12)
    eyebrow = style("eyebrow", fontName="Helvetica-Bold", fontSize=8.5, textColor=colors.HexColor(MARIGOLD), spaceBefore=8, spaceAfter=2)
    link = style("link", fontSize=8.4, textColor=colors.HexColor("#b8730a"), leading=11)

    story: List[Any] = []

    # ---- cover: title on the left, lighthouse logo top-right per the style guide ----
    from pathlib import Path as _Path

    from reportlab.platypus import Image as RLImage

    title_block = [
        Paragraph("Takshashila Institution", style("brand", fontName="Helvetica-Bold", fontSize=10, textColor=colors.HexColor(MARIGOLD), spaceAfter=2)),
        Paragraph("Content Roadmap", h_title),
        Paragraph(
            f"Week {plan.get('week', '')} &nbsp;·&nbsp; {plan.get('week_start', '')} to {plan.get('week_end', '')} "
            f"&nbsp;·&nbsp; generated {humanise(plan.get('generated_at'), '%d %b %Y, %H:%M')}",
            h_sub,
        ),
    ]
    logo_path = _Path(__file__).resolve().parent.parent / "assets" / "logo.png"
    if logo_path.exists():
        try:
            logo = RLImage(str(logo_path), width=20 * mm, height=20 * mm, kind="proportional")
            header = Table([[title_block, logo]], colWidths=[145 * mm, 25 * mm])
            header.setStyle(TableStyle([
                ("VALIGN", (0, 0), (0, 0), "TOP"),
                ("VALIGN", (1, 0), (1, 0), "TOP"),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]))
            story.append(header)
        except Exception:
            story.extend(title_block)
    else:
        story.extend(title_block)
    story.append(HRFlowable(width="100%", thickness=1.4, color=colors.HexColor(MARIGOLD), spaceAfter=10))

    inputs = plan.get("inputs", {})
    planned = sum(len(day["items"]) for day in plan["days"])
    figures = [
        ["Planned items", str(planned)],
        ["Events considered", str(inputs.get("events_considered", 0))],
        ["Correlated articles", str(inputs.get("correlated_articles", 0))],
        ["Knowledge-base documents", f"{inputs.get('knowledge_base_documents', 0):,}"],
    ]
    table = Table([[Paragraph(f"<b>{v}</b>", style('fig', fontSize=15, textColor=colors.HexColor(LLAMA))), Paragraph(k, muted)] for k, v in figures], colWidths=[28 * mm, 55 * mm])
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story.append(table)
    story.append(Spacer(1, 6))
    story.append(Paragraph(
        "Every item below is generated from evidence — the calendar, correlated news scored for policy fit, and "
        "engagement analytics. Where a day has no evidence-backed item, it is left empty rather than filled.",
        muted,
    ))
    story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor(HAIRLINE), spaceBefore=10, spaceAfter=4))

    # ---- days ----
    for day in plan["days"]:
        story.append(Paragraph(f"{day['day']} &nbsp;·&nbsp; {day['date']}", h_day))
        if not day["items"]:
            story.append(Paragraph(day.get("note") or "No item scheduled.", muted))
            continue
        for index, item in enumerate(day["items"], start=1):
            colour = PRIORITY_COLOUR.get(item.get("priority", "Medium"), MUTED)
            bucket = item.get("bucket")
            badge = ""
            if bucket:
                bcolour = BUCKET_COLOUR.get(bucket, MUTED)
                score = item.get("editorial_score")
                overall = item.get("overall_confidence")
                conf = item.get("confidence")
                conf_str = (f"{overall}% confidence" if overall is not None else (f"{conf} confidence" if conf else ""))
                epri = item.get("editorial_priority")
                badge = (
                    f" &nbsp; <font color='{bcolour}'><b>{bucket}</b></font>"
                    + (f" <font color='{MUTED}'>· score {score}</font>" if score is not None else "")
                    + (f" <font color='{MUTED}'>· {conf_str}</font>" if conf_str else "")
                    + (f" <font color='{MARIGOLD}'>· {epri}</font>" if epri else "")
                )
            story.append(Paragraph(
                f"<font color='{colour}'><b>{item.get('priority','')}</b></font>{badge} &nbsp; "
                f"<font color='{MUTED}'>{fix_mojibake(item.get('content_type',''))} · {item.get('audience','')}</font>",
                muted,
            ))
            story.append(Paragraph(f"{index}. {fix_mojibake(item.get('topic',''))}", h_item))
            # The editorial angle — Takshashila's perspective, not a restatement of the news.
            if item.get("editorial_angle"):
                story.append(Paragraph(
                    f"<b><font color='{MARIGOLD}'>Editorial angle:</font></b> <i>{fix_mojibake(item['editorial_angle'])}</i>", base))
            # Why this is scheduled — labelled so the rationale reads as an explanation.
            reason = fix_mojibake(item.get("reason", "")).strip()
            if reason:
                story.append(Paragraph(f"<b><font color='{MARIGOLD}'>Why this is scheduled:</font></b> {reason}", base))
            # Editorial narrative lines (v13), shown only when present.
            if item.get("why_now"):
                story.append(Paragraph(f"<font color='{MUTED}'>Why this matters now:</font> {fix_mojibake(item['why_now'])}", muted))
            if item.get("why_takshashila"):
                story.append(Paragraph(f"<font color='{MUTED}'>Why Takshashila should cover it:</font> {fix_mojibake(item['why_takshashila'])}", muted))
            # Each planning detail on its own labelled line, rather than a cramped dot-list.
            detail_rows = []
            author_value = item.get("suggested_expert") or item.get("suggested_author")
            if author_value:
                expert_line = fix_mojibake(str(author_value))
                if item.get("expert_reason"):
                    expert_line += f" — {fix_mojibake(str(item['expert_reason']))}"
                detail_rows.append(("Suggested expert", expert_line))
            if item.get("related_publication"):
                detail_rows.append(("Best supporting publication", fix_mojibake(_ed.readable_title(item["related_publication"]))))
            if item.get("related_event"):
                detail_rows.append(("Related event", fix_mojibake(item["related_event"])))
            if item.get("mission_area"):
                detail_rows.append(("Mission area", fix_mojibake(str(item["mission_area"]))))
            if item.get("estimated_effort"):
                detail_rows.append(("Estimated effort", fix_mojibake(str(item["estimated_effort"]))))
            if item.get("publishing_deadline"):
                detail_rows.append(("Publish by", str(item["publishing_deadline"])))
            if item.get("estimated_impact"):
                detail_rows.append(("Expected reach", fix_mojibake(str(item["estimated_impact"]))))
            # Explainable confidence: show the per-factor breakdown, not a bare label.
            cb = item.get("confidence_breakdown") or {}
            if cb:
                cb_str = " · ".join(f"{k} {v}%" for k, v in cb.items())
                detail_rows.append(("Confidence", cb_str))
            if item.get("evidence_summary"):
                detail_rows.append(("Evidence summary", fix_mojibake(str(item["evidence_summary"]))))
            for label_text, value in detail_rows:
                story.append(Paragraph(f"<font color='{MUTED}'>{label_text}:</font> {value}", muted))
            # Supporting sources (v13): corroborating articles, LinkedIn posts, op-eds.
            for label_text, key in (("Supporting articles", "supporting_articles"),
                                     ("Supporting LinkedIn posts", "supporting_linkedin"),
                                     ("Supporting op-eds", "supporting_oped")):
                extras = item.get(key) or []
                if extras:
                    names = "; ".join(
                        fix_mojibake(str(e.get("headline") or e.get("title") or e.get("url") or ""))[:70]
                        for e in extras[:3]
                    )
                    if names.strip("; "):
                        story.append(Paragraph(f"<font color='{MUTED}'>{label_text}:</font> {names}", muted))
            # Marketing brief (v17): the concise, decision-support summary Pranay asked for —
            # replaces the bare "Suggested CTA: Publish this week" with something actionable.
            brief = item.get("marketing_brief") or {}
            if brief:
                story.append(Paragraph("Marketing brief", eyebrow))
                if brief.get("editorial_hook"):
                    story.append(Paragraph(f"<font color='{MUTED}'>Editorial hook:</font> {fix_mojibake(str(brief['editorial_hook']))}", muted))
                cite = brief.get("evidence_to_cite") or []
                if cite:
                    story.append(Paragraph(
                        "<font color='" + MUTED + "'>Evidence to cite:</font> " + "; ".join(fix_mojibake(str(c))[:70] for c in cite), muted))
                if brief.get("recommended_format"):
                    story.append(Paragraph(f"<font color='{MUTED}'>Recommended format:</font> {fix_mojibake(str(brief['recommended_format']))}", muted))
                if brief.get("target_audience"):
                    story.append(Paragraph(f"<font color='{MUTED}'>Target audience:</font> {fix_mojibake(str(brief['target_audience']))}", muted))
                if brief.get("why_now"):
                    story.append(Paragraph(f"<font color='{MUTED}'>Why now:</font> {fix_mojibake(str(brief['why_now']))}", muted))
            # Evidence with links — labelled so it is clearly the support for the item.
            evidence = item.get("evidence", [])
            if evidence:
                story.append(Paragraph("Evidence this item is grounded in", eyebrow))
                bullets = []
                seen_labels = set()
                for source in evidence[:5]:
                    raw_label = source.get("title") or source.get("headline") or source.get("type", "source")
                    # News/analytics keep their headline; internal docs get a readable title.
                    stype = (source.get("type") or source.get("source_type") or "").lower()
                    label = fix_mojibake(raw_label if stype in ("news", "analytics", "linkedin", "event")
                                         else _ed.readable_title(raw_label))
                    kind = source.get("content_type") or source.get("type") or source.get("source_type")
                    kind_tag = f" <font color='{MUTED}'>({kind})</font>" if kind else ""
                    url = source.get("url")
                    key = (label, url)
                    if key in seen_labels:
                        continue
                    seen_labels.add(key)
                    if url:
                        text = f'{label}{kind_tag} — <link href="{url}"><font color="#b8730a">{url}</font></link>'
                    else:
                        text = f"{label}{kind_tag}"
                    bullets.append(ListItem(Paragraph(text, link), leftIndent=6))
                story.append(ListFlowable(bullets, bulletType="bullet", start="•", bulletColor=colors.HexColor(MARIGOLD)))
            story.append(HRFlowable(width="100%", thickness=0.4, color=colors.HexColor(HAIRLINE), spaceBefore=6, spaceAfter=4))

    # ---- ignored this week (editorial rejections, with reasons) ----
    ignored = plan.get("ignored") or []
    if ignored:
        story.append(Paragraph("Considered but not recommended", h_day))
        story.append(Paragraph(
            "The editorial engine reviewed these stories and set them aside. Each rejection states why, "
            "so the decision is auditable rather than silent.",
            muted,
        ))
        rows = [["Story", "Source", "Reason"]]
        for entry in ignored[:25]:
            rows.append([
                fix_mojibake(str(entry.get("headline", "")))[:70],
                fix_mojibake(str(entry.get("source", "") or "")),
                fix_mojibake(str(entry.get("reason", ""))),
            ])
        ign_table = Table(rows, colWidths=[78 * mm, 28 * mm, 60 * mm], repeatRows=1)
        ign_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(MUTED)),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.6),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(CREAM)]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor(HAIRLINE)),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(ign_table)
        story.append(Spacer(1, 8))

    # ---- opportunities ----
    if opportunities:
        story.append(Paragraph("Content opportunities", h_day))
        story.append(Paragraph(
            "Where coverage, events and posting diverge — themes the institution researches but has under-promoted, "
            "or posted about without a research base.",
            muted,
        ))
        rows = [["Theme", "Signal", "Reading", "Posts", "Research", "Events"]]
        for opportunity in opportunities[:12]:
            rows.append([
                fix_mojibake(str(opportunity.get("theme", ""))),
                str(opportunity.get("signal", "")),
                fix_mojibake(str(opportunity.get("reading", "")))[:60],
                str(opportunity.get("posts", "")),
                str(opportunity.get("research_items", "")),
                str(opportunity.get("events", "")),
            ])
        opp_table = Table(rows, colWidths=[30 * mm, 26 * mm, 62 * mm, 14 * mm, 16 * mm, 14 * mm], repeatRows=1)
        opp_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(LLAMA)),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor(CREAM)]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor(HAIRLINE)),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(opp_table)

    story.append(Spacer(1, 12))
    story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor(HAIRLINE), spaceAfter=4))
    story.append(Paragraph(
        "Generated by the Takshashila Content Intelligence Platform. Every recommendation is grounded in the "
        "records cited above; nothing has been invented to fill the schedule.",
        muted,
    ))

    document.build(story)
    return buffer.getvalue()
