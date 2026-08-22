# Deploying the Monday 06:00 weekly pipeline

The platform now has one master job — the **weekly pipeline** — that runs, in order:

1. crawl the Takshashila site (incremental) → re-chunk → re-embed → export
2. sync the Google Calendar (service account) → embed new/changed events
3. re-ingest the LinkedIn export → refresh engagement analytics
4. refresh external news → correlate every article against the knowledge base
5. analyse coverage gaps (external interest high, internal research thin)
6. build the weekly plan and render the branded **roadmap PDF** (persisted to `data/roadmaps/`)
7. collect upcoming publishable **events to promote** for the marketing team

Default schedule: **Monday 06:00 Asia/Kolkata**, set in `.env`
(`CRAWL_SCHEDULE_DAY=mon`, `CRAWL_SCHEDULE_HOUR=6`, `CRAWL_SCHEDULE_MINUTE=0`).

The one thing to get right in production is **making sure something is alive at 06:00 on
Monday to fire the job.** There are three supported shapes.

---

## The core question: what fires the job?

`streamlit run app.py` can start an in-process scheduler (`TCIP_START_SCHEDULER=true`),
but a Streamlit process only runs while the app is awake. On **Streamlit Community Cloud**
the app sleeps when no one is viewing it, so the in-process scheduler will usually miss a
06:00 Monday slot. Pick the option that matches where you host.

---

## Option A — Always-on worker (recommended: Railway, Render, a small VM)

Run **two processes** from the same codebase (see `Procfile`):

- `web` — the Streamlit dashboard the marketing team uses
- `worker` — an always-on process holding a blocking scheduler that fires the pipeline

```bash
# the dashboard
streamlit run app.py --server.port $PORT --server.address 0.0.0.0
# the scheduler (separate process / Railway "worker" service)
python worker.py
```

On Railway: deploy the repo, add a second service using the same repo with the start
command `python worker.py`. Set the environment variables (below) on **both** services so
they share the same database path and calendar credentials. Set `RUN_ON_STARTUP=true` on
the worker if you want a roadmap generated immediately on first deploy rather than waiting
for Monday.

Key env vars for the worker:

```
CRAWL_SCHEDULE_DAY=mon
CRAWL_SCHEDULE_HOUR=6
CRAWL_SCHEDULE_MINUTE=0
WEEKLY_PIPELINE_ENABLED=true
GCAL_ENABLED=true
GCAL_CREDENTIALS_FILE=service_account.json   # or mount the JSON and point here
RUN_ON_STARTUP=false                          # true to run once on boot
```

> **Persistent storage matters.** The SQLite DB, FAISS index and `data/roadmaps/` must live
> on a persistent volume so the `web` process reads what the `worker` wrote and results
> survive restarts. On Railway attach a volume mounted at `data/` (and set `TCIP_DB_PATH`
> to a path on that volume). Containers with an ephemeral filesystem will lose the index
> between runs.

---

## Option B — External scheduler calls the CLI (works even where nothing stays alive)

Keep only the Streamlit `web` process (including Streamlit Community Cloud) and let an
external scheduler run the pipeline once a week by invoking the CLI:

```bash
python scripts/manage.py weekly-run          # the whole pipeline
python scripts/manage.py weekly-run --llm     # + LLM prose polish
python scripts/manage.py weekly-run --skip crawl   # regenerate without re-crawling
```

Wire it to whatever scheduler you have:

**GitHub Actions** (`.github/workflows/weekly.yml`):

```yaml
name: weekly-pipeline
on:
  schedule:
    - cron: "30 0 * * 1"   # 00:30 UTC Monday = 06:00 IST Monday
  workflow_dispatch: {}
jobs:
  run:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - run: pip install -r requirements.txt
      - run: python scripts/manage.py weekly-run
        env:
          GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
          GCAL_ENABLED: "true"
          # write service_account.json from a secret, then point GCAL_CREDENTIALS_FILE at it
```

> Note the cron is **00:30 UTC**, which is 06:00 IST. GitHub cron is always UTC.
> For this option the runner needs access to the same persistent DB/index (commit the
> `data/` artifacts back, use a hosted DB, or run the Action on a self-hosted runner with a
> mounted volume). If the Action runs in a throwaway container it will rebuild from the
> crawl each week, which is slower but still correct.

**systemd timer** (a VM you control): a `tcip-weekly.service` running
`python scripts/manage.py weekly-run` plus a `tcip-weekly.timer` with
`OnCalendar=Mon *-*-* 06:00:00` and `Persistent=true`.

---

## Option C — In-process scheduler (single always-on container only)

If you run the Streamlit app on a host that never sleeps (your own VM, a Railway `web`
service kept warm), set `TCIP_START_SCHEDULER=true` and the app will start the scheduler
inside the Streamlit process. This is the simplest single-container setup but is **not**
reliable on Streamlit Community Cloud because of sleeping. Prefer Option A there.

---

## Verifying it works

- **Admin → Scheduled jobs** shows the next fire time for `weekly_pipeline` and the last
  run's per-stage status.
- **Admin → Run weekly pipeline →** runs the whole chain on demand with a live per-stage
  read-out — use this to confirm end to end before trusting the schedule.
- The freshest roadmap is always at `data/roadmaps/roadmap_latest.pdf` (plus a dated copy).
- `python scripts/manage.py status` prints recent job runs.

## Turning the pipeline off / back to crawl-only

Set `WEEKLY_PIPELINE_ENABLED=false` to make the Monday slot run the old crawl-only weekly
job (no calendar/news/planner chaining). Everything else is unchanged.
