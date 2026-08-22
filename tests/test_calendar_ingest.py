"""Calendar classification rules."""
from ingest.calendar_ingest import (
    classify_event_type,
    detect_audience,
    detect_programme,
    extract_speakers,
    normalise_event,
    read_ics,
)


def test_title_evidence_beats_body_noise():
    # The body mentions a podcast in a reading list; the title says masterclass.
    assert classify_event_type(
        "[NAS-LEP Masterclass Session] Discussion on the Justice Report",
        "Reading list includes a Podcast on state capacity.",
    ) == "Course"


def test_programme_requires_title_or_repeated_evidence():
    assert detect_programme("ECC- Geospatial Start", "") == "Geospatial Programme"
    assert detect_programme("Discussion on the Justice Report", "structural health of the system") is None


def test_audience_detection():
    assert detect_audience("Staff Day Out [Mandatory]", "", ["a@gmail.com"]) == "Internal"
    assert detect_audience("Expert Dialogue", "", ["guest@jgu.edu.in"]) == "External"
    assert detect_audience("Team sync", "", ["x@takshashila.org.in"]) == "Internal"


def test_speaker_extraction_rejects_non_names():
    speakers = extract_speakers("The session will be led by Maja Daruwala with these dates confirmed.", [])
    assert "Maja Daruwala" in speakers
    assert not any("these dates" in name.lower() for name in speakers)


def test_normalise_event_shapes_a_row():
    row = normalise_event(
        {
            "id": "abc123",
            "title": "Geospatial ECC Webinar - Week 3",
            "description": "<p>Session on <b>remote sensing</b>.</p>",
            "start": "2026-07-18T16:00:00+05:30",
            "end": "2026-07-18T17:00:00+05:30",
            "attendees": ["gopal@takshashila.org.in"],
            "all_day": False,
        },
        source_file="events.jsonl",
    )
    assert row["duration_min"] == 60
    assert row["event_type"] == "Course"
    assert "Geospatial" in row["themes"]
    assert "<b>" not in row["description"]


def test_ics_reader(tmp_path):
    path = tmp_path / "calendar.ics"
    path.write_text(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:1\nSUMMARY:Podcast Recording\n"
        "DTSTART:20260703T160000\nDTEND:20260703T164500\nEND:VEVENT\nEND:VCALENDAR",
        encoding="utf-8",
    )
    events = read_ics(path)
    assert events and events[0]["title"] == "Podcast Recording"
