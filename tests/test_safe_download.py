import gzip
import socket
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests
from urllib3.response import HTTPResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.safe_download import (  # noqa: E402
    ExternalDownloadError,
    download_external_bytes,
    download_external_file,
    public_get,
)
from utils.safe_url import (  # noqa: E402
    UnsafeExternalAddressError,
    resolve_public_address,
    safe_external_http_url,
)
from parsers.mineru_parser import MineruParser  # noqa: E402


class _Response:
    def __init__(self, *, status_code=200, headers=None, chunks=(), error=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = list(chunks)
        self._error = error
        self.closed = False

    def raise_for_status(self):
        if self._error is not None:
            raise self._error
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=1):
        del chunk_size
        yield from self._chunks

    def close(self):
        self.closed = True


class SafeExternalUrlTests(unittest.TestCase):
    def test_external_fetch_urls_reject_credentials_and_non_global_numeric_hosts(self):
        self.assertEqual(
            safe_external_http_url("https://arxiv.org/pdf/2501.12345.pdf"),
            "https://arxiv.org/pdf/2501.12345.pdf",
        )
        for url in (
            "http://127.0.0.1/admin",
            "http://127.1/admin",
            "http://0x7f000001/admin",
            "http://[::1]/admin",
            "http://169.254.169.254/latest/meta-data",
            "http://localhost/admin",
            "http://service.localhost/admin",
            "https://user:pass@example.test/paper.pdf",
            "file:///etc/passwd",
        ):
            with self.subTest(url=url):
                self.assertEqual(safe_external_http_url(url), "")


class PublicAddressResolutionTests(unittest.TestCase):
    def test_every_resolved_address_must_be_public(self):
        with patch("utils.safe_url.socket.getaddrinfo") as resolve:
            resolve.return_value = [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443)),
            ]
            self.assertEqual(resolve_public_address("https://example.test/paper.pdf"), "93.184.216.34")
            for private in ("127.0.0.1", "10.0.0.4", "169.254.169.254", "::1"):
                with self.subTest(address=private):
                    resolve.return_value = [
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (private, 443)),
                    ]
                    with self.assertRaisesRegex(UnsafeExternalAddressError, "非公网"):
                        resolve_public_address("https://example.test/paper.pdf")

    def test_failed_or_empty_resolution_is_rejected(self):
        with patch("utils.safe_url.socket.getaddrinfo", side_effect=socket.gaierror("fixture")):
            with self.assertRaisesRegex(UnsafeExternalAddressError, "无法安全解析"):
                resolve_public_address("https://example.test/paper.pdf")
        with patch("utils.safe_url.socket.getaddrinfo", return_value=[]):
            with self.assertRaisesRegex(UnsafeExternalAddressError, "没有可用解析"):
                resolve_public_address("https://example.test/paper.pdf")

    def test_numeric_public_host_does_not_require_dns(self):
        with patch("utils.safe_url.socket.getaddrinfo") as resolve:
            self.assertEqual(resolve_public_address("https://1.1.1.1/paper.pdf"), "1.1.1.1")
        resolve.assert_not_called()


