"""B13: a retry after a connection error must not reuse the pooled dead socket."""
import ssl
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from googleapiclient.errors import HttpError

from core import google_docs


class FakeConn:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def make_service():
    conn = FakeConn()
    pool = {"https:docs.googleapis.com": conn}
    http = SimpleNamespace(connections=pool)
    service = SimpleNamespace(_http=SimpleNamespace(http=http))
    return service, pool, conn


def make_fn(first, pool, seen):
    calls = []

    def fn():
        calls.append(1)
        seen.append(dict(pool))
        if len(calls) == 1:
            raise first
        return "ok"
    return fn


@pytest.mark.parametrize("error", [
    BrokenPipeError("broken pipe"),
    ssl.SSLError(1, "[SSL: UNEXPECTED_EOF_WHILE_READING] unexpected eof while reading"),
])
def test_connection_error_drops_pool_before_retry(error):
    service, pool, conn = make_service()
    seen = []
    with patch("core.google_docs.time.sleep"):
        result = google_docs._api_call_with_retry(make_fn(error, pool, seen), service=service)
    assert result == "ok"
    assert conn.closed
    assert pool == {}
    assert seen[0] != {} and seen[1] == {}


def test_http_error_retry_keeps_pool():
    service, pool, conn = make_service()
    err = HttpError(SimpleNamespace(status=503, reason="unavailable"), b"")
    seen = []
    with patch("core.google_docs.time.sleep"):
        result = google_docs._api_call_with_retry(make_fn(err, pool, seen), service=service)
    assert result == "ok"
    assert not conn.closed
    assert len(pool) == 1


def test_without_service_behaves_as_before():
    service, pool, conn = make_service()
    seen = []
    with patch("core.google_docs.time.sleep") as sleep:
        result = google_docs._api_call_with_retry(make_fn(BrokenPipeError(), pool, seen))
    assert result == "ok"
    assert sleep.call_count == 1
    assert not conn.closed
    assert len(pool) == 1
