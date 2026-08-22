"""Tests for the crawler's Unicode/URL handling and failure classification.

These pin the exact production bug from the crawl logs — a URL containing a smart quote
(India's spelt with U+2019) raising ``UnicodeEncodeError`` inside ``requests`` — and the
misclassification that let such a deterministic client-side fault trip the circuit breaker.
"""
import http.server
import socketserver
import threading
from urllib.parse import quote

import pytest

from crawler.fetcher import (
    PERMANENT_KINDS,
    TRANSPORT_KINDS,
    Fetcher,
    encode_url_for_request,
)

# The literal characters that broke the live crawl.
SMART_QUOTE = "\u2019"  # ’
EN_DASH = "\u2013"      # –
EM_DASH = "\u2014"      # —


# --------------------------------------------------------------------------- #
# URL encoding                                                                 #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        f"https://takshashila.org.in/content/publications/assets/A-Background-to-India{SMART_QUOTE}s-Position.pdf",
        f"https://takshashila.org.in/title-with-en{EN_DASH}dash-and-em{EM_DASH}dash.pdf",
        f"https://takshashila.org.in/content/UN{SMART_QUOTE}s-OEWG-on-Space Threats.html",
    ],
)
def test_encoded_url_is_latin1_safe(url):
    """The whole point: the encoded URL must survive requests' latin-1 request line."""
    encoded = encode_url_for_request(url)
    assert all(ord(ch) < 128 for ch in encoded)
    encoded.encode("latin-1")  # must not raise — this is what requests does internally
    assert SMART_QUOTE not in encoded and EN_DASH not in encoded and EM_DASH not in encoded


def test_encoding_is_idempotent_and_does_not_double_encode():
    url = f"https://takshashila.org.in/India{SMART_QUOTE}s.pdf"
    once = encode_url_for_request(url)
    twice = encode_url_for_request(once)
    assert once == twice
    assert "%2519" not in twice  # would indicate a double-encoded %


def test_plain_ascii_url_passes_through_unchanged():
    url = "https://takshashila.org.in/content/publications/plain.html"
    assert encode_url_for_request(url) == url


def test_existing_percent_encoding_preserved():
    url = "https://takshashila.org.in/already%20quoted/file.pdf"
    assert encode_url_for_request(url) == url


def test_unicode_host_is_idna_encoded():
    encoded = encode_url_for_request("https://त.example/x")
    assert "xn--" in encoded


# --------------------------------------------------------------------------- #
# Failure classification                                                       #
# --------------------------------------------------------------------------- #


def test_unicode_encode_error_classified_permanent():
    try:
        f"India{SMART_QUOTE}s".encode("latin-1")
    except UnicodeEncodeError as exc:
        assert Fetcher.classify(exc) == "encoding"
        assert "encoding" in PERMANENT_KINDS


def test_transport_errors_classified_transport():
    assert Fetcher.classify(ConnectionResetError(10054, "reset by peer")) == "reset"
    assert Fetcher.classify(TimeoutError("timed out")) == "timeout"
    assert {"reset", "timeout", "dns"} <= TRANSPORT_KINDS
    assert PERMANENT_KINDS.isdisjoint(TRANSPORT_KINDS)


# --------------------------------------------------------------------------- #
# Fetcher behaviour: permanent vs transport                                    #
# --------------------------------------------------------------------------- #


class _RaisingSession:
    def __init__(self, exc):
        self.exc = exc
        self.calls = 0

    def get(self, *a, **k):
        self.calls += 1
        raise self.exc

    def close(self):
        pass


def _fetcher(monkeypatch):
    f = Fetcher(timeout=1, max_retries=3)
    monkeypatch.setattr(f, "_recycle_session", lambda *a, **k: None)
    monkeypatch.setattr(f, "await_dns", lambda *a, **k: False)
    return f


def test_permanent_failure_not_retried_and_spares_circuit(monkeypatch):
    f = _fetcher(monkeypatch)
    try:
        f"India{SMART_QUOTE}s".encode("latin-1")
    except UnicodeEncodeError as exc:
        f.session = _RaisingSession(exc)
        result = f.fetch("https://x/India.pdf")
    assert result.status == 0
    assert result.error_kind == "encoding"
    assert result.attempts == 1                 # tried once, not three times
    assert f.session.calls == 1
    assert f._consecutive_failures == 0         # did not count against the host


def test_transport_failure_is_retried(monkeypatch):
    f = _fetcher(monkeypatch)
    monkeypatch.setattr("time.sleep", lambda *a, **k: None)
    f.session = _RaisingSession(ConnectionResetError(10054, "reset by peer"))
    result = f.fetch("https://x/page.html")
    assert result.error_kind == "reset"
    assert result.attempts == 3                 # transport faults are retried
    assert f.session.calls == 3


# --------------------------------------------------------------------------- #
# Live server: a Unicode URL is fetched successfully                           #
# --------------------------------------------------------------------------- #


@pytest.fixture()
def server():
    payload = b"<html><body>space paper</body></html>"

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_live_fetch_of_unicode_url(server):
    f = Fetcher(timeout=5, max_retries=2)
    url = f"{server}/India{SMART_QUOTE}s-Spaceflight.html"  # raw smart quote in the path
    result = f.fetch(url)
    f.close()
    assert result.status == 200
    assert "space paper" in result.text
    assert f.stats["encoding_failures"] == 0


def test_ascii_target_with_unicode_referrer_does_not_crash(server):
    """An ASCII target URL linked from a page whose URL contains a smart quote: the Referer
    header must be encoded too, or requests raises UnicodeEncodeError on the header."""
    f = Fetcher(timeout=5, max_retries=2)
    result = f.fetch(
        f"{server}/a-pathway-to-ai-governance.pdf",             # plain ASCII target
        referrer=f"{server}/India{SMART_QUOTE}s-position.html",  # smart quote in referrer
    )
    f.close()
    assert result.status == 200
    assert f.stats["encoding_failures"] == 0
