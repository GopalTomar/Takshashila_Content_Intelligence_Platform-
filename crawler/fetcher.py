"""HTTP fetching built for long single-host crawls on unreliable networks.

Two failures dominate real crawls of a single site from a laptop, and both were seen
against takshashila.org.in from Windows:

* ``ConnectionResetError(10054)`` — the server, a CDN or a WAF drops a keep-alive socket
  that has been held open across many requests. Retrying over the same pooled connection
  fails again, so the session itself has to be rebuilt.
* ``NameResolutionError`` / ``getaddrinfo failed (11001)`` — the local resolver stops
  answering for a few seconds under sustained crawling. A two-second retry is useless
  here: the fix is to wait for the resolver to recover and only then continue.

The fetcher therefore classifies each failure, waits appropriately, recycles its
connection pool, and opens a circuit breaker when a host stops answering altogether, so
that a passing network fault does not mark every remaining URL as permanently failed.
"""
from __future__ import annotations

import random
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional
from urllib.parse import urlparse

from config.settings import settings
from utils.logging_utils import get_logger

log = get_logger(__name__)

DNS_MARKERS = (
    "getaddrinfo",
    "name or service not known",
    "nameresolutionerror",
    "temporary failure in name resolution",
    "11001",
)
RESET_MARKERS = (
    "connection aborted",
    "connectionreseterror",
    "10054",
    "remotedisconnected",
    "connection reset by peer",
    "broken pipe",
)
RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 522, 524}

# Failures that will never succeed on retry and say nothing about the host's health.
# Classifying these correctly is what stops a malformed URL from being retried three times
# and, worse, from tripping the circuit breaker as if the server had gone down.
ENCODING_MARKERS = (
    "codec can't encode",
    "codec can't decode",
    "unicodeencodeerror",
    "unicodedecodeerror",
    "ordinal not in range",
)
URL_MARKERS = (
    "invalidurl",
    "invalid url",
    "failed to parse",
    "label empty or too long",
    "invalid ipv6 url",
    "no host supplied",
)

# Genuine transport faults — only these say anything about whether the host is reachable,
# so only these count toward the circuit breaker and are worth retrying.
TRANSPORT_KINDS = frozenset({"dns", "reset", "timeout", "tls", "redirects", "other"})
# Deterministic client-side faults: never retried, never counted against the host.
PERMANENT_KINDS = frozenset({"encoding", "url"})


def encode_url_for_request(url: str) -> str:
    """Return an ASCII, RFC 3986-safe form of `url` fit for an HTTP request line.

    ``requests``/``urllib3`` encode the request line and headers as latin-1, so a URL whose
    path or query contains raw non-ASCII characters — a smart quote (’), an en/em dash (–—),
    a Unicode slug or filename — raises ``UnicodeEncodeError`` before a single byte reaches
    the network. That is a client-side encoding bug, not a server fault, yet it surfaced as a
    "network failure" and tripped the circuit breaker.

    This percent-encodes non-ASCII bytes in the path and query as UTF-8 (leaving existing
    ``%XX`` escapes intact), IDNA-encodes a Unicode host, and drops the fragment (never sent
    to a server). ASCII URLs pass through unchanged, so nothing that worked before changes.
    """
    from urllib.parse import urlsplit, urlunsplit

    try:
        import requests.utils as rutils
    except Exception:  # pragma: no cover - requests is always present in practice
        rutils = None

    try:
        parts = urlsplit(url)
    except ValueError:
        return url

    netloc = parts.netloc
    host = parts.hostname
    if host and any(ord(ch) > 127 for ch in host):
        try:
            encoded_host = host.encode("idna").decode("ascii")
            # Preserve any userinfo/port around the host when substituting.
            netloc = netloc.replace(host, encoded_host)
        except Exception:
            pass

    rebuilt = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    if rutils is not None:
        # requote_uri unquotes only unreserved characters then re-quotes, so it neither
        # double-encodes existing %XX nor leaves raw non-ASCII behind.
        try:
            return rutils.requote_uri(rebuilt)
        except Exception:
            pass
    from urllib.parse import quote

    return quote(rebuilt, safe="!#$%&'()*+,/:;=?@[]~")


