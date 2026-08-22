# Two process types. Deploy both on an always-on host (Railway, Render, Heroku-style):
#   web    — the Streamlit dashboard the marketing team uses
#   worker — the always-on scheduler that fires the Monday 06:00 pipeline
#
# On Streamlit Community Cloud you only get the `web` process and it sleeps when idle,
# so there run the pipeline from an external scheduler instead (see
# DEPLOYMENT_MONDAY_PIPELINE.md) — e.g. a weekly GitHub Action calling `manage.py weekly-run`.
web: streamlit run app.py --server.port $PORT --server.address 0.0.0.0
worker: python worker.py
