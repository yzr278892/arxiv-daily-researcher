import contextlib
import http.client
import json
import ssl
import sys
import tempfile
import threading
import time
import traceback
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from pathlib import Path
from unittest.mock import Mock, patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils import arxiv_collector  # noqa: E402
from utils.arxiv_collector import (  # noqa: E402
    ArxivCollectorClient,
    ArxivCollectorError,
    make_collector_server,
    validate_collector_token,
    validate_collector_url,
)
from utils.arxiv_request import (  # noqa: E402
    ArxivRequestController,
    ArxivRequestDeferred,
    ArxivResponse,
    normalize_arxiv_query_url,
)


TOKEN = "synthetic-collector-" + "a" * 40
QUERY = "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&start=0&max_results=100"
FEED = b'''<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
<title>Synthetic query</title><id>synthetic-query</id><updated>2026-11-17T00:00:00Z</updated>
<opensearch:totalResults>0</opensearch:totalResults><opensearch:startIndex>0</opensearch:startIndex><opensearch:itemsPerPage>100</opensearch:itemsPerPage>
</feed>'''
ONE_FEED = FEED.replace(b"<opensearch:totalResults>0", b"<opensearch:totalResults>1").replace(
    b"</feed>",
    b'''<entry><id>http://arxiv.org/abs/2611.00001v1</id><title>Synthetic paper</title>
<published>2026-11-17T00:00:00Z</published><updated>2026-11-17T00:00:00Z</updated>
<summary>Synthetic abstract</summary><author><name>Synthetic Author</name></author>
<link href="https://arxiv.org/abs/2611.00001v1" rel="alternate" type="text/html"/>
<link href="https://arxiv.org/pdf/2611.00001v1" rel="related" type="application/pdf" title="pdf"/>
<category term="quant-ph"/><arxiv:primary_category xmlns:arxiv="http://arxiv.org/schemas/atom" term="quant-ph"/></entry></feed>''',
)


@contextlib.contextmanager
def _server(fetch):
    server = make_collector_server(("127.0.0.1", 0), TOKEN, fetch)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        assert not thread.is_alive()


class _Response:
    def __init__(self, content=FEED, *, status=200, headers=None, chunks=None):
        self.content = content
        self.status_code = status
        self.headers = headers or {}
        self.chunks = chunks if chunks is not None else [content]
        self.closed = False

    def iter_content(self, chunk_size):
        yield from self.chunks

    def close(self):
        self.closed = True


