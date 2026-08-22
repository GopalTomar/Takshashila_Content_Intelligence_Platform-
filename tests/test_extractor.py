"""HTML extraction and URL normalisation."""
from crawler.extractor import extract_page, normalise_url, programme_from_url, same_site

HTML = """
<html lang="en"><head><title>Geospatial policy note</title>
<link rel="canonical" href="https://takshashila.org.in/research/note/">
<meta name="description" content="A note on the National Geospatial Policy 2022.">
<meta name="author" content="Y Nithiyanandam">
<meta property="article:published_time" content="2026-02-11T10:00:00+05:30">
</head><body><nav><a href="/menu">Menu</a></nav>
<article><h1>Geospatial policy</h1>
<p>The National Geospatial Policy 2022 liberalised access to satellite imagery. ISRO retains custody of archives.</p>
<figure><img src="/img/map.png" alt="District map"><figcaption>District coverage</figcaption></figure>
<a href="/research/report.pdf">Report</a><a href="https://example.com/x">External</a>
<iframe src="https://www.youtube.com/embed/abc"></iframe></article></body></html>
"""


def test_metadata_extraction():
    page = extract_page(HTML, "https://takshashila.org.in/research/note/")
    assert page.title.startswith("Geospatial policy")
    assert page.author == "Y Nithiyanandam"
    assert page.published_at.startswith("2026-02-11")
    assert page.meta_description.startswith("A note on")
    assert page.canonical_url == "https://takshashila.org.in/research/note"


def test_link_media_and_theme_extraction():
    page = extract_page(HTML, "https://takshashila.org.in/research/note/")
    assert "https://takshashila.org.in/research/report.pdf" in page.pdf_links
    assert "https://example.com/x" in page.outbound_links
    assert page.videos and "youtube" in page.videos[0]
    assert page.images[0]["caption"] == "District coverage"
    assert "Geospatial" in page.themes
    assert page.content_hash


def test_url_normalisation_drops_tracking_and_fragments():
    assert normalise_url("/a/b/?utm_source=x&id=3#top", "https://takshashila.org.in/") == "https://takshashila.org.in/a/b?id=3"
    assert same_site("https://www.takshashila.org.in/x", "https://takshashila.org.in/")
    assert not same_site("https://example.com/x", "https://takshashila.org.in/")


def test_dates_and_types_are_recovered_from_the_url():
    from crawler.extractor import content_type_from_url, date_from_url, title_from_slug

    url = "https://takshashila.org.in/content/publications/20230601-Biological-Weapons-Convention.html"
    assert date_from_url(url) == "2023-06-01"
    assert content_type_from_url(url) == "Publication"
    assert title_from_slug(url) == "Biological Weapons Convention"

    blog = "https://takshashila.org.in/content/blogs/20251114-The-Tussle-Over-Nexperia.html"
    assert content_type_from_url(blog) == "Blog"
    assert date_from_url(blog) == "2025-11-14"
    assert date_from_url("https://takshashila.org.in/about") is None
    assert content_type_from_url("https://takshashila.org.in/podcast/all-things-policy") == "Podcast"


def test_slug_date_fills_a_missing_published_date():
    page = extract_page(
        "<html><head><title>A note</title></head><body><article><p>" + ("Policy analysis. " * 40) + "</p></article></body></html>",
        "https://takshashila.org.in/content/blogs/20240715-A-Note.html",
    )
    assert page.slug_date == "2024-07-15"
    assert page.published_at == "2024-07-15"
    assert page.content_type == "Blog"
    assert page.body_quality == "ok"


def test_byline_in_the_body_yields_authors():
    html = (
        "<html><head><title>Chips</title></head><body><article><h1>Chips</h1>"
        "<p>By Pranay Kotasthane and Arjun Gargeyas</p>"
        "<p>" + ("Semiconductor supply chains are contested. " * 20) + "</p></article></body></html>"
    )
    page = extract_page(html, "https://takshashila.org.in/content/blogs/20240102-Chips.html")
    assert page.authors[:2] == ["Pranay Kotasthane", "Arjun Gargeyas"]
    assert page.author == "Pranay Kotasthane"


def test_thin_pages_are_marked_rather_than_dropped():
    page = extract_page("<html><body><nav><a href='/a'>Home</a></nav><p>Menu</p></body></html>", "https://takshashila.org.in/menu")
    assert page.body_quality in ("thin", "empty")


def test_programme_inferred_from_path():
    assert programme_from_url("https://takshashila.org.in/geospatial/course") == "Geospatial Programme"
    assert programme_from_url("https://takshashila.org.in/about") is None
