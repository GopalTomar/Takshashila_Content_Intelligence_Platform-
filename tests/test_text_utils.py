"""Text utilities: cleaning, theme detection and coverage."""
from utils.text import (
    clean_html,
    detect_themes,
    extract_hashtags,
    keywords,
    reading_time_minutes,
    summarise,
    weighted_themes,
    word_count,
)


def test_clean_html_strips_markup_and_meet_boilerplate():
    raw = (
        "Hi All,<br><br><b>Session</b> on geospatial policy.<br>"
        "-::~:~::~:~:~:~::- Join with Google Meet: https://meet.google.com/abc-defg-hij "
        "More phone numbers: https://tel.meet/x Please do not edit this section. -::~:~::-"
    )
    cleaned = clean_html(raw)
    assert "Session" in cleaned and "geospatial policy" in cleaned
    assert "<b>" not in cleaned
    assert "Please do not edit" not in cleaned


def test_theme_detection_uses_word_boundaries():
    # "forward" must not trigger the Defence theme through the substring "war".
    assert detect_themes("We will meet to plan our design work going forward") == []
    assert "Geospatial" in detect_themes("satellite imagery and remote sensing for districts")


def test_weighted_themes_prefers_title_evidence():
    themes = weighted_themes("Geospatial ECC webinar", "A short note that mentions health once.")
    assert themes[0] == "Geospatial"


def test_word_count_and_reading_time():
    text = " ".join(["policy"] * 440)
    assert word_count(text) == 440
    assert reading_time_minutes(text) == 2


def test_summarise_is_extractive():
    body = "India liberalised geospatial data in 2022. Procurement remains the binding constraint. A third sentence."
    summary = summarise(body, max_sentences=2)
    assert summary.startswith("India liberalised")
    assert summary in body or body.startswith(summary[:40])


def test_keywords_and_hashtags():
    assert "semiconductor" in keywords("Semiconductor policy and semiconductor fabs in India")
    assert extract_hashtags("Great session #AttentionSpan #Policy") == ["attentionspan", "policy"]
