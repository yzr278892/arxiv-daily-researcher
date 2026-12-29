"""Zotero server backoff and uncertain-write handling without network traffic."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.zotero import ZoteroClient, ZoteroError  # noqa: E402


class _Response:
    def __init__(self, status=200, payload=None, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.content = b"" if status == 204 else json.dumps(payload).encode()
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.content

    def json(self):
        return json.loads(self.content)

    def close(self):
        self.closed = True


class _Session:
    def __init__(self, responses, clock):
        self.responses = list(responses)
        self.clock = clock
        self.calls = []
        self.proxies = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, self.clock[0]))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


class _ZoteroClientTestCase(unittest.TestCase):
    def setUp(self):
        for name in ("_METADATA_CACHE", "_SERVER_BACKOFFS"):
            isolated = patch.dict(f"utils.zotero.{name}", clear=True)
            isolated.start()
            self.addCleanup(isolated.stop)
        self.clock = [100.0]
        self.sleep = patch(
            "utils.zotero.time.sleep",
            side_effect=lambda seconds: self.clock.__setitem__(0, self.clock[0] + seconds),
        )
        self.monotonic = patch("utils.zotero.time.monotonic", side_effect=lambda: self.clock[0])
        self.sleep.start()
        self.monotonic.start()
        self.addCleanup(self.sleep.stop)
        self.addCleanup(self.monotonic.stop)


class ZoteroTransportTests(_ZoteroClientTestCase):
    def test_reads_and_writes_honor_each_others_backoff(self):
        responses = [
            _Response(payload=[], headers={"Backoff": "5"}),
            _Response(status=204, headers={"Backoff": "4"}),
            _Response(payload=[]),
        ]
        session = _Session(responses, self.clock)
        client = ZoteroClient("synthetic-only", session=session)

        client._request_json("/users/123/collections", {})
        client._write_request("PATCH", "/users/123/items/PAPER001", payload={"collections": []})
        client._request_json("/users/123/collections", {})

        self.assertEqual(session.calls, [("GET", 100.0), ("PATCH", 105.0), ("GET", 109.0)])
        self.assertTrue(all(response.closed for response in responses))

    def test_rate_limited_write_records_http_date_without_automatic_resubmission(self):
        wall_time = 1_700_000_000
        limited = _Response(
            status=429,
            headers={"Retry-After": formatdate(wall_time + 7, usegmt=True)},
        )
        session = _Session([limited, _Response(payload=[])], self.clock)
        client = ZoteroClient("synthetic-only", session=session)
        with patch("utils.zotero.time.time", return_value=wall_time):
            with self.assertRaisesRegex(ZoteroError, "过于频繁"):
                client._write_request("POST", "/users/123/items", payload=[])
            self.assertEqual(session.calls, [("POST", 100.0)])
            client._request_json("/users/123/collections", {})

        self.assertEqual(session.calls, [("POST", 100.0), ("GET", 107.0)])
        self.assertTrue(limited.closed)

    def test_successful_write_with_long_backoff_stays_confirmed(self):
        accepted = _Response(status=204, headers={"Backoff": "3600"})
        session = _Session([accepted], self.clock)
        client = ZoteroClient("synthetic-only", session=session)

        self.assertIsNone(client._write_request("PATCH", "/users/123/items/PAPER001", payload={}))
        with self.assertRaisesRegex(ZoteroError, "稍后重试"):
            client._write_request("PATCH", "/users/123/items/PAPER002", payload={})

        self.assertEqual(session.calls, [("PATCH", 100.0)])
        self.assertEqual(self.clock[0], 100.0)
        self.assertTrue(accepted.closed)

    def test_connection_failure_never_blindly_retries_an_uncertain_write(self):
        session = _Session([requests.Timeout("synthetic-private-transport-detail")], self.clock)
        client = ZoteroClient("synthetic-only", session=session)

        with self.assertRaisesRegex(ZoteroError, "尚未确认写入") as raised:
            client._write_request("POST", "/users/123/items", payload=[])

        self.assertEqual(session.calls, [("POST", 100.0)])
        self.assertNotIn("synthetic-private-transport-detail", str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    def test_rate_limited_reads_stop_after_three_attempts(self):
        responses = [_Response(status=429, headers={"Retry-After": "0"}) for _ in range(3)]
        session = _Session(responses, self.clock)
        client = ZoteroClient("synthetic-only", session=session)

        with self.assertRaisesRegex(ZoteroError, "过于频繁"):
            client._request_json("/users/123/collections", {})

        self.assertEqual(len(session.calls), 3)
        self.assertTrue(all(response.closed for response in responses))


class ZoteroMetadataCacheTests(_ZoteroClientTestCase):
    @staticmethod
    def collection_response(name, *, headers=None):
        return _Response(
            payload=[{"key": "ROOT0001", "data": {"name": name, "parentCollection": False}}],
            headers=headers,
        )

    def client(self, responses=(), *, key="synthetic-only", proxy=""):
        session = _Session(responses, self.clock)
        return ZoteroClient(key, proxy_url=proxy, session=session), session

    def test_metadata_is_reused_across_clients_without_sharing_mutable_rows(self):
        first, first_session = self.client([self.collection_response("Reading")])
        second, second_session = self.client()
        rows = first.collections("user", "123")
        rows[0]["name"] = "Changed by caller"

        self.assertEqual(second.collections("user", "123")[0]["name"], "Reading")
        self.assertEqual(len(first_session.calls), 1)
        self.assertEqual(second_session.calls, [])

    def test_cache_is_isolated_by_credentials_proxy_and_library(self):
        cases = (
            ("first", "", "user", "123", "First"),
            ("second", "", "user", "123", "Other key"),
            ("first", "https://proxy.example.test", "user", "123", "Other proxy"),
            ("first", "", "user", "456", "Other library"),
            ("first", "", "group", "123", "Other kind"),
        )
        for key, proxy, kind, library_id, name in cases:
            with self.subTest(name=name):
                client, session = self.client([self.collection_response(name)], key=key, proxy=proxy)
                self.assertEqual(client.collections(kind, library_id)[0]["name"], name)
                self.assertEqual(len(session.calls), 1)

    def test_force_refresh_and_expiry_fetch_current_metadata(self):
        first, _ = self.client([self.collection_response("Before")])
        first.collections("user", "123")
        refresh, refresh_session = self.client([self.collection_response("After")])
        self.assertEqual(refresh.collections("user", "123", force_refresh=True)[0]["name"], "After")
        self.assertEqual(first.collections("user", "123")[0]["name"], "After")
        self.assertEqual(len(refresh_session.calls), 1)

        self.clock[0] += 61
        expired, expired_session = self.client([self.collection_response("Latest")])
        self.assertEqual(expired.collections("user", "123")[0]["name"], "Latest")
        self.assertEqual(len(expired_session.calls), 1)

    def test_forced_library_connection_check_does_not_return_cached_success(self):
        info = {"userID": 123, "access": {"user": {"library": True, "write": True}}}
        first, _ = self.client([_Response(payload=info), _Response(payload=[])])
        self.assertTrue(first.libraries())
        revoked, session = self.client([_Response(status=403)])

        with self.assertRaisesRegex(ZoteroError, "读取权限"):
            revoked.libraries(force_refresh=True)

        self.assertEqual(len(session.calls), 1)
        repaired, repaired_session = self.client([_Response(payload=info), _Response(payload=[])])
        self.assertTrue(repaired.libraries())
        self.assertEqual(len(repaired_session.calls), 2)

    def test_metadata_invalidation_keeps_backoff_for_a_new_client(self):
        first, _ = self.client([self.collection_response("Reading", headers={"Backoff": "5"})])
        first.collections("user", "123")
        second, second_session = self.client([_Response(status=204)])
        # Returning a valid cached list requires no API request, but neither
        # the new client nor an explicit refresh may clear the server delay.
        self.assertEqual(second.collections("user", "123")[0]["name"], "Reading")
        second.invalidate_metadata_cache()
        second._write_request("PATCH", "/users/123/items/PAPER001", payload={})

        self.assertEqual(second_session.calls, [("PATCH", 105.0)])

    def test_another_client_can_extend_backoff_while_a_request_waits(self):
        first, _ = self.client()
        first._record_backoff(_Response(headers={"Backoff": "5"}))
        second, session = self.client([_Response(status=204)])
        sleeps = []

        def sleep_and_extend(seconds):
            sleeps.append(seconds)
            self.clock[0] += seconds
            if len(sleeps) == 1:
                first._record_backoff(_Response(headers={"Backoff": "4"}))

        with patch("utils.zotero.time.sleep", side_effect=sleep_and_extend):
            second._write_request("PATCH", "/users/123/items/PAPER001", payload={})

        self.assertEqual(sleeps, [5.0, 4.0])
        self.assertEqual(session.calls, [("PATCH", 109.0)])

    def test_extended_backoff_does_not_restart_the_total_wait_budget(self):
        first, _ = self.client()
        first._record_backoff(_Response(headers={"Backoff": "5"}))
        second, session = self.client()

        def sleep_and_extend(seconds):
            self.clock[0] += seconds
            first._record_backoff(_Response(headers={"Backoff": "30"}))

        with patch("utils.zotero.time.sleep", side_effect=sleep_and_extend):
            with self.assertRaisesRegex(ZoteroError, "稍后重试"):
                second._write_request("PATCH", "/users/123/items/PAPER001", payload={})

        self.assertEqual(self.clock[0], 105.0)
        self.assertEqual(session.calls, [])

    def test_concurrent_clients_fetch_the_same_metadata_once(self):
        first, first_session = self.client([self.collection_response("Reading")])
        second, second_session = self.client([self.collection_response("Unexpected duplicate")])
        ready, release = threading.Event(), threading.Event()
        original = first_session.get

        def paused_get(*args, **kwargs):
            ready.set()
            if not release.wait(5):
                raise RuntimeError("test metadata request was not released")
            return original(*args, **kwargs)

        with patch.object(first_session, "get", side_effect=paused_get), ThreadPoolExecutor(max_workers=2) as pool:
            first_result = pool.submit(first.collections, "user", "123")
            try:
                self.assertTrue(ready.wait(2))
                second_result = pool.submit(second.collections, "user", "123")
                with self.assertRaises(TimeoutError):
                    second_result.result(timeout=0.1)
            finally:
                release.set()
            self.assertEqual(first_result.result(timeout=2), second_result.result(timeout=2))
        self.assertEqual(len(first_session.calls), 1)
        self.assertEqual(second_session.calls, [])

    def test_inflight_request_cannot_repopulate_explicitly_invalidated_cache(self):
        first, session = self.client([self.collection_response("Before")])
        ready, release = threading.Event(), threading.Event()
        original = session.get

        def paused_get(*args, **kwargs):
            ready.set()
            if not release.wait(5):
                raise RuntimeError("test metadata request was not released")
            return original(*args, **kwargs)

        with patch.object(session, "get", side_effect=paused_get), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(first.collections, "user", "123")
            try:
                self.assertTrue(ready.wait(2))
                first.invalidate_metadata_cache("user", "123")
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=2)[0]["name"], "Before")

        current, current_session = self.client([self.collection_response("After")])
        self.assertEqual(current.collections("user", "123")[0]["name"], "After")
        self.assertEqual(len(current_session.calls), 1)

    def test_metadata_cache_has_a_fixed_capacity(self):
        with patch("utils.zotero._MAX_METADATA_CACHE_ENTRIES", 2):
            for library_id in ("1", "2", "3"):
                client, _ = self.client([self.collection_response(library_id)])
                client.collections("user", library_id)
            evicted, session = self.client([self.collection_response("Fetched again")])
            self.assertEqual(evicted.collections("user", "1")[0]["name"], "Fetched again")
            self.assertEqual(len(session.calls), 1)
