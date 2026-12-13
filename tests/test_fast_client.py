"""Exercise the desktop updater's network policy without contacting Tencent."""
import http.client
import io
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from haikesi import data
from haikesi.data import Cancelled, DataError, RateLimited, TencentClient, URLS, _Redirect

URL = URLS["heroes"]


class Response(io.BytesIO):
    url = URL
    status = 200


def redirect(client, request, dest=URLS["items"]):
    handler = next(h for h in client._opener.handlers if isinstance(h, _Redirect))
    return handler.redirect_request(request, None, 302, "", {}, dest)


@pytest.mark.parametrize("options,interval,timeout", [
    ({}, 1.01, 15), (dict(interval=.11, timeout=4, retries=0), .11, 4),
])
def test_request_and_redirect_share_one_clock(monkeypatch, options, interval, timeout):
    client = TencentClient(**options)
    now = 0.
    cancel = threading.Event()

    def advance(delay):
        nonlocal now
        now += delay

    cancel.wait = advance
    monkeypatch.setattr(data, "time", SimpleNamespace(monotonic=lambda: now))
    times = []

    def request(req, timeout):
        times.append(now)
        assert redirect(client, req).full_url == URLS["items"]
        times.append(now)
        return Response(b"{}")

    client._opener.open = Mock(side_effect=request)
    for _ in range(2):
        assert client.json(URL, cancel) == {}
    assert times == pytest.approx([i * interval for i in range(4)])
    assert all(call.kwargs["timeout"] == timeout for call in client._opener.open.call_args_list)


def test_concurrent_requests_share_throttle_and_fifth_can_cancel():
    client = TencentClient(interval=.02, timeout=4, retries=0)
    ready = threading.Event()
    release = threading.Event()
    starts = []

    def request(req, timeout):
        starts.append(client._last_request)
        if len(starts) == 4:
            ready.set()
        assert release.wait(5)
        return Response(b"{}")

    client._opener.open = request
    with ThreadPoolExecutor(max_workers=5) as pool:
        first = [pool.submit(client.fetch, URL) for _ in range(4)]
        try:
            assert ready.wait(3)
            cancel = threading.Event()
            fifth = pool.submit(client.fetch, URL, cancel)
            cancel.set()
            with pytest.raises(Cancelled):
                fifth.result(timeout=2)
            assert len(starts) == 4
            assert all(b - a >= .019 for a, b in zip(starts, starts[1:]))
        finally:
            release.set()
        assert all(f.result() == b"{}" for f in first)


def test_redirect_cancellation_is_local_to_its_fetch():
    client = TencentClient(interval=0)
    first_started = threading.Event()
    second_started = threading.Event()
    interrupted = threading.Event()
    cancel = threading.Event()

    def request(req, timeout):
        if req.full_url == URL:
            first_started.set()
            assert second_started.wait(3)
            cancel.set()
            with pytest.raises(Cancelled):
                redirect(client, req)
            interrupted.set()
            raise Cancelled()
        second_started.set()
        assert interrupted.wait(3)
        assert redirect(client, req).full_url == URLS["items"]
        return Response(b"ok")

    client._opener.open = request
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.fetch, URL, cancel)
        assert first_started.wait(3)
        second = pool.submit(client.fetch, URLS["augments"])
        with pytest.raises(Cancelled):
            first.result()
        assert second.result() == b"ok"


def test_allowed_urls_and_response_byte_limit():
    client = TencentClient(interval=0, retries=0)
    client._opener.open = Mock()
    invalid = URL.replace("https:", "http:")
    with pytest.raises(DataError):
        client.fetch(invalid)
    client._opener.open.assert_not_called()
    with pytest.raises(DataError):
        redirect(client, None, invalid)
    bad = Response(b"{}")
    bad.url = invalid
    client._opener.open.side_effect = [bad, Response(b"x" * 65537), Response(b"x" * 65537)]
    with pytest.raises(DataError):
        client.fetch(URL)
    with pytest.raises(DataError, match="大小限制"):
        client.fetch(URL, max_bytes=65536)
    assert len(client.fetch(URL, max_bytes=65537)) == 65537


def test_cancelling_a_blocked_read_discards_partial_body():
    client = TencentClient(interval=0)
    cancel = threading.Event()
    closed = threading.Event()

    class Stalled(Response):
        def read1(self, size):
            cancel.set()
            assert closed.wait(2)
            return b"partial"

        def close(self):
            super().close()
            closed.set()

    client._opener.open = Mock(return_value=Stalled())
    with pytest.raises(Cancelled):
        client.fetch(URL, cancel)
    assert closed.is_set()
    client._opener.open.assert_called_once()


@pytest.mark.parametrize("code,headers", [(429, {}), (503, {"Retry-After": "60"}), (403, {"Retry-After": "60"})])
def test_rate_limited_http_errors_do_not_retry(code, headers):
    client = TencentClient(interval=0)
    body = io.BytesIO(b"private body")
    client._opener.open = Mock(side_effect=urllib.error.HTTPError(URL, code, "busy", headers, body))
    with pytest.raises(RateLimited, match="限流"):
        client.fetch(URL)
    assert body.closed
    client._opener.open.assert_called_once()


@pytest.mark.parametrize("body", ['{"code":"429"}', '{"status":429}', '{"msg":"请求过于频繁"}',
                                  '{"errmsg":"访问频繁，请稍后再试"}', 'Too Many Requests'])
def test_rate_limited_json_does_not_retry(body):
    client = TencentClient(interval=0)
    client._opener.open = Mock(return_value=Response(body.encode()))
    with pytest.raises(RateLimited):
        client.json(URL)
    client._opener.open.assert_called_once()


def test_retry_and_decode_failures():
    client = TencentClient(interval=0)
    cancel = threading.Event()
    cancel.wait = Mock(return_value=False)
    client._opener.open = Mock(side_effect=[TimeoutError(), Response(b"\xef\xbb\xbf[]"), Response(b"invalid")])
    assert client.json(URL, cancel) == []
    cancel.wait.assert_called_once_with(2)
    with pytest.raises(DataError, match="JSON"):
        client.json(URL, cancel)
    client = TencentClient(interval=.11, timeout=4, retries=0)
    client._opener.open = Mock(side_effect=http.client.IncompleteRead(b"private body"))
    with pytest.raises(DataError, match="IncompleteRead") as error:
        client.fetch(URL)
    assert "private" not in str(error.value)
    client._opener.open.assert_called_once()