class ArxivCollectorValidationTests(unittest.TestCase):
    def test_valid_urls_have_explicit_private_http_or_https(self):
        cases = {
            "http://127.0.0.1:8731/": "http://127.0.0.1:8731",
            "http://[::1]:8731/": "http://[::1]:8731",
            "http://10.20.30.40:8731": "http://10.20.30.40:8731",
            "http://100.100.100.100:8731": "http://100.100.100.100:8731",
            "http://[fd12::1]:8731": "http://[fd12::1]:8731",
            "http://collector.internal:8731": "http://collector.internal:8731",
            "http://collector.local:8731": "http://collector.local:8731",
            "http://arxiv-collector:8731": "http://arxiv-collector:8731",
            "https://EXAMPLE.invalid:443/collector/": "https://example.invalid/collector",
        }
        for source, normalized in cases.items():
            with self.subTest(source=source):
                self.assertEqual(validate_collector_url(source), normalized)

    def test_invalid_urls_do_not_expose_a_secret_to_public_plain_http(self):
        for value in (
            "", None, " https://collector.invalid", "https://collector.invalid\n",
            "http://example.invalid", "http://8.8.8.8:8731", "http://0x08080808",
            "http://134744072", "http://169.254.169.254", "http://0.0.0.0", "http://224.0.0.1",
            "http://[fe80::1]", "https://user:password@example.invalid",
            "https://example.invalid?token=secret", "https://example.invalid?",
            "https://example.invalid#fragment", "https://example.invalid#",
            "https://example.invalid:0", "https://example.invalid:65536",
            "https://example.invalid:-1", "https://example.invalid/%2e%2e",
            "https://example.invalid/../collector", "https://bad_name.invalid",
            "file:///tmp/socket", "https://a..invalid", "http://[fd12::1%eth0]",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_collector_url(value)

    def test_tokens_are_header_safe_and_long_enough(self):
        self.assertEqual(validate_collector_token(TOKEN), TOKEN)
        for token in ("", None, "a" * 31, "a" * 513, "a" * 32 + "\r\n", "a" * 31 + " ", "测试" * 20):
            with self.subTest(token_type=type(token).__name__):
                with self.assertRaises(ValueError) as caught:
                    validate_collector_token(token)
                self.assertNotIn(str(token), str(caught.exception)) if token else None


class ArxivCollectorServerTests(unittest.TestCase):
    def test_two_clients_share_one_collector_and_forward_no_client_credentials(self):
        seen = []

        def fetch(url):
            seen.append(url)
            return ArxivResponse(200, FEED, {"X-Arxiv-Cache": "hit", "Set-Cookie": TOKEN}, url)

        with _server(fetch) as base:
            for _ in range(2):
                client = ArxivCollectorClient(base, TOKEN)
                self.addCleanup(client.close)
                client.proxies["https"] = "http://ignored.invalid"
                response = client.get(QUERY, headers={"Authorization": "different-secret"}, proxies={"https": "http://also-ignored.invalid"})
                self.assertEqual(response.content, FEED)
                self.assertEqual(response.headers.get("X-Arxiv-Cache"), "hit")
                self.assertNotIn("Set-Cookie", response.headers)
        self.assertEqual(seen, [normalize_arxiv_query_url(QUERY)] * 2)

    def test_real_sdk_uses_collector_protocol_without_direct_arxiv_request(self):
        import arxiv

        seen = []

        def fetch(url):
            seen.append(url)
            return ArxivResponse(200, ONE_FEED, {}, url)

        with _server(fetch) as base:
            client = arxiv.Client(page_size=100, num_retries=0)
            client._session = ArxivCollectorClient(base, TOKEN)
            self.addCleanup(client._session.close)
            rows = list(client.results(arxiv.Search(query="cat:quant-ph", max_results=1)))
        self.assertEqual([row.get_short_id() for row in rows], ["2611.00001v1"])
        self.assertEqual(len(seen), 1)

    def test_authentication_happens_before_query_parsing_or_upstream_fetch(self):
        fetch = Mock()
        with _server(fetch) as base:
            response = requests.post(base + arxiv_collector.QUERY_PATH, data=b"not json", timeout=2)
            self.assertEqual(response.status_code, 401)
            response = requests.post(base + arxiv_collector.QUERY_PATH, json={"url": QUERY}, headers={"Authorization": "Bearer " + "x" * 40}, timeout=2)
            self.assertEqual(response.status_code, 401)
        fetch.assert_not_called()

    def test_health_and_unknown_paths_never_fetch_metadata(self):
        fetch = Mock()
        with _server(fetch) as base:
            response = requests.get(base + "/health", timeout=2)
            self.assertEqual((response.status_code, response.content), (200, b"ok"))
            response = requests.get(base + arxiv_collector.QUERY_PATH, timeout=2)
            self.assertEqual(response.status_code, 404)
            response = requests.post(base + "/other", timeout=2)
            self.assertEqual(response.status_code, 404)
        fetch.assert_not_called()

    def test_only_official_query_urls_and_exact_json_schema_reach_upstream(self):
        fetch = Mock()
        headers = {"Authorization": "Bearer " + TOKEN}
        payloads = [
            {"url": "http://127.0.0.1/private"},
            {"url": "https://export.arxiv.org.evil.invalid/api/query?search_query=a"},
            {"url": "https://export.arxiv.org/api/query?search_query=a&start=0&start=1"},
            {"url": "https://export.arxiv.org/api/query?search_query=a&max_results=2001"},
            {"url": QUERY, "headers": {"Authorization": TOKEN}},
            {"url": QUERY, "proxies": {"https": "http://ignored.invalid"}},
            {"url": 42}, [QUERY], {},
        ]
        with _server(fetch) as base:
            for payload in payloads:
                with self.subTest(kind=type(payload).__name__):
                    response = requests.post(base + arxiv_collector.QUERY_PATH, json=payload, headers=headers, timeout=2)
                    self.assertEqual(response.status_code, 400)
        fetch.assert_not_called()

    def test_duplicate_json_keys_oversized_and_wrong_media_requests_are_rejected(self):
        fetch = Mock()
        headers = {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"}
        with _server(fetch) as base:
            response = requests.post(base + arxiv_collector.QUERY_PATH, data=b'{"url":"first","url":"second"}', headers=headers, timeout=2)
            self.assertEqual(response.status_code, 400)
            # The server rejects the declared length before reading the body.
            # Sending the unread body on a closing socket can reset the reply.
            with contextlib.closing(http.client.HTTPConnection(base.removeprefix("http://"), timeout=2)) as connection:
                oversized = {**headers, "Content-Length": str(arxiv_collector.MAX_REQUEST_BYTES + 1)}
                connection.request("POST", arxiv_collector.QUERY_PATH, headers=oversized)
                self.assertEqual(connection.getresponse().status, 413)
            response = requests.post(base + arxiv_collector.QUERY_PATH, data=b"query", headers={"Authorization": "Bearer " + TOKEN}, timeout=2)
            self.assertEqual(response.status_code, 415)
        fetch.assert_not_called()

    def test_duplicate_auth_and_conflicting_content_length_are_rejected(self):
        fetch = Mock()
        with _server(fetch) as base:
            authority = base.removeprefix("http://")
            for extra, expected in [("Authorization", 401), ("Content-Length", 400)]:
                with self.subTest(extra=extra):
                    connection = http.client.HTTPConnection(authority, timeout=2)
                    self.addCleanup(connection.close)
                    connection.putrequest("POST", arxiv_collector.QUERY_PATH)
                    connection.putheader("Authorization", "Bearer " + TOKEN)
                    connection.putheader("Content-Length", "2")
                    connection.putheader("Content-Type", "application/json")
                    connection.putheader(extra, "Bearer " + TOKEN if extra == "Authorization" else "3")
                    connection.endheaders(b"{}")
                    self.assertEqual(connection.getresponse().status, expected)
        fetch.assert_not_called()

    def test_cooldown_deadline_survives_http_boundary(self):
        deadline = time.time() + 3600

        def fetch(url):
            raise ArxivRequestDeferred(deadline, status_code=429, headers={"Retry-After": "3600"})

        with _server(fetch) as base:
            client = ArxivCollectorClient(base, TOKEN)
            self.addCleanup(client.close)
            with self.assertRaises(ArxivRequestDeferred) as caught:
                client.get(QUERY)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertAlmostEqual(caught.exception.retry_at, deadline, places=4)
        self.assertGreaterEqual(caught.exception.retry_after_seconds, 3598)

    def test_pagination_context_crosses_http_boundary_without_free_form_error(self):
        deadline = time.time() + 60

        def fetch(_url):
            raise ArxivRequestDeferred(
                deadline, reason=TOKEN, status_code=503, upstream_status=200,
                page_start=100, pagination_conflict=True,
            )

        with _server(fetch) as base:
            client = ArxivCollectorClient(base, TOKEN)
            self.addCleanup(client.close)
            with self.assertRaises(ArxivRequestDeferred) as caught:
                client.get(QUERY)
        error = caught.exception
        self.assertEqual(error.status_code, 503)
        self.assertEqual(error.upstream_status, 200)
        self.assertEqual(error.page_start, 100)
        self.assertTrue(error.pagination_conflict)
        self.assertNotIn(TOKEN, str(error))

    def test_upstream_errors_and_invalid_atom_are_safe_failures(self):
        def fail(url):
            raise RuntimeError(TOKEN)

        with _server(fail) as base, self.assertLogs(arxiv_collector.logger, level="ERROR") as logs:
            client = ArxivCollectorClient(base, TOKEN)
            self.addCleanup(client.close)
            with self.assertRaises(ArxivCollectorError) as caught:
                client.get(QUERY)
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(TOKEN, "\n".join(logs.output))
        with _server(lambda url: ArxivResponse(200, b"<html>rate exceeded</html>", {}, url)) as base:
            client = ArxivCollectorClient(base, TOKEN)
            self.addCleanup(client.close)
            with self.assertRaises(ArxivCollectorError):
                client.get(QUERY)


class ArxivCollectorClientTests(unittest.TestCase):
    def _client(self, response=None, error=None):
        session = Mock(spec=requests.Session)
        if error:
            session.post.side_effect = error
        else:
            session.post.return_value = response
        return ArxivCollectorClient("https://collector.example.invalid", TOKEN, session=session), session

    def test_unavailable_collector_has_no_direct_upstream_fallback_or_secret_cause(self):
        for error in (
            requests.ConnectionError(TOKEN),
            requests.ConnectTimeout(TOKEN),
            requests.ReadTimeout(TOKEN),
            requests.exceptions.SSLError(ssl.SSLEOFError(TOKEN)),
            requests.exceptions.ContentDecodingError(TOKEN),
        ):
            with self.subTest(error=type(error).__name__):
                client, session = self._client(error=error)
                with self.assertRaises(ArxivRequestDeferred) as caught:
                    client.get(QUERY)
                self.assertEqual(caught.exception.status_code, 503)
                self.assertGreaterEqual(caught.exception.retry_after_seconds, 59)
                session.post.assert_called_once()
                session.get.assert_not_called()
                formatted = "".join(traceback.format_exception(caught.exception))
                self.assertNotIn(TOKEN, formatted)
                self.assertFalse(session.trust_env)

    def test_certificate_and_request_configuration_failures_are_safe_errors(self):
        for error, message in (
            (requests.exceptions.SSLError(ssl.SSLCertVerificationError(1, TOKEN)), "证书校验失败"),
            (requests.exceptions.InvalidHeader(TOKEN), "核对采集端配置"),
        ):
            with self.subTest(error=type(error).__name__):
                client, _ = self._client(error=error)
                with self.assertRaisesRegex(ArxivCollectorError, message) as caught:
                    client.get(QUERY)
                self.assertNotIn(TOKEN, "".join(traceback.format_exception(caught.exception)))

    def test_stream_disconnect_closes_response_and_keeps_retry_after(self):
        response = _Response(status=503, headers={"Retry-After": "120"})
        response.iter_content = Mock(side_effect=requests.exceptions.ChunkedEncodingError(TOKEN))
        client, _ = self._client(response)
        with patch.object(arxiv_collector.time, "time", return_value=1_800_000_000):
            with self.assertRaises(ArxivRequestDeferred) as caught:
                client.get(QUERY)
        self.assertEqual(caught.exception.retry_after_seconds, 120)
        self.assertTrue(response.closed)

    def test_redirect_is_not_followed_and_authentication_stays_at_original_host(self):
        response = _Response(b"", status=302, headers={"Location": "https://other.invalid"})
        client, session = self._client(response)
        with self.assertRaises(ArxivCollectorError):
            client.get(QUERY)
        self.assertFalse(session.post.call_args.kwargs["allow_redirects"])
        session.post.assert_called_once()
        self.assertTrue(response.closed)

    def test_authentication_error_is_distinct_from_no_results(self):
        response = _Response(b'{"error":"unauthorized"}', status=401)
        client, _ = self._client(response)
        with self.assertRaisesRegex(ArxivCollectorError, "认证失败"):
            client.get(QUERY)
        self.assertTrue(response.closed)

    def test_reverse_proxy_cooldown_parses_seconds_and_http_date(self):
        now = 1_800_000_000
        for status in (429, 502, 503, 504):
            for headers, delay in (
                ({"Retry-After": "3600"}, 3600),
                ({"retry-after": formatdate(now + 3600, usegmt=True)}, 3600),
                ({}, 60),
            ):
                with self.subTest(status=status, headers=headers):
                    response = _Response(b"temporarily unavailable", status=status, headers=headers)
                    client, _ = self._client(response)
                    with patch.object(arxiv_collector.time, "time", return_value=now):
                        with self.assertRaises(ArxivRequestDeferred) as caught:
                            client.get(QUERY)
                    self.assertEqual(caught.exception.status_code, status)
                    self.assertEqual(caught.exception.retry_at, now + delay)
                    self.assertTrue(response.closed)

    def test_malformed_declared_and_streamed_response_lengths_are_bounded(self):
        for response in (
            _Response(headers={"Content-Length": "invalid"}),
            _Response(headers={"Content-Length": "-1"}),
            _Response(headers={"Content-Length": "17"}),
            _Response(chunks=[b"x" * 10, b"x" * 10]),
        ):
            with self.subTest(headers=response.headers):
                client, _ = self._client(response)
                with patch.object(arxiv_collector, "MAX_RESPONSE_BYTES", 16), self.assertRaises(ArxivCollectorError):
                    client.get(QUERY)
                self.assertTrue(response.closed)

    def test_invalid_success_response_is_not_returned_as_zero_papers(self):
        response = _Response(b"<html>rate exceeded</html>")
        client, _ = self._client(response)
        with self.assertRaisesRegex(ArxivCollectorError, "无效"):
            client.get(QUERY)
        self.assertTrue(response.closed)


if __name__ == "__main__":
    unittest.main()
