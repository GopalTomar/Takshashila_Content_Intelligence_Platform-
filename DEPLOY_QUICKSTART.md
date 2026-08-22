# Deploy quickstart — GitHub → Railway / DigitalOcean

This repo ships **without** secrets. Before it does anything real you must supply your own
`GROQ_API_KEY` and (for the calendar) a Google service-account key. Nothing sensitive is in
git — `.env` and `data/service_account.json` are gitignored, and `.env.example` /
`data/service_account.json.example` show the shape.

---

## 1. Push to GitHub

```bash
cd tcip_v23_calendar_fix
git init
git add .
git status --ignored          # CONFIRM .env and data/service_account.json show as IGNORED
git commit -m "TCIP v23 — deploy-ready"
git branch -M main
git remote add origin git@github.com:<you>/<repo>.git
git push -u origin main
```

If `git status` ever lists `.env` or `data/service_account.json` as staged, **stop** and
remove them (`git rm --cached <file>`) before committing. Never `git add -f` them.

---

## 2. The one thing to understand: two processes

- **web** — the Streamlit dashboard the marketing team reads: `streamlit run app.py ...`
- **worker** — the always-on scheduler that fires the **Monday 06:00 Asia/Kolkata** pipeline:
  `python worker.py`

The `web` process only *reads* results, so it does **not** need the scheduler. Run the
`worker` as a separate always-on service. Both are declared in the `Procfile`.

---

## 3. Railway

1. **New Project → Deploy from GitHub repo.** Railway builds the `Dockerfile` (full
   requirements → calendar + semantic retrieval both work).
2. This first service is the **web** service. Start command (Settings → Deploy):
   `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
3. **Add a second service** on the same repo → start command: `python worker.py`.
4. **Attach a Volume** mounted at `/app/data` on **both** services so they share one SQLite
   DB + FAISS index, and set `TCIP_DB_PATH=/app/data/tcip.sqlite3`.
5. **Variables** (set on both services — copy from `.env.example`, real values only here):
   `GROQ_API_KEY`, `NEWS_API_KEY` (optional), `GCAL_ENABLED=true`,
   `GCAL_CALENDAR_ID=...`, `GCAL_CREDENTIALS_FILE=service_account.json`,
   `WEEKLY_PIPELINE_ENABLED=true`, `TCIP_TIMEZONE=Asia/Kolkata`, `TCIP_START_SCHEDULER=false`.
6. **Service account key:** add it as a file. Easiest is a Railway *Secret File* mounted at
   `/app/data/service_account.json`, or add a small pre-deploy step that writes
   `GCAL_SERVICE_ACCOUNT_JSON` (a variable holding the JSON) to that path.
7. Set `RUN_ON_STARTUP=true` on the **worker** for the first deploy if you want a roadmap
   generated immediately instead of waiting for Monday. Turn it back to `false` after.

---

## 4. DigitalOcean App Platform

- Create an App from the repo. Add **two components** from the same source:
  - a **Web Service** → run command `streamlit run app.py --server.port $PORT --server.address 0.0.0.0`
  - a **Worker** → run command `python worker.py`
- Both build from the `Dockerfile`.
- Add the same environment variables as above (App-level so both components inherit them).
- Attach persistent storage for `data/` (DO uses a volume / managed disk); point
  `TCIP_DB_PATH` at it. On an ephemeral filesystem the index is rebuilt each run — correct
  but slower.
- Provide the service-account JSON via an env var written to `data/service_account.json` at
  start, or a mounted secret.

> Plain DigitalOcean **Droplet** instead of App Platform? `docker compose up -d` works out
> of the box — `docker-compose.yml` already runs the app + a standalone scheduler and reads
> your local `.env`. Put the real `.env` and `data/service_account.json` on the droplet only.

---

## 5. Memory note (important)

The `Dockerfile` installs the **full** requirements (includes `torch` via
sentence-transformers, ~2 GB). Use a plan with **≥ 2 GB RAM**, especially for the worker,
which re-embeds during the weekly crawl. On a smaller plan, use the lean path documented in
the `Dockerfile` comments (drop sentence-transformers/faiss, keep the two Google libs, and
set `EMBEDDING_PROVIDER=hashing`) — retrieval then uses the lexical fallback.

---

## 6. Verify after deploy

- Open the dashboard → **Admin** page → the scheduler should show the next
  `weekly_pipeline` fire time as the upcoming **Monday 06:00**.
- Trigger one run manually (Admin → run job, or `python scripts/manage.py weekly-run`) and
  confirm a fresh `data/roadmaps/roadmap_latest.pdf` appears and job status is `success`.
- If the calendar shows an error, the service-account key isn't reachable or the calendar
  isn't shared with the service-account email — share it (read-only) and re-run.
