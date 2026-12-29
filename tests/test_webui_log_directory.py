"""Regression tests for the WebUI log directory cache and pagination."""

from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from modern_webui import backend


@pytest.fixture
def log_root(tmp_path, monkeypatch):
    monkeypatch.setattr(backend, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(backend, "_LOG_PAGE_SNAPSHOTS", backend.OrderedDict())
    backend._clear_runtime_caches()
    (tmp_path / "daily_first.log").write_text("INFO synthetic log\n")
    return tmp_path


def test_log_cache_freshness_starts_after_scan_and_explicit_refresh_still_scans(log_root, monkeypatch):
    now = 0.0
    scan = backend._scan_log_entries

    def slow_scan(root):
        nonlocal now
        now += 3.0
        return scan(root)

    scan_log = Mock(side_effect=slow_scan)
    monkeypatch.setattr(backend, "_scan_log_entries", scan_log)
    monkeypatch.setattr(backend, "time", SimpleNamespace(monotonic=lambda: now))
    assert backend.log_directory(10)["groups"]["run"]["total"] == 1
    (log_root / "daily_second.log").write_text("INFO new synthetic log\n")
    assert backend.list_logs_page(category="run")["total"] == 1
    assert scan_log.call_count == 1
    assert backend.log_directory(10, refresh=True)["groups"]["run"]["total"] == 2
    assert backend.list_logs_page(category="run")["total"] == 2
    assert scan_log.call_count == 2
    now += backend._LOG_LIST_CACHE_TTL_SECONDS
    assert backend.list_logs_page(category="run")["total"] == 2
    assert scan_log.call_count == 3


@pytest.mark.parametrize("refresh_second", [False, True])
def test_overlapping_log_refreshes_share_one_scan(log_root, monkeypatch, refresh_second):
    scanning = Event()
    waiting = Event()
    release = Event()
    scan = backend._scan_log_entries

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout)

    def block_scan(root):
        scanning.set()
        assert release.wait(5)
        return scan(root)

    scan_log = Mock(side_effect=block_scan)
    monkeypatch.setattr(backend, "Future", ObservedFuture)
    monkeypatch.setattr(backend, "_scan_log_entries", scan_log)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(backend.log_directory, 10, refresh=True)
        try:
            assert scanning.wait(5)
            second = executor.submit(backend.list_logs_page, limit=10, category="run", refresh=refresh_second)
            assert waiting.wait(5)
            assert scan_log.call_count == 1
        finally:
            release.set()
        assert first.result(5)["groups"]["run"]["items"] == second.result(5)["items"]


def test_log_invalidation_keeps_a_previous_scan_from_overwriting_fresh_rows(log_root, monkeypatch):
    scanning = Event()
    release = Event()
    scan = backend._scan_log_entries

    def block_first_scan(root):
        rows = scan(root)
        if not scanning.is_set():
            scanning.set()
            assert release.wait(5)
        return rows

    monkeypatch.setattr(backend, "_scan_log_entries", block_first_scan)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(backend.list_logs_page, category="run")
        try:
            assert scanning.wait(5)
            (log_root / "daily_second.log").write_text("INFO new synthetic log\n")
            backend._clear_runtime_caches()
            assert backend.list_logs_page(category="run")["total"] == 2
        finally:
            release.set()
        assert first.result(5)["total"] == 1
    assert backend.list_logs_page(category="run")["total"] == 2


def test_expired_log_snapshot_resumes_at_first_page_with_a_current_version(log_root, monkeypatch):
    now = 0.0
    monkeypatch.setattr(backend, "time", SimpleNamespace(monotonic=lambda: now))
    first = backend.log_directory(1)["groups"]["run"]
    version = first["snapshot"]
    (log_root / "daily_second.log").write_text("INFO new synthetic log\n")
    now += backend._LOG_PAGE_SNAPSHOT_IDLE_SECONDS / 2
    assert backend.list_logs_page(category="run", snapshot=version)["total"] == 1
    now += backend._LOG_PAGE_SNAPSHOT_IDLE_SECONDS / 2
    assert backend.list_logs_page(category="run", snapshot=version)["total"] == 1
    now += backend._LOG_PAGE_SNAPSHOT_IDLE_SECONDS
    reset = backend.list_logs_page(1, limit=1, category="run", snapshot=version)
    assert reset["snapshot_reset"] is True
    assert reset["offset"] == 0
    assert reset["total"] == 2
    assert reset["snapshot"] != version
    assert backend.list_logs_page(1, limit=1, category="run", snapshot=reset["snapshot"])["offset"] == 1