class PinnedPublicRequestTests(unittest.TestCase):
    def test_https_connects_to_the_validated_ip_with_original_tls_identity(self):
        with patch("utils.safe_download.urllib3.HTTPSConnectionPool") as pool_type:
            response = pool_type.return_value.urlopen.return_value
            result = public_get(
                "https://example.test:8443/paper.pdf?download=1",
                pinned_address="93.184.216.34", stream=True,
                allow_redirects=False, timeout=(3, 5), headers={"User-Agent": "fixture"},
            )
        self.assertIs(result, response)
        options = pool_type.call_args.kwargs
        self.assertEqual(options["host"], "93.184.216.34")
        self.assertEqual(options["port"], 8443)
        self.assertEqual(options["server_hostname"], "example.test")
        self.assertEqual(options["assert_hostname"], "example.test")
        self.assertTrue(options["ca_certs"])
        request = pool_type.return_value.urlopen.call_args
        self.assertEqual(request.args[:2], ("GET", "/paper.pdf?download=1"))
        self.assertEqual(request.kwargs["headers"]["Host"], "example.test:8443")
        self.assertFalse(request.kwargs["redirect"])
        self.assertFalse(request.kwargs["preload_content"])

    def test_plain_http_uses_validated_ip_and_original_port(self):
        with patch("utils.safe_download.urllib3.HTTPConnectionPool") as pool_type:
            public_get(
                "http://example.test:8080/paper.pdf",
                pinned_address="93.184.216.34", stream=True,
                allow_redirects=False, timeout=5, headers={},
            )
        options = pool_type.call_args.kwargs
        self.assertEqual(options["host"], "93.184.216.34")
        self.assertEqual(options["port"], 8080)
        self.assertNotIn("server_hostname", options)
        self.assertEqual(pool_type.return_value.urlopen.call_args.kwargs["headers"]["Host"], "example.test:8080")


