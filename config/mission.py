"""Takshashila's research mission, encoded so gap analysis can be grounded, not asserted.

The institution is an independent centre for research and education in public policy, with a
stated focus on strategic studies, technology and its geopolitics, and building state
capacity in India. The theme priorities below map that agenda onto the platform's taxonomy,
so the coverage-gap engine can say *why* a gap matters — because the theme is central,
adjacent, or peripheral to the mission — rather than merely noting that a gap exists.

Priorities are 0..1. They can be overridden without code by placing a JSON file at
data/mission.json (or the path in MISSION_FILE) of the form:
    {"summary": "...", "priorities": {"Geospatial": 1.0, ...}}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict

# The default agenda, from the institution's programmes and published research focus.
_DEFAULT_PRIORITIES: Dict[str, float] = {
    # Central to the stated agenda
    "Geospatial": 1.0,
    "High-Tech Geopolitics": 1.0,
    "Technology Policy": 1.0,
    "Semiconductors": 0.95,
    "Artificial Intelligence": 0.95,
    "China Studies": 0.9,
    "Indo-Pacific": 0.9,
    "Defence & Military": 0.9,
    "Space": 0.85,
    "Health & Biosecurity": 0.85,   # the Advanced Biology programme
    "Economic Policy": 0.8,
    "Governance & Institutions": 0.8,  # state capacity
    "Nuclear": 0.75,
    "Cybersecurity": 0.75,
    "Quantum": 0.7,
    # Adjacent
    "United States": 0.6,
    "West Asia": 0.55,
    "Neighbourhood": 0.6,
    "Climate & Energy": 0.55,
    "Education & Skilling": 0.5,
    # Peripheral, but tracked
    "Urban & Infrastructure": 0.35,
}

_DEFAULT_SUMMARY = (
    "The Takshashila Institution is an independent centre for research and education in public "
    "policy, focused on strategic studies, the geopolitics of technology, and building India's "
    "state capacity. Gap analysis weights themes by how central they are to this agenda."
)


def _load() -> Dict:
    import os

    path = Path(os.environ.get("MISSION_FILE", "")) if os.environ.get("MISSION_FILE") else Path("data/mission.json")
    priorities = dict(_DEFAULT_PRIORITIES)
    summary = _DEFAULT_SUMMARY
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            summary = payload.get("summary", summary)
            priorities.update(payload.get("priorities", {}))
        except (json.JSONDecodeError, OSError):
            pass
    return {"summary": summary, "priorities": priorities}


MISSION = _load()


def mission_theme_priority(theme: str) -> float:
    """How central a theme is to the mission, 0..1. Unknown themes are mildly relevant."""
    return float(MISSION["priorities"].get(theme, 0.3))
