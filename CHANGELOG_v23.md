# v23 — Calendar events are first-class in the planner; configurable source weighting

## The bug: "0 Events considered" (root cause, fixed)

The weekly roadmap reported **Events considered: 0** even though `sync-calendar` was
fetching the Takshashila Events calendar correctly. The cause was a **variable-shadowing
bug** in `planner/weekly_planner.py`:

```python
events = _upcoming_events(start, end)          # correct: publishable upcoming events
...
for cluster in clusters:
    related, research, opeds, linked, events = _split_related(...)   # clobbers `events`
```

`_split_related` returns its own (always-empty) events list as the 5th value, so every
loop iteration overwrote the calendar `events` list with `[]`. By the time
`inputs.events_considered = len(events)` ran, `events` was `[]`. The fix binds that 5th
value to a throwaway (`_corr_events`) so the calendar list is preserved. A regression test
(`tests/test_calendar_reaches_planner.py`) locks this in.

## Calendar events are now a first-class planner input

Beyond the count, events now generate real plan items:

- **`build_event_items()`** turns publishable upcoming events into Event promotion items,
  placed on the day marketing should act:
  - an event **inside this week** surfaces on its own day — including **Saturday/Sunday**;
  - an event whose **promotion should begin this week** gets a "Prepare promotion" reminder
    on the start day;
  - an event **further out but within the horizon** surfaces as a low-priority "plan ahead"
    heads-up, spread across the early week (with spillover) so distinct programmes aren't
    capped out — a day is no longer left empty when a real event is pending.
- Each item carries the **event title, date/time, why it matters for marketing, and the
  recommended promotional lead time**, with urgency flagged Critical/High/Medium
  (P0/P1/P2) by days-out.
- The plan now emits **all seven days** (config: `PLANNER_INCLUDE_WEEKEND`, default on).
- Internal noise ("red scrub", stand-ups, holidays) is still filtered by the existing
  `_is_publishable_event` gate — legitimate courses, workshops, public events, talks,
  webinars and podcasts are not over-filtered.
- The news pathway is unchanged: news recommendations still land on weekdays, and a day
  with neither event nor evidence is still left honestly empty.

Bounds (`PLANNER_MAX_EVENTS=6`, `PLANNER_MAX_EVENTS_PER_DAY=2`) keep a busy calendar from
flooding the roadmap.

## Source hierarchy is transparent and configurable

- **`SOURCE_TIER_WEIGHTS`** (JSON) is now the single, overridable source of truth for how
  much each trust tier influences an article's policy-fit score. Flagship mastheads
  (NYT, WSJ, Washington Post, Reuters, AP, BBC, FT, Hindu sci-tech) sit at 0.92; research
  0.85; established (Mint, HT, Indian Express, Xinhua) 0.80; aggregators 0.60; and a new
  **`low` tier at 0.40** for low-signal imagery feeds.
- **NASA Earth and ESA Earth are kept enabled** (still ingested and visible) but moved to
  the `low` tier, so they are **de-weighted rather than disabled** — exactly as requested.
  They keep `newsworthy: false` so a pure photo caption still cannot be pushed to a Strong
  Recommendation, which preserves the W33 false-positive fix. (The W33 test was updated to
  assert the new "enabled but de-weighted" contract.)
- **`CORRELATION_WEIGHTS`** (JSON) exposes the five-factor policy-fit weights and
  renormalises them if a partial override doesn't sum to 1, so `internal_depth` (0.30) and
  `research_match` (0.28) keep dominating — a recommendation rests on Takshashila's own
  research, not a broad theme overlap — while `source_quality` (0.16) still lets reliable
  outlets rank above aggregators.

## Verified in this build

- `events_considered` on the bundled data went from **0 → 5**; event items now appear
  (weekend event on Saturday, a 2-day-out event flagged Critical/P0, September programmes
  as heads-ups).
- Source weighting reflected in scores: a flagship article scored **0.273** vs **0.190**
  for the same content on the `low` tier.
- **88 existing tests pass** plus 7 new/updated ones (`test_calendar_reaches_planner.py`
  and the revised NASA/ESA contract). No regressions.
- The dashboard, CLI, database schema and the v22 Monday-06:00 pipeline are unchanged and
  backward-compatible.

## Files touched

- `planner/weekly_planner.py` — shadow fix; `build_event_items()`; 7-day output; event merge.
- `planner/roadmap_pdf.py` — "Event Promotion" bucket colour.
- `news/correlate.py` — tier weights and five-factor weights read from settings.
- `news/sources/registry.py` — NASA/ESA re-enabled at the `low` tier.
- `config/settings.py` — `SOURCE_TIER_WEIGHTS`, `CORRELATION_WEIGHTS`, event lead times,
  weekend/event caps, plus an `_env_json` helper.
- `.env` — schedule already Monday 06:00 (v22); new tuning keys appended (all have defaults).
- `tests/` — new `test_calendar_reaches_planner.py`; updated NASA/ESA test.