class BoundedExternalDownloadTests(unittest.TestCase):
    def setUp(self):
        proxies = patch("utils.safe_download.requests.utils.get_environ_proxies", return_value={})
        resolver = patch("utils.safe_download.resolve_public_address", return_value="93.184.216.34")
        proxies.start()
        self.resolve_address = resolver.start()
        self.addCleanup(proxies.stop)
        self.addCleanup(resolver.stop)

    def test_valid_pdf_stream_is_bounded_and_closes_response(self):
        response = _Response(
            headers={"Content-Length": "14"},
            chunks=[b"%PDF-1.7\nbody"],
        )
        calls = []

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return response

        content = download_external_bytes(
            "https://example.test/paper.pdf",
            request,
            max_bytes=100,
            required_magic=b"%PDF-",
        )
        self.assertEqual(content, b"%PDF-1.7\nbody")
        self.assertTrue(response.closed)
        self.assertFalse(calls[0][1]["allow_redirects"])
        self.assertTrue(calls[0][1]["stream"])
        self.assertEqual(calls[0][1]["pinned_address"], "93.184.216.34")

    def test_pdf_chunks_reach_the_file_before_the_response_finishes(self):
        response = _Response()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "paper.pdf"

            def iter_content(chunk_size):
                self.assertEqual(chunk_size, 64 * 1024)
                yield b"prefix%P"
                self.assertEqual(path.read_bytes(), b"prefix%P")
                yield b"DF-1.7"

            response.iter_content = iter_content
            with path.open("wb", buffering=0) as output:
                download_external_file(
                    "https://example.test/paper.pdf", lambda *_args, **_kwargs: response,
                    output, max_bytes=100, required_magic=b"%PDF-",
                )
            self.assertEqual(path.read_bytes(), b"prefix%PDF-1.7")
        self.assertTrue(response.closed)

    def test_pinned_redirect_and_encoded_body_work_with_urllib3_responses(self):
        content = b"%PDF-1.7\n" + b"synthetic body\n" * 10
        compressed = gzip.compress(content)
        redirect = HTTPResponse(
            status=302, headers={"location": "https://cdn.example.test/paper.pdf"},
            preload_content=False,
        )
        final = HTTPResponse(
            status=200, body=BytesIO(compressed),
            headers={"content-encoding": "gzip", "content-length": str(len(compressed))},
            preload_content=False, decode_content=False,
        )
        self.resolve_address.side_effect = ["93.184.216.34", "1.1.1.1"]
        with patch("utils.safe_download.urllib3.HTTPSConnectionPool") as pool, BytesIO() as output:
            pool.return_value.urlopen.side_effect = [redirect, final]
            download_external_file(
                "https://example.test/start.pdf", public_get, output,
                max_bytes=len(content), required_magic=b"%PDF-",
            )
            self.assertEqual(output.getvalue(), content)
        self.assertEqual(
            [call.kwargs["host"] for call in pool.call_args_list],
            ["93.184.216.34", "1.1.1.1"],
        )
        self.assertTrue(final.closed)

    def test_pinned_http_error_is_rejected_before_writing_the_body(self):
        response = HTTPResponse(status=404, body=BytesIO(b"%PDF-1.7"), preload_content=False)
        with patch("utils.safe_download.urllib3.HTTPSConnectionPool") as pool, BytesIO() as output:
            pool.return_value.urlopen.return_value = response
            with self.assertRaisesRegex(requests.HTTPError, "404"):
                download_external_file(
                    "https://example.test/paper.pdf", public_get, output,
                    max_bytes=100, required_magic=b"%PDF-",
                )
            self.assertEqual(output.getvalue(), b"")
        self.assertTrue(response.closed)

    def test_declared_or_streamed_oversize_is_rejected_before_parser(self):
        cases = [
            _Response(headers={"Content-Length": "101"}, chunks=[b"%PDF-"]),
            _Response(headers={}, chunks=[b"%PDF-", b"x" * 100]),
        ]
        for response in cases:
            with self.subTest(headers=response.headers):
                with self.assertRaisesRegex(ExternalDownloadError, "超过允许上限"):
                    download_external_bytes(
                        "https://example.test/paper.pdf",
                        lambda *_args, response=response, **_kwargs: response,
                        max_bytes=100,
                        required_magic=b"%PDF-",
                    )
                self.assertTrue(response.closed)

    def test_non_pdf_and_invalid_content_length_are_rejected(self):
        for response, error in (
            (_Response(chunks=[b"<html>not pdf</html>"]), "不是预期的文件格式"),
            (_Response(headers={"Content-Length": "not-a-number"}, chunks=[b"%PDF-"]), "Content-Length 无效"),
        ):
            with self.subTest(error=error):
                with self.assertRaisesRegex(ExternalDownloadError, error):
                    download_external_bytes(
                        "https://example.test/paper.pdf",
                        lambda *_args, response=response, **_kwargs: response,
                        max_bytes=100,
                        required_magic=b"%PDF-",
                    )
                self.assertTrue(response.closed)

    def test_pdf_magic_may_span_transport_chunks(self):
        response = _Response(chunks=[b"prefix%P", b"DF-1.7"])
        content = download_external_bytes(
            "https://example.test/paper.pdf",
            lambda *_args, **_kwargs: response,
            max_bytes=100,
            required_magic=b"%PDF-",
        )
        self.assertEqual(content, b"prefix%PDF-1.7")

    def test_redirect_target_is_checked_before_following(self):
        redirect = _Response(
            status_code=302,
            headers={"Location": "http://127.0.0.1/internal"},
        )
        calls = []

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return redirect

        with self.assertRaisesRegex(ExternalDownloadError, "重定向目标"):
            download_external_bytes(
                "https://example.test/paper.pdf", request, max_bytes=100, required_magic=b"%PDF-"
            )
        self.assertEqual(len(calls), 1)
        self.assertTrue(redirect.closed)

    def test_private_dns_answer_on_redirect_stops_before_second_request(self):
        redirect = _Response(status_code=302, headers={"Location": "https://cdn.example.test/paper.pdf"})
        responses = [redirect]
        calls = []
        self.resolve_address.side_effect = ["93.184.216.34", UnsafeExternalAddressError("外部地址解析到非公网地址")]

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return responses.pop(0)

        with self.assertRaisesRegex(ExternalDownloadError, "非公网"):
            download_external_bytes(
                "https://example.test/paper.pdf", request,
                max_bytes=100, required_magic=b"%PDF-",
            )
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.resolve_address.call_count, 2)
        self.assertTrue(redirect.closed)

    def test_trusted_proxy_keeps_original_url_and_skips_local_resolution(self):
        response = _Response(chunks=[b"%PDF-1.7"])
        calls = []

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return response

        with patch(
            "utils.safe_download.requests.utils.get_environ_proxies",
            return_value={"https": "http://proxy.example.test:8080"},
        ):
            content = download_external_bytes(
                "https://example.test/paper.pdf", request,
                max_bytes=100, required_magic=b"%PDF-",
            )
        self.assertEqual(content, b"%PDF-1.7")
        self.assertEqual(calls[0][0], "https://example.test/paper.pdf")
        self.assertNotIn("pinned_address", calls[0][1])
        self.resolve_address.assert_not_called()

    def test_relative_public_redirect_is_followed_with_every_hop_checked(self):
        redirect = _Response(status_code=302, headers={"Location": "/files/paper.pdf"})
        final = _Response(chunks=[b"%PDF-1.7"])
        responses = [redirect, final]
        calls = []

        def request(url, **kwargs):
            calls.append((url, kwargs))
            return responses.pop(0)

        content = download_external_bytes(
            "https://example.test/original.pdf", request, max_bytes=100, required_magic=b"%PDF-"
        )
        self.assertEqual(content, b"%PDF-1.7")
        self.assertEqual(
            [call[0] for call in calls],
            ["https://example.test/original.pdf", "https://example.test/files/paper.pdf"],
        )
        self.assertTrue(redirect.closed)
        self.assertTrue(final.closed)

    def test_ipv4_mapped_ipv6_and_https_downgrade_are_rejected(self):
        self.assertEqual(safe_external_http_url("http://[::ffff:127.0.0.1]/admin"), "")
        self.assertEqual(safe_external_http_url("http://[::ffff:10.0.0.1]/admin"), "")
        with patch("utils.safe_url.socket.getaddrinfo") as resolve:
            resolve.return_value = [
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:127.0.0.1", 443, 0, 0)),
            ]
            with self.assertRaisesRegex(UnsafeExternalAddressError, "非公网"):
                resolve_public_address("https://example.test/paper.pdf")

        redirect = _Response(
            status_code=302,
            headers={"Location": "http://example.test/downgraded.pdf"},
        )
        with patch("utils.safe_download.requests.utils.get_environ_proxies", return_value={}), patch(
            "utils.safe_download.resolve_public_address", return_value="93.184.216.34"
        ):
            with self.assertRaisesRegex(ExternalDownloadError, "降级"):
                download_external_file(
                    "https://example.test/original.pdf",
                    lambda *a, **kw: redirect,
                    BytesIO(),
                    max_bytes=1024,
                )
        self.assertTrue(redirect.closed)


