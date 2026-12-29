"""Explicit report-card saves to Zotero and their safe API contract."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.zotero import ZoteroClient, ZoteroError, normalize_item  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=201, payload=None, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = b"" if status_code == 204 else json.dumps(payload).encode()
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.content

    def json(self):
        return json.loads(self.content)

    def close(self):
        self.closed = True


class FakeUploadSession:
    def __init__(self):
        self.posts = []

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        return FakeResponse(201)


class ZoteroNormalizeTests(unittest.TestCase):
    def test_normalized_records_include_abstract_and_added_date(self):
        row = {
            "key": "PAPER001",
            "data": {
                "itemType": "preprint",
                "title": "A title",
                "abstractNote": "An abstract",
                "dateAdded": "2026-09-20T08:30:00Z",
                "date": "2026",
                "archiveLocation": "2601.01234v2",
                "tags": [],
                "creators": [],
            },
        }
        normalized = normalize_item(row)
        self.assertEqual(normalized["abstract"], "An abstract")
        self.assertEqual(normalized["date_added"], "2026-09-20T08:30:00Z")
        self.assertEqual(normalized["date"], "2026")
        self.assertEqual(normalized["identity"], "arxiv:2601.01234")


class ZoteroSaveClientTests(unittest.TestCase):
    def make_client(self):
        return ZoteroClient("test-key", session=FakeUploadSession())

    def test_explicit_save_creates_metadata_once_and_returns_pdf_status(self):
        client = self.make_client()
        paper = {
            "title": "Quantum paper",
            "authors": ["Alice Example"],
            "abstract": "Abstract text",
            "published": "2026-01-02",
            "url": "https://arxiv.org/abs/2601.01234v2",
            "arxiv_id": "2601.01234v2",
        }
        writes = []
        with patch.object(client, "_library_write_access"), patch.object(
            client, "collections", return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]
        ), patch.object(client, "_find_existing", return_value=None), patch.object(
            client, "_download_arxiv_pdf", return_value=None
        ), patch.object(
            client, "_write_request", side_effect=lambda *args, **kwargs: writes.append((args, kwargs)) or {"successful": {"0": {"key": "PAPER001"}}}
        ), patch.object(client, "_request_json", return_value=[]):
            result = client.save_paper("user", "123", "ROOT0001", paper)

        self.assertEqual(result["item_key"], "PAPER001")
        self.assertFalse(result["duplicate"])
        self.assertFalse(result["pdf_attached"])
        self.assertEqual(result["pdf_status"], "unavailable")
        self.assertEqual(result["pdf_error_code"], "download_unavailable")
        self.assertIn("条目已保存", result["pdf_message"])
        self.assertEqual(len(writes), 1)
        payload = writes[0][1]["payload"][0]
        self.assertEqual(payload["title"], "Quantum paper")
        self.assertEqual(payload["abstractNote"], "Abstract text")
        self.assertEqual(payload["collections"], ["ROOT0001"])
        self.assertEqual(payload["archiveLocation"], "2601.01234v2")
        self.assertEqual(payload["creators"], [{"creatorType": "author", "name": "Alice Example"}])
        self.assertNotIn("fieldMode", payload["creators"][0])

    def test_existing_item_is_added_to_selected_folder_without_recreating_parent(self):
        client = self.make_client()
        existing = {
            "key": "PAPER001",
            "version": 9,
            "data": {
                "itemType": "preprint",
                "title": "Quantum paper",
                "archiveLocation": "2601.01234",
                "url": "https://arxiv.org/abs/2601.01234",
                "collections": ["OTHER001"],
            },
        }
        writes = []
        children = [{"key": "ATTACH001", "data": {"contentType": "application/pdf", "md5": "a" * 32}}]
        with patch.object(client, "_library_write_access"), patch.object(
            client, "collections", return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]
        ), patch.object(client, "_find_existing", return_value=existing), patch.object(
            client, "_write_request", side_effect=lambda *args, **kwargs: writes.append((args, kwargs))
        ), patch.object(client, "_request_json", return_value=children), patch.object(
            client, "_download_arxiv_pdf", side_effect=AssertionError("existing PDF must not be downloaded again")
        ):
            result = client.save_paper("user", "123", "ROOT0001", {
                "title": "Quantum paper", "authors": [], "abstract": "", "published": "",
                "url": "https://arxiv.org/abs/2601.01234", "arxiv_id": "2601.01234",
            })

        self.assertTrue(result["duplicate"])
        self.assertTrue(result["pdf_attached"])
        self.assertEqual(result["pdf_status"], "attached")
        self.assertEqual(result["pdf_error_code"], "")
        self.assertEqual(result["item_key"], "PAPER001")
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][0][0], "PATCH")
        self.assertEqual(writes[0][1]["payload"], {"collections": ["OTHER001", "ROOT0001"]})

    def test_doi_paper_uses_arxiv_alias_before_creating_a_second_parent(self):
        client = self.make_client()
        existing = {
            "key": "PAPER001", "version": 3,
            "data": {"itemType": "preprint", "title": "Same paper",
                     "archiveLocation": "2601.01234", "collections": ["ROOT0001"]},
        }
        queries = []

        def lookup(_kind, _library_id, _item, *, query):
            queries.append(query)
            return None if len(queries) == 1 else existing

        with patch.object(client, "_library_write_access"), patch.object(
            client, "collections", return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]
        ), patch.object(client, "_find_existing", side_effect=lookup), patch.object(
            client, "_request_json", return_value=[]
        ), patch.object(client, "_download_arxiv_pdf", return_value=None), patch.object(
            client, "_write_request", side_effect=AssertionError("must not create a duplicate parent")
        ):
            result = client.save_paper("user", "123", "ROOT0001", {
                "title": "Same paper", "authors": [], "abstract": "", "published": "2026",
                "url": "https://arxiv.org/abs/2601.01234",
                "arxiv_id": "2601.01234", "doi": "10.1000/example",
            })
        self.assertEqual(queries, ["10.1000/example", "2601.01234"])
        self.assertTrue(result["duplicate"])

    def test_matching_title_alone_never_merges_papers_without_an_identifier(self):
        client = self.make_client()
        row = {
            "key": "PAPER001",
            "data": {"itemType": "journalArticle", "title": "Common title",
                     "date": "2025", "creators": [{"name": "Different Author"}]},
        }
        with patch.object(client, "_request_json", return_value=[row]):
            found = client._find_existing("user", "123", {
                "identity": "", "title": "Common title", "url": "", "date": "2025",
                "creators": [{"name": "Alice Example"}],
            }, query="Common title")
        self.assertIsNone(found)

    def test_pdf_upload_follows_authorization_without_forwarding_api_key(self):
        session = FakeUploadSession()
        client = ZoteroClient("must-not-leave-zotero-host", session=session)
        replies = iter([
            {"successful": {"0": {"key": "ATTCH001"}}},
            {
                "url": "https://s3.amazonaws.com/zotero-upload/object",
                "uploadKey": "upload-token",
                "contentType": "multipart/form-data; boundary=test",
                "prefix": "--test\\r\\n",
                "suffix": "\\r\\n--test--\\r\\n",
            },
            None,
        ])
        calls = []
        with patch.object(client, "_write_request", side_effect=lambda *args, **kwargs: calls.append((args, kwargs)) or next(replies)):
            client._upload_pdf("user", "123", "PAPER001", "A title", b"%PDF-1.7 test")

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][1]["form"]["filesize"], str(len(b"%PDF-1.7 test")))
        self.assertEqual(calls[2][1]["form"], {"upload": "upload-token"})
        self.assertEqual(len(session.posts), 1)
        url, kwargs = session.posts[0]
        self.assertTrue(url.startswith("https://s3.amazonaws.com/"))
        self.assertNotIn("Zotero-API-Key", kwargs["headers"])
        self.assertTrue(kwargs["data"].startswith(b"--test\\r\\n%PDF-1.7"))


class _SaveSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.proxies = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


class ZoteroAttachmentFailureTests(unittest.TestCase):
    def setUp(self):
        for name in ("_METADATA_CACHE", "_SERVER_BACKOFFS"):
            isolated = patch.dict(f"utils.zotero.{name}", clear=True)
            isolated.start()
            self.addCleanup(isolated.stop)

    @staticmethod
    def created(key):
        return FakeResponse(200, {"successful": {"0": {"key": key}}})

    @staticmethod
    def upload_authorization():
        return FakeResponse(200, {
            "url": "https://s3.amazonaws.com/zotero-upload/object",
            "uploadKey": "synthetic-upload",
            "contentType": "multipart/form-data; boundary=test",
            "prefix": "--test\r\n",
            "suffix": "\r\n--test--\r\n",
        })

    def save(self, responses, *, existing=None, arxiv_id="2601.01234"):
        session = _SaveSession(responses)
        client = ZoteroClient("synthetic-pdf-failure", session=session)
        with patch.object(client, "_library_write_access"), patch.object(
            client, "collections", return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]
        ), patch.object(client, "_find_existing", return_value=existing), patch.object(
            client, "_download_arxiv_pdf", return_value=b"%PDF-1.7 synthetic"
        ):
            result = client.save_paper("user", "123", "ROOT0001", {
                "title": "Synthetic attachment test", "authors": [],
                "abstract": "", "published": "2026", "arxiv_id": arxiv_id,
            })
        self.assertTrue(result["ok"])
        self.assertEqual(result["item_key"], "PAPER001")
        self.assertFalse(session.responses, "all expected requests should be used")
        return result, session

    def test_storage_quota_keeps_the_saved_parent_and_explains_the_reason(self):
        cases = (
            ([self.created("ATTCH001"), FakeResponse(413)], 4),
            ([FakeResponse(200, {"failed": {"0": {
                "code": 413, "message": "synthetic-private-server-detail",
            }}})], 3),
        )
        for attachment_responses, request_count in cases:
            with self.subTest(request_count=request_count):
                result, session = self.save([
                    self.created("PAPER001"), FakeResponse(200, []), *attachment_responses,
                ])
                self.assertFalse(result["pdf_attached"])
                self.assertEqual(result["pdf_status"], "failed")
                self.assertEqual(result["pdf_error_code"], "storage_quota")
                self.assertIn("存储空间不足", result["pdf_message"])
                self.assertIn("文献条目已保存", result["pdf_message"])
                self.assertNotIn("synthetic-private-server-detail", json.dumps(result))
                self.assertEqual(len(session.calls), request_count)

    def test_interrupted_upload_is_safe_and_never_blindly_retried(self):
        result, session = self.save([
            self.created("PAPER001"), FakeResponse(200, []), self.created("ATTCH001"),
            self.upload_authorization(), requests.Timeout("synthetic-private-transport-detail"),
        ])
        self.assertEqual(result["pdf_status"], "failed")
        self.assertEqual(result["pdf_error_code"], "network_error")
        self.assertIn("网络", result["pdf_message"])
        self.assertIn("文献条目已保存", result["pdf_message"])
        self.assertNotIn("synthetic-private-transport-detail", json.dumps(result))
        self.assertEqual(len(session.calls), 5)

    def test_rate_limited_upload_keeps_the_parent_without_resubmitting(self):
        result, session = self.save([
            self.created("PAPER001"), FakeResponse(200, []), self.created("ATTCH001"),
            FakeResponse(429, headers={"Retry-After": "3600"}),
        ])
        self.assertEqual(result["pdf_status"], "failed")
        self.assertEqual(result["pdf_error_code"], "rate_limited")
        self.assertIn("等待", result["pdf_message"])
        self.assertEqual(len(session.calls), 4)

    def test_unknown_attachment_state_never_creates_another_attachment(self):
        cases = (
            (FakeResponse(403), "permission_denied"),
            (requests.Timeout("synthetic-private-transport-detail"), "network_error"),
            (FakeResponse(200, {"unexpected": "object"}), "status_unknown"),
        )
        for response, code in cases:
            with self.subTest(code=code):
                result, session = self.save([self.created("PAPER001"), response])
                self.assertEqual(result["pdf_status"], "unknown")
                self.assertEqual(result["pdf_error_code"], code)
                self.assertIn("无法确认 PDF", result["pdf_message"])
                self.assertIn("文献条目已保存", result["pdf_message"])
                self.assertNotIn("synthetic-private-transport-detail", json.dumps(result))
                self.assertEqual([call[0] for call in session.calls], ["POST", "GET"])

    def test_retry_reuses_the_pending_attachment_without_recreating_the_parent(self):
        existing = {"key": "PAPER001", "data": {"collections": ["ROOT0001"]}}
        result, session = self.save([
            FakeResponse(200, [{
                "key": "ATTCH001", "data": {"contentType": "application/pdf", "md5": None},
            }]),
            self.upload_authorization(), FakeResponse(201), FakeResponse(204),
        ], existing=existing)
        self.assertTrue(result["duplicate"])
        self.assertTrue(result["pdf_attached"])
        self.assertEqual(result["pdf_status"], "attached")
        self.assertEqual(result["pdf_error_code"], "")
        self.assertFalse(any(url.endswith("/items") for _, url, _ in session.calls))
        self.assertTrue(session.calls[1][1].endswith("/items/ATTCH001/file"))

    def test_missing_pdf_source_is_distinct_from_an_upload_failure(self):
        result, session = self.save([self.created("PAPER001")], arxiv_id="")
        self.assertEqual(result["pdf_status"], "unavailable")
        self.assertEqual(result["pdf_error_code"], "missing_pdf_source")
        self.assertEqual(len(session.calls), 1)



    def test_download_and_upload_stream_pdf_via_temp_file_without_holding_save_lock(self):
        import threading
        from utils import zotero as zotero_module

        pdf_bytes = b"%PDF-1.7\n" + (b"0123456789abcdef" * 4096)

        class StreamingSession:
            def __init__(self):
                self.proxies = {}
                self.uploads = []

            def get(self, url, **kwargs):
                resp = FakeResponse(200, headers={"Content-Type": "application/pdf"})
                resp.content = pdf_bytes
                return resp

            def post(self, url, **kwargs):
                data = kwargs["data"]
                self.uploads.append((url, kwargs["headers"], type(data).__name__, len(data), data.read()))
                return FakeResponse(201)

        session = StreamingSession()
        client = ZoteroClient("stream-key", session=session)
        downloaded = client._download_arxiv_pdf("2601.01234")
        self.assertIsInstance(downloaded, zotero_module._DownloadedPdf)
        self.assertTrue(downloaded.path.exists())
        self.assertEqual(downloaded.size, len(pdf_bytes))

        replies = iter([
            {"successful": {"0": {"key": "ATTCH002"}}},
            {
                "url": "https://s3.amazonaws.com/zotero-upload/object",
                "uploadKey": "upload-token-2",
                "contentType": "multipart/form-data; boundary=test",
                "prefix": "--test\r\n",
                "suffix": "\r\n--test--\r\n",
            },
            None,
        ])
        other_thread_acquired_save_lock = []

        def fake_download(arxiv_id):
            result_box = []
            def probe():
                acquired = zotero_module._ZOTERO_SAVE_LOCK.acquire(blocking=False)
                if acquired:
                    zotero_module._ZOTERO_SAVE_LOCK.release()
                result_box.append(acquired)
            t = threading.Thread(target=probe)
            t.start()
            t.join(timeout=5)
            other_thread_acquired_save_lock.extend(result_box)
            return downloaded

        with patch.object(client, "_library_write_access"), patch.object(
            client, "collections", return_value=[{"key": "ROOT0001", "name": "Reading", "parent": ""}]
        ), patch.object(client, "_find_existing", return_value=None), patch.object(
            client, "_download_arxiv_pdf", side_effect=fake_download
        ), patch.object(
            client, "_request_json", return_value=[]
        ), patch.object(
            client, "_write_request",
            side_effect=lambda *a, **kw: {"successful": {"0": {"key": "PAPER001"}}} if a[1].endswith("/items") and kw.get("payload", [{}])[0].get("itemType") == "preprint" else next(replies),
        ):
            res = client.save_paper("user", "123", "ROOT0001", {
                "title": "Streaming paper", "authors": [], "abstract": "",
                "published": "2026", "arxiv_id": "2601.01234",
            })

        self.assertTrue(res["pdf_attached"])
        self.assertEqual(other_thread_acquired_save_lock, [True])
        self.assertFalse(downloaded.path.exists(), "temp PDF file must be cleaned up")
        self.assertEqual(len(session.uploads), 1)
        _url, headers, stream_type, stream_len, body = session.uploads[0]
        self.assertEqual(stream_type, "_MultipartFileStream")
        self.assertEqual(int(headers["Content-Length"]), stream_len)
        self.assertEqual(body, b"--test\r\n" + pdf_bytes + b"\r\n--test--\r\n")

if __name__ == "__main__":
    unittest.main()
