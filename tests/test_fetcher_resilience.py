"""The fetcher must recognise the failures that actually occur on long crawls."""
import socket

import pytest

from crawler.fetcher import Fetcher


@pytest.fixture()
def fetcher(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "crawl_backoff_base", 0.05)
    monkeypatch.setattr(settings, "crawl_backoff_max", 0.2)
    monkeypatch.setattr(settings, "crawl_dns_retries", 2)
    instance = Fetcher(delay=0.0, max_retries=1)
    yield instance
    instance.close()


def test_windows_reset_and_dns_errors_are_classified(fetcher):
    reset = ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
    assert Fetcher.classify(reset) == "reset"

    aborted = Exception("('Connection aborted.', RemoteDisconnected('Remote end closed connection without response'))")
    assert Fetcher.classify(aborted) == "reset"

    dns = socket.gaierror(11001, "getaddrinfo failed")
    assert Fetcher.classify(dns) == "dns"

    linux_dns = Exception("NameResolutionError: Failed to resolve 'takshashila.org.in' (Errno -2)")
    assert Fetcher.classify(linux_dns) == "dns"

    assert Fetcher.classify(TimeoutError("read timed out")) == "timeout"
    assert Fetcher.classify(ValueError("something else")) == "other"


def test_dns_backoff_is_longer_than_ordinary_backoff():
    """A resolver that has stopped answering needs seconds; a fast retry is wasted."""
    instance = Fetcher(delay=0.0, max_retries=1)  # default settings, not the fast test ones
    try:
        assert instance._backoff(1, "dns") >= 5.0
        assert instance._backoff(1, "dns") > instance._backoff(1, "reset")
        assert instance._backoff(3, "reset") > instance._backoff(1, "reset")
    finally:
        instance.close()


def test_a_reset_rebuilds_the_connection_pool(fetcher):
    original = fetcher.session
    fetcher._recycle_session("test")
    assert fetcher.session is not original
    assert fetcher.stats["session_rebuilds"] == 1


def test_unresolvable_host_fails_fast_without_raising(fetcher):
    """A host that never resolved should not hold the crawl waiting for the resolver."""
    import time

    started = time.time()
    result = fetcher.fetch("http://host.invalid.takshashila-test/nothing")
    assert result.ok is False
    assert result.error_kind == "dns"
    assert result.status == 0
    assert time.time() - started < 20, "an unknown host should fail quickly, not wait on the resolver"


def test_a_host_that_resolved_before_is_waited_for(fetcher, monkeypatch):
    """A passing resolver failure on a known-good host is retried, not abandoned."""
    fetcher._resolved_hosts.add("known.example")
    waited = {"calls": 0}

    def fake_await(host, max_wait=0):
        waited["calls"] += 1
        return False

    monkeypatch.setattr(fetcher, "await_dns", fake_await)
    result = fetcher.fetch("http://known.example/page")
    assert result.error_kind == "dns"
    assert waited["calls"] >= 1


def test_resolve_returns_none_for_an_invalid_host():
    assert Fetcher.resolve("host.invalid.takshashila-test") is None