class MineruDownloadBoundaryTests(unittest.TestCase):
    def test_mineru_refuses_unsafe_pdf_before_submitting_its_secret_bearing_request(self):
        fake_settings = SimpleNamespace(
            MINERU_API_KEY="configured-key",
            MINERU_MODEL_VERSION="pipeline",
            MINERU_POLL_INTERVAL=1,
            MINERU_POLL_TIMEOUT=1,
        )
        with patch("parsers.mineru_parser.settings", fake_settings), patch(
            "parsers.mineru_parser.requests.post"
        ) as post:
            parser = MineruParser()
            self.assertIsNone(parser._submit_task("http://127.0.0.1/private.pdf"))
        post.assert_not_called()


    def test_mineru_mark_unavailable_notifies_only_once_under_lock(self):
        fake_settings = SimpleNamespace(
            MINERU_API_KEY="configured-key",
            MINERU_MODEL_VERSION="pipeline",
            MINERU_POLL_INTERVAL=1,
            MINERU_POLL_TIMEOUT=1,
        )
        with patch("parsers.mineru_parser.settings", fake_settings):
            parser = MineruParser()
            with patch.object(parser, "_send_error_notification") as notify:
                parser._mark_unavailable("quota exhausted", "429")
                parser._mark_unavailable("quota exhausted again", "429")
        self.assertFalse(parser.is_available())
        notify.assert_called_once()

if __name__ == "__main__":
    unittest.main()