class HostUnavailable(RuntimeError):
    """Raised when a host has been unreachable for longer than the abort window."""


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    content_type: str
    text: str = ""
    content: bytes = b""
    headers: Dict[str, str] = field(default_factory=dict)
    error: Optional[str] = None
    error_kind: Optional[str] = None
    rendered: bool = False
    attempts: int = 1
    elapsed_ms: int = 0

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 300

    @property
    def not_modified(self) -> bool:
        return self.status == 304

    @property
    def gone(self) -> bool:
        return self.status in (404, 410)

    @property
    def is_html(self) -> bool:
        if "html" in (self.content_type or "").lower():
            return True
        return not self.content_type and bool(self.text)

    @property
    def is_pdf(self) -> bool:
        return "pdf" in (self.content_type or "").lower() or self.final_url.lower().split("?")[0].endswith(".pdf")

    @property
    def is_xml(self) -> bool:
        lowered = (self.content_type or "").lower()
        return "xml" in lowered or self.final_url.lower().split("?")[0].endswith((".xml", ".xml.gz"))


class Fetcher:
    """One request at a time, spaced by a delay, with patient and typed retries."""

    def __init__(
        self,
        delay: Optional[float] = None,
        timeout: Optional[int] = None,
        use_playwright: Optional[bool] = None,
        max_retries: Optional[int] = None,
    ):
        import requests

        self._requests = requests
        self.delay = settings.crawl_delay_seconds if delay is None else max(0.0, delay)
        self.timeout = timeout or settings.crawl_timeout
        self.use_playwright = settings.crawl_use_playwright if use_playwright is None else use_playwright
        self.max_retries = max_retries or settings.crawl_max_retries

        self._lock = threading.Lock()
        self._last_request = 0.0
        self._requests_made = 0
        self._consecutive_failures = 0
        self._unavailable_since: Optional[float] = None
        self._resolved_hosts: set = set()
        self._browser = None
        self._playwright = None
        self.session = self._build_session()

        self.stats = {
            "requests": 0,
            "retries": 0,
            "dns_failures": 0,
            "connection_resets": 0,
            "timeouts": 0,
            "encoding_failures": 0,
            "url_failures": 0,
            "rate_limited": 0,
            "session_rebuilds": 0,
            "bytes": 0,
        }

    # ------------------------------------------------------------- session --
    def _build_session(self):
        session = self._requests.Session()
        session.headers.update(
            {
                "User-Agent": settings.crawl_user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.8,*/*;q=0.7",
                "Accept-Language": "en-IN,en;q=0.9",
                "Accept-Encoding": "gzip, deflate",
                "Connection": "keep-alive",
            }
        )
        try:
            from requests.adapters import HTTPAdapter

            # Retries are handled in this class rather than in urllib3, so that each
            # failure can be classified and waited on differently.
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=0)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
        except Exception:  # pragma: no cover - the adapter is always available in practice
            pass
        return session

    def _recycle_session(self, reason: str) -> None:
        """Throw away the connection pool. Required after a reset: the pooled socket is dead."""
        try:
            self.session.close()
        except Exception:
            pass
        self.session = self._build_session()
        self.stats["session_rebuilds"] += 1
        log.info("Connection pool rebuilt (%s)", reason)

    # ---------------------------------------------------------------- wait --
    def _wait(self) -> None:
        with self._lock:
            elapsed = time.time() - self._last_request
            if elapsed < self.delay:
                time.sleep(self.delay - elapsed)
            self._last_request = time.time()

    def _backoff(self, attempt: int, kind: str) -> float:
        base = settings.crawl_backoff_base
        if kind == "dns":
            base = max(base, 5.0)  # the resolver needs seconds, not milliseconds
        wait = min(settings.crawl_backoff_max, base * (2 ** (attempt - 1)))
        return wait + random.uniform(0, wait * 0.25)  # jitter, so retries do not synchronise

    # ------------------------------------------------------------ resolver --
    @staticmethod
    def resolve(host: str, timeout: float = 5.0) -> Optional[str]:
        """Resolve a host once, returning the first address or None."""
        previous = socket.getdefaulttimeout()
        socket.setdefaulttimeout(timeout)
        try:
            infos = socket.getaddrinfo(host, None)
            return infos[0][4][0] if infos else None
        except (socket.gaierror, OSError):
            return None
        finally:
            socket.setdefaulttimeout(previous)

    def await_dns(self, host: str, max_wait: float = 120.0) -> bool:
        """Block until the resolver answers for `host`, or give up after `max_wait`."""
        deadline = time.time() + max_wait
        delay = 2.0
        while time.time() < deadline:
            if self.resolve(host) is not None:
                return True
            log.warning("Resolver not answering for %s; waiting %.0fs", host, delay)
            time.sleep(delay)
            delay = min(30.0, delay * 1.7)
        return self.resolve(host) is not None

    @staticmethod
    def classify(exception: Exception) -> str:
        text = f"{type(exception).__name__}: {exception}".lower()
        # Deterministic client-side faults first: these must never be retried or counted as
        # transport failures, otherwise a single bad URL trips the circuit breaker.
        if any(marker in text for marker in ENCODING_MARKERS):
            return "encoding"
        if any(marker in text for marker in URL_MARKERS):
            return "url"
        if any(marker in text for marker in DNS_MARKERS):
            return "dns"
        if any(marker in text for marker in RESET_MARKERS):
            return "reset"
        if "timeout" in text or "timed out" in text:
            return "timeout"
        if "ssl" in text or "certificate" in text:
            return "tls"
        if "too many redirects" in text:
            return "redirects"
        return "other"

    # --------------------------------------------------------------- fetch --
    def fetch(
        self,
        url: str,
        conditional: Optional[Dict[str, str]] = None,
        render: bool = False,
        referrer: Optional[str] = None,
    ) -> FetchResult:
        """GET `url`, retrying patiently and classifying every failure."""
        host = urlparse(url).netloc
        attempts = max(1, self.max_retries)
        last_error: Optional[str] = None
        last_kind: Optional[str] = None
        started = time.time()
        attempt = 0

        while attempt < attempts:
            attempt += 1
            self._wait()
            headers = dict(conditional or {})
            if referrer:
                # The Referer is a URL too: if the linking page's address carries a smart
                # quote or dash, encoding the *header* to latin-1 fails just as the request
                # line would. This was the cause of failures on plainly-ASCII target URLs.
                headers["Referer"] = encode_url_for_request(referrer)
            try:
                request_url = encode_url_for_request(url)
                response = self.session.get(
                    request_url,
                    timeout=(min(15, self.timeout), self.timeout),
                    headers=headers,
                    allow_redirects=True,
                )
                self.stats["requests"] += 1
                self._requests_made += 1
                self._resolved_hosts.add(host)
                self._consecutive_failures = 0
                self._unavailable_since = None

                # Rebuild the pool periodically: long-lived keep-alive sockets are
                # precisely what gets reset on a sustained crawl.
                if settings.crawl_recycle_after and self._requests_made % settings.crawl_recycle_after == 0:
                    self._recycle_session("scheduled recycle")

                if response.status_code in RETRYABLE_STATUS and attempt < attempts:
                    wait = self._retry_after(response) or self._backoff(attempt, "status")
                    if response.status_code == 429:
                        self.stats["rate_limited"] += 1
                    log.warning(
                        "HTTP %s for %s; waiting %.1fs (%s/%s)", response.status_code, url, wait, attempt, attempts
                    )
                    self.stats["retries"] += 1
                    time.sleep(wait)
                    continue

                content_type = response.headers.get("Content-Type", "")
                lowered = content_type.lower()
                text = ""
                if any(token in lowered for token in ("html", "xml", "text", "json")) or not content_type:
                    text = self._decode(response)
                binary = response.content if "html" not in lowered else b""
                self.stats["bytes"] += len(response.content or b"")

                result = FetchResult(
                    url=url,
                    final_url=str(response.url),
                    status=response.status_code,
                    content_type=content_type,
                    text=text,
                    content=binary,
                    headers=dict(response.headers),
                    attempts=attempt,
                    elapsed_ms=int((time.time() - started) * 1000),
                )
                if render and self.use_playwright and result.is_html:
                    rendered = self._render(url)
                    if rendered:
                        result.text = rendered
                        result.rendered = True
                if not result.ok and not result.not_modified and not result.gone:
                    result.error = f"HTTP {response.status_code}"
                    result.error_kind = "http"
                return result

            except Exception as exception:  # requests raises a wide family of errors here
                kind = self.classify(exception)
                last_error = f"{type(exception).__name__}: {exception}"[:400]
                last_kind = kind

                # Deterministic client-side faults (bad encoding, malformed URL) will never
                # succeed on retry and say nothing about the host. They must not be retried
                # and must not count toward the circuit breaker.
                if kind in PERMANENT_KINDS:
                    self.stats[f"{kind}_failures"] = self.stats.get(f"{kind}_failures", 0) + 1
                    log.warning("Permanent %s failure for %s: %s (not retried)", kind, url, exception)
                    break

                # From here on the fault is a genuine transport error.
                self._consecutive_failures += 1
                if self._unavailable_since is None:
                    self._unavailable_since = time.time()

                if kind == "dns":
                    self.stats["dns_failures"] += 1
                elif kind == "reset":
                    self.stats["connection_resets"] += 1
                elif kind == "timeout":
                    self.stats["timeouts"] += 1

                if kind in ("reset", "timeout", "tls"):
                    self._recycle_session(kind)

                if kind == "dns":
                    # A host that resolved earlier in this session is suffering a passing
                    # resolver failure and is worth waiting for. A host that has never
                    # resolved is more likely to be misspelt or genuinely absent, so it
                    # fails quickly rather than holding the crawl for two minutes.
                    if host in self._resolved_hosts:
                        attempts = max(attempts, settings.crawl_dns_retries)
                        if self.await_dns(host, max_wait=min(120.0, settings.crawl_backoff_max * 2)):
                            log.info("Resolver recovered for %s; retrying %s", host, url)
                            self.stats["retries"] += 1
                            continue
                    else:
                        log.warning("%s has not resolved in this session; not waiting on the resolver", host)
                        break

                if attempt >= attempts:
                    break

                wait = self._backoff(attempt, kind)
                log.warning(
                    "Fetch failed (%s/%s, %s) for %s: %s — retrying in %.1fs",
                    attempt,
                    attempts,
                    kind,
                    url,
                    exception,
                    wait,
                )
                self.stats["retries"] += 1
                time.sleep(wait)
                self._check_circuit(host)

        log.error("Giving up on %s after %s attempt(s): %s", url, attempt, last_error)
        return FetchResult(
            url=url,
            final_url=url,
            status=0,
            content_type="",
            error=last_error,
            error_kind=last_kind,
            attempts=attempt,
            elapsed_ms=int((time.time() - started) * 1000),
        )

    @staticmethod
    def _decode(response) -> str:
        """Decode a response body correctly.

        requests defaults to ISO-8859-1 whenever the HTTP header omits a charset, which is
        the HTTP/1.1 rule but wrong for the modern web: most such pages are UTF-8. Decoding
        UTF-8 bytes as Latin-1 is exactly what turns an em-dash into "\u00e2\u20ac\u201d".
        The body's own <meta charset> and a UTF-8 trial are trusted before that default.
        """
        raw = response.content or b""
        if not raw:
            return ""

        header_charset = None
        content_type = response.headers.get("Content-Type", "").lower()
        if "charset=" in content_type:
            header_charset = content_type.split("charset=", 1)[1].split(";")[0].strip() or None

        meta_charset = None
        head = raw[:4096].lower()
        for marker in (b"charset=", b"charset ="):
            index = head.find(marker)
            if index != -1:
                fragment = head[index + len(marker):index + len(marker) + 40]
                fragment = fragment.strip(b" \"'>/")
                meta_charset = fragment.split(b'"')[0].split(b"'")[0].split(b">")[0].split(b";")[0].decode("ascii", "ignore").strip()
                break

        candidates = []
        for charset in (header_charset, meta_charset, "utf-8"):
            if charset and charset.lower() not in [c.lower() for c in candidates]:
                candidates.append(charset)
        # ISO-8859-1 never fails, so it is the last resort only.
        candidates.append("cp1252")
        candidates.append("iso-8859-1")

        for charset in candidates:
            try:
                decoded = raw.decode(charset)
                # If a declared non-UTF-8 charset produced replacement characters, keep trying.
                if "\ufffd" not in decoded or charset in ("iso-8859-1", "cp1252"):
                    return decoded
            except (LookupError, UnicodeDecodeError):
                continue
        return raw.decode("utf-8", "replace")

    def _retry_after(self, response) -> Optional[float]:
        raw = response.headers.get("Retry-After")
        if not raw:
            return None
        try:
            return min(settings.crawl_backoff_max, float(raw))
        except ValueError:
            return None

    def _check_circuit(self, host: str) -> None:
        """Pause when a host stops answering; abort when it stays down."""
        if self._consecutive_failures < settings.crawl_circuit_threshold:
            return
        down_for = time.time() - (self._unavailable_since or time.time())
        if down_for > settings.crawl_abort_after_minutes * 60:
            raise HostUnavailable(
                f"{host} has been unreachable for {down_for / 60:.1f} minutes. "
                "The crawl has been stopped and its queue saved; resume it when the network recovers."
            )
        log.warning(
            "%s consecutive failures for %s — pausing %.0fs before continuing",
            self._consecutive_failures,
            host,
            settings.crawl_circuit_cooldown,
        )
        self._recycle_session("circuit breaker")
        time.sleep(settings.crawl_circuit_cooldown)
        self._consecutive_failures = 0

    # --------------------------------------------------------- diagnostics --
    def diagnose(self, url: Optional[str] = None) -> Dict[str, object]:
        """Check DNS, TCP and HTTP for a host. Used by `manage.py doctor`."""
        target = url or settings.site_root
        parsed = urlparse(target)
        host = parsed.netloc
        port = 443 if parsed.scheme == "https" else 80
        report: Dict[str, object] = {"url": target, "host": host}

        started = time.time()
        address = self.resolve(host)
        report["dns"] = {"ok": address is not None, "address": address, "ms": int((time.time() - started) * 1000)}

        if address:
            started = time.time()
            try:
                with socket.create_connection((host, port), timeout=10):
                    report["tcp"] = {"ok": True, "port": port, "ms": int((time.time() - started) * 1000)}
            except OSError as exc:
                report["tcp"] = {"ok": False, "port": port, "error": str(exc)}
        else:
            report["tcp"] = {"ok": False, "error": "skipped, DNS did not resolve"}

        started = time.time()
        result = self.fetch(target)
        report["http"] = {
            "ok": result.ok,
            "status": result.status,
            "attempts": result.attempts,
            "content_type": result.content_type,
            "bytes": len(result.text or "") or len(result.content or b""),
            "error": result.error,
            "ms": int((time.time() - started) * 1000),
        }
        report["stats"] = dict(self.stats)
        return report

    # -------------------------------------------------------------- render --
    def _render(self, url: str) -> Optional[str]:
        """Render with Playwright when a page needs JavaScript to produce content."""
        try:
            if self._browser is None:
                from playwright.sync_api import sync_playwright

                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.launch(headless=True)
            page = self._browser.new_page(user_agent=settings.crawl_user_agent)
            page.goto(url, timeout=self.timeout * 1000, wait_until="networkidle")
            html = page.content()
            page.close()
            return html
        except Exception as exc:
            log.warning("Playwright rendering unavailable for %s: %s", url, exc)
            return None

    def close(self) -> None:
        try:
            self.session.close()
        finally:
            if self._browser is not None:
                try:
                    self._browser.close()
                    self._playwright.stop()
                except Exception:
                    pass
                self._browser = None
                self._playwright = None
