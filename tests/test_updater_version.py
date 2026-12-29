import sys
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import settings  # noqa: E402
from utils import updater  # noqa: E402
from utils.updater import _is_remote_newer, _parse_version  # noqa: E402


class VersionComparisonTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data_dir = Path(directory.name)
        override = patch.object(settings, "DATA_DIR", self.data_dir)
        override.start()
        self.addCleanup(override.stop)

    def test_parse_simple_semver(self):
        self.assertEqual(_parse_version("4.0"), (4, 0))
        self.assertEqual(_parse_version("v3.2.1"), (3, 2, 1))
        self.assertEqual(_parse_version("4.0.0"), (4, 0, 0))

    def test_parse_rejects_non_numeric(self):
        self.assertIsNone(_parse_version("4.0-beta"))
        self.assertIsNone(_parse_version("unknown"))
        self.assertIsNone(_parse_version(""))

    def test_older_remote_is_not_newer(self):
        # 本地领先远端（开发中的 4.0 对已发布的 3.2）不能报新版本。
        self.assertFalse(_is_remote_newer("3.2", "4.0"))
        self.assertFalse(_is_remote_newer("3.2.9", "4.0"))
        # 带后缀的本地版本无法比较，宁可安静也不误报。
        self.assertIsNone(_is_remote_newer("4.0", "4.0.1-local"))
        self.assertIsNone(_is_remote_newer("4.0", "unknown"))

    def test_newer_remote_is_newer(self):
        self.assertTrue(_is_remote_newer("4.1", "4.0"))
        self.assertTrue(_is_remote_newer("4.0.1", "4.0"))
        self.assertTrue(_is_remote_newer("5", "4.9.9"))

    def test_padding_makes_4_and_4_0_equal(self):
        self.assertFalse(_is_remote_newer("4", "4.0"))
        self.assertFalse(_is_remote_newer("4.0", "4"))

    def test_check_for_updates_is_detection_only(self):
        with (
            patch.object(updater, "_inject_proxy_env") as inject_proxy,
            patch.object(updater, "_check_version_via_api", return_value=True) as check_api,
        ):
            self.assertTrue(updater.check_for_updates())
            self.assertTrue(updater.check_and_update())

        self.assertEqual(inject_proxy.call_count, 2)
        self.assertEqual(check_api.call_count, 2)

    @staticmethod
    def _latest_release_response(version="4.1"):
        response = Mock()
        response.status_code = 302
        response.headers = {
            "Location": (
                "https://github.com/yzr278892/arxiv-daily-researcher/"
                f"releases/tag/v{version}"
            )
        }
        return response

    def test_new_release_is_marked_only_after_a_delivery(self):
        response = self._latest_release_response()
        with (
            patch("requests.get", return_value=response),
            patch.object(updater, "_get_local_version", return_value="4.0"),
            patch.object(updater, "_update_already_notified", return_value=False),
            patch.object(updater, "_send_update_notification", return_value=True) as send,
            patch.object(updater, "_mark_update_notified") as mark,
        ):
            self.assertTrue(updater._check_version_via_api())

        send.assert_called_once()
        mark.assert_called_once_with("4.1")

    def test_new_release_retries_when_all_notifications_fail(self):
        response = self._latest_release_response()
        with (
            patch("requests.get", return_value=response),
            patch.object(updater, "_get_local_version", return_value="4.0"),
            patch.object(updater, "_update_already_notified", return_value=False),
            patch.object(updater, "_send_update_notification", return_value=False) as send,
            patch.object(updater, "_mark_update_notified") as mark,
        ):
            self.assertTrue(updater._check_version_via_api())

        send.assert_called_once()
        mark.assert_not_called()

    def test_worker_publishes_older_release_and_preserves_it_on_network_failure(self):
        response = self._latest_release_response("4.7")
        release_url = response.headers["Location"]
        with (
            patch("requests.get", return_value=response) as fetch,
            patch.object(updater, "_get_local_version", return_value="5.0"),
            patch.object(updater, "_send_update_notification") as notify,
        ):
            self.assertTrue(updater._check_version_via_api())
            self.assertEqual(updater.read_cached_release(self.data_dir), ("4.7", release_url))
            fetch.side_effect = TimeoutError("synthetic proxy failure")
            self.assertFalse(updater._check_version_via_api())
            self.assertEqual(updater.read_cached_release(self.data_dir), ("4.7", release_url))

        notify.assert_not_called()

    def test_failed_cache_write_preserves_last_release_and_does_not_block_notification(self):
        older = self._latest_release_response("4.7")
        newer = self._latest_release_response("5.1")
        with (
            patch("requests.get", side_effect=[older, newer]),
            patch.object(updater, "_get_local_version", return_value="5.0"),
            patch.object(updater, "_update_already_notified", return_value=False),
            patch.object(updater, "_send_update_notification", return_value=True) as notify,
            patch.object(updater, "_mark_update_notified") as mark,
        ):
            self.assertTrue(updater._check_version_via_api())
            with patch.object(updater.os, "replace", side_effect=PermissionError):
                self.assertTrue(updater._check_version_via_api())

        self.assertEqual(
            updater.read_cached_release(self.data_dir), ("4.7", older.headers["Location"])
        )
        self.assertFalse(list((self.data_dir / "run").glob("*.tmp")))
        notify.assert_called_once()
        mark.assert_called_once_with("5.1")

    def test_release_redirect_avoids_rest_api_rate_limits(self):
        response = self._latest_release_response("4.1")
        with patch("requests.get", return_value=response) as get:
            release = updater._fetch_latest_release(__import__("requests"), Mock())

        self.assertEqual(
            release,
            (
                "4.1",
                "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.1",
                "请查看发布页面中的完整更新日志。",
            ),
        )
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], updater.GITHUB_LATEST_RELEASE_PAGE)



    def test_load_template_strips_multiline_html_comments_and_formats_safely(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmpdir:
            tpl_dir = Path(tmpdir) / "notifications"
            tpl_dir.mkdir(parents=True)
            (tpl_dir / "sample.md").write_text(
                "<!--\nmultiline comment line\nstill comment\n-->\n"
                "Body {remote_version} {release_notes}\n",
                encoding="utf-8",
            )
            with patch.object(updater, "TEMPLATES_DIR", Path(tmpdir)):
                loaded = updater._load_template("sample.md")
        self.assertEqual(loaded, "Body {remote_version} {release_notes}")

        rendered_html = updater._format_update_html(
            {
                "local_version": "5.0",
                "remote_version": "5.1",
                "release_url": "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v5.1",
                "release_notes": "<script>alert(1)</script> {local_version}",
            }
        )
        self.assertNotIn("<script>", rendered_html)
        self.assertIn("&lt;script&gt;", rendered_html)
        self.assertIn("{local_version}", rendered_html)

    def test_update_proxy_never_mutates_process_environ(self):
        import os
        from types import SimpleNamespace

        before_http = os.environ.get("http_proxy")
        before_https = os.environ.get("https_proxy")
        fake_settings = SimpleNamespace(
            PROXY_ENABLED=True,
            PROXY_UPDATE_CHECK=True,
            PROXY_URL="http://127.0.0.1:7890",
            PROXY_NO_PROXY="api.github.com",
        )
        with patch("config.settings", fake_settings):
            updater._inject_proxy_env()
            proxied = updater._update_proxy_kwargs(updater.GITHUB_LATEST_RELEASE_PAGE)
            bypassed = updater._update_proxy_kwargs(updater.GITHUB_API_LATEST)
        self.assertEqual(os.environ.get("http_proxy"), before_http)
        self.assertEqual(os.environ.get("https_proxy"), before_https)
        self.assertEqual(bypassed, {"proxies": {"http": "", "https": "", "all": ""}})
        self.assertEqual(proxied, {"proxies": {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}})

if __name__ == "__main__":
    unittest.main()
