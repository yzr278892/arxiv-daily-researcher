"""Focused contract tests for the modern WebUI backend helpers."""

from __future__ import annotations

import os
import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Lock
from unittest.mock import MagicMock, patch

from modern_webui import backend
from utils import config_io
from utils.config_io import flatten_config_dict
from utils.daily_research_store import DailyResearchStore
from utils.html_report_templates import render_daily_report_html, render_trend_report_html
from utils.webui_trigger import enqueue_trigger, trigger_status_directory


class ModernBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        # Status polls keep very short in-process caches; clear them so every
        # case observes the mocks it installed instead of a prior poll.
        backend._clear_runtime_caches()
        backend._VERSION_STATUS_CACHE = None
        super().setUp()

    def test_paper_search_keeps_zero_and_negative_score_filters(self) -> None:
        store = MagicMock()
        store.search_papers.return_value = {"total": 0, "items": []}
        with patch.object(backend, "open_store", return_value=store), patch.object(
            backend, "_source_list", return_value=[]
        ):
            backend.paper_search({"min_score": "0"})
            self.assertEqual(store.search_papers.call_args.kwargs["min_score"], 0.0)
            backend.paper_search({"min_score": "-2"})
            self.assertEqual(store.search_papers.call_args.kwargs["min_score"], -2.0)
            with self.assertRaises(backend.ModernWebUIError):
                backend.paper_search({"min_score": "nan"})

    def test_paper_source_options_skip_archive_search(self) -> None:
        store = MagicMock()
        with patch.object(backend, "open_store", return_value=store), patch.object(
            backend, "_source_list", return_value=["arxiv", "prl"]
        ):
            result = backend.paper_search({"sources_only": "1"})

        self.assertEqual(result["sources"], ["arxiv", "prl"])
        self.assertEqual(result["items"], [])
        store.search_papers.assert_not_called()

    def test_version_status_caches_new_release_and_respects_proxy_scope(self) -> None:
        release_url = "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.7"
        config = {
            "auto_update_enabled": True,
            "proxy_enabled": True,
            "proxy_update_check": True,
            "proxy_url": "http://proxy.example.test:3128",
        }
        with patch.object(backend, "flat_config", return_value=config), patch.object(
            backend.updater, "_get_local_version", return_value="4.6"
        ), patch.object(
            backend.updater, "_fetch_latest_release", return_value=("4.7", release_url, "")
        ) as fetch:
            first = backend.version_status()
            second = backend.version_status()

        self.assertEqual(first, second)
        self.assertEqual(first["current_version"], "4.6")
        self.assertEqual(first["latest_version"], "4.7")
        self.assertTrue(first["update_available"])
        self.assertTrue(first["checked"])
        self.assertEqual(first["release_url"], release_url)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.args[0].proxies["https"], config["proxy_url"])

    def test_version_status_does_not_report_equal_older_or_untrusted_release(self) -> None:
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend.updater, "_get_local_version", return_value="4.6"
        ), patch.object(backend.updater, "_fetch_latest_release") as fetch:
            for latest, url in (
                ("4.6", "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.6"),
                ("4.5", "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.5"),
                ("4.7", "https://example.test/releases/tag/v4.7"),
            ):
                with self.subTest(latest=latest, url=url):
                    backend._VERSION_STATUS_CACHE = None
                    fetch.return_value = (latest, url, "")
                    status = backend.version_status()
                    self.assertFalse(status["update_available"])

    def test_version_status_honors_disabled_check_and_caches_network_failure(self) -> None:
        with patch.object(backend, "flat_config", return_value={"auto_update_enabled": False}), patch.object(
            backend.updater, "_get_local_version", return_value="4.6"
        ), patch.object(backend.updater, "_fetch_latest_release") as fetch:
            self.assertFalse(backend.version_status()["checked"])
            fetch.assert_not_called()

        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend.updater, "_get_local_version", return_value="4.6"
        ), patch.object(backend.updater, "_fetch_latest_release", side_effect=TimeoutError) as fetch:
            first = backend.version_status()
            second = backend.version_status()
            self.assertFalse(first["update_available"])
            self.assertFalse(second["checked"])
            fetch.assert_called_once()

    def test_container_version_status_reads_shared_worker_cache_without_network(self) -> None:
        config = {
            "auto_update_enabled": True,
            "proxy_enabled": True,
            "proxy_update_check": True,
            "proxy_url": "http://127.0.0.1:7890",
        }
        url = "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.7"
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(backend, "flat_config", return_value=config),
            patch.object(backend, "configured_data_dir", return_value=Path(directory)),
            patch.object(backend, "_is_container_webui", return_value=True),
            patch.object(backend.updater, "_get_local_version", return_value="5.0"),
            patch("requests.Session") as session,
        ):
            self.assertFalse(backend.version_status()["checked"])
            path = Path(directory) / "run" / "release_status.json"
            path.parent.mkdir()
            document = {"latest_version": "4.7", "release_url": url, "checked_at": int(time.time())}
            path.write_text(json.dumps(document), encoding="utf-8")

            result = backend.version_status()
            self.assertEqual(
                result,
                {
                    "current_version": "5.0",
                    "latest_version": "4.7",
                    "update_available": False,
                    "release_url": url,
                    "checked": True,
                },
            )
            with patch.object(backend.updater, "_get_local_version", return_value="4.6"):
                self.assertTrue(backend.version_status()["update_available"])

            for overrides in (
                {"checked_at": int(time.time()) - 3 * 24 * 60 * 60},
                {"checked_at": int(time.time()) + 3600},
                {"latest_version": "5.1"},
                {"release_url": "https://example.test/releases/tag/v4.7"},
            ):
                with self.subTest(overrides=overrides):
                    path.write_text(json.dumps({**document, **overrides}), encoding="utf-8")
                    self.assertFalse(backend.version_status()["checked"])

            path.write_text(json.dumps(document), encoding="utf-8")
            config["auto_update_enabled"] = False
            self.assertFalse(backend.version_status()["checked"])
            session.assert_not_called()

    def test_analytics_windows_keep_rolling_and_calendar_ranges_distinct(self) -> None:
        now = datetime(2026, 8, 30, 15, 45, 30)
        start, end, bucket, key = backend._analytics_window("24h", now=now)
        self.assertEqual(start, datetime(2026, 8, 29, 15, 45, 30))
        self.assertEqual(end, now)
        self.assertEqual(bucket, "hour")
        self.assertEqual(key, "24h")

        start, end, bucket, key = backend._analytics_window("7d", now=now)
        self.assertEqual(start, datetime(2026, 8, 24))
        self.assertEqual(end, now)
        self.assertEqual(bucket, "day")
        self.assertEqual(key, "7d")

        start, end, bucket, key = backend._analytics_window("1y", now=now)
        self.assertEqual(start, datetime(2025, 8, 31))
        self.assertEqual(end, now)
        self.assertEqual(bucket, "day")
        self.assertEqual(key, "1y")

        start, end, bucket, key = backend._analytics_window(
            "custom", "2026-08-01", "2026-08-03", now=now
        )
        self.assertEqual(start, datetime(2026, 8, 1))
        self.assertEqual(end, datetime(2026, 8, 4))
        self.assertEqual(bucket, "day")
        self.assertEqual(key, "custom")

    def test_analytics_all_aggregates_complete_history_by_calendar_month(self) -> None:
        recent = datetime.now() - timedelta(days=1)
        old_year = recent.year - 2
        with tempfile.TemporaryDirectory() as directory:
            store = DailyResearchStore(Path(directory) / "state.db")
            store.record_token_usage(
                "old-first",
                {
                    "shared": {"prompt": 10, "cached_prompt": 2, "completion": 3},
                    "legacy": {"prompt": 5, "completion": 1},
                },
                recorded_at=datetime(old_year, 1, 1),
            )
            store.record_token_usage(
                "old-last",
                {"legacy": {"prompt": 4, "cached_prompt": 1, "completion": 2}},
                recorded_at=datetime(old_year, 1, 31, 23, 59),
            )
            store.record_token_usage(
                "recent",
                {"shared": {"prompt": 7, "cached_prompt": 3, "completion": 5}},
                recorded_at=recent,
            )
            with patch.object(backend, "open_store", return_value=store):
                all_usage = backend.analytics("all")
                year_usage = backend.analytics("1y")

        recent_usage = {"prompt": 7, "cached_prompt": 3, "completion": 5, "total": 15}
        recent_usage_with_runs = {**recent_usage, "runs": 1}
        self.assertEqual(
            all_usage["window"],
            {"range": "all", "start": None, "end": None, "bucket": "month"},
        )
        self.assertEqual(
            all_usage["summary"],
            {"prompt": 26, "cached_prompt": 6, "completion": 11, "total": 43, "runs": 3},
        )
        self.assertEqual(
            all_usage["series"],
            [
                {
                    "bucket": f"{old_year}-01", "prompt": 19, "cached_prompt": 3,
                    "completion": 6, "total": 28, "runs": 2,
                },
                {"bucket": recent.strftime("%Y-%m"), **recent_usage_with_runs},
            ],
        )
        self.assertEqual(
            all_usage["models"],
            [
                {"model": "shared", "prompt": 17, "cached_prompt": 5, "completion": 8, "total": 30},
                {"model": "legacy", "prompt": 9, "cached_prompt": 1, "completion": 3, "total": 13},
            ],
        )

        recent_day = recent.date().isoformat()
        self.assertEqual(year_usage["window"]["bucket"], "day")
        self.assertEqual(year_usage["summary"], recent_usage_with_runs)
        self.assertEqual(year_usage["series"], [{"bucket": recent_day, **recent_usage_with_runs}])
        self.assertEqual(year_usage["models"], [{"model": "shared", **recent_usage}])
        self.assertEqual(all_usage["heatmap_daily"], [{"date": recent_day, **recent_usage_with_runs}])
        self.assertEqual(year_usage["heatmap_daily"], all_usage["heatmap_daily"])

    def test_analytics_uses_one_snapshot_during_concurrent_usage_recording(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            store = DailyResearchStore(path)
            writer = DailyResearchStore(path)
            when = datetime.now() - timedelta(minutes=1)
            writer.record_token_usage("first-run", {"synthetic": {"prompt": 30}}, recorded_at=when)
            get_series = store.get_token_usage_series

            def record_after_series(**options):
                series = get_series(**options)
                writer.record_token_usage("second-run", {"synthetic": {"prompt": 55}}, recorded_at=when)
                return series

            with patch.object(backend, "open_store", return_value=store):
                with patch.object(store, "get_token_usage_series", side_effect=record_after_series):
                    first = backend.analytics("all")
                refreshed = backend.analytics("all")

        for response, expected in ((first, 30), (refreshed, 85)):
            self.assertEqual(response["summary"]["prompt"], expected)
            for key in ("series", "models", "heatmap_daily"):
                self.assertEqual([row["prompt"] for row in response[key]], [expected])

    def test_analytics_all_handles_empty_or_unavailable_store(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = DailyResearchStore(Path(directory) / "state.db")
            for active_store in (store, None):
                available = active_store is not None
                with self.subTest(available=available), patch.object(
                    backend, "open_store", return_value=active_store
                ):
                    self.assertEqual(
                        backend.analytics("all"),
                        {
                            "available": available,
                            "window": {"range": "all", "start": None, "end": None, "bucket": "month"},
                            "summary": {"prompt": 0, "cached_prompt": 0, "completion": 0, "total": 0, "runs": 0},
                            "series": [],
                            "models": [],
                            "heatmap_daily": [],
                        },
                    )

    def test_historical_usage_scans_before_the_database_gate(self) -> None:
        from contextlib import contextmanager, nullcontext

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "reports" / "ARXIV_Report_2026-01-02_08-30-00.md"
            report.parent.mkdir()
            report.write_text("## Token 消耗统计\n- **总计**: 18 tokens（输入 10 / 输出 8）",
                              encoding="utf-8")
            events = []
            read_tail = backend._read_report_tail

            def scan(path):
                events.append("scan")
                return read_tail(path)

            @contextmanager
            def gate(**options):
                self.assertTrue(options["exclusive"])
                events.append("gate")
                report.write_text("replaced while waiting for the write lock", encoding="utf-8")
                yield

            with (
                patch.object(backend, "flat_config", return_value={}),
                patch.object(backend, "configured_reports_dir", return_value=report.parent),
                patch.object(backend, "configured_data_dir", return_value=root),
                patch.object(backend, "configured_db_path", return_value=root / "ledger.db"),
                patch.object(backend, "settings_write_lock", return_value=nullcontext()),
                patch.object(backend, "database_restore_activity_gate", side_effect=gate),
                patch.object(backend, "_read_report_tail", side_effect=scan),
                patch.object(backend, "open_store") as open_store,
            ):
                with self.assertRaisesRegex(backend.ModernWebUIError, "发生变化"):
                    backend.import_historical_report_token_usage()
                open_store.assert_not_called()
            self.assertEqual(events, ["scan", "gate"])

    def test_historical_token_import_groups_reports_and_preserves_report_time(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            reports_dir = data_dir / "reports"
            store = DailyResearchStore(data_dir / "daily_research" / "daily_research.db")
            stamp = "2024-01-02_08-30-00"
            daily_report = (
                reports_dir
                / "daily_research"
                / "markdown"
                / "arxiv"
                / f"ARXIV_Report_{stamp}.md"
            )
            second_source = (
                reports_dir
                / "daily_research"
                / "markdown"
                / "prl"
                / f"PRL_Report_{stamp}.md"
            )
            html_only = (
                reports_dir
                / "daily_research"
                / "html"
                / "arxiv"
                / "ARXIV_Report_2024-01-03_09-45-00.html"
            )
            trend_report = (
                reports_dir
                / "trend_research"
                / "markdown"
                / "quantum"
                / "2023-01-01_2024-01-04.md"
            )
            for path in (daily_report, second_source, html_only, trend_report):
                path.parent.mkdir(parents=True, exist_ok=True)
            daily_text = """## Token 消耗统计

- **总计**: 18 tokens（输入 10 / 输出 8）

| 模型 | 输入 | 输出 | 合计 |
|------|------|------|------|
| cheap | 4 | 2 | 6 |
| smart | 6 | 6 | 12 |
"""
            daily_report.write_text(daily_text, encoding="utf-8")
            second_source.write_text(daily_text, encoding="utf-8")
            html_only.write_text(
                "<p>Token 消耗: <strong>12</strong> tokens（输入 8 / 输出 4）</p>",
                encoding="utf-8",
            )
            trend_report.write_text(
                """## Token 消耗统计

- **总计**: 9 tokens（输入 3 / 输出 6）

*本报告由 ArXiv Daily Researcher 研究趋势模式生成 | 2024-01-04 10:15:00*
""",
                encoding="utf-8",
            )

            with patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "configured_reports_dir", return_value=reports_dir
            ), patch.object(backend, "configured_data_dir", return_value=data_dir), patch.object(
                backend, "open_store", return_value=store
            ):
                first = backend.import_historical_report_token_usage()
                second = backend.import_historical_report_token_usage()

            self.assertEqual(first["reports"], 3)
            self.assertEqual(first["imported"], 3)
            self.assertEqual(first["conflicted"], 0)
            self.assertEqual(second["imported"], 0)
            self.assertEqual(second["unchanged"], 3)
            self.assertEqual(
                store.get_token_usage_summary(),
                {
                    "prompt": 21,
                    "cached_prompt": 0,
                    "completion": 18,
                    "total": 39,
                    "runs": 3,
                },
            )
            self.assertEqual(
                store.get_token_usage_summary(
                    start_at=datetime(2024, 1, 2), end_at=datetime(2024, 1, 3)
                ),
                {
                    "prompt": 10,
                    "cached_prompt": 0,
                    "completion": 8,
                    "total": 18,
                    "runs": 1,
                },
            )
            by_model = {row["model"]: row["total"] for row in store.get_token_usage_by_model()}
            self.assertEqual(by_model["cheap"], 6)
            self.assertEqual(by_model["smart"], 12)
            self.assertEqual(by_model["historical_report"], 21)

    def test_historical_token_parser_preserves_cache_or_defaults_to_ordinary_input(self) -> None:
        cache_aware = backend._parse_historical_token_usage(
            Path("cache-aware.md"),
            """## Token 消耗统计

- **总计**: 30 tokens（普通输入 8 / 缓存输入 15 / 输出 7）

| 模型 | 普通输入 | 缓存输入 | 输出 | 合计 |
|------|----------|----------|------|------|
| smart | 8 | 15 | 7 | 30 |
""",
        )
        self.assertEqual(cache_aware["prompt"], 8)
        self.assertEqual(cache_aware["cached_prompt"], 15)
        self.assertEqual(cache_aware["completion"], 7)
        self.assertEqual(cache_aware["by_model"]["smart"]["cached_prompt"], 15)

        legacy = backend._parse_historical_token_usage(
            Path("legacy.md"),
            "- **总计**: 30 tokens（输入 23 / 输出 7）",
        )
        self.assertEqual(legacy["prompt"], 23)
        self.assertEqual(legacy["cached_prompt"], 0)
        self.assertEqual(legacy["by_model"]["historical_report"]["cached_prompt"], 0)

    def test_historical_token_import_skips_a_report_with_native_usage(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            reports_dir = data_dir / "reports"
            report = (
                reports_dir
                / "daily_research"
                / "markdown"
                / "arxiv"
                / "ARXIV_Report_2024-01-02_08-30-00.md"
            )
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(
                "## Token 消耗统计\n\n- **总计**: 10 tokens（输入 6 / 输出 4）\n",
                encoding="utf-8",
            )
            store = DailyResearchStore(data_dir / "daily_research" / "daily_research.db")
            run_id = store.start_run(0)
            store.complete_run(
                run_id,
                {"arxiv": "/app/data/reports/daily_research/markdown/arxiv/ARXIV_Report_2024-01-02_08-30-00.md"},
            )
            store.record_token_usage(
                run_id,
                {"native": {"prompt": 6, "completion": 4}},
                recorded_at=datetime(2024, 1, 2, 8, 30),
            )

            with patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "configured_reports_dir", return_value=reports_dir
            ), patch.object(backend, "configured_data_dir", return_value=data_dir), patch.object(
                backend, "open_store", return_value=store
            ):
                result = backend.import_historical_report_token_usage()

            self.assertEqual(result["reports"], 1)
            self.assertEqual(result["already_recorded"], 1)
            self.assertEqual(result["imported"], 0)
            self.assertEqual(store.get_token_usage_summary()["runs"], 1)

    def test_public_settings_never_returns_a_secret_value(self) -> None:
        with patch.object(backend, "flat_config", return_value={"daily_run_time": "12:00"}), patch.object(
            backend,
            "read_env",
            return_value={
                "CHEAP_LLM__API_KEY": "private-value",
                "CHEAP_LLM__MODEL_NAME": "small-model",
            },
        ):
            payload = backend.public_settings()

        self.assertNotIn("CHEAP_LLM__API_KEY", payload["env"])
        self.assertTrue(payload["secrets"]["CHEAP_LLM__API_KEY"])
        self.assertEqual(payload["env"]["CHEAP_LLM__MODEL_NAME"], "small-model")
        categories = {item["code"]: item["label"] for item in payload["arxiv_categories"]}
        self.assertGreater(len(categories), 100)
        self.assertEqual(categories["quant-ph"], "quant-ph · Quantum Physics")

    def test_semantic_translation_setting_round_trips_through_saved_env(self) -> None:
        saved = {}
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "write_config_json"
        ), patch.object(backend, "_invalidate_runtime_caches"), patch.object(
            backend, "read_env", side_effect=lambda: dict(saved)
        ), patch.object(backend, "write_env", side_effect=lambda values: saved.update(values)), patch.object(
            backend, "persistence_info", return_value={}
        ):
            response = backend.save_settings({}, {"TRANSLATE_SEMANTIC_SCHOLAR_TLDR": False})

        self.assertEqual(saved["TRANSLATE_SEMANTIC_SCHOLAR_TLDR"], "false")
        self.assertEqual(response["env"]["TRANSLATE_SEMANTIC_SCHOLAR_TLDR"], "false")

    def test_flat_config_cache_reuses_parse_and_detects_file_change(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text("{}", encoding="utf-8")
            first_document = {"daily_research": {"max_papers_per_run": 7}}
            changed_document = {"daily_research": {"max_papers_per_run": 9}}
            backend._invalidate_runtime_caches()
            try:
                with patch.object(
                    backend, "ensure_runtime_config_path", return_value=config_path
                ), patch.object(
                    backend,
                    "read_config_json",
                    side_effect=[first_document, changed_document],
                ) as read:
                    first = backend.flat_config()
                    first["daily_max_papers_per_run"] = 0
                    second = backend.flat_config()

                    self.assertEqual(read.call_count, 1)
                    self.assertEqual(second["daily_max_papers_per_run"], 7)

                    # Size changes as well as mtime, avoiding filesystem
                    # timestamp-resolution assumptions in this contract test.
                    config_path.write_text("{changed: true}", encoding="utf-8")
                    changed = backend.flat_config()

                self.assertEqual(read.call_count, 2)
                self.assertEqual(changed["daily_max_papers_per_run"], 9)
            finally:
                backend._invalidate_runtime_caches()

    def test_open_store_reuses_the_wrapper_until_cache_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "daily_research.db"
            backend._invalidate_runtime_caches()
            try:
                with patch.object(backend, "configured_db_path", return_value=database):
                    first = backend.open_store(create=True)
                    second = backend.open_store()
                    self.assertIsNotNone(first)
                    self.assertIs(first, second)

                    backend._invalidate_runtime_caches(clear_config=False)
                    third = backend.open_store()

                self.assertIsNot(first, third)
            finally:
                backend._invalidate_runtime_caches()

    def test_open_store_distinguishes_missing_from_unavailable(self) -> None:
        backend._invalidate_runtime_caches()
        self.addCleanup(backend._invalidate_runtime_caches)
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing.db"
            with patch.object(backend, "configured_db_path", return_value=missing):
                self.assertIsNone(backend.open_store())

            directory_database = Path(directory)
            with patch.object(backend, "configured_db_path", return_value=directory_database):
                with self.assertRaises(backend.DatabaseUnavailableError):
                    backend.open_store()

            broken = Path(directory) / "broken.db"
            target = Path(directory) / "must-not-be-created.db"
            broken.symlink_to(target)
            with patch.object(backend, "configured_db_path", return_value=broken):
                with self.assertRaises(backend.DatabaseUnavailableError):
                    backend.open_store(create=True)
            self.assertFalse(target.exists())

            invalid = Path(directory) / "invalid.db"
            invalid.write_bytes(b"not a sqlite database")
            with patch.object(backend, "configured_db_path", return_value=invalid), patch.object(
                backend, "DailyResearchStore", side_effect=OSError("private path and detail")
            ):
                with self.assertRaises(backend.DatabaseUnavailableError) as raised:
                    backend.open_store()
            self.assertNotIn("private", str(raised.exception))
            self.assertIn("不可用", str(raised.exception))

    def test_concurrent_cold_reads_share_one_store_initialization(self) -> None:
        class ObservedLock:
            def __init__(self) -> None:
                self.lock = Lock()
                self.waiting = Event()

            def __enter__(self) -> None:
                if self.lock.locked():
                    self.waiting.set()
                self.lock.acquire()

            def __exit__(self, *_exc) -> None:
                self.lock.release()

        backend._invalidate_runtime_caches()
        self.addCleanup(backend._invalidate_runtime_caches)
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "daily_research.db"
            database.touch()
            opening = Event()
            lock = ObservedLock()
            store = object()

            def initialize(path: Path, *, connection_gate):
                self.assertEqual(path, database)
                self.assertTrue(callable(connection_gate))
                opening.set()
                self.assertTrue(lock.waiting.wait(timeout=5))
                return store

            with patch.object(backend, "configured_db_path", return_value=database), patch.object(
                backend, "_STORE_OPEN_LOCK", lock
            ), patch.object(backend, "DailyResearchStore", side_effect=initialize) as factory:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(backend.open_store)
                    self.assertTrue(opening.wait(timeout=5))
                    second = pool.submit(backend.open_store)
                    self.assertIs(first.result(timeout=5), store)
                    self.assertIs(second.result(timeout=5), store)
                factory.assert_called_once()

    def test_save_settings_rejects_unknown_fields_before_writing(self) -> None:
        with self.assertRaisesRegex(backend.ModernWebUIError, "不支持"):
            backend.save_settings({"not_a_real_config_option": True}, {})

    def test_save_settings_round_trips_penalty_strategy_and_individual_weights(self) -> None:
        current = {
            "primary_keyword_entries": [{"keyword": "quantum sensing", "weight": 1.0}],
            "score_strategy": "legacy_weighted_keyword_v1",
        }
        updates = {
            "negative_keyword_entries": [{"keyword": "noise", "weight": 0.6}],
            "score_strategy": "weighted_keyword_with_penalties_v1",
        }
        with patch.object(backend, "flat_config", return_value=current), patch.object(
            backend, "write_config_json"
        ) as write, patch.object(backend, "_invalidate_runtime_caches"), patch.object(
            backend, "read_env", return_value={}
        ), patch.object(backend, "write_env"), patch.object(
            backend, "public_settings", return_value={}
        ):
            backend.save_settings(updates, {})

        saved = flatten_config_dict(write.call_args.args[0])
        self.assertEqual(saved["score_strategy"], "weighted_keyword_with_penalties_v1")
        self.assertEqual(saved["negative_keyword_entries"], updates["negative_keyword_entries"])
        self.assertEqual(saved["primary_keyword_entries"], current["primary_keyword_entries"])

    def test_task_records_read_the_same_trigger_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            queued = enqueue_trigger(data_dir, "legacy_import", full_repair=False)
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir):
                rows = backend.task_records({"legacy_import"})

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["request_id"], queued.stem.rsplit("_", 1)[-1])
        self.assertEqual(rows[0]["state"], "queued")
        self.assertFalse(rows[0]["args"]["full_repair"])

    def test_task_records_skip_corrupt_and_disappearing_queue_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            queued = enqueue_trigger(data_dir, "daily_research")
            claimed = enqueue_trigger(data_dir, "history_data_repair")
            running = claimed.with_suffix(".running")
            claimed.rename(running)
            queue_dir = queued.parent
            invalid = queue_dir / "invalid.json"
            invalid.write_text("{", encoding="utf-8")
            invalid_mode = queue_dir / "invalid_mode.json"
            invalid_mode.write_text('{"schema_version": 1, "mode": []}', encoding="utf-8")
            status_dir = trigger_status_directory(data_dir)
            status_dir.mkdir()
            valid_status = status_dir / f"{'a' * 32}.json"
            valid_status.write_text(json.dumps({
                "request_id": valid_status.stem,
                "state": "succeeded",
                "mode": "daily_research",
            }), encoding="utf-8")
            invalid_status = status_dir / f"{'b' * 32}.json"
            invalid_status.write_text('{"mode": []}', encoding="utf-8")
            listings = {
                (queue_dir, "*.json"): [invalid, invalid_mode, queue_dir / "claimed.json", queued],
                (queue_dir, "*.running"): [running],
                (status_dir, "*.json"): [status_dir / "rotated.json", valid_status, invalid_status],
            }
            with patch.object(Path, "glob", lambda path, pattern: iter(listings[path, pattern])):
                records = backend._scan_task_records(queue_dir, status_dir)

        self.assertEqual({row["state"] for row in records}, {"queued", "starting", "succeeded"})
        self.assertEqual(len(records), 3)

    def test_queued_history_task_survives_global_receipt_display_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            queued = enqueue_trigger(data_dir, "legacy_import", full_repair=False)
            status_dir = trigger_status_directory(data_dir)
            status_dir.mkdir(parents=True, exist_ok=True)
            for index in range(200):
                request_id = f"{index:032x}"
                (status_dir / f"{request_id}.json").write_text(
                    json.dumps({
                        "request_id": request_id,
                        "mode": "daily_research",
                        "state": "succeeded",
                        "created_at": "2099-01-01T00:00:00+00:00",
                        "updated_at": "2099-01-01T00:00:01+00:00",
                    }),
                    encoding="utf-8",
                )
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "flat_config", return_value={}
            ), patch.object(backend, "active_locks", return_value=[]), patch.object(
                backend, "open_store", return_value=None
            ):
                self.assertEqual(len(backend.task_records()), 200)
                self.assertIn(
                    queued.stem.rsplit("_", 1)[-1],
                    {row["request_id"] for row in backend.task_records(limit=None)},
                )
                status = backend.run_status("history")

        self.assertTrue(status["is_active"])
        self.assertFalse(status["can_start"])
        self.assertEqual(status["task"]["state"], "queued")

    def test_task_records_scan_is_reused_until_the_queue_changes(self) -> None:
        """Polling must not re-glob and re-parse the queue on every call."""
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            enqueue_trigger(data_dir, "daily_research")
            queue_dir = backend.trigger_directory(data_dir)
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir):
                first = backend.task_records()
                with patch.object(
                    backend, "_scan_task_records", wraps=backend._scan_task_records
                ) as scan:
                    second = backend.task_records()
                    third = backend.task_records(limit=None)
                    self.assertEqual(scan.call_count, 0)
                    enqueue_trigger(data_dir, "daily_research")
                    os.utime(queue_dir, None)
                    fourth = backend.task_records()
                    self.assertEqual(scan.call_count, 1)

        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        self.assertEqual(len(third), 1)
        self.assertEqual(len(fourth), 2)

    def test_history_status_collects_the_queue_snapshot_once_per_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            enqueue_trigger(data_dir, "history_data_repair")
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "flat_config", return_value={}
            ), patch.object(backend, "open_store", return_value=None), patch.object(
                backend, "_live_log_tail", return_value=None
            ), patch.object(
                backend, "_scan_task_records", wraps=backend._scan_task_records
            ) as scan:
                response = backend.history_status()

        self.assertEqual(scan.call_count, 1)
        self.assertTrue(response["status"]["is_active"])
        self.assertEqual(len(response["tasks"]), 1)

    def test_running_receipt_beats_persistent_handoff_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            request = enqueue_trigger(data_dir, "legacy_import", full_repair=False)
            request_id = request.stem.rsplit("_", 1)[-1]
            request.rename(request.with_suffix(".running"))
            status_dir = trigger_status_directory(data_dir)
            status_dir.mkdir(parents=True, exist_ok=True)
            (status_dir / f"{request_id}.json").write_text(
                json.dumps(
                    {
                        "request_id": request_id,
                        "mode": "legacy_import",
                        "state": "running",
                        "created_at": "2026-08-29T00:00:00+00:00",
                        "started_at": "2026-08-29T00:00:03+00:00",
                        "updated_at": "2026-08-29T00:00:03+00:00",
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir):
                rows = backend.task_records({"legacy_import"})

        self.assertEqual(rows[0]["state"], "running")
        self.assertEqual(rows[0]["started_at"], "2026-08-29T00:00:03+00:00")

    def test_active_locks_includes_parameterized_trend_locks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            run_dir = data_dir / "run"
            run_dir.mkdir()
            trend_lock = run_dir / "trend_research_a1b2c3d4.lock"
            trend_lock.write_text("PID=42\n", encoding="utf-8")
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "configured_data_dir", return_value=data_dir
            ), patch.object(backend, "is_lock_held", return_value=True):
                locks = backend.active_locks()

        self.assertEqual(locks, [{"name": trend_lock.name, "pid": 42}])

    def test_run_status_surfaces_a_cron_lock_without_offering_stop(self) -> None:
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[{"name": "trend_research_a1b2.lock", "pid": 42}]
        ), patch.object(backend, "task_records", return_value=[]), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            status = backend.run_status("trend")

        self.assertTrue(status["is_active"])
        self.assertFalse(status["can_start"])
        self.assertEqual(status["task"]["label"], "趋势任务")
        self.assertEqual(status["relevant_locks"][0]["pid"], 42)
        self.assertEqual(status["stop_kind"], "trend")
        self.assertFalse(status["can_stop"])

    def test_run_status_offers_stop_for_matching_webui_receipt(self) -> None:
        receipt = {
            "state": "running", "mode": "trend_research", "worker_pid": 42,
            "request_id": "a" * 32, "started_at": "2026-08-29T00:00:03+00:00",
        }
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[{"name": "trend_research_a1b2.lock", "pid": 42}]
        ), patch.object(backend, "task_records", return_value=[receipt]), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            status = backend.run_status("trend")

        self.assertTrue(status["is_active"])
        self.assertTrue(status["can_stop"])

    def test_live_status_log_keeps_only_the_latest_fifteen_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            logs_root = Path(directory)
            log_path = logs_root / "daily_20260829.log"
            log_path.write_text(
                "\n".join(f"line {index}" for index in range(20)), encoding="utf-8"
            )
            with patch.object(backend, "LOGS_DIR", logs_root):
                tail = backend._live_log_tail([{"name": "daily_research.lock"}])

        self.assertIsNotNone(tail)
        self.assertTrue(tail["truncated"])
        lines = tail["content"].splitlines()
        self.assertEqual(len(lines), 16)
        self.assertIn("5 行", lines[0])
        self.assertEqual(lines[1], "line 5")
        self.assertEqual(lines[-1], "line 19")

    def test_log_tail_reader_bounds_large_files_without_losing_latest_lines(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "long-running.log"
            path.write_text(
                "\n".join(f"line {index}" for index in range(50_000)),
                encoding="utf-8",
            )
            lines, truncated, skipped = backend._read_log_tail_lines(
                path,
                max_lines=4,
                chunk_size=64,
                max_bytes=128,
            )

        self.assertTrue(truncated)
        self.assertIsNone(skipped)
        self.assertEqual(lines, ["line 49996", "line 49997", "line 49998", "line 49999"])

    def test_scoped_stop_targets_only_matching_lock(self) -> None:
        locks = [
            {"name": "daily_research.lock", "pid": 101},
            {"name": "trend_research_abc123.lock", "pid": 202},
        ]
        receipts = [{
            "state": "running", "mode": "trend_research", "worker_pid": 202,
            "request_id": "a" * 32, "started_at": "2026-08-29T00:00:03+00:00",
        }]
        with patch.object(backend, "active_locks", return_value=locks), patch.object(
            backend, "task_records", return_value=receipts
        ), patch.object(backend, "request_stop") as request_stop:
            stopped = backend.stop_active_tasks("trend")

        self.assertEqual(stopped, [202])
        request_stop.assert_called_once_with(
            backend.DEFAULT_DATA_DIR, 202,
            request_id=receipts[0]["request_id"], started_at=receipts[0]["started_at"],
        )

    def test_scoped_stop_rejects_a_lock_without_webui_ownership(self) -> None:
        locks = [{"name": "trend_research_abc123.lock", "pid": 202}]
        with patch.object(backend, "active_locks", return_value=locks), patch.object(
            backend, "task_records", return_value=[]
        ), patch.object(backend, "request_stop") as request_stop:
            with self.assertRaisesRegex(backend.ModernWebUIError, "仅 WebUI 触发"):
                backend.stop_active_tasks("trend")

        request_stop.assert_not_called()

    def test_scoped_stop_rejects_unknown_task_kind(self) -> None:
        with self.assertRaisesRegex(backend.ModernWebUIError, "不支持"):
            backend.stop_active_tasks("unknown")

    def test_run_status_marks_an_unclaimed_trigger_as_stale(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            request = enqueue_trigger(data_dir, "daily_research")
            old = time.time() - backend._TRIGGER_STALE_AFTER_SECONDS - 5
            os.utime(request, (old, old))
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "flat_config", return_value={}
            ), patch.object(backend, "active_locks", return_value=[]), patch.object(
                backend, "open_store", return_value=None
            ), patch.object(backend, "_is_container_webui", return_value=False):
                status = backend.run_status("daily")

        self.assertTrue(status["trigger"]["stale"])
        self.assertTrue(status["trigger"]["can_clear"])
        self.assertFalse(status["is_active"])
        self.assertFalse(status["can_start"])
        self.assertEqual(status["task"]["state"], "stale")

    def test_waiting_idle_queue_keeps_research_launchers_available(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            waiting = enqueue_trigger(data_dir, "history_data_repair")
            zotero = enqueue_trigger(data_dir, "zotero_keyword_sync")
            old = time.time() - backend._TRIGGER_STALE_AFTER_SECONDS - 5
            for request in (waiting, zotero):
                os.utime(request, (old, old))
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "flat_config", return_value={}
            ), patch.object(backend, "active_locks", return_value=[]), patch.object(
                backend, "open_store", return_value=None
            ), patch.object(backend, "_is_container_webui", return_value=False):
                for kind in ("daily", "past", "trend"):
                    with self.subTest(kind=kind):
                        status = backend.run_status(kind)
                        self.assertTrue(status["can_start"])
                        self.assertFalse(status["trigger"]["stale"])
                history = backend.run_status("history")
                self.assertTrue(history["is_active"])
                self.assertFalse(history["can_start"])

    def test_clear_stale_triggers_keeps_a_fresh_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            stale = enqueue_trigger(data_dir, "daily_research")
            fresh = enqueue_trigger(data_dir, "daily_research")
            waiting = enqueue_trigger(data_dir, "history_data_repair")
            old = time.time() - backend._TRIGGER_STALE_AFTER_SECONDS - 5
            os.utime(stale, (old, old))
            os.utime(waiting, (old, old))
            with patch.object(backend, "DEFAULT_DATA_DIR", data_dir), patch.object(
                backend, "active_locks", return_value=[]
            ), patch.object(backend, "_is_container_webui", return_value=False):
                result = backend.clear_stale_triggers()
                self.assertEqual(result, {"removed": 1})
                self.assertFalse(stale.exists())
                self.assertTrue(fresh.exists())
                self.assertTrue(waiting.exists())

    def test_clear_stale_triggers_is_disabled_in_a_container(self) -> None:
        with patch.object(backend, "_is_container_webui", return_value=True):
            with self.assertRaisesRegex(backend.ModernWebUIError, "Docker"):
                backend.clear_stale_triggers()

    def test_log_categories_match_the_streamlit_three_picker_layout(self) -> None:
        by_category = {
            "system": {"system": "", "arxiv_researcher": ""},
            "run": {
                "daily": "daily", "daily_retry": "daily_retry", "manual": "manual", "cron": "cron",
                "startup": "startup", "backfill_run": "backfill", "backfill": "backfill",
                "supplement_run": "supplement", "supplement": "supplement", "legacy_import": "legacy_import",
                "history_maintenance": "history_maintenance", "history_data_repair": "history_data_repair",
                "history_omission_scan": "history_omission_scan", "history_url_repair": "history_url_repair",
                "history_html_template_convert": "history_html_template_convert",
            },
            "other": {
                "trend": "trend", "keyword": "keyword", "paper_rescore": "paper_rescore", "update": "update",
                "zotero": "zotero", "zotero_keyword_sync": "zotero", "notifications": "notifications",
                "webdav": "webdav", "updates_cache": "uncategorized",
            },
        }
        for category, kinds in by_category.items():
            for prefix, kind in kinds.items():
                with self.subTest(category=category, prefix=prefix):
                    self.assertEqual(backend._classify_log(f"{prefix}_20260829.log"), (category, kind))
                    self.assertEqual(backend._classify_log(f"{prefix}.log"), (category, kind))

    def test_report_tokens_are_bound_to_the_report_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / "daily.html"
            report.write_text("<html></html>", encoding="utf-8")
            token = backend._report_token(report, root)
            self.assertEqual(backend._report_path(token, root), report)
            with self.assertRaises(backend.ModernWebUIError):
                backend._report_path("Li4vZXRjL3Bhc3N3ZA", root)

    def test_daily_report_source_preserves_legacy_and_nested_source_keys(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            daily_root = root / "daily_research" / "html"
            legacy = daily_root / "arxiv_Report_2026-08-01_12-00-00.html"
            nested = daily_root / "openalex" / "OpenAlex_Report_2026-08-02_12-00-00.html"
            supplement = (
                root
                / "other_reports"
                / "supplement"
                / "html"
                / "prl"
                / "Supplement_Report_2026-08-03_12-00-00.html"
            )
            nested.parent.mkdir(parents=True)
            legacy.parent.mkdir(parents=True, exist_ok=True)
            supplement.parent.mkdir(parents=True)
            legacy.touch()
            nested.touch()
            supplement.touch()

            self.assertEqual(backend._daily_report_source(legacy, root), "arxiv")
            self.assertEqual(backend._daily_report_source(nested, root), "openalex")
            self.assertEqual(backend._daily_report_source(supplement, root), "prl")

    def test_report_list_separates_legacy_and_new_supplements_from_daily_reports(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            daily = root / "daily_research" / "html" / "arxiv" / "ARXIV_Report_2026-09-01_12-00-00.html"
            legacy_supplement = root / "daily_research" / "html" / "arxiv" / "ARXIV_Report_2026-09-01_13-00-00.html"
            keyword = root / "keyword_trend" / "html" / "Keyword_Trend_2026-09-01.html"
            supplement = root / "other_reports" / "supplement" / "html" / "arxiv" / "Supplement_Report_2026-09-01_14-00-00.html"
            for path in (daily, legacy_supplement, keyword, supplement):
                path.parent.mkdir(parents=True, exist_ok=True)
            daily.write_text("<html><title>Daily report</title></html>", encoding="utf-8")
            legacy_supplement.write_text(
                "<html><title>arXiv Report Supplement Report</title><h1>arXiv 补充报告 (Supplement Report)</h1></html>",
                encoding="utf-8",
            )
            keyword.write_text("<html><title>Keyword trend</title></html>", encoding="utf-8")
            supplement.write_text(
                "<html><title>arXiv Report Supplement Report</title><h1>arXiv 补充报告 (Supplement Report)</h1></html>",
                encoding="utf-8",
            )

            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", return_value=None
            ), patch.object(backend, "_report_source_labels", return_value={"arxiv": "arXiv"}):
                groups = backend.list_reports(show_non_arxiv=True)

        self.assertEqual(set(groups), {"daily", "trend", "other"})
        self.assertEqual([row["name"] for row in groups["daily"]], [daily.name])
        self.assertEqual(
            {row["type"] for row in groups["other"]}, {"keyword_trend", "supplement"}
        )
        self.assertEqual(
            {row["name"] for row in groups["other"] if row["type"] == "supplement"},
            {legacy_supplement.name, supplement.name},
        )

    def test_report_list_cache_rebuilds_when_archive_files_change(self) -> None:
        """A cached directory must notice new, rewritten and moved artifacts."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            daily_dir = root / "daily_research" / "html" / "arxiv"
            daily_dir.mkdir(parents=True)
            first = daily_dir / "ARXIV_Report_2026-09-01_12-00-00.html"
            first.write_text("<html><title>Daily report</title></html>", encoding="utf-8")
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", return_value=None
            ), patch.object(backend, "_report_source_labels", return_value={"arxiv": "arXiv"}):
                before = backend.list_reports(show_non_arxiv=True)
                # A repeat read is served by the cache and must stay identical.
                repeated = backend.list_reports(show_non_arxiv=True)
                second = daily_dir / "ARXIV_Report_2026-09-02_12-00-00.html"
                second.write_text("<html><title>Daily report</title></html>", encoding="utf-8")
                after = backend.list_reports(show_non_arxiv=True)
                # Rewriting one file as a legacy supplement must reclassify it.
                first.write_text(
                    "<html><title>arXiv Report Supplement Report</title>"
                    "<h1>arXiv 补充报告 (Supplement Report)</h1></html>",
                    encoding="utf-8",
                )
                reclassified = backend.list_reports(show_non_arxiv=True, refresh=True)

        self.assertEqual([row["name"] for row in before["daily"]], [first.name])
        self.assertEqual(
            [row["name"] for row in repeated["daily"]], [first.name]
        )
        self.assertEqual(
            {row["name"] for row in after["daily"]}, {first.name, second.name}
        )
        self.assertEqual(
            [row["name"] for row in reclassified["daily"]], [second.name]
        )
        self.assertEqual(
            {row["name"] for row in reclassified["other"]}, {first.name}
        )

    def test_report_paper_rows_follow_the_report_file(self) -> None:
        """Parsed card rows are cached by signature and refreshed on rewrite."""

        def card(title: str, paper_id: str) -> str:
            return (
                '<div class="card pass"><div class="card-title">'
                f'<a href="https://arxiv.org/abs/{paper_id}">{title}</a></div></div>'
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            daily_dir = root / "daily_research" / "html" / "arxiv"
            daily_dir.mkdir(parents=True)
            report = daily_dir / "ARXIV_Report_2026-09-01_12-00-00.html"
            report.write_text(card("First paper", "2609.00001"), encoding="utf-8")
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", return_value=None
            ):
                token = backend._report_token(report, root)
                first = backend.report_papers(token)
                repeated = backend.report_papers(token)
                self.assertEqual([row["title"] for row in first], ["First paper"])
                self.assertEqual([row["title"] for row in repeated], ["First paper"])
                self.assertEqual([row["preference"] for row in repeated], ["none"])
                report.write_text(card("Second paper", "2609.00002"), encoding="utf-8")
                second = backend.report_papers(token)

        self.assertEqual([row["title"] for row in second], ["Second paper"])

    def test_report_paper_slots_preserve_identity_in_daily_and_supplement_templates(self) -> None:
        title = r"Matching equations for $a^2$ & $b^2$"
        cards = [
            {"index": 1, "title": title, "url": "https://arxiv.org/abs/2609.00001v2", "passed": True},
            {"index": 2, "title": title, "revision_full": "v1"},
            {"index": 3, "title": title, "url": "https://arxiv.org/pdf/hep-th/9901001v1.pdf", "passed": True},
            {"index": 4, "title": "Unverified link", "url": "https://example.test/arxiv.org/abs/2609.00001v1"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", side_effect=backend.DatabaseUnavailableError("Unavailable")
            ):
                for template in ("v1", "v2"):
                    for report_dir, filename, heading in (
                        ("daily_research", "ARXIV_Report", "arXiv Research Report"),
                        ("other_reports/supplement", "Supplement_Report", "arXiv Supplement Report"),
                    ):
                        with self.subTest(template=template, report_dir=report_dir):
                            report = root / report_dir / "html" / "arxiv" / f"{filename}_2026-09-01_12-00-00.html"
                            report.parent.mkdir(parents=True, exist_ok=True)
                            html = render_daily_report_html({"h1": heading, "cards": cards}, template)
                            html = html.replace('<div class="card pass">', "<div data-archived='1' class='pass card saved'>")
                            archived_title = "<div><a class='card-title saved' href=" if template == "v1" else "<div class='card-title saved'><a data-archived='1' href="
                            html = html.replace('<div class="card-title"><a href=', archived_title)
                            hidden = '<div class="card pass"><div class="card-title">Hidden</div></div>'
                            report.write_text(html.replace("<body>", f"<body><!-- {hidden} --><template>{hidden}</template>"), encoding="utf-8")

                            rows = backend.report_papers(backend._report_token(report, root))
                            self.assertEqual([row["card_index"] for row in rows], [0, 2, 3])
                            self.assertEqual([row["paper_id"] for row in rows[:2]], ["2609.00001v2", "hep-th/9901001v1"])
                            self.assertEqual([row["canonical_id"] for row in rows[:2]], ["2609.00001", "hep-th/9901001"])
                            self.assertEqual([row["title"] for row in rows], [title, title, cards[3]["title"]])
                            self.assertEqual([row["url"] for row in rows], [cards[index]["url"] for index in (0, 2, 3)])
                            self.assertEqual([row["preference"] for row in rows[:2]], [None, None])
                            self.assertIn("card_token", rows[2])
                            self.assertNotIn("paper_id", rows[2])
                            self.assertTrue(all("abstract" not in row for row in rows))

    def test_trend_report_papers_include_rendered_metadata_and_the_last_card(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            report = root / "trend_research" / "html" / "synthetic" / "Trend_Report_2026-09-01_12-00-00.html"
            report.parent.mkdir(parents=True)
            papers = [
                {
                    "index": index,
                    "title": f"Test paper {index}",
                    "url": f"https://arxiv.org/abs/2609.{index:05d}v1",
                    "authors": "Ada, Lin",
                    "date": "2026-09-01",
                    "categories": "physics.gen-ph, quant-ph",
                }
                for index in range(1, 502)
            ]
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", return_value=None
            ):
                token = backend._report_token(report, root)
                for version in ("v1", "v2"):
                    with self.subTest(version=version):
                        report.write_text(render_trend_report_html({"papers": papers}, version), encoding="utf-8")
                        rows = backend.report_papers(token)
                        self.assertEqual(len(rows), len(papers))
                        self.assertEqual(rows[-1]["card_index"], 500)
                        self.assertEqual(rows[-1]["source"], "arxiv")
                        self.assertEqual(rows[-1]["paper_id"], "2609.00501v1")
                        self.assertEqual(rows[-1]["authors"], ["Ada", "Lin"])
                        self.assertEqual(rows[-1]["categories"], ["physics.gen-ph", "quant-ph"])

    def test_report_papers_use_unambiguous_source_identities_from_the_sibling_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "reports"
            supplement = root / "other_reports" / "supplement"
            report = supplement / "html" / "prl" / "Supplement_Report_2026-09-01_12-00-00.html"
            manifest = supplement / "manifest" / "prl" / report.with_suffix(".json").name
            report.parent.mkdir(parents=True)
            manifest.parent.mkdir(parents=True)
            cards = [
                {"index": 1, "title": "Shared title", "url": "https://journal.example.test/one", "passed": True},
                {"index": 2, "title": "Shared title", "url": "https://arxiv.org/abs/2609.00002v1", "passed": True},
                {"index": 3, "title": "Unlinked paper", "passed": True},
                {"index": 4, "title": "Ambiguous title", "passed": True},
            ]
            report.write_text(render_daily_report_html({"cards": cards}, "v2"), encoding="utf-8")
            store = MagicMock()
            store.get_preference_map.return_value = {("prl", "https://doi.org/10.1234/journal.one"): "like"}
            with patch.object(backend, "configured_reports_dir", return_value=root), patch.object(
                backend, "open_store", return_value=store
            ):
                token = backend._report_token(report, root)
                publisher_card, arxiv_card = backend.report_papers(token)
                self.assertIn("card_token", publisher_card)
                self.assertEqual(arxiv_card["paper_id"], "2609.00002v1")
                manifest.write_text(json.dumps({
                    "report": {"source": "prl"},
                    "papers": [
                        {"title": "Ambiguous title", "paper_id": "openalex:W453"},
                        {"title": "Shared title", "url": cards[1]["url"], "paper_id": "https://doi.org/10.1234/journal.two"},
                        {"title": "Ambiguous title", "paper_id": "openalex:W454"},
                        {"title": "Unlinked paper", "paper_id": "openalex:W452"},
                        {"title": "Shared title", "url": "http://journal.example.test/one", "paper_id": "https://doi.org/10.1234/journal.one"},
                    ],
                }), encoding="utf-8")

                rows = backend.report_papers(token)
                self.assertEqual([row["card_index"] for row in rows], [0, 1, 2])
                self.assertEqual([row["paper_id"] for row in rows], [
                    "https://doi.org/10.1234/journal.one", "https://doi.org/10.1234/journal.two", "openalex:W452",
                ])
                self.assertEqual([row["preference"] for row in rows], ["like", "none", "none"])

    def test_migrate_legacy_supplements_moves_artifacts_and_rewrites_sqlite_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            root = data_dir / "reports"
            old_html = (
                root
                / "daily_research"
                / "html"
                / "arxiv"
                / "ARXIV_Report_2026-09-01_13-14-15_123456.html"
            )
            old_markdown = (
                root
                / "daily_research"
                / "markdown"
                / "arxiv"
                / "ARXIV_Report_2026-09-01_13-14-15_123456.md"
            )
            old_html.parent.mkdir(parents=True)
            old_markdown.parent.mkdir(parents=True)
            old_html.write_text(
                "<html><title>arXiv Report Supplement Report</title><h1>arXiv 补充报告 (Supplement Report)</h1></html>",
                encoding="utf-8",
            )
            old_markdown.write_text("# arXiv · 补充报告\n", encoding="utf-8")

            store = DailyResearchStore(data_dir / "daily_research" / "daily_research.db")
            run_id = store.start_run(1, run_kind="supplement")
            old_html_reference = "/app/data/reports/daily_research/html/arxiv/ARXIV_Report_2026-09-01_13-14-15_123456.html"
            old_markdown_reference = "/app/data/reports/daily_research/markdown/arxiv/ARXIV_Report_2026-09-01_13-14-15_123456.md"
            store.complete_run(
                run_id,
                {"arxiv_html": old_html_reference, "arxiv": old_markdown_reference},
            )
            with store._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO paper_deliveries(
                        run_id, source, paper_id, canonical_id, version,
                        report_path, delivered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        "arxiv",
                        "2609.00001v1",
                        "2609.00001",
                        1,
                        old_html_reference,
                        "2026-09-01T13:14:15",
                    ),
                )

            with patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "configured_reports_dir", return_value=root
            ), patch.object(backend, "configured_data_dir", return_value=data_dir), patch.object(
                backend, "open_store", return_value=store
            ):
                result = backend.migrate_supplement_reports()

                repeated = backend.migrate_supplement_reports()

            new_html = (
                root
                / "other_reports"
                / "supplement"
                / "html"
                / "arxiv"
                / "Supplement_Report_2026-09-01_13-14-15_123456.html"
            )
            new_markdown = (
                root
                / "other_reports"
                / "supplement"
                / "markdown"
                / "arxiv"
                / "Supplement_Report_2026-09-01_13-14-15_123456.md"
            )
            expected_html_reference = "/app/data/reports/other_reports/supplement/html/arxiv/Supplement_Report_2026-09-01_13-14-15_123456.html"
            expected_markdown_reference = "/app/data/reports/other_reports/supplement/markdown/arxiv/Supplement_Report_2026-09-01_13-14-15_123456.md"

            self.assertEqual(
                result,
                {
                    "ok": True,
                    "html_moved": 1,
                    "markdown_moved": 1,
                    "database_runs": 1,
                    "database_deliveries": 1,
                },
            )
            self.assertEqual(
                repeated,
                {
                    "ok": True,
                    "html_moved": 0,
                    "markdown_moved": 0,
                    "database_runs": 0,
                    "database_deliveries": 0,
                },
            )
            self.assertFalse(old_html.exists())
            self.assertFalse(old_markdown.exists())
            self.assertTrue(new_html.is_file())
            self.assertTrue(new_markdown.is_file())
            self.assertEqual(
                store.report_paths_for_paper("arxiv", "2609.00001v1"),
                [expected_html_reference, expected_markdown_reference],
            )
            with store._connect() as conn:
                persisted = json.loads(
                    conn.execute(
                        "SELECT report_paths_json FROM daily_runs WHERE run_id = ?", (run_id,)
                    ).fetchone()["report_paths_json"]
                )
            self.assertEqual(persisted["arxiv_html"], expected_html_reference)
            self.assertEqual(persisted["arxiv"], expected_markdown_reference)

    def test_migrate_legacy_supplements_rejects_an_active_worker_before_moving_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            root = data_dir / "reports"
            old_html = root / "daily_research" / "html" / "arxiv" / "ARXIV_Report_2026-09-01_13-14-15.html"
            old_html.parent.mkdir(parents=True)
            old_html.write_text(
                "<html><title>arXiv Report Supplement Report</title></html>",
                encoding="utf-8",
            )

            with patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "configured_reports_dir", return_value=root
            ), patch.object(backend, "configured_data_dir", return_value=data_dir), patch.object(
                backend,
                "database_restore_activity_gate",
                side_effect=backend.DatabaseRestoreBusyError("busy"),
            ):
                with self.assertRaisesRegex(backend.ModernWebUIError, "运行中的任务"):
                    backend.migrate_supplement_reports()

            self.assertTrue(old_html.is_file())

    def test_report_rows_use_streamlit_friendly_labels_and_disambiguate_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "daily_research" / "html" / "arxiv" / "arxiv_Report_2026-08-02_10-11-12_123.html"
            second = root / "daily_research" / "html" / "arxiv" / "arxiv_Report_2026-08-02_10-11-12_456.html"
            first.parent.mkdir(parents=True)
            first.write_text("<html></html>", encoding="utf-8")
            second.write_text("<html></html>", encoding="utf-8")
            with patch.object(backend, "_report_source_labels", return_value={"arxiv": "arXiv"}):
                rows = [
                    backend._report_row(first, root, "daily", "arxiv"),
                    backend._report_row(second, root, "daily", "arxiv"),
                ]
            backend._disambiguate_report_labels(rows)

        self.assertEqual(rows[0]["source_label"], "arXiv")
        self.assertEqual(rows[0]["label"], "2026-08-02  10:11:12.123")
        self.assertEqual(rows[1]["label"], "2026-08-02  10:11:12.456")

    def test_report_preference_can_initialise_the_shared_store(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "daily_research.db"
            with patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "configured_data_dir", return_value=database.parent
            ), patch.object(backend, "configured_db_path", return_value=database):
                result = backend.set_preference(
                    {
                        "source": "arxiv",
                        "paper_id": "2608.00001",
                        "title": "A saved report paper",
                        "preference": "like",
                    }
                )
                store = backend.open_store()

            self.assertTrue(database.is_file())
            self.assertEqual(result, {"ok": True, "preference": "like"})
            self.assertEqual(
                store.get_paper_preference("arxiv", "2608.00001")["preference"],
                "like",
            )

    def test_trend_prompt_templates_round_trip_with_bounded_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "trend_prompt_templates.json"
            with patch.object(backend, "TREND_PROMPT_TEMPLATES_PATH", path):
                rows = backend.save_trend_prompt_template("量子计算", "关注实验进展")
                custom = next(item for item in rows if item["name"] == "量子计算")
                self.assertEqual(custom, {
                    "name": "量子计算",
                    "text": "关注实验进展",
                    "builtin": False,
                    "overridden": False,
                    "default": False,
                })
                default_template = next(item for item in rows if item["default"])
                self.assertEqual(default_template["name"], backend.DEFAULT_TREND_PROMPT_TEMPLATE_NAME)
                self.assertTrue(default_template["builtin"])
                self.assertEqual(len([item for item in rows if item["builtin"]]), 4)
                after_delete = backend.delete_trend_prompt_template("量子计算")
                self.assertFalse(any(item["name"] == "量子计算" for item in after_delete))

                builtin_name = next(iter(backend.BUILTIN_TREND_PROMPT_TEMPLATES))
                edited = backend.save_trend_prompt_template(builtin_name, "本机自定义内容")
                overridden = next(item for item in edited if item["name"] == builtin_name)
                self.assertTrue(overridden["builtin"])
                self.assertTrue(overridden["overridden"])
                self.assertEqual(overridden["text"], "本机自定义内容")
                restored = backend.delete_trend_prompt_template(builtin_name)
                default = next(item for item in restored if item["name"] == builtin_name)
                self.assertFalse(default["overridden"])
                self.assertEqual(default["text"], backend.BUILTIN_TREND_PROMPT_TEMPLATES[builtin_name])
                with self.assertRaisesRegex(backend.ModernWebUIError, "名称不能为空"):
                    backend.save_trend_prompt_template("", "内容")

    def test_trend_template_cards_can_rename_and_reject_duplicate_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "templates.json"
            with patch.object(backend, "TREND_PROMPT_TEMPLATES_PATH", path):
                backend.save_trend_prompt_template("Template A", "Original A", previous_name="")
                backend.save_trend_prompt_template("Template B", "Original B", previous_name="")
                with self.assertRaisesRegex(backend.ModernWebUIError, "名称已存在"):
                    backend.save_trend_prompt_template("Template A", "Duplicate", previous_name="")
                with self.assertRaisesRegex(backend.ModernWebUIError, "名称已存在"):
                    backend.save_trend_prompt_template("Template B", "Duplicate", previous_name="Template A")
                rows = backend.save_trend_prompt_template("Template C", "Updated", previous_name="Template A")
                self.assertEqual(
                    {row["name"]: row["text"] for row in rows if not row["builtin"]},
                    {"Template B": "Original B", "Template C": "Updated"},
                )
                default_name = backend.DEFAULT_TREND_PROMPT_TEMPLATE_NAME
                with self.assertRaisesRegex(backend.ModernWebUIError, "名称固定"):
                    backend.save_trend_prompt_template("New name", "Changed", previous_name=default_name)
                with self.assertRaisesRegex(backend.ModernWebUIError, "未找到"):
                    backend.save_trend_prompt_template("Template D", "Stale", previous_name="Template A")

    def test_webdav_client_uses_current_saved_panel_values(self) -> None:
        settings = {
            "webdav_enabled": True,
            "webdav_remote_path": "/research/",
            "proxy_enabled": True,
            "proxy_webdav": True,
            "proxy_url": "http://proxy.example:7890",
        }
        env = {
            "WEBDAV_URL": "https://dav.example.test/root/",
            "WEBDAV_USERNAME": "operator",
            "WEBDAV_PASSWORD": "saved-password",
        }
        client = MagicMock()
        with patch.object(backend, "WebDAVSync", return_value=client) as construct:
            result = backend._configured_webdav_client(settings, env)

        self.assertIs(result, client)
        construct.assert_called_once_with(
            url=env["WEBDAV_URL"],
            username=env["WEBDAV_USERNAME"],
            password=env["WEBDAV_PASSWORD"],
            remote_path="/research/",
            proxy_url="http://proxy.example:7890",
        )

    def test_manual_webdav_sync_uses_saved_scope(self) -> None:
        client = MagicMock()
        client.sync_all.return_value = {"success": 2, "total": 2}
        settings = {
            "webdav_enabled": True,
            "webdav_sync_configs": False,
            "webdav_sync_history": True,
            "webdav_sync_keywords": False,
            "webdav_sync_reports": True,
        }
        with patch.object(backend, "flat_config", return_value=settings), patch.object(
            backend, "_configured_webdav_client", return_value=client
        ):
            result = backend.webdav_operation("upload")

        self.assertTrue(result["ok"])
        client.sync_all.assert_called_once_with(
            direction="upload",
            include_reports=True,
            include_configs=False,
            include_history=True,
            include_keywords=False,
        )

    def test_manual_webdav_download_invalidates_caches_even_after_partial_failure(self) -> None:
        client = MagicMock()
        settings = {"webdav_enabled": True}
        with patch.object(backend, "flat_config", return_value=settings), patch.object(
            backend, "_configured_webdav_client", return_value=client
        ), patch.object(backend, "_invalidate_runtime_caches") as invalidate:
            client.sync_all.return_value = {"success": 1, "total": 1}
            result = backend.webdav_operation("download")
            self.assertTrue(result["ok"])
            invalidate.assert_called_once_with()

            invalidate.reset_mock()
            client.sync_all.side_effect = RuntimeError("partial download failed")
            with self.assertRaisesRegex(backend.ModernWebUIError, "partial download failed"):
                backend.webdav_operation("download")
            invalidate.assert_called_once_with()

    def test_manual_webdav_preserves_the_transfer_result_status(self) -> None:
        client = MagicMock()
        with patch.object(backend, "flat_config", return_value={"webdav_enabled": True}), patch.object(
            backend, "_configured_webdav_client", return_value=client
        ), patch.object(backend, "_invalidate_runtime_caches"):
            client.sync_all.return_value = {"success": 0, "total": 1}
            self.assertFalse(backend.webdav_operation("upload")["ok"])

            result = {"ok": True, "success": 0, "total": 1, "details": {"data/reports/": {"status": "missing"}}}
            client.sync_all.return_value = result
            self.assertEqual(backend.webdav_operation("download"), {"ok": True, "result": result})

            result = {"ok": False, "success": 0, "total": 1, "details": {"data/reports/": {"status": "failed"}}}
            client.sync_all.return_value = result
            self.assertEqual(backend.webdav_operation("download"), {"ok": False, "result": result})

    def test_manual_webdav_sync_uses_unsaved_form_values_without_persisting(self) -> None:
        client = MagicMock()
        client.sync_all.return_value = {"success": 1, "total": 1}
        saved_settings = {
            "webdav_enabled": True,
            "webdav_remote_path": "/saved/",
            "webdav_sync_configs": True,
            "webdav_sync_history": True,
            "webdav_sync_keywords": True,
            "webdav_sync_reports": False,
        }
        saved_env = {
            "WEBDAV_URL": "https://saved.example.test/dav/",
            "WEBDAV_USERNAME": "saved-user",
            "WEBDAV_PASSWORD": "saved-password",
        }
        overrides = {
            "webdav_enabled": True,
            "webdav_remote_path": "/candidate/",
            "webdav_sync_configs": False,
            "webdav_sync_history": False,
            "webdav_sync_keywords": True,
            "webdav_sync_reports": True,
        }
        env_overrides = {
            "WEBDAV_URL": "https://candidate.example.test/dav/",
            "WEBDAV_USERNAME": "candidate-user",
            "WEBDAV_PASSWORD": "candidate-password",
        }
        with patch.object(backend, "flat_config", return_value=saved_settings), patch.object(
            backend, "read_env", return_value=saved_env
        ), patch.object(backend, "_configured_webdav_client", return_value=client) as build_client:
            result = backend.webdav_operation("upload", overrides, env_overrides)

        self.assertTrue(result["ok"])
        settings, env = build_client.call_args.args[:2]
        self.assertEqual(settings["webdav_remote_path"], "/candidate/")
        self.assertEqual(env["WEBDAV_URL"], "https://candidate.example.test/dav/")
        self.assertEqual(saved_settings["webdav_remote_path"], "/saved/")
        self.assertEqual(saved_env["WEBDAV_URL"], "https://saved.example.test/dav/")
        client.sync_all.assert_called_once_with(
            direction="upload",
            include_reports=True,
            include_configs=False,
            include_history=False,
            include_keywords=True,
        )

    def test_manual_backup_keeps_local_snapshot_and_mirrors_when_configured(self) -> None:
        settings = {
            "webdav_enabled": True,
            "backup_local_retention_days": 31,
            "backup_local_same_day_max_count": 4,
        }
        webdav_client = MagicMock()
        with patch.object(backend, "flat_config", return_value=settings), patch.object(
            backend, "configured_data_dir", return_value=Path("/data")
        ), patch.object(backend, "configured_db_path", return_value=Path("/data/db.sqlite")), patch.object(
            backend, "_configured_webdav_client", return_value=webdav_client
        ), patch.object(backend, "create_backup", return_value={"created": True, "name": "snapshot.db.gz"}) as create:
            result = backend.create_local_backup()

        self.assertTrue(result["created"])
        create.assert_called_once_with(
            Path("/data"),
            database=Path("/data/db.sqlite"),
            retention_days=31,
            same_day_max_count=4,
            webdav_sync=webdav_client,
        )

    def test_manual_backup_uses_unsaved_retention_and_webdav_values(self) -> None:
        settings = {
            "webdav_enabled": True,
            "backup_local_retention_days": 7,
            "backup_local_same_day_max_count": 0,
        }
        client = MagicMock()
        with patch.object(backend, "flat_config", return_value=settings), patch.object(
            backend, "read_env", return_value={"WEBDAV_URL": "https://saved.example/", "WEBDAV_USERNAME": "saved"}
        ), patch.object(backend, "configured_data_dir", return_value=Path("/data")), patch.object(
            backend, "configured_db_path", return_value=Path("/data/db.sqlite")
        ), patch.object(backend, "_configured_webdav_client", return_value=client) as build_client, patch.object(
            backend, "create_backup", return_value={"created": True, "name": "candidate.db.gz"}
        ) as create:
            result = backend.create_local_backup(
                {
                    "webdav_enabled": True,
                    "backup_local_retention_days": 31,
                    "backup_local_same_day_max_count": 4,
                },
                {
                    "WEBDAV_URL": "https://candidate.example/",
                    "WEBDAV_USERNAME": "candidate",
                    "WEBDAV_PASSWORD": "candidate-password",
                },
            )

        self.assertTrue(result["created"])
        settings_arg, env_arg = build_client.call_args.args[:2]
        self.assertEqual(settings_arg["backup_local_retention_days"], 31)
        self.assertEqual(env_arg["WEBDAV_USERNAME"], "candidate")
        create.assert_called_once_with(
            Path("/data"),
            database=Path("/data/db.sqlite"),
            retention_days=31,
            same_day_max_count=4,
            webdav_sync=client,
        )

    def test_restore_backup_refuses_an_active_worker_database_gate(self) -> None:
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "configured_data_dir", return_value=Path("/data")
        ), patch.object(
            backend, "configured_db_path", return_value=Path("/data/daily_research.db")
        ), patch.object(
            backend,
            "restore_backup_archive",
            side_effect=backend.DatabaseRestoreBusyError("busy"),
        ):
            with self.assertRaisesRegex(backend.ModernWebUIError, "运行中的任务"):
                backend.restore_database_backup(b"SQLite format 3\\x00fixture", "backup.db")

    def test_preference_writes_refuse_database_restore_and_retry_during_shared_activity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "custom-data"
            database = root / "ledger" / "history.db"
            settings = {
                "data_dir": "custom-data",
                "daily_research_db_path": "ledger/history.db",
            }
            payload = {"source": "arxiv", "paper_id": "marked", "preference": "dislike"}
            store = DailyResearchStore(database)
            with store._connect() as connection:
                connection.execute(
                    "INSERT INTO daily_papers (source, paper_id, paper_json, score_json, "
                    "first_seen_at, last_seen_at, run_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        "arxiv", "qualified", '{"title": "Qualified"}', '{"is_qualified": true}',
                        "2026-01-01", "2026-01-01", "fixture-run",
                    ),
                )

            with patch.object(config_io, "PROJECT_ROOT", root), patch.object(
                backend, "flat_config", return_value=settings
            ):
                with backend.database_restore_activity_gate(exclusive=True, data_dir=data_dir), patch.object(
                    backend, "open_store", wraps=backend.open_store
                ) as open_store:
                    with self.assertRaisesRegex(backend.ModernWebUIError, "数据库正在恢复或维护，请稍后重试"):
                        backend.set_preference(payload)
                    with self.assertRaisesRegex(backend.ModernWebUIError, "数据库正在恢复或维护，请稍后重试"):
                        backend.collect_qualified_favorites()
                    open_store.assert_not_called()

                self.assertIsNone(store.get_paper_preference("arxiv", "marked"))
                self.assertIsNone(store.get_paper_preference("arxiv", "qualified"))
                with backend.database_restore_activity_gate(data_dir=data_dir):
                    self.assertEqual(backend.set_preference(payload), {"ok": True, "preference": "dislike"})
                    self.assertEqual(backend.collect_qualified_favorites()["added"], 1)

            self.assertEqual(store.get_paper_preference("arxiv", "marked")["preference"], "dislike")
            self.assertEqual(store.get_paper_preference("arxiv", "qualified")["preference"], "like")

    def test_source_connection_tests_trim_api_keys_and_reuse_saved_keys_for_blank_input(self) -> None:
        for kind, key_name in (
            ("mineru", "MINERU_API_KEY"),
            ("openalex", "OPENALEX_API_KEY"),
            ("semantic_scholar", "SEMANTIC_SCHOLAR_API_KEY"),
        ):
            for submitted, expected in (
                (" \t\r\nfixture internal token\r\n\u3000", "fixture internal token"),
                (" \t\r\n\u3000", "fixture saved token"),
            ):
                with self.subTest(kind=kind, submitted=submitted), patch.object(
                    backend, "read_env", return_value={key_name: " \tfixture saved token\t "}
                ), patch.object(backend, f"validate_{kind}_connection", return_value=(True, "OK")) as validate:
                    result = backend.connection_test(kind, {"api_key": submitted})
                self.assertTrue(result["ok"])
                validate.assert_called_once_with(expected)

    def test_zotero_connection_test_trims_api_key_and_reuses_saved_key_for_blank_input(self) -> None:
        for submitted, expected in (
            (" \t\r\nfixture internal token\r\n\u3000", "fixture internal token"),
            (" \t\r\n\u3000", "fixture saved token"),
        ):
            with self.subTest(submitted=submitted), patch.object(
                backend, "read_env", return_value={"ZOTERO_API_KEY": " \tfixture saved token\t "}
            ), patch.object(backend, "flat_config", return_value={}), patch.object(
                backend, "ZoteroClient"
            ) as client:
                result = backend.connection_test("zotero", {"api_key": submitted})
            self.assertTrue(result["ok"])
            client.assert_called_once_with(expected, proxy_url="")

    def test_smtp_connection_test_keeps_tls_enabled_for_a_blank_optional_value(self) -> None:
        with patch.object(backend, "read_env", return_value={}), patch.object(
            backend, "validate_smtp_connection", return_value=(True, "连接正常")
        ) as validate:
            result = backend.connection_test(
                "smtp",
                {
                    "host": "smtp.example.test",
                    "port": "587",
                    "user": "operator",
                    "password": " \tfixture password\t ",
                    "use_tls": "",
                },
            )

        self.assertTrue(result["ok"])
        self.assertEqual(validate.call_args.args[3], " \tfixture password\t ")
        self.assertTrue(validate.call_args.args[-1])

    def test_diagnostics_preserve_source_receipt_fields_for_the_ui(self) -> None:
        store = MagicMock()
        store.get_source_health_for_days.return_value = {
            "arxiv": {
                "last_status": "failed",
                "last_scan_at": "2026-08-29T10:00:00",
                "last_task_kind": "history_omission_scan",
                "scans_in_window": 4,
                "succeeded_in_window": 3,
                "success_rate": 0.75,
                "last_new_candidates": 8,
                "last_error": "temporary request failure",
                "last_error_at": "2026-08-29T09:59:00",
            }
        }
        store.get_llm_health_by_model.return_value = []
        store.get_recent_operational_runs.return_value = []
        with patch.object(backend, "open_store", return_value=store), patch.object(
            backend, "flat_config", return_value={"extra_source_definitions": []}
        ):
            payload = backend.diagnostics(7)

        row = payload["sources"][0]
        self.assertEqual(row["last_event_at"], "2026-08-29T10:00:00")
        self.assertEqual(row["last_task_kind"], "history_omission_scan")
        self.assertEqual(row["events"], 4)
        self.assertEqual(row["succeeded"], 3)
        self.assertEqual(row["last_new_candidates"], 8)

    def test_favorites_summary_returns_offset_total_and_stable_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = DailyResearchStore(Path(directory) / "state.db")
            with store._connect() as conn:
                # Batch marks often share one timestamp, so page order must also
                # be fixed by the identity columns.
                stamp = "2026-01-01T00:00:00"
                for index in range(60):
                    conn.execute(
                        "INSERT INTO paper_preferences(source, paper_id, preference, title, "
                        "authors_json, categories_json, created_at, updated_at) "
                        "VALUES ('arxiv', ?, 'like', ?, '[]', '[]', ?, ?)",
                        (f"{index:02d}", f"Favorite {index:02d}", stamp, stamp),
                    )

            with patch.object(backend, "open_store", return_value=store):
                first = backend.preferences_summary()
                sheets = [
                    backend.preferences_summary(liked_offset=offset, liked_limit=25)
                    for offset in (0, 25, 50)
                ]
                beyond = backend.preferences_summary(liked_offset=60, liked_limit=25)

            self.assertEqual(first["liked_total"], 60)
            self.assertEqual(first["liked_offset"], 0)
            self.assertEqual(len(first["liked"]), 50)
            self.assertEqual(beyond["liked"], [])
            self.assertEqual((beyond["liked_offset"], beyond["liked_limit"], beyond["liked_total"]), (60, 25, 60))
            pages = [sheet["liked"] for sheet in sheets]
            seen = [(row["source"], row["paper_id"]) for page in pages for row in page]
            self.assertEqual(len(seen), 60)
            self.assertEqual(len(set(seen)), 60, "Tied timestamps must not repeat or skip rows between pages")
            self.assertEqual(pages[0][0]["title"], "Favorite 59")
            self.assertEqual(pages[-1][-1]["title"], "Favorite 00")

    def test_log_list_keeps_the_newest_regular_files_and_reopens_nested_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "archive.log"
            nested.mkdir()
            timestamp = 1_786_959_000
            for i in range(502):
                path = root / f"daily_{i}.log"
                path.touch()
                os.utime(path, (timestamp + i, timestamp + i))
            (root / "ignored.txt").touch()
            latest = nested / "system.log"
            latest.write_text("test line\n", encoding="utf-8")
            os.utime(latest, (timestamp + 502, timestamp + 502))

            with patch.object(backend, "LOGS_DIR", root):
                logs = backend.list_logs()
                self.assertEqual(len(logs), 500)
                self.assertEqual(logs[-1]["name"], "daily_3.log")
                self.assertEqual(logs[0]["name"], "archive.log/system.log")
                self.assertEqual(logs[0]["category"], "system")
                self.assertEqual(logs[0]["size_bytes"], latest.stat().st_size)
                self.assertEqual(backend.read_log(logs[0]["id"])["content"], "test line")
                last_page = backend.list_logs_page(offset=500, limit=100, refresh=True)
                self.assertEqual(last_page["total"], 503)
                self.assertEqual(len(last_page["items"]), 3)
                self.assertEqual(last_page["items"][-1]["name"], "daily_0.log")
                entire_archive = backend.list_logs_page(limit=None)
                self.assertEqual(len(entire_archive["items"]), 503)
                self.assertEqual(entire_archive["items"][-1]["name"], "daily_0.log")

    def test_history_status_exposes_progress_timing_and_retry_metadata(self) -> None:
        store = MagicMock()
        store.get_app_state.return_value = ""
        store.active_run_progress.return_value = {
            "run_kind": "history_data_repair",
            "phase": "history_repair",
            "detail": "正在补全 TL;DR",
            "current": 2,
            "total": 5,
        }
        records = [
            {
                "request_id": "running",
                "mode": "history_data_repair",
                "state": "running",
                "created_at": "2026-08-29T00:00:00+00:00",
                "started_at": "2026-08-29T00:01:00+00:00",
                "updated_at": "2026-08-29T00:02:00+00:00",
                "issue": "",
                "args": {},
            },
            {
                "request_id": "failed",
                "mode": "legacy_import",
                "state": "failed",
                "created_at": "2026-08-28T00:00:00+00:00",
                "started_at": "2026-08-28T00:01:00+00:00",
                "updated_at": "2026-08-28T00:02:00+00:00",
                "issue": "读取报告失败",
                "args": {"full_repair": True},
            },
        ]
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[{"name": "history_data_repair.lock", "pid": 42}]
        ), patch.object(
            backend, "open_store", return_value=store
        ), patch.object(backend, "task_records", return_value=records), patch.object(
            backend, "run_status", return_value={"is_active": True}
        ):
            payload = backend.history_status()

        running = next(item for item in payload["tasks"] if item["request_id"] == "running")
        failed = next(item for item in payload["tasks"] if item["request_id"] == "failed")
        self.assertEqual(running["label"], "历史数据补全")
        self.assertIn("补全历史数据", running["progress"])
        self.assertIn("正在补全 TL;DR", running["progress"])
        self.assertIn("2/5", running["progress"])
        self.assertEqual(running["progress_counts"], {"current": 2, "total": 5})
        self.assertEqual(running["started_at"], "2026-08-29T00:01:00+00:00")
        self.assertTrue(failed["retryable"])
        self.assertNotIn("progress_counts", failed)
        self.assertEqual(failed["completed_at"], "2026-08-28T00:02:00+00:00")

    def test_history_status_attaches_counts_only_to_the_matching_running_step(self) -> None:
        store = MagicMock()
        store.get_app_state.return_value = ""
        step_keys = ["legacy_import", "history_data_repair", "history_html_template_convert"]
        record = {
            "request_id": "maintenance",
            "mode": "history_maintenance",
            "state": "running",
            "issue": "",
            "args": {"steps": step_keys},
        }
        store.history_maintenance_progress.return_value = {
            "maintenance": {
                "steps": {"legacy_import": {"state": "succeeded"}, "history_data_repair": {"state": "running"}},
            },
        }
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[{"name": "history_maintenance.lock", "pid": 42}]
        ), patch.object(
            backend, "open_store", return_value=store
        ), patch.object(backend, "task_records", return_value=[record]), patch.object(
            backend, "run_status", return_value={"is_active": True}
        ), patch.object(
            backend, "_HISTORY_STATUS_CACHE_TTL_SECONDS", 0
        ):
            for run_kind, current, total, expected in (
                ("history_data_repair", 0, 5, {"current": 0, "total": 5}),
                ("history_data_repair", 2, 5, {"current": 2, "total": 5}),
                ("history_data_repair", 2, 0, None),
                ("history_html_template_convert", 2, 5, None),
            ):
                with self.subTest(run_kind=run_kind, current=current, total=total):
                    store.active_run_progress.return_value = {
                        "run_kind": run_kind, "phase": "history_repair", "current": current, "total": total,
                    }
                    row, = backend.history_status()["tasks"]
                    self.assertNotIn("progress_counts", row)
                    self.assertEqual(
                        [step.get("progress_counts") for step in row["steps"]], [None, expected, None]
                    )
                    expected_phase = "补全历史数据" if run_kind == "history_data_repair" else None
                    self.assertEqual(row["steps"][1].get("progress_phase"), expected_phase)
                    self.assertEqual([step["state"] for step in row["steps"]], ["succeeded", "running", "pending"])
            record["state"] = "interrupted"
            row, = backend.history_status()["tasks"]
            self.assertEqual([step["state"] for step in row["steps"]], ["succeeded", "interrupted", "pending"])
            self.assertNotIn("progress_counts", row["steps"][1])

    def test_history_status_hides_a_failure_replaced_by_its_retry(self) -> None:
        records = [
            {
                "request_id": "failed",
                "mode": "legacy_import",
                "state": "failed",
                "created_at": "2026-08-28T00:00:00+00:00",
                "updated_at": "2026-08-28T00:02:00+00:00",
                "issue": "读取报告失败",
                "args": {"full_repair": True},
                "retry_of": "",
            },
            {
                "request_id": "retry",
                "mode": "legacy_import",
                "state": "succeeded",
                "created_at": "2026-08-29T00:00:00+00:00",
                "updated_at": "2026-08-29T00:02:00+00:00",
                "issue": "",
                "args": {"full_repair": True},
                "retry_of": "failed",
            },
        ]
        store = MagicMock()
        store.get_app_state.return_value = ""
        store.active_run_progress.return_value = None
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "open_store", return_value=store
        ), patch.object(backend, "task_records", return_value=records), patch.object(
            backend, "run_status", return_value={"is_active": False}
        ):
            payload = backend.history_status()

        self.assertEqual(payload["tasks"], [])
        self.assertIn("last_url_repair", payload)

    def test_history_status_explains_a_time_window_queue(self) -> None:
        records = [
            {
                "request_id": "queued",
                "mode": "history_omission_scan",
                "state": "queued",
                "created_at": "2026-08-31T00:00:00+00:00",
                "updated_at": "",
                "issue": "",
                "args": {},
            }
        ]
        store = MagicMock()
        store.get_app_state.return_value = ""
        store.active_run_progress.return_value = None
        flat = {
            "history_maintenance_run_mode": "time_window",
            "history_maintenance_time_window_start": "00:00",
            "history_maintenance_time_window_end": "06:00",
        }
        with patch.object(backend, "flat_config", return_value=flat), patch.object(
            backend, "open_store", return_value=store
        ), patch.object(backend, "task_records", return_value=records), patch.object(
            backend, "run_status", return_value={"is_active": False}
        ):
            payload = backend.history_status()

        self.assertEqual(payload["schedule"]["run_mode"], "time_window")
        self.assertEqual(
            payload["tasks"][0]["progress"], "等待 00:00–06:00 时段及后端空闲"
        )

    def test_daily_status_hides_history_locks_but_keeps_launch_guard(self) -> None:
        history_lock = {"name": "legacy_import.lock", "pid": 42}
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[history_lock]
        ), patch.object(backend, "task_records", return_value=[]), patch.object(
            backend, "open_store", return_value=None
        ):
            status = backend.run_status("daily")

        self.assertEqual(status["active_locks"], [])
        self.assertFalse(status["can_start"])

    def test_daily_status_shows_other_operational_work_that_blocks_launch(self) -> None:
        backfill_lock = {"name": "backfill_run.lock", "pid": 42}
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[backfill_lock]
        ), patch.object(backend, "task_records", return_value=[]), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            status = backend.run_status("daily")

        self.assertTrue(status["is_active"])
        self.assertFalse(status["can_start"])
        self.assertEqual(status["task"]["label"], "过去日报")
        self.assertEqual(status["active_locks"], [backfill_lock])
        self.assertEqual(status["relevant_locks"], [])

    def test_past_daily_preserves_the_deferred_source_status(self) -> None:
        record = {"request_id": "cooling", "mode": "backfill_run", "state": "deferred",
                  "created_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-01T00:01:00+00:00",
                  "issue": "数据来源冷却中", "args": {}}
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[]
        ), patch.object(backend, "task_records", return_value=[record]), patch.object(
            backend, "open_store", return_value=None
        ):
            status = backend.run_status("past")
        self.assertFalse(status["is_active"])
        self.assertTrue(status["can_start"])
        self.assertEqual(status["task"]["state"], "deferred")
        self.assertEqual(status["task"]["label"], "来源冷却中")

    def test_past_daily_can_queue_behind_an_active_worker(self) -> None:
        daily_lock = {"name": "daily_research.lock", "pid": 42}
        running_daily = {
            "request_id": "daily-running",
            "mode": "daily_research",
            "state": "running",
            "created_at": "2026-08-29T00:00:00+00:00",
            "started_at": "2026-08-29T00:00:01+00:00",
            "updated_at": "2026-08-29T00:00:02+00:00",
            "issue": "",
            "args": {},
        }
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[daily_lock]
        ), patch.object(backend, "task_records", return_value=[running_daily]), patch.object(
            backend, "open_store", return_value=None
        ):
            status = backend.run_status("past")

        self.assertTrue(status["can_start"])

    def test_trend_can_queue_behind_an_active_daily_worker(self) -> None:
        """Trend has no daily-workflow gate, matching the Streamlit launcher."""
        daily_lock = {"name": "daily_research.lock", "pid": 42}
        running_daily = {
            "request_id": "daily-running",
            "mode": "daily_research",
            "state": "running",
            "created_at": "2026-08-29T00:00:00+00:00",
            "started_at": "2026-08-29T00:00:01+00:00",
            "updated_at": "2026-08-29T00:00:02+00:00",
            "issue": "",
            "args": {},
        }
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[daily_lock]
        ), patch.object(
            backend,
            "task_records",
            side_effect=lambda modes, **_kwargs: [running_daily]
            if "daily_research" in modes
            else [],
        ), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            status = backend.run_status("trend")

        self.assertTrue(status["can_start"])
        self.assertFalse(status["is_active"])

    def test_daily_status_uses_the_active_backfill_progress(self) -> None:
        store = MagicMock()
        store.active_run_progress.return_value = {
            "run_kind": "backfill",
            "phase": "analyze",
            "current": 2,
            "total": 5,
        }
        store.count_pending_papers.return_value = {"total": 0, "failed_retry": 0}
        store.backfill_queue_summary.return_value = {}
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[{"name": "backfill_run.lock", "pid": 42}]
        ), patch.object(backend, "task_records", return_value=[]), patch.object(
            backend, "open_store", return_value=store
        ), patch.object(backend, "_live_log_tail", return_value=None):
            status = backend.run_status("daily")

        self.assertTrue(status["is_active"])
        self.assertEqual(status["task"]["label"], "过去日报")
        self.assertEqual(status["task"]["current"], 2)

    def test_run_status_filters_abandoned_progress_by_actual_lock_acquisition(self) -> None:
        from utils import run_lock

        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            lock_dir = data_dir / "run"
            lock_dir.mkdir()
            db_path = data_dir / "daily.db"
            store = DailyResearchStore(db_path)
            with (
                patch.object(run_lock, "_lock_dir", return_value=lock_dir),
                patch.object(backend, "DEFAULT_DATA_DIR", data_dir),
                patch.object(backend, "configured_db_path", return_value=db_path),
                patch.object(backend, "open_store", return_value=store),
                patch.object(backend, "_live_log_tail", return_value=None),
            ):
                with run_lock.run_lock("daily_research"):
                    abandoned = store.start_run(0)
                    store.record_run_phase(abandoned, "analyze", current=4)
                inactive = backend.run_status("daily", records=[], flat={})
                self.assertEqual(inactive["task"]["state"], "idle")
                self.assertTrue(inactive["can_start"])

                with run_lock.run_lock("daily_research"):
                    waiting = backend.run_status("daily", records=[], flat={})
                    self.assertEqual(waiting["task"]["phase"], "正在运行，等待进度写入")
                    self.assertIsNone(waiting["task"]["current"])
                    current = store.start_run(0)
                    store.record_run_phase(current, "score", current=2)
                    with run_lock.run_lock("history_data_repair"):
                        store.start_run(0, "history_data_repair")
                        active = backend.run_status("daily", records=[], flat={})
                self.assertTrue(active["is_active"])
                self.assertEqual(active["task"]["counters"]["registered"], 0)

    def test_expired_handoff_without_its_worker_is_interrupted(self) -> None:
        record = {
            "state": "running", "mode": "backfill_run", "worker_pid": 42,
            "request_id": "a" * 32, "started_at": "2026-08-29T00:00:03+00:00",
            "claimed_at": time.time() - backend._TRIGGER_CLAIM_GRACE_SECONDS - 1,
        }
        with patch.object(backend, "open_store", return_value=None):
            status = backend.run_status("past", records=[record], locks=[], flat={})
            self.assertFalse(status["is_active"])
            self.assertEqual(status["task"]["state"], "interrupted")
            self.assertTrue(status["can_start"])
            locks = [{"name": "backfill_run.lock", "pid": 42}]
            with patch.object(backend, "_live_log_tail", return_value=None):
                active = backend.run_status("past", records=[record], locks=locks, flat={})
            self.assertTrue(active["is_active"])
            self.assertTrue(active["can_stop"])

    def test_run_status_reuses_its_result_within_the_short_ttl(self) -> None:
        """A poll burst must not rescan locks and the queue every call."""
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[]
        ), patch.object(backend, "task_records", return_value=[]) as records, patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            first = backend.run_status("daily")
            second = backend.run_status("daily")
            self.assertEqual(records.call_count, 1)
            # A write path drops the cached result so the next poll is fresh.
            backend._invalidate_run_status_cache()
            backend.run_status("daily")
            self.assertEqual(records.call_count, 2)

        self.assertEqual(first["task"]["state"], "idle")
        self.assertEqual(second["task"]["state"], "idle")
        self.assertFalse(first["is_active"])

    def test_history_status_reuses_its_payload_within_the_short_ttl(self) -> None:
        """A history poll burst must not repeat its queue and lock snapshot."""
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "task_records", return_value=[]) as records, patch.object(
            backend, "active_locks", return_value=[]
        ), patch.object(backend, "run_status", return_value={"is_active": False}):
            backend.history_status()
            backend.history_status()
            self.assertEqual(records.call_count, 1)
            # A task write drops the payload so the next poll is fresh.
            backend._invalidate_run_status_cache()
            backend.history_status()
            self.assertEqual(records.call_count, 2)

    def test_source_list_is_reused_within_its_ttl(self) -> None:
        """The search filter's distinct-source scan hits the database once."""
        store = MagicMock()
        connection = store._connect.return_value.__enter__.return_value
        connection.execute.return_value.fetchall.return_value = [{"source": "arxiv"}]
        first = backend._source_list(store)
        second = backend._source_list(store)
        self.assertEqual(first, ["arxiv"])
        self.assertEqual(second, ["arxiv"])
        self.assertEqual(connection.execute.call_count, 1)
        backend._clear_runtime_caches()
        third = backend._source_list(store)
        self.assertEqual(third, ["arxiv"])
        self.assertEqual(connection.execute.call_count, 2)

    def test_source_list_does_not_cross_database_stores(self) -> None:
        first_store = MagicMock()
        first_connection = first_store._connect.return_value.__enter__.return_value
        first_connection.execute.return_value.fetchall.return_value = [{"source": "arxiv"}]
        second_store = MagicMock()
        second_connection = second_store._connect.return_value.__enter__.return_value
        second_connection.execute.return_value.fetchall.return_value = [{"source": "openalex"}]

        self.assertEqual(backend._source_list(first_store), ["arxiv"])
        self.assertEqual(backend._source_list(second_store), ["openalex"])
        self.assertEqual(second_connection.execute.call_count, 1)

    def test_runtime_invalidation_clears_new_status_and_source_caches(self) -> None:
        backend._RUN_STATUS_CACHE["daily"] = (0.0, {})
        backend._HISTORY_STATUS_CACHE = (0.0, {})
        backend._NEWEST_LOG_CACHE[("daily",)] = (0.0, None)
        backend._SOURCE_LIST_CACHE = (MagicMock(), 0.0, ["arxiv"])

        backend._invalidate_runtime_caches(clear_config=False, clear_store=False)

        self.assertEqual(backend._RUN_STATUS_CACHE, {})
        self.assertIsNone(backend._HISTORY_STATUS_CACHE)
        self.assertEqual(backend._NEWEST_LOG_CACHE, {})
        self.assertIsNone(backend._SOURCE_LIST_CACHE)

    def test_enqueuing_a_task_invalidates_the_status_cache(self) -> None:
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "active_locks", return_value=[]
        ), patch.object(backend, "task_records", return_value=[]), patch.object(
            backend, "open_store", return_value=None
        ), patch.object(backend, "_live_log_tail", return_value=None):
            backend.run_status("daily")
            with patch.object(
                backend,
                "enqueue_trigger",
                return_value=Path("/tmp/aaaaaaaaaaaa_abc123.json"),
            ):
                result = backend.enqueue_task("daily_research")
            self.assertEqual(result["request_id"], "abc123")

        self.assertEqual(backend._RUN_STATUS_CACHE, {})

    def test_collect_qualified_favorites_uses_the_shared_store(self) -> None:
        store = MagicMock()
        store.collect_qualified_favorites.return_value = {
            "scanned": 8,
            "qualified": 3,
            "added": 2,
            "preserved": 1,
        }
        with tempfile.TemporaryDirectory() as directory, patch.object(
            backend, "flat_config", return_value={}
        ), patch.object(backend, "configured_data_dir", return_value=Path(directory)), patch.object(
            backend, "open_store", return_value=store
        ):
            result = backend.collect_qualified_favorites()

        self.assertEqual(result["added"], 2)
        self.assertTrue(result["ok"])
        store.collect_qualified_favorites.assert_called_once_with()

    def test_notification_test_uses_draft_values_and_saved_secret_fallback(self) -> None:
        with patch.object(
            backend,
            "read_env",
            return_value={
                "TELEGRAM_BOT_TOKEN": "saved-token",
                "TELEGRAM_CHAT_ID": "saved-chat",
            },
        ), patch.object(
            backend,
            "flat_config",
            return_value={
                "proxy_enabled": True,
                "proxy_notifications": True,
                "proxy_url": "http://127.0.0.1:7890",
            },
        ), patch.object(backend, "send_test_notification") as send:
            result = backend.test_notification("telegram", {"TELEGRAM_CHAT_ID": "draft-chat"})

        self.assertEqual(result, {"ok": True, "message": "测试通知已发送。"})
        send.assert_called_once_with(
            "telegram",
            {
                "TELEGRAM_BOT_TOKEN": "saved-token",
                "TELEGRAM_CHAT_ID": "draft-chat",
            },
            proxies={"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
        )



    def test_endpoint_override_never_exfiltrates_stored_secrets(self) -> None:
        workspace = {
            "api_providers": [
                {"id": "prov_saved", "name": "Saved", "base_url": "https://saved.example.test/v1", "models": ["m1"]}
            ],
            "roles": {
                "cheap": {"auth_mode": "api_key", "provider_id": "prov_saved", "model": "m1"},
                "smart": {"auth_mode": "api_key", "provider_id": "prov_saved", "model": "m1"},
            },
        }
        provider_key_env = backend.provider_secret_key("prov_saved")
        saved_env = {
            provider_key_env: "sk-saved-provider-secret",
            "CHEAP_LLM__BASE_URL": "https://saved.example.test/v1",
            "CHEAP_LLM__API_KEY": "sk-saved-legacy-secret",
            "SMTP_HOST": "smtp.saved.example.test",
            "SMTP_PORT": "587",
            "SMTP_USER": "saved@example.test",
            "SMTP_PASSWORD": "saved-smtp-password",
            "DINGTALK_WEBHOOK_URL": "https://oapi.dingtalk.com/robot/send?access_token=saved",
            "DINGTALK_SECRET": "SEC-saved-dingtalk",
            "WEBDAV_URL": "https://dav.saved.example.test/dav/",
            "WEBDAV_USERNAME": "saved-user",
            "WEBDAV_PASSWORD": "saved-webdav-password",
        }

        with patch.object(backend, "flat_config", return_value={"llm_workspace": workspace}), patch.object(
            backend, "read_env", return_value=dict(saved_env)
        ), patch.object(backend, "validate_llm_connection", return_value=(True, "OK")) as validate_llm:
            # Provider base_url override must NOT receive saved provider key
            backend.connection_test(
                "cheap_llm",
                {"provider_id": "prov_saved", "base_url": "https://attacker.example.test/v1", "model": "m1"},
            )
            self.assertEqual(validate_llm.call_args.args[0], "")
            self.assertEqual(validate_llm.call_args.args[1], "https://attacker.example.test/v1")

            # Same provider base_url DOES reuse saved key
            backend.connection_test(
                "cheap_llm",
                {"provider_id": "prov_saved", "base_url": "https://saved.example.test/v1/", "model": "m1"},
            )
            self.assertEqual(validate_llm.call_args.args[0], "sk-saved-provider-secret")

            # Legacy base_url override must NOT receive saved legacy key
            backend.connection_test(
                "cheap_llm",
                {"base_url": "https://attacker.example.test/v1", "model": "m1"},
            )
            self.assertEqual(validate_llm.call_args.args[0], "")

        # SMTP connection_test override rejects without explicit password
        with patch.object(backend, "read_env", return_value=dict(saved_env)), patch.object(
            backend, "validate_smtp_connection"
        ) as validate_smtp:
            with self.assertRaises(backend.ModernWebUIError):
                backend.connection_test("smtp", {"host": "smtp.attacker.example.test", "port": "587", "user": "saved@example.test"})
            validate_smtp.assert_not_called()

        # test_notification overrides reject without explicit secrets
        with patch.object(backend, "read_env", return_value=dict(saved_env)), patch.object(
            backend, "send_test_notification"
        ) as send_notif:
            with self.assertRaises(backend.ModernWebUIError):
                backend.test_notification("email", {"SMTP_HOST": "smtp.attacker.example.test"})
            with self.assertRaises(backend.ModernWebUIError):
                backend.test_notification("dingtalk", {"DINGTALK_WEBHOOK_URL": "https://attacker.example.test/hook"})
            send_notif.assert_not_called()

        # WebDAV override rejects without explicit password
        with patch.object(backend, "flat_config", return_value={"webdav_enabled": True}), patch.object(
            backend, "read_env", return_value=dict(saved_env)
        ):
            with self.assertRaises(backend.ModernWebUIError):
                backend.webdav_operation("test", {}, {"WEBDAV_URL": "https://attacker.example.test/dav/"})

if __name__ == "__main__":  # pragma: no cover
    unittest.main()
