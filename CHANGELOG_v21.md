# TCIP v21 — Correlation precision, honest experts, readable references (Pranay's final audit)

Targeted precision fixes, **not a rewrite**. All working ingestion, retrieval (BM25 + vector +
FAISS + cross-encoder rerank), calendar, LinkedIn, news (36 feeds), dashboard and PDF generation
are preserved. This round acts on the 10-Aug W33 (v20) PDF, which was much cleaner but still let
through a specific class of false positive: a match riding on **one shared token that isn't the
subject** — a country the paper isn't actually about, a broad activity noun, or a month.

Full suite green: **219 passed** (209 previous + 10 new incidental-match regressions), 0 failures.

The core chain is now enforced end to end: *current external news → a Takshashila publication
that is **specifically about the same subject** → why it matters now → actionable recommendation
with the real author and a readable reference.*

---

## 1. Incidental country / broad-activity matches rejected (items 2, 3, 4)

**The W33 (v20) false positives and why they passed:**
- *Japan's imperial reforms* → a 2014 **fiscal-consolidation** paper — matched on the keyword
  "japan", though the paper isn't about Japan's monarchy.
- *India–US Kochi naval **exercise*** → **China's military exercises** — matched on "exercise".
- *Criminal-law "distance from crime scene"* → a **policing** page — matched on "crime".
- *Adivasi-Dalit **violence*** → a **mobilised-violence** paper — matched on "violence".
- *Census / caste enumeration* → **Delimitation in J&K** — matched on a broad governance overlap.

**Root cause:** the specific-subject test counted (a) broad activity nouns and (b) a country name
that appeared only in a publication's keywords/body, not its title.

**Fixes (`planner/editorial.py`):**
- `_BROAD_FIELD_WORDS` extended with **broad activity/process nouns** (exercise, reform, meeting,
  summit, party, crime, violence, protest, march, movement, doctrine, …) and **month names** —
  none of these is a subject on its own.
- A shared **place/country** name (new `_PLACE_WORDS` set) counts **only when the publication's
  title is actually about that place** — an incidental keyword mention does not. So "Japan →
  fiscal paper" is rejected, while "Trump/Iran → Congress-Iran-War" (Iran in the title) is kept.
- Subject tokenisation now **splits hyphen/underscore/dot filename titles**
  ("Congress-Iran-War-2005" → congress, iran, war), so the subject inside a filename-style title
  is actually visible for matching.

Result on the exact W33 items: Japan, Kochi-exercise, criminal-law, Adivasi-violence and Census
are all **rejected** ("Generic topic overlap only" / "No internal work connects"); genuine
matches (Jharkhand JPSC **exam** → exam-leak paper; China → **Taiwan** exercises → Taiwan paper;
chip → **semiconductor** ecosystem) are kept.

## 2. Experts are honest (item 8)

The theme-owner fallback that stamped "Arjun Gargeyas — Owns the Governance/Defence/China/US
theme" on almost everything is **removed**. An expert is now suggested **only when the cited
research records an author**; otherwise the item says *"Unassigned — no author recorded on the
cited research."* In validation the three recommendations correctly showed their real authors
(Nitin Pai, Manoj Kewalramani, Pranay Kotasthane).

## 3. Readable, traceable references (item 12)

Filename titles like `TDD-FiscalConsolidationKeytoGrowth-MVN-July2014` are no longer shown raw.
A new `readable_title()` renders a human title ("Fiscal Consolidation Key to Growth",
"Indian Approach To Navigate China Rise") for the "Best supporting publication" line and the
evidence list in the PDF, while descriptive titles pass through unchanged and the direct URL is
always shown. Junk titles ("Manoj SlideDoc", "…Sets.cdr") are now also caught by `is_junk_title`.

## 4. Editorial angle names the specific connection (carried from v20, verified)

The angle references the shared subject ("how Takshashila's research on *taiwan* informs it")
rather than stamping a generic domain framing, and month/junk tokens no longer leak into it.

## 5. Preserved (explicitly not changed)

Architecture, commands, dashboard, all ingestion (news 36 feeds, calendar, LinkedIn, crawler),
retrieval infrastructure (BM25/vector/FAISS/cross-encoder), the correlation engine, the
"Considered but not recommended" auditability, engagement analytics as a **secondary** factor,
coverage-gap analysis, current-week-only planner (v20), and PDF/dashboard generation. Event
promotion and "Revisit X" fillers stay removed. Known source issues (WSJ 403, ORF/CSIS 404,
Xinhua/Reuters/FT/AP disabled) are left as-is — not reliably fixable here, per the brief.

---

## Files changed this round
- `planner/editorial.py` — broad activity nouns + months + `_PLACE_WORDS`; place-in-title rule;
  filename-splitting subject tokenisation; `readable_title()`; SlideDoc/junk markers;
  expert from cited author only (no theme fallback).
- `planner/roadmap_pdf.py` — render readable titles for the supporting publication and evidence;
  show content type where available.
- `tests/test_planner_quality_w33_incidental.py` — **new**, 10 regressions for the v20 false
  positives, the place-in-title rule, the expert fix, and readable titles.

## Validation (synthetic reproduction of W33 through the real correlation path)
Recommended → **3**: Jharkhand JPSC exam → exam-leak paper (Nitin Pai); China → Taiwan exercises
→ Taiwan paper (Manoj Kewalramani); chip export → semiconductor ecosystem (Pranay Kotasthane) —
each a specific subject match with the real author. Rejected → Japan/fiscal, Kochi-exercise,
criminal-law, Adivasi-violence, Census/delimitation. A current-week PDF was generated and
inspected: no junk titles, readable references, correct experts. Sample attached
(`sample_current_week_roadmap.pdf`).

## Security / hygiene
No secrets in the archive: the live `.env`, `data/service_account.json` and the runtime sqlite
are excluded; sanitised `.env.example` and `service_account.json.example` are provided. Rotate
the Groq / NewsAPI / GitHub-PAT / HuggingFace tokens and the service-account key.

## Remaining limitations (stated honestly)
- Real thresholds depend on the live cross-encoder scores; the gates are tuned against the W33
  examples but should be eyeballed on a fresh `manage.py news` run.
- News-source outages (WSJ/ORF/CSIS/Xinhua/Reuters/FT/AP) are upstream/feed issues, unchanged.
- News-theme misclassification (e.g. a Ladakh story tagged Defence) can still mislabel a
  *rejected* item's theme in the audit list; it no longer affects recommendations because the
  subject gate and author-grounded expert override it.
