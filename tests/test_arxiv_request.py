import multiprocessing
import hashlib
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

import requests

from utils.arxiv_request import (
    ARXIV_MAX_RESPONSE_BYTES, ARXIV_USER_AGENT, ArxivRequestController,
    ArxivRequestError, ArxivRequestDeferred, normalize_arxiv_query_url,
    retry_after_deadline, validate_arxiv_atom,
)


URL = "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&start=0&max_results=100"
ATOM = b'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:os="http://a9.com/-/spec/opensearch/1.1/"><id>synthetic</id><title>synthetic</title><updated>2026-11-17T00:00:00Z</updated><os:totalResults>0</os:totalResults><os:startIndex>0</os:startIndex><os:itemsPerPage>100</os:itemsPerPage></feed>'''


class Clock:
    def __init__(self):
        self.value = 1000.0
        self.sleeps = []

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


class Response:
    def __init__(self, content=ATOM, status=200, headers=None, on_read=None):
        self.status_code = status
        self.headers = headers or {}
        self.content = content
        self.on_read = on_read
        self.closed = False

    def iter_content(self, chunk_size):
        if self.on_read:
            self.on_read()
        yield self.content

    def close(self):
        self.closed = True


class Session:
    def __init__(self, responses, clock):
        self.responses = list(responses)
        self.clock = clock
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append((url, self.clock.now(), kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _physical_request_process(root, ready, release, events):
    class PhysicalSession:
        def get(self, url, **kwargs):
            events.put(("start", time.time()))
            ready.set()
            return Response(on_read=lambda: release.wait(8))

    controller = ArxivRequestController(Path(root), session=PhysicalSession(), interval_seconds=3)
    result = controller.get(URL)
    events.put(("end", time.time()))
    assert result.content == ATOM


class ArxivRequestTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.clock = Clock()

    def controller(self, responses, **kwargs):
        session = Session(responses, self.clock)
        controller = ArxivRequestController(
            self.root, session=session, clock=self.clock.now, sleep=self.clock.sleep,
            jitter=lambda: 0, **kwargs
        )
        return controller, session

    def test_independent_clients_share_spacing_after_complete_body(self):
        def read_body():
            self.clock.value += 0.5

        first, first_session = self.controller([Response(on_read=read_body)])
        second, second_session = self.controller([Response()])
        first.get(URL)
        second.get(URL)
        self.assertEqual(first_session.requests[0][1], 1000)
        self.assertEqual(second_session.requests[0][1], 1006.5)
        self.assertEqual(self.clock.sleeps, [6])
        self.assertEqual(second.state(), {"next_allowed": 1012.5})
        self.assertEqual(first.database_path.stat().st_mode & 0o777, 0o600)

    def test_sdk_headers_are_replaced_and_request_options_are_bounded(self):
        response = Response()
        controller, session = self.controller([response])
        result = controller.get(URL, headers={"user-agent": "old-sdk", "Authorization": "secret"}, proxies={"https": "http://proxy.invalid"})
        options = session.requests[0][2]
        self.assertEqual(options["headers"]["User-Agent"], ARXIV_USER_AGENT)
        self.assertNotIn("Authorization", options["headers"])
        self.assertEqual(options["timeout"], (15, 90))
        self.assertTrue(options["stream"])
        self.assertFalse(options["allow_redirects"])
        self.assertEqual(options["proxies"], {"https": "http://proxy.invalid"})
        self.assertEqual(result.content, ATOM)
        self.assertTrue(response.closed)

    def test_only_the_arxiv_query_endpoint_receives_the_configured_contact(self):
        contact = "synthetic+arxiv@example.invalid"
        redirected = "https://example.invalid/api/query?search_query=cat%3Aquant-ph"
        controller, session = self.controller(
            [Response(status=302, headers={"Location": redirected})],
            contact_email=contact,
        )
        with self.assertRaisesRegex(ValueError, "arXiv 官方 HTTPS 查询接口"):
            controller.get(URL, headers={"User-Agent": "fixture-sdk"})
        self.assertEqual(len(session.requests), 1)
        self.assertEqual(
            session.requests[0][2]["headers"]["User-Agent"],
            f"{ARXIV_USER_AGENT} (mailto:{contact})",
        )

    def test_connection_failure_still_preserves_spacing_for_next_client(self):
        first, _ = self.controller([requests.ConnectionError("synthetic")])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            first.get(URL)
        second, session = self.controller([Response()])
        with self.assertRaises(ArxivRequestDeferred):
            second.get(URL)
        self.assertFalse(session.requests)
        self.clock.value = caught.exception.retry_at
        second.get(URL)
        self.assertEqual(session.requests[0][1], 1060)

    def test_explicit_timeout_never_disables_or_exceeds_the_network_bound(self):
        for value, expected in [(None, (15, 90)), (1200, (15, 90)), ((4, 12), (4, 12))]:
            with self.subTest(value=value):
                controller, session = self.controller([Response()])
                controller.get(URL, timeout=value)
                self.assertEqual(session.requests[0][2]["timeout"], expected)
        for value in [0, float("inf"), (1,), True, (1, None)]:
            with self.subTest(value=value):
                controller, session = self.controller([])
                with self.assertRaises(ValueError):
                    controller.get(URL, timeout=value)
                self.assertFalse(session.requests)

    def test_close_failure_also_advances_spacing(self):
        response = Response(on_read=lambda: setattr(self.clock, "value", self.clock.value + 2))
        response.close = lambda: (_ for _ in ()).throw(RuntimeError("synthetic close failure"))
        controller, _ = self.controller([response])
        with self.assertRaises(RuntimeError):
            controller.get(URL)
        self.assertEqual(controller.state(), {"next_allowed": 1008})

    def test_redirect_hops_each_spend_budget_and_close_response(self):
        first = Response(content=b"", status=302, headers={"Location": "/api/query?search_query=cat%3Aquant-ph&start=100&max_results=100"})
        second = Response()
        controller, session = self.controller([first, second])
        controller.get(URL)
        self.assertEqual([item[1] for item in session.requests], [1000, 1006])
        self.assertTrue(first.closed and second.closed)

    def test_redirect_to_other_host_is_rejected_before_another_request(self):
        response = Response(content=b"", status=302, headers={"Location": "https://example.invalid/api/query"})
        controller, session = self.controller([response])
        with self.assertRaises(ValueError):
            controller.get(URL)
        self.assertEqual(len(session.requests), 1)
        self.assertTrue(response.closed)

    def test_invalid_atom_and_bounded_bodies_are_rejected_and_closed(self):
        for response in [Response(content=b"<html>rate exceeded</html>"), Response(content=b"not xml"), Response(content=ATOM, headers={"Content-Length": str(ARXIV_MAX_RESPONSE_BYTES + 1)}), Response(content=b"x" * (ARXIV_MAX_RESPONSE_BYTES + 1))]:
            with self.subTest(response=response):
                controller, _ = self.controller([response])
                with self.assertRaises(ArxivRequestError):
                    controller.get(URL)
                self.assertTrue(response.closed)
                self.clock.value = max(self.clock.value, controller.status()["cooldown_until"])

    def test_endpoint_validation_rejects_credentials_duplicates_and_unbounded_pages(self):
        invalid = ["http://export.arxiv.org/api/query", "https://user:secret@export.arxiv.org/api/query", "https://export.arxiv.org.evil.invalid/api/query", "https://export.arxiv.org/api/query#fragment", "https://export.arxiv.org/api/query?start=1&start=2", "https://export.arxiv.org/api/query?max_results=2001", "https://export.arxiv.org/api/query?start=-1", "https://export.arxiv.org/api/query?search_query=cat%0Asecret", "https://export.arxiv.org/api/query?unexpected=1"]
        controller, session = self.controller([])
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                controller.get(url)
        self.assertFalse(session.requests)
        self.assertFalse(controller.database_path.exists())
        self.assertEqual(normalize_arxiv_query_url("https://export.arxiv.org:443/api/query?start=000&search_query=cat%3Aquant-ph"), "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&start=0")

    def test_invalid_feeds_cannot_be_declared_successful_empty_results(self):
        validate_arxiv_atom(ATOM)
        for content in [ATOM.replace(b">0</os:totalResults>", b">3</os:totalResults>"), b"<!DOCTYPE feed [<!ENTITY x 'synthetic'>]><feed/>", b"<feed/>"]:
            with self.subTest(content=content), self.assertRaises(ArxivRequestError):
                validate_arxiv_atom(content)

    def test_global_minimum_interval_is_enforced(self):
        for value in [0, -1, 2.999, float("nan"), float("inf")]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                ArxivRequestController(self.root, interval_seconds=value)

    def test_numeric_retry_after_is_complete_and_shared_without_more_http_calls(self):
        response = Response(content=b"too many requests", status=429,
                            headers={"Retry-After": "3600", "Set-Cookie": "secret"})
        first, session = self.controller([response])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            first.get(URL)
        error = caught.exception
        self.assertEqual(error.retry_at, 4600)
        self.assertEqual(error.retry_after_seconds, 3600)
        self.assertEqual(error.status_code, 429)
        self.assertEqual(error.headers, {"Retry-After": "3600"})
        self.assertEqual(len(session.requests), 1)
        self.assertTrue(response.closed)
        second, second_session = self.controller([Response()])
        with self.assertRaises(ArxivRequestDeferred) as blocked:
            second.get(URL)
        self.assertEqual(blocked.exception.retry_at, 4600)
        self.assertFalse(second_session.requests)
        status = second.status()
        self.assertEqual(status["physical_requests"], 1)
        self.assertEqual(status["pending_requests"], 1)
        self.assertEqual(status["consecutive_failures"], 1)
        self.assertEqual(status["rate_limited_requests"], 1)
        with sqlite3.connect(first.database_path) as connection:
            row = connection.execute("SELECT * FROM deferred_requests").fetchone()
        self.assertEqual(row[0], hashlib.sha256(normalize_arxiv_query_url(URL).encode()).hexdigest())
        self.assertEqual(row[1:4], (4600, 1, 429))

    def test_date_retry_after_and_missing_header_exponential_backoff_survive_restart(self):
        date = format_datetime(datetime.fromtimestamp(8200, timezone.utc), usegmt=True)
        first, _ = self.controller([Response(status=503, headers={"retry-after": date})])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            first.get(URL)
        self.assertEqual(caught.exception.retry_at, 8200)
        self.clock.value = 8200
        second, _ = self.controller([Response(status=429)])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            second.get(URL)
        self.assertEqual(caught.exception.retry_at, 8320)
        with sqlite3.connect(first.database_path) as connection:
            self.assertEqual(connection.execute("SELECT attempt_count FROM deferred_requests").fetchone()[0], 2)
        self.clock.value = 8320
        third, _ = self.controller([Response()])
        third.get(URL)
        self.assertEqual(third.status()["consecutive_failures"], 0)
        self.assertEqual(third.status()["pending_requests"], 0)
        self.assertEqual(third.status()["cooldown_until"], 0)
        self.assertEqual(third.status()["successful_requests"], 1)

    def test_status_is_read_only_and_never_waits_for_network_flock(self):
        controller, _ = self.controller([Response()])
        self.assertEqual(controller.state(), {"next_allowed": 0})
        self.assertFalse(controller.gate_path.parent.exists())
        controller.get(URL)
        import fcntl
        with controller.gate_path.open("a+") as gate:
            fcntl.flock(gate, fcntl.LOCK_EX)
            started = time.monotonic()
            self.assertEqual(controller.status()["physical_requests"], 1)
            self.assertLess(time.monotonic() - started, 0.5)
            fcntl.flock(gate, fcntl.LOCK_UN)

    def test_previous_budget_schema_is_readable_and_migrates_on_first_request(self):
        controller, session = self.controller([Response()])
        controller.database_path.parent.mkdir(parents=True)
        with sqlite3.connect(controller.database_path) as connection:
            connection.execute("CREATE TABLE request_budget (id INTEGER PRIMARY KEY,next_allowed REAL NOT NULL)")
            connection.execute("INSERT INTO request_budget VALUES (1,1006)")
        self.assertEqual(controller.status()["next_allowed"], 1006)
        controller.get(URL)
        self.assertEqual(session.requests[0][1], 1006)
        self.assertEqual(controller.status()["successful_requests"], 1)

    def test_rate_limit_html_is_deferred_instead_of_successful_empty_results(self):
        controller, session = self.controller([Response(content=b"<html>rate exceeded</html>")])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            controller.get(URL)
        self.assertEqual(caught.exception.status_code, 429)
        self.assertEqual(controller.status()["pending_requests"], 1)
        self.assertEqual(len(session.requests), 1)

    def test_truncated_error_body_preserves_server_cooldown(self):
        response = Response(status=429, headers={"Retry-After": "7200", "Content-Length": str(ARXIV_MAX_RESPONSE_BYTES + 1)})
        controller, session = self.controller([response])
        with self.assertRaises(ArxivRequestDeferred) as caught:
            controller.get(URL)
        self.assertEqual(caught.exception.retry_at, 8200)
        self.assertTrue(response.closed)
        self.assertEqual(len(session.requests), 1)

    def test_retry_after_parser_accepts_standard_forms_and_ignores_invalid_fields(self):
        for value in ["bad", "-1", "1.5", "inf"]:
            with self.subTest(value=value):
                self.assertIsNone(retry_after_deadline({"Retry-After": value}, 1000))
        self.assertEqual(retry_after_deadline({"RETRY-AFTER": "3600"}, 1000), 4600)
        self.assertEqual(retry_after_deadline({"Retry-After": "0"}, 1000), 1000)

    def test_real_processes_serialize_until_body_completion(self):
        context = multiprocessing.get_context("fork")
        ready, release, events = context.Event(), context.Event(), context.Queue()
        first = context.Process(target=_physical_request_process, args=(str(self.root), ready, release, events))
        second = context.Process(target=_physical_request_process, args=(str(self.root), ready, release, events))
        first.start()
        try:
            self.assertTrue(ready.wait(3))
            first_start = events.get(timeout=2)
            self.assertEqual(first_start[0], "start")
            second.start()
            time.sleep(0.15)
            self.assertTrue(second.is_alive())
            release.set()
            first.join(5)
            second.join(6)
            self.assertFalse(first.is_alive() or second.is_alive())
            self.assertEqual(first.exitcode, 0)
            self.assertEqual(second.exitcode, 0)
            remaining = [events.get(timeout=2) for _ in range(3)]
            first_end = next(value for event, value in remaining if event == "end")
            second_start = next(value for event, value in remaining if event == "start")
            self.assertGreaterEqual(second_start - first_end, 2.9)
        finally:
            release.set()
            for process in (first, second):
                if process.pid is not None and process.is_alive():
                    process.terminate()
                    process.join(3)


if __name__ == "__main__":
    unittest.main()
