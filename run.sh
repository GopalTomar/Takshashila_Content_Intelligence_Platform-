#!/usr/bin/env bash
# Convenience launcher: create the virtual environment if needed, then start the app.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
    ./.venv/bin/pip install --upgrade pip
    ./.venv/bin/pip install -r requirements-minimal.txt
fi

if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "Created .env from .env.example — add your GROQ_API_KEY before using generated answers."
fi

./.venv/bin/python scripts/manage.py init
exec ./.venv/bin/streamlit run app.py "$@"
