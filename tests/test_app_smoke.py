"""Smoke test: every section must render without raising.

Uses Streamlit's AppTest harness, which executes the real script in-process.
"""
from pathlib import Path

import pytest

streamlit_testing = pytest.importorskip("streamlit.testing.v1")
AppTest = streamlit_testing.AppTest

# Resolve app.py from the project root. Newer Streamlit resolves a relative script path
# against the calling test file's directory (…/tests/app.py) rather than the CWD, which made
# the harness raise FileNotFoundError; an absolute path is correct under every version.
APP_PATH = str((Path(__file__).resolve().parent.parent / "app.py"))

SECTIONS = [
    "Home",
    "Calendar",
    "Knowledge Base",
    "RAG Search",
    "Current News",
    "Correlation Engine",
    "Coverage Gaps",
    "Content Planner",
    "Marketing Analytics",
    "Daily Checklist",
    "Universal Search",
    "Admin",
]


@pytest.mark.parametrize("section", SECTIONS)
def test_section_renders(section):
    app = AppTest.from_file(APP_PATH, default_timeout=180)
    app.run()
    assert not app.exception, f"App failed before navigation: {app.exception}"
    app.sidebar.radio[0].set_value(section).run()
    assert not app.exception, f"Section {section} raised: {app.exception}"
    assert not app.error, f"Section {section} reported an error: {[e.value for e in app.error]}"
