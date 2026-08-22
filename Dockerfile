FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    STREAMLIT_SERVER_HEADLESS=true \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt requirements-minimal.txt ./

# IMPORTANT: install the FULL requirements, not the minimal set.
# The deployed config (.env) sets GCAL_ENABLED=true and EMBEDDING_PROVIDER=sentence-transformers.
# requirements-minimal.txt has NEITHER the google-api-python-client/google-auth libraries
# (so every calendar sync would error) NOR sentence-transformers/faiss (so retrieval would
# silently drop to the lexical fallback). requirements.txt includes both, so the calendar
# stage and semantic retrieval actually work end to end.
#
# NOTE ON MEMORY: the full set pulls in torch (~2 GB) and needs a plan with >= 2 GB RAM for
# the worker's weekly re-embed. If you are on a small/hobby plan and are happy with lexical
# retrieval, you can instead run the lean image by:
#   1) swapping the line below for:  RUN pip install --no-cache-dir -r requirements-minimal.txt \
#          google-api-python-client google-auth
#   2) setting EMBEDDING_PROVIDER=hashing in the environment (makes the fallback intentional).
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN mkdir -p data/raw data/knowledge_base data/vector_db data/documents data/roadmaps logs

EXPOSE 8501
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
    CMD curl -fsS http://localhost:8501/_stcore/health || exit 1

# Default process = the web dashboard. The scheduler that fires the Monday 06:00 pipeline
# runs as a SECOND service from this same image with its start command overridden to:
#     python worker.py
# (On Railway: add a second service on the same repo/image with that start command. On a VM
#  with docker-compose, the `scheduler` service already does this.) The web process only
# READS results, so it does not need TCIP_START_SCHEDULER=true when a worker is running.
CMD ["streamlit", "run", "app.py", "--server.port=8501", "--server.address=0.0.0.0"]
