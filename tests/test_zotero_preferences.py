"""Read-only Zotero access, bounded scopes, and item normalization."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.zotero import ZoteroClient, ZoteroError, normalize_item, validate_scope  # noqa: E402


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self.body = json.dumps(payload).encode("utf-8")
        self.status_code = status
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size):
        for index in range(0, len(self.body), chunk_size):
            yield self.body[index:index + chunk_size]

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []
        self.trust_env = True

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.pages.get((url, kwargs["params"].get("start", 0)), FakeResponse([], status=404))


def item(key, *, doi="", url="", tags=(), authors=()):
    return {
        "key": key,
        "data": {
            "itemType": "journalArticle", "title": key, "DOI": doi,
            "url": url,
            "tags": [{"tag": tag, "type": 0} for tag in tags],
            "creators": [{"creatorType": "author", "name": name} for name in authors],
        },
    }


class ZoteroClientTests(unittest.TestCase):
    def setUp(self):
        for name in ("_METADATA_CACHE", "_SERVER_BACKOFFS"):
            isolated = patch.dict(f"utils.zotero.{name}", clear=True)
            isolated.start()
            self.addCleanup(isolated.stop)

    def test_key_discovers_personal_and_group_libraries_without_exposing_secret(self):
        session = FakeSession({
            ("https://api.zotero.org/keys/test-key", 0): FakeResponse({
                "userID": 123,
                "access": {"user": {"library": True, "write": False}, "groups": {"7": {"library": True, "write": True}}},
            }),
            ("https://api.zotero.org/users/123/groups", 0): FakeResponse([
                {"id": 7, "data": {"name": "Research Group"}},
            ]),
        })
        libraries = ZoteroClient("test-key", session=session).libraries()
        self.assertEqual(libraries, [
            {"kind": "user", "id": "123", "name": "My Library", "can_write": False},
            {"kind": "group", "id": "7", "name": "Research Group", "can_write": True},
        ])
        self.assertNotIn("test-key", str(libraries))

    def test_scope_rejects_invalid_paths_and_unbounded_selection(self):
        self.assertEqual(validate_scope("group", "123", ["ab12cd34"]), ("group", "123", ["AB12CD34"]))
        for kind, library_id, keys in (
            ("other", "123", []), ("user", "../../secret", []),
            ("user", "0", []), ("user", "123", ["x/../y"]),
            ("user", "123", ["AB12CD34"] * 21),
        ):
            with self.subTest(kind=kind, library_id=library_id, keys=keys), self.assertRaises(ZoteroError):
                validate_scope(kind, library_id, keys)

    def test_read_only_selected_parent_includes_children_and_deduplicates(self):
        root = "https://api.zotero.org/users/123"
        collections = [
            {"key": "ROOT0001", "data": {"name": "Reading", "parentCollection": False}},
            {"key": "CHILD001", "data": {"name": "Theory", "parentCollection": "ROOT0001"}},
        ]
        pages = {
            (root + "/collections", 0): FakeResponse(collections),
            (root + "/collections/ROOT0001/items/top", 0): FakeResponse([
                item("PAPER001", doi="10.1000/ABC", url="https://arxiv.org/abs/2501.01234v2", tags=["quantum"], authors=["Alice"]),
            ]),
            (root + "/collections/CHILD001/items/top", 0): FakeResponse([
                item("PAPER002", url="https://arxiv.org/abs/2501.01234", tags=["spin"], authors=["Alice"]),
                item("PAPER003", doi="10.1000/DEF", tags=["automatic", "manual"], authors=["Bob"]),
            ]),
        }
        session = FakeSession(pages)
        client = ZoteroClient("secret-test-key", session=session)
        found = client.collections("user", "123")
        imported, included = client.selected_items("user", "123", ["ROOT0001"], found)
        self.assertEqual(included, 2)
        self.assertEqual(len(imported), 2)
        self.assertEqual(set(imported[0]["tags"]), {"quantum", "spin"})
        self.assertFalse(session.trust_env)
        for url, kwargs in session.calls:
            self.assertTrue(url.startswith("https://api.zotero.org/users/123/"))
            self.assertEqual(kwargs["headers"]["Zotero-API-Key"], "secret-test-key")
            self.assertEqual(kwargs["headers"]["Zotero-API-Version"], "3")
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["stream"])
            self.assertLessEqual(kwargs["params"]["limit"], 100)

    def test_automatic_tags_and_non_paper_items_are_ignored(self):
        raw = item("ITEM0001", tags=["manual"], authors=["A"])
        raw["data"]["tags"].append({"tag": "from publisher", "type": 1})
        self.assertEqual(normalize_item(raw)["tags"], ["manual"])
        raw["data"]["itemType"] = "attachment"
        self.assertIsNone(normalize_item(raw))

    def test_unauthorized_response_never_contains_key(self):
        session = FakeSession({("https://api.zotero.org/groups/7/collections", 0): FakeResponse([], status=403)})
        client = ZoteroClient("private-key", session=session)
        with self.assertRaises(ZoteroError) as error:
            client.collections("group", "7")
        self.assertNotIn("private-key", str(error.exception))

    def test_pagination_and_rate_limit_retry_are_bounded(self):
        url = "https://api.zotero.org/users/123/collections"
        first = FakeResponse([{"key": f"ITEM{i:04d}"} for i in range(100)])
        second = FakeResponse([{"key": "LAST0001"}])
        session = FakeSession({(url, 0): first, (url, 100): second})
        client = ZoteroClient("key", session=session)
        self.assertEqual(len(client._pages("/users/123/collections", max_rows=101)), 101)
        self.assertEqual([call[1]["params"]["start"] for call in session.calls], [0, 100])
        self.assertTrue(first.closed and second.closed)

        limited = FakeResponse([], status=429, headers={"Retry-After": "0"})
        recovered = FakeResponse([])

        class RetrySession(FakeSession):
            def __init__(self):
                super().__init__({})
                self.responses = [limited, recovered]

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return self.responses.pop(0)

        retry_session = RetrySession()
        self.assertEqual(ZoteroClient("key", session=retry_session)._request_page("/users/123/collections", 0), [])
        self.assertEqual(len(retry_session.calls), 2)
        self.assertTrue(limited.closed and recovered.closed)

        long_backoff = FakeSession({(url, 0): FakeResponse([], headers={"Backoff": "3600"})})
        client = ZoteroClient("key", session=long_backoff)
        # A successful response is still valid. Its server deadline prevents
        # the next call, instead of discarding data we already received.
        self.assertEqual(client._request_page("/users/123/collections", 0), [])
        with self.assertRaisesRegex(ZoteroError, "稍后重试"):
            client._request_page("/users/123/collections", 0)
        self.assertEqual(len(long_backoff.calls), 1)


if __name__ == "__main__":
    unittest.main()
