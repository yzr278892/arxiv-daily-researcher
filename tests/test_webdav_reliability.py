import hashlib
import json
import multiprocessing
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlsplit
from unittest.mock import patch

import sys

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.run_lock import database_restore_activity_gate  # noqa: E402
from utils.webdav_sync import (  # noqa: E402
    DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS,
    WebDAVSync,
    after_report_sync_maintenance_entry,
    cron_schedule_matches,
    latest_cron_schedule_match,
    normalize_webdav_base_url,
    normalize_webdav_remote_path,
    validate_cron_schedule,
)
from utils.webdav_scheduler import (  # noqa: E402
    deliver_pending_after_report_syncs,
    run_scheduled_webdav_sync,
)
from utils import webdav_scheduler  # noqa: E402


def _scheduler_settings(root):
    from config import Settings

    root = Path(root)
    settings = Settings(
        _env_file=None,
        PROJECT_ROOT=root,
        DATA_DIR=root / "data",
        DAILY_RESEARCH_DB_PATH=root / "data" / "daily.db",
    )
    settings.load_from_search_config()
    return settings


def _scheduler_process(
    root, current, results, gate_started=None, transfer_started=None, transfer_release=None
):
    """Exercise the real entrypoint/flock with only a synthetic config and DB."""
    from utils.run_lock import legacy_import_activity_gate

    def gate(*args, **kwargs):
        gate_started.set()
        return legacy_import_activity_gate(*args, **kwargs)

    def transfer(_log):
        if transfer_started is not None:
            transfer_started.set()
            if not transfer_release.wait(10):
                raise RuntimeError("synthetic transfer release timed out")
        return {"results": {"snapshot": True}}

    with ExitStack() as stack:
        stack.enter_context(patch("config.settings", _scheduler_settings(root)))
        stack.enter_context(patch.object(webdav_scheduler, "_current_minute", return_value=current))
        stack.enter_context(patch("utils.webdav_sync.sync_scheduled", side_effect=transfer))
        if gate_started is not None:
            stack.enter_context(patch("utils.run_lock.legacy_import_activity_gate", side_effect=gate))
        results.put(webdav_scheduler.main())


class _FakeClient:
    def __init__(self, remote_database: Path):
        self.remote_database = remote_database

    def download_file(self, _remote_file: str, local_file: str) -> None:
        Path(local_file).write_bytes(self.remote_database.read_bytes())


class _ConfigDownloadClient:
    def __init__(self, content: str):
        self.content = content

    def download_file(self, _remote_file: str, local_file: str) -> None:
        Path(local_file).write_text(self.content, encoding="utf-8")


class _ConfigUploadClient:
    def __init__(self):
        self.calls = []

    def upload_file(self, remote_file: str, local_file: str) -> None:
        self.calls.append((remote_file, local_file))


def _sync_shell(project_root: Path, *, legacy: bool = True) -> WebDAVSync:
    """Create a WebDAVSync object without importing the optional client library."""
    sync = WebDAVSync.__new__(WebDAVSync)
    sync._project_root = project_root
    sync.remote_root = "arxiv-researcher"
    sync._username = "synthetic"
    if legacy:
        sync._read_snapshot_manifest = lambda _: (None, None)
    return sync


class _PropfindResponse:
    def __init__(self, status_code: int):
        self.status_code = status_code
        self.closed = False

    def close(self):
        self.closed = True


class _PropfindSession:
    def __init__(self, response: _PropfindResponse):
        self.response = response
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


class _WebDavLibraryClient:
    def __init__(self, options):
        self.options = options
        self.session = type("Session", (), {"proxies": {}})()


class _StreamingResponse:
    def __init__(self, status_code: int, content: bytes, headers=None):
        self.status_code = status_code
        self._content = content
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size=1):
        del chunk_size
        yield self._content

    def close(self):
        self.closed = True


class _RequestSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class _FakeDownloadSession:
    def __init__(self, remote_file: Path):
        self.remote_file = remote_file
        self.calls = []

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        content = self.remote_file.read_bytes()
        return _StreamingResponse(200, content, {"Content-Length": str(len(content))})


class _NeverPullClient:
    def pull(self, *_args, **_kwargs):
        raise AssertionError("untrusted WebDAV pull() must not be used")


class _ArchiveDAVSession:
    """A small in-memory DAV collection used to count remote requests."""

    def __init__(self, directory_xml):
        self.directory_xml = directory_xml
        self.directories = set()
        self.files = {}
        self.calls = []
        self.failed = set()
        self.move_failed = set()
        self.before_move = lambda *_: None
        self.use_etag = True
        self.allow_lock = False
        self.locks = {}

    def mkdir(self, remote_path):
        self.directories.add(remote_path.strip("/"))

    def request(self, method, url, **kwargs):
        path = unquote(urlsplit(url).path.strip("/"))
        depth = kwargs.get("headers", {}).get("Depth")
        self.calls.append((method, path, depth))
        if method == "GET":
            if path not in self.files:
                return _StreamingResponse(404, b"")
            content = self.files[path]
            headers = {"Content-Length": str(len(content))}
            if self.use_etag:
                headers["ETag"] = f'"{hashlib.sha256(content).hexdigest()}"'
            return _StreamingResponse(200, content, headers)
        if method == "LOCK":
            if not self.allow_lock:
                return _PropfindResponse(405)
            if path in self.locks:
                return _PropfindResponse(423)
            self.locks[path] = "<opaquelocktoken:fixture>"
            return _StreamingResponse(200, b"", {"Lock-Token": self.locks[path]})
        if method == "UNLOCK":
            self.locks.pop(path)
            return _PropfindResponse(204)
        if method == "MOVE":
            destination = unquote(urlsplit(kwargs["headers"]["Destination"]).path.strip("/"))
            if destination in self.move_failed:
                return _PropfindResponse(503)
            self.before_move(destination, self.files[path])
            current = self.files.get(destination)
            headers = kwargs["headers"]
            if current is not None and headers["Overwrite"] == "F":
                return _PropfindResponse(412)
            if destination in self.locks:
                if headers.get("If") != f'<{headers["Destination"]}> ({self.locks[destination]})':
                    return _PropfindResponse(423)
            elif "If" in headers:
                expected = f'<{headers["Destination"]}> (["{hashlib.sha256(current or b"").hexdigest()}"])'
                if current is None or headers["If"] != expected:
                    return _PropfindResponse(412)
            status = 204 if destination in self.files else 201
            self.files[destination] = self.files.pop(path)
            return _PropfindResponse(status)
        if method == "DELETE":
            self.files.pop(path, None)
            return _PropfindResponse(204)
        if method == "PUT":
            data = kwargs["data"]
            self.files[path] = data if isinstance(data, bytes) else data.read()
            if path in self.failed:
                return _PropfindResponse(503)
            return _PropfindResponse(201)
        if path not in self.directories and path not in self.files:
            return _PropfindResponse(404)
        if depth == "0":
            return _PropfindResponse(207)
        listing = [
            (collection.rsplit("/", 1)[1], True, None)
            for collection in self.directories if collection.rpartition("/")[0] == path
        ]
        listing.extend(
            (file.rsplit("/", 1)[1], False, len(content))
            for file, content in self.files.items() if file.rpartition("/")[0] == path
        )
        return _StreamingResponse(207, self.directory_xml(path, listing))


class WebDAVReliabilityTests(unittest.TestCase):
    @staticmethod
    def _settings(**overrides):
        defaults = {
            "WEBDAV_ENABLED": True,
            "WEBDAV_SYNC_MODE": "after_report",
            "RETRY_MAX_ATTEMPTS": 3,
            "RETRY_MIN_WAIT": 1,
            "RETRY_MAX_WAIT": 4,
        }
        defaults.update(overrides)
        return SimpleNamespace(**defaults)

    def _store(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        return DailyResearchStore(Path(temp_dir.name) / "daily.db")

    @staticmethod
    def _dav_directory_xml(remote_path: str, entries) -> bytes:
        """Build a minimal DAV Depth-1 response for controlled-download tests."""
        response_entries = [
            f"""
            <d:response>
              <d:href>/{remote_path}/</d:href>
              <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat>
            </d:response>
            """
        ]
        for name, is_collection, length in entries:
            resource_type = "<d:resourcetype><d:collection/></d:resourcetype>" if is_collection else "<d:resourcetype/>"
            length_element = "" if length is None else f"<d:getcontentlength>{length}</d:getcontentlength>"
            trailing = "/" if is_collection else ""
            response_entries.append(
                f"""
                <d:response>
                  <d:href>/{remote_path}/{name}{trailing}</d:href>
                  <d:propstat><d:prop>{resource_type}{length_element}</d:prop></d:propstat>
                </d:response>
                """
            )
        return (
            '<d:multistatus xmlns:d="DAV:">' + "".join(response_entries) + "</d:multistatus>"
        ).encode("utf-8")

    @staticmethod
    def _directory_sync_shell(root: Path, responses) -> WebDAVSync:
        sync = _sync_shell(root)
        sync._base_url = "https://dav.example.test"
        sync._http = _RequestSession(responses)
        sync.client = _NeverPullClient()
        return sync

    def test_report_finalization_atomically_queues_maintenance_task(self):
        store = self._store()
        run_id = store.start_run(0)
        entry = {
            "task_key": f"webdav_after_report:{run_id}",
            "payload": {"run_id": run_id, "task_type": "webdav_after_report"},
        }

        store.finalize_report_delivery(run_id, {}, {}, maintenance_entries=[entry])
        task = store.get_maintenance_task(entry["task_key"])
        self.assertIsNotNone(task)
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["attempt_count"], 0)

    def test_failed_webdav_upload_is_deferred_without_reopening_report_delivery(self):
        store = self._store()
        run_id = store.start_run(0)
        entry = {
            "task_key": f"webdav_after_report:{run_id}",
            "payload": {"run_id": run_id, "task_type": "webdav_after_report"},
        }
        store.finalize_report_delivery(run_id, {}, {}, maintenance_entries=[entry])

        with patch("config.settings", self._settings()), patch(
            "utils.webdav_sync.sync_after_report", side_effect=RuntimeError("remote offline")
        ):
            summary = deliver_pending_after_report_syncs(store)

        self.assertEqual(summary, {"claimed": 1, "completed": 0, "deferred": 1})
        task = store.get_maintenance_task(entry["task_key"])
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["attempt_count"], 1)
        self.assertIn("remote offline", task["last_error"])
        with store._connect() as conn:
            run = conn.execute("SELECT status FROM daily_runs WHERE run_id = ?", (run_id,)).fetchone()
        self.assertEqual(run["status"], "completed")

    def test_successful_webdav_upload_completes_only_its_maintenance_task(self):
        store = self._store()
        run_id = store.start_run(0)
        entry = {
            "task_key": f"webdav_after_report:{run_id}",
            "payload": {"run_id": run_id, "task_type": "webdav_after_report"},
        }
        store.finalize_report_delivery(run_id, {}, {}, maintenance_entries=[entry])

        with patch("config.settings", self._settings()), patch(
            "utils.webdav_sync.sync_after_report", return_value={"success": 1, "total": 1, "results": {}}
        ):
            summary = deliver_pending_after_report_syncs(store)

        self.assertEqual(summary, {"claimed": 1, "completed": 1, "deferred": 0})
        task = store.get_maintenance_task(entry["task_key"])
        self.assertEqual(task["status"], "completed")
        self.assertIsNotNone(task["completed_at"])

    def test_maintenance_entry_respects_webdav_configuration(self):
        with patch("config.settings", self._settings()):
            entry = after_report_sync_maintenance_entry("run-1")
        self.assertEqual(entry["task_key"], "webdav_after_report:run-1")

        with patch("config.settings", self._settings(WEBDAV_ENABLED=False)):
            self.assertIsNone(after_report_sync_maintenance_entry("run-1"))

    def test_downloaded_sqlite_snapshot_is_checked_and_preserves_previous_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            local_database = data_dir / "daily_research" / "daily_research.db"
            remote_database = root / "remote.db"
            local_database.parent.mkdir(parents=True)

            for database, marker in ((local_database, "local"), (remote_database, "remote")):
                store = DailyResearchStore(database)
                conn = store._connect()
                try:
                    with conn:
                        conn.execute("CREATE TABLE marker(value TEXT)")
                        conn.execute("INSERT INTO marker VALUES (?)", (marker,))
                finally:
                    # The remote fixture represents a completed standalone
                    # snapshot, including any just-committed WAL changes.
                    conn.close()

            sync = _sync_shell(root)
            sync.client = _FakeClient(remote_database)
            sync._base_url = "https://dav.example.test"
            sync._http = _FakeDownloadSession(remote_database)
            sync._check_remote = lambda _remote: True
            sync._remote = lambda relative: relative

            # SQLite may remove old sidecars when its last connection closes,
            # including after the restore has detected the file.
            old_shm = local_database.with_name(local_database.name + "-shm")
            backed_up = sync._write_sqlite_backup
            replace = os.replace
            removed = []

            def make_backup(source, target):
                backed_up(source, target)
                old_shm.write_bytes(b"synthetic sidecar")

            def replace_during_close(source, target):
                if source == old_shm:
                    source.unlink()
                    removed.append(source)
                replace(source, target)

            artifact = "data/daily_research/daily_research.db"
            with (
                patch.object(sync, "_write_sqlite_backup", side_effect=make_backup),
                patch("utils.webdav_sync.os.replace", side_effect=replace_during_close),
            ):
                details = sync._restore_selected([artifact], current_paths=sync._local_storage_paths(data_dir))
            self.assertEqual(details[artifact]["status"], "restored")
            self.assertEqual(removed, [old_shm])
            with sqlite3.connect(local_database) as conn:
                self.assertEqual(conn.execute("SELECT value FROM marker").fetchone()[0], "remote")
            backup_path = local_database.with_name("daily_research.db.before_webdav_restore")
            with sqlite3.connect(backup_path) as conn:
                self.assertEqual(conn.execute("SELECT value FROM marker").fetchone()[0], "local")

    def test_invalid_download_does_not_replace_local_sqlite_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            local_database = data_dir / "daily_research" / "daily_research.db"
            remote_database = root / "remote.db"
            local_database.parent.mkdir(parents=True)

            with sqlite3.connect(local_database) as conn:
                conn.execute("CREATE TABLE marker(value TEXT)")
                conn.execute("INSERT INTO marker VALUES ('local')")
            remote_database.write_text("not a sqlite database", encoding="utf-8")

            sync = _sync_shell(root)
            sync.client = _FakeClient(remote_database)
            sync._base_url = "https://dav.example.test"
            sync._http = _FakeDownloadSession(remote_database)
            sync._check_remote = lambda _remote: True
            sync._remote = lambda relative: relative

            self.assertEqual(sync._restore_selected(["data/daily_research/daily_research.db"], current_paths=sync._local_storage_paths(data_dir))["data/daily_research/daily_research.db"]["status"], "failed")
            with sqlite3.connect(local_database) as conn:
                self.assertEqual(conn.execute("SELECT value FROM marker").fetchone()[0], "local")

    def test_unrelated_sqlite_download_keeps_live_ledger_and_previous_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            local_database = data_dir / "daily_research" / "daily_research.db"
            store = DailyResearchStore(local_database)
            store.set_app_state("seed", "local-ledger")
            previous = local_database.with_name("daily_research.db.before_webdav_restore")
            previous.write_bytes(b"previous recovery copy")
            remote_database = root / "unrelated.db"
            conn = sqlite3.connect(remote_database)
            try:
                with conn:
                    conn.execute("CREATE TABLE unrelated (value TEXT)")
                self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
            finally:
                conn.close()
            sync = _sync_shell(root)
            sync._base_url = "https://dav.example.test"
            sync._http = _FakeDownloadSession(remote_database)
            sync._check_remote = lambda _remote: True
            sync._remote = lambda relative: relative

            with self.assertLogs("utils.webdav_sync", level="ERROR") as captured:
                self.assertEqual(sync._restore_selected(["data/daily_research/daily_research.db"], current_paths=sync._local_storage_paths(data_dir))["data/daily_research/daily_research.db"]["status"], "failed")

            self.assertTrue(any("不是每日研究数据库" in line for line in captured.output))
            self.assertEqual(store.get_app_state("seed"), "local-ledger")
            self.assertEqual(previous.read_bytes(), b"previous recovery copy")
            self.assertEqual(list(local_database.parent.glob(".daily_research.download.*")), [])

    def test_staged_sqlite_is_not_installed_while_worker_is_active(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data_dir = root / "data"
            artifact = "data/daily_research/daily_research.db"
            installed = root / artifact
            installed.parent.mkdir(parents=True)
            installed.write_bytes(b"local database")
            remote = root / "remote.db"
            store = DailyResearchStore(remote)
            store.set_app_state("seed", "remote")
            store._connect().close()
            sync = self._directory_sync_shell(root, [
                _PropfindResponse(207),
                _StreamingResponse(200, remote.read_bytes()),
            ])

            with database_restore_activity_gate(data_dir=data_dir):
                with self.assertRaisesRegex(RuntimeError, "有运行中的任务"):
                    sync.download_data(include_keywords=False)

            self.assertEqual(len(sync._http.calls), 2)
            self.assertEqual(installed.read_bytes(), b"local database")
            self.assertFalse(installed.with_name(installed.name + ".before_webdav_restore").exists())

    def test_restore_stages_config_and_database_without_holding_activity_gates(self):
        config_name = "configs/config.json"
        database_name = "data/daily_research/daily_research.db"
        incoming = b'{"paths":{"data_dir":"new-state"}}'

        for include_history in (False, True):
            with self.subTest(include_history=include_history), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                config = root / "runtime" / "config.json"
                config.parent.mkdir()
                # An existing invalid Worker setting must remain recoverable.
                config.write_bytes(b'{"pdf_parser":{"download_max_bytes":0}}')
                active_dir = root / "old-state"
                next_dir = root / "new-state"
                (root / ".env").write_text(f"DATA_DIR={active_dir}\n", encoding="utf-8")
                staged_bytes = {config_name: incoming}
                if include_history:
                    remote_db = root / "remote.db"
                    store = DailyResearchStore(remote_db)
                    store.set_app_state("seed", "remote")
                    store._connect().close()
                    staged_bytes[database_name] = remote_db.read_bytes()

                sync = _sync_shell(root)
                sync._remote = lambda name: name
                sync._check_remote = lambda name: name in staged_bytes
                downloaded = []

                def download(name, destination, *, maximum_bytes):
                    # Use real locks on both directories, including on the
                    # second download after the new paths are known.
                    with (
                        database_restore_activity_gate(data_dir=active_dir, nonblocking=True),
                        database_restore_activity_gate(data_dir=next_dir, nonblocking=True),
                    ):
                        downloaded.append(name)
                        return destination.write_bytes(staged_bytes[name])

                publish = sync._publish_restore

                def check_commit_gates(*args):
                    for data_dir in (active_dir, next_dir):
                        with (
                            self.assertRaises(BlockingIOError),
                            database_restore_activity_gate(data_dir=data_dir, nonblocking=True),
                        ):
                            self.fail("restore commit must hold the exclusive gate")
                    return publish(*args)

                with (
                    patch.object(sync, "_download_remote_file_to_path", side_effect=download),
                    patch.object(sync, "_publish_restore", side_effect=check_commit_gates),
                    patch.dict(sys.modules, {"config": None}),
                ):
                    result = sync.sync_all(
                        direction="download", include_history=include_history, include_keywords=False,
                    )

                self.assertTrue(result["ok"], result)
                self.assertEqual(downloaded, list(staged_bytes))
                self.assertEqual(config.read_bytes(), incoming)
                restored = next_dir / "daily_research" / "daily_research.db"
                self.assertEqual(restored.is_file(), include_history)
                if include_history:
                    store = DailyResearchStore(restored)
                    try:
                        self.assertEqual(store.get_app_state("seed"), "remote")
                    finally:
                        store._connect().close()

    def test_restore_rejects_settings_changed_during_download(self):
        from utils.config_io import settings_write_lock

        config_name = "configs/config.json"
        for changed in ("runtime/config.json", "configs/config.json", ".env"):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                staged_config = root / "runtime" / "config.json"
                local = root / changed
                local.parent.mkdir(parents=True, exist_ok=True)
                previous = b"TZ=UTC\n" if local.name == ".env" else b'{"paths":{"data_dir":"old"}}'
                updated = b"TZ=Asia/Shanghai\n" if local.name == ".env" else b'{"paths":{"data_dir":"edited"}}'
                local.write_bytes(previous)
                sync = _sync_shell(root)
                sync._check_remote = lambda name: True

                def download(_name, destination, *, maximum_bytes):
                    size = destination.write_bytes(b'{"paths":{"data_dir":"restored"}}')
                    with settings_write_lock(staged_config, env_path=root / ".env"):
                        local.write_bytes(updated)
                    return size

                with patch.object(sync, "_download_remote_file_to_path", side_effect=download):
                    result = sync.sync_all(
                        direction="download", include_history=False, include_keywords=False,
                    )

                self.assertFalse(result["ok"])
                self.assertIn("本地配置在下载期间发生变化", result["details"][config_name]["error"])
                self.assertEqual(local.read_bytes(), updated)
                self.assertEqual(staged_config.is_file(), changed == "runtime/config.json")
                self.assertFalse((root / "restored").exists())

    def test_combined_restore_rejects_retargeted_storage_path(self):
        config_name = "configs/config.json"
        database_name = "data/daily_research/daily_research.db"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "runtime" / "config.json"
            config.parent.mkdir()
            config.write_bytes(b"{}")
            old_target = root / "first-target"
            new_target = root / "second-target"
            old_target.mkdir()
            new_target.mkdir()
            alias = root / "alias"
            alias.symlink_to(old_target, target_is_directory=True)
            remote_db = root / "remote.db"
            store = DailyResearchStore(remote_db)
            store.set_app_state("seed", "remote")
            store._connect().close()

            sync = _sync_shell(root)
            sync._remote = lambda name: name
            sync._check_remote = lambda name: name in {config_name, database_name}

            def download(name, destination, *, maximum_bytes):
                if name == config_name:
                    return destination.write_bytes(b'{"paths":{"data_dir":"alias"}}')
                alias.unlink()
                alias.symlink_to(new_target, target_is_directory=True)
                return destination.write_bytes(remote_db.read_bytes())

            with patch.object(sync, "_download_remote_file_to_path", side_effect=download):
                result = sync.sync_all(direction="download", include_keywords=False)

            self.assertFalse(result["ok"])
            self.assertIn("恢复目标在下载期间发生变化", result["details"][config_name]["error"])
            self.assertEqual(result["details"][database_name]["status"], "not_applied")
            self.assertEqual(config.read_bytes(), b"{}")
            self.assertEqual(list(old_target.iterdir()), [])
            self.assertEqual(list(new_target.iterdir()), [])

    def test_invalid_webdav_config_download_keeps_the_existing_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "runtime" / "config.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text('{"old": true}\n', encoding="utf-8")

            sync = _sync_shell(root)
            sync.client = _ConfigDownloadClient("<html>not config</html>")
            sync._base_url = "https://dav.example.test"
            sync._http = _FakeDownloadSession(root / "invalid-config-response")
            (root / "invalid-config-response").write_text("<html>not config</html>", encoding="utf-8")
            sync._check_remote = lambda _remote: True
            sync._remote = lambda relative: relative

            with patch.dict(sys.modules, {"config": None}):
                result = sync.download_configs()
            self.assertFalse(result["configs/config.json"])
            self.assertEqual(config_path.read_text(encoding="utf-8"), '{"old": true}\n')
            self.assertEqual(list(config_path.parent.glob("*.download")), [])

    def test_thin_webui_validates_restored_config_with_worker_and_mounted_env(self):
        cases = (
            (b'{"pdf_parser":{"download_max_bytes":0}}', "", "pdf_parser.download_max_bytes"),
            (b'{}', "PDF_DOWNLOAD_MAX_BYTES=invalid\n", "PDF_DOWNLOAD_MAX_BYTES"),
        )
        for incoming, dotenv, invalid_field in cases:
            with self.subTest(field=invalid_field), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                config = root / "runtime" / "config.json"
                config.parent.mkdir()
                config.write_bytes(b'{"old":true}')
                (root / ".env").write_text(dotenv, encoding="utf-8")
                database = root / "data" / "daily_research" / "daily_research.db"
                database.parent.mkdir(parents=True)
                database.write_bytes(b"existing database")
                reports = root / "data" / "reports"
                reports.mkdir()
                report = reports / "report.html"
                report.write_bytes(b"existing report")
                sync = self._directory_sync_shell(root, [
                    _PropfindResponse(207),
                    _StreamingResponse(200, incoming),
                ])

                # The presentation image has the shared validator, not the
                # Worker's startup singleton or the rest of its task code.
                with patch.dict(sys.modules, {"config": None}):
                    result = sync.sync_all(direction="download", include_reports=True)

                self.assertFalse(result["ok"])
                self.assertEqual(result["success"], 0)
                self.assertIn(invalid_field, result["details"]["configs/config.json"]["error"])
                self.assertEqual(result["details"]["data/reports/"]["status"], "not_applied")
                self.assertEqual(result["details"]["data/daily_research/daily_research.db"]["status"], "not_applied")
                self.assertEqual(config.read_bytes(), b'{"old":true}')
                self.assertEqual(database.read_bytes(), b"existing database")
                self.assertEqual(report.read_bytes(), b"existing report")

    def test_restore_distinguishes_absent_data_from_request_failures(self):
        scopes = {
            "data/keywords/": {"include_keywords": True},
            "data/reports/": {"include_reports": True},
            "data/daily_research/daily_research.db": {"include_history": True},
        }
        for name, enabled in scopes.items():
            for response, expected in (
                (_PropfindResponse(404), "missing"),
                (_PropfindResponse(401), "failed"),
                (_PropfindResponse(503), "failed"),
                (requests.Timeout("private endpoint"), "failed"),
            ):
                with self.subTest(name=name, response=response), tempfile.TemporaryDirectory() as temp:
                    sync = self._directory_sync_shell(Path(temp), [response])
                    options = dict(include_configs=False, include_keywords=False, include_reports=False, include_history=False)
                    options.update(enabled)
                    with patch.dict(sys.modules, {"config": None}):
                        result = sync.sync_all(direction="download", **options)

                    self.assertEqual(result["details"][name]["status"], expected)
                    self.assertEqual(result["ok"], expected == "missing")
                    self.assertEqual(result["success"], 0)
                    self.assertEqual(len(sync._http.calls), 1)
                    if expected == "failed":
                        self.assertNotIn("private endpoint", result["details"][name]["error"])

    def test_combined_restore_validates_every_scope_and_rolls_back_application_failure(self):
        database_name = "data/daily_research/daily_research.db"
        for cause in ("invalid database", "config write failure", "success"):
            with self.subTest(cause=cause), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                config = root / "runtime" / "config.json"
                config.parent.mkdir()
                config.write_text('{"synthetic": "old"}', encoding="utf-8")
                data = root / "data"
                keywords = data / "keywords" / "terms.json"
                reports = data / "reports" / "report.html"
                orphan = reports.with_name("unrelated.html")
                for path in (keywords, reports, orphan):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"old content")
                database = root / database_name
                previous = database.with_name(database.name + ".before_webdav_restore")
                remote_database = root / "incoming.db"
                for path, seed in ((database, "local"), (remote_database, "remote")):
                    store = DailyResearchStore(path)
                    store.set_app_state("seed", seed)
                    store._connect().close()
                previous.write_bytes(b"prior backup")
                database_bytes = remote_database.read_bytes() if cause != "invalid database" else b"not SQLite"
                config_bytes = b'{"synthetic": "new"}'
                sync = self._directory_sync_shell(root, [
                    _PropfindResponse(207),
                    _StreamingResponse(200, config_bytes),
                    _PropfindResponse(207),
                    _StreamingResponse(207, self._dav_directory_xml(
                        "arxiv-researcher/data/keywords", [(keywords.name, False, 3), ("new.json", False, 3)],
                    )),
                    _StreamingResponse(200, b"new"),
                    _StreamingResponse(200, b"new"),
                    _PropfindResponse(207),
                    _StreamingResponse(207, self._dav_directory_xml(
                        "arxiv-researcher/data/reports", [(reports.name, False, 3)],
                    )),
                    _StreamingResponse(200, b"new"),
                    _PropfindResponse(207),
                    _StreamingResponse(200, database_bytes),
                ])

                with ExitStack() as patches:
                    patches.enter_context(patch.dict(sys.modules, {"config": None}))
                    if cause == "config write failure":
                        patches.enter_context(patch("utils.config_io._atomic_write_text", side_effect=OSError("simulated write error")))
                    result = sync.sync_all(direction="download", include_reports=True)

                self.assertEqual(orphan.read_bytes(), b"old content")
                self.assertFalse(list(root.rglob(".webdav-rollback-*")))
                restored = DailyResearchStore(database)
                self.addCleanup(restored._connect().close)
                if cause == "success":
                    self.assertTrue(result["ok"])
                    self.assertEqual(result["success"], 4)
                    self.assertEqual(config.read_bytes(), config_bytes)
                    self.assertEqual(keywords.read_bytes(), b"new")
                    self.assertEqual(reports.read_bytes(), b"new")
                    self.assertEqual(restored.get_app_state("seed"), "remote")
                    with sqlite3.connect(previous) as connection:
                        self.assertEqual(connection.execute("SELECT value FROM app_state WHERE key='seed'").fetchone()[0], "local")
                else:
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["success"], 0)
                    failed = database_name if cause == "invalid database" else "configs/config.json"
                    self.assertEqual(result["details"][failed]["status"], "failed")
                    self.assertEqual(result["details"]["data/reports/"]["status"], "not_applied")
                    self.assertEqual(config.read_bytes(), b'{"synthetic": "old"}')
                    self.assertEqual(keywords.read_bytes(), b"old content")
                    self.assertEqual(reports.read_bytes(), b"old content")
                    self.assertFalse(keywords.with_name("new.json").exists())
                    self.assertEqual(restored.get_app_state("seed"), "local")
                    self.assertEqual(previous.read_bytes(), b"prior backup")

    def test_config_upload_uses_runtime_file_and_stable_remote_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "runtime" / "config.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text('{"target_domains": {"domains": ["quant-ph"]}}\n', encoding="utf-8")

            sync = _sync_shell(root)
            client = _ConfigUploadClient()
            sync.client = client
            sync._ensure_remote_dir = lambda _remote: True
            sync._remote = lambda relative: f"remote/{relative}"

            self.assertEqual(sync.upload_configs(), {"configs/config.json": True})
            self.assertEqual(client.calls, [("remote/configs/config.json", str(config_path))])

    def test_archive_upload_deduplicates_puts_and_checks_each_remote_folder_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local_dir = root / "reports"
            local_dir.mkdir()
            parent = "arxiv-researcher/data/reports"
            paths = {
                "top.html": b"",
                "arxiv/first.html": b"first",
                "arxiv/second.html": b"second",
                "prl/third.html": b"third",
            }
            for relative, content in paths.items():
                local_file = local_dir / relative
                local_file.parent.mkdir(exist_ok=True)
                local_file.write_bytes(content)
            server = _ArchiveDAVSession(self._dav_directory_xml)

            def upload(endpoint="dav.example.test", username="synthetic", remote=parent):
                # Each upload represents a fresh WebUI client or cron process.
                sync = _sync_shell(root)
                sync._base_url = f"https://{endpoint}"
                sync._username = username
                sync._http = server
                sync.client = server
                server.calls.clear()
                result = sync._upload_directory(local_dir, remote, root)
                return result, list(server.calls)

            result, calls = upload()
            self.assertTrue(result)
            self.assertEqual(len([c for c in calls if c[0] == "PUT"]), 4)
            self.assertEqual(
                len([c for c in calls if c[0] == "PROPFIND" and c[1] == "arxiv-researcher"]),
                2,  # Creation check and confirmation, regardless of the number of files.
            )
            result, calls = upload()
            self.assertTrue(result)
            self.assertCountEqual(calls, [
                ("PROPFIND", parent, "1"),
                ("PROPFIND", f"{parent}/arxiv", "1"),
                ("PROPFIND", f"{parent}/prl", "1"),
            ])

            (local_dir / "arxiv/first.html").write_bytes(b"edited")
            (local_dir / "arxiv/second.html").unlink()
            del server.files[f"{parent}/prl/third.html"]
            result, calls = upload()
            self.assertTrue(result)
            self.assertCountEqual(
                [path for method, path, _ in calls if method == "PUT"],
                [f"{parent}/arxiv/first.html", f"{parent}/prl/third.html"],
            )
            self.assertEqual(server.files[f"{parent}/arxiv/second.html"], b"second")

            for kwargs in (
                {"username": "other-account"},
                {"endpoint": "other.example.test"},
                {"remote": "another/archive"},
            ):
                result, calls = upload(**kwargs)
                self.assertTrue(result)
                self.assertEqual(len([c for c in calls if c[0] == "PUT"]), 3)

    def test_archive_upload_retries_only_unconfirmed_remote_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local_dir = root / "keywords"
            local_dir.mkdir()
            parent = "arxiv-researcher/data/keywords"
            (local_dir / "01.json").write_bytes(b"first")
            (local_dir / "02.json").write_bytes(b"second")

            server = _ArchiveDAVSession(self._dav_directory_xml)
            sync = _sync_shell(root)
            sync._base_url = "https://dav.example.test"
            sync._http = server
            sync.client = server
            failed = f"{parent}/02.json"
            server.failed.add(failed)
            server.directories.update(("arxiv-researcher", "arxiv-researcher/data", parent))

            # Force the successful transfer to happen before the simulated failure.
            with patch.object(Path, "rglob", return_value=iter(sorted(local_dir.iterdir()))):
                self.assertFalse(sync._upload_directory(local_dir, parent, root))

            server.calls.clear()
            server.failed.clear()
            self.assertTrue(sync._upload_directory(local_dir, parent, root))
            self.assertEqual([path for method, path, _ in server.calls if method == "PUT"], [failed])

            # A failed attempt to repair a deleted remote copy also loses its
            # old receipt, even when the server exposes the failed write.
            del server.files[failed]
            server.failed.add(failed)
            self.assertFalse(sync._upload_directory(local_dir, parent, root))
            server.calls.clear()
            server.failed.clear()
            self.assertTrue(sync._upload_directory(local_dir, parent, root))
            self.assertEqual([path for method, path, _ in server.calls if method == "PUT"], [failed])

    def test_concurrent_uploads_create_the_second_snapshot_after_the_first_is_published(self):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import closing
        from threading import Event

        with tempfile.TemporaryDirectory() as temp_dir, ThreadPoolExecutor(2) as workers:
            root = Path(temp_dir)
            paths = _sync_shell(root)._local_storage_paths(root / "data")
            paths.database.parent.mkdir(parents=True)
            with closing(sqlite3.connect(paths.database)) as db, db:
                db.execute("CREATE TABLE snapshot_state (revision INTEGER)")
                db.execute("INSERT INTO snapshot_state VALUES (1)")

            older_waiting, newer_started, newer_snapshot, finish_older = (
                Event(), Event(), Event(), Event()
            )
            revisions = []

            def observe_transfer(_target, content):
                if not content.startswith(b"SQLite format 3\x00"):
                    return
                with closing(sqlite3.connect(":memory:")) as snapshot:
                    snapshot.deserialize(content)
                    revision = snapshot.execute("SELECT revision FROM snapshot_state").fetchone()[0]
                if revision == 1:
                    older_waiting.set()
                    if not finish_older.wait(5):
                        raise TimeoutError("Old snapshot did not resume")
                else:
                    newer_snapshot.set()
                revisions.append(revision)

            server = _ArchiveDAVSession(self._dav_directory_xml)
            server.before_move = observe_transfer

            def sync_instance(*, newer=False):
                sync = _sync_shell(root, legacy=False)
                sync._base_url = "https://dav.example.test/archive" if newer else "https://dav.example.test"
                sync.remote_root = "research" if newer else "archive/research"
                sync._local_storage_paths = lambda: paths
                sync._ensure_remote_dir = lambda *_args, **_kwargs: True
                sync._http = server
                if newer:
                    newer_started.set()
                return sync.sync_all(include_configs=False, include_keywords=False)

            older = workers.submit(sync_instance)
            try:
                self.assertTrue(older_waiting.wait(5))
                with closing(sqlite3.connect(paths.database)) as db, db:
                    db.execute("UPDATE snapshot_state SET revision = 2")
                newer = workers.submit(sync_instance, newer=True)
                self.assertTrue(newer_started.wait(5))
                self.assertFalse(newer_snapshot.wait(0.2))
            finally:
                finish_older.set()
            self.assertTrue(older.result(timeout=5)["ok"])
            self.assertTrue(newer.result(timeout=5)["ok"])
            self.assertEqual(revisions, [1, 2])

    def test_history_scope_syncs_sqlite_only_and_leaves_legacy_json_local(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            legacy_history = data_dir / "history"
            legacy_history.mkdir(parents=True)
            (legacy_history / "arxiv_history.json").write_text("{}", encoding="utf-8")

            sync = _sync_shell(root)
            paths = sync._local_storage_paths(data_dir)
            sync._local_storage_paths = lambda **_: paths
            uploads = []
            sync._upload_daily_research_snapshot = lambda database: (
                uploads.append(database) or True
            )
            sync._upload_directory = lambda *_args, **_kwargs: self.fail(
                "normal SQLite history sync must not upload legacy data/history"
            )

            result = sync.upload_data(
                include_history=True,
                include_keywords=False,
                include_reports=False,
            )

            self.assertEqual(
                result,
                {"data/daily_research/daily_research.db": True},
            )
            self.assertEqual(uploads, [paths.database])
            self.assertTrue((legacy_history / "arxiv_history.json").exists())

    def test_history_scope_download_restores_sqlite_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            sync = _sync_shell(root)
            paths = sync._local_storage_paths(data_dir)
            sync._local_storage_paths = lambda **_: paths
            probed = []
            sync._check_remote = lambda remote: probed.append(remote) or False

            result = sync.download_data(
                include_history=True,
                include_keywords=False,
                include_reports=False,
            )

            self.assertEqual(
                result,
                {"data/daily_research/daily_research.db": True},
            )
            self.assertEqual(probed, [sync._remote("data/daily_research/daily_research.db")])
            self.assertFalse((data_dir / "history").exists())

    def test_worker_paths_respect_configured_storage_and_an_explicit_alternate_tree(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            custom_database = root / "state" / "research.sqlite"
            custom_reports = root / "archive"
            sync = _sync_shell(root)

            (root / ".env").write_text(
                f"DATA_DIR={data_dir}\nDAILY_RESEARCH_DB_PATH={custom_database}\nREPORTS_DIR={custom_reports}\n",
                encoding="utf-8",
            )
            configured = sync._local_storage_paths(data_dir)
            self.assertEqual(configured.data_dir, data_dir)
            self.assertEqual(configured.database, custom_database)
            self.assertEqual(configured.reports_dir, custom_reports)

            alternate_dir = root / "other-data"
            alternate = sync._local_storage_paths(alternate_dir)
            self.assertEqual(alternate.data_dir, alternate_dir)
            self.assertEqual(alternate.database, alternate_dir / "daily_research" / "daily_research.db")
            self.assertEqual(alternate.reports_dir, alternate_dir / "reports")

    def test_thin_webui_upload_and_restore_follow_runtime_storage_paths(self):
        self._check_upload_and_restore_paths(thin_webui=True)

    def test_worker_upload_and_restore_follow_runtime_storage_paths(self):
        self._check_upload_and_restore_paths(thin_webui=False)

    def _check_upload_and_restore_paths(self, *, thin_webui):
        from config import Settings

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "runtime" / "config.json"
            config_path.parent.mkdir()
            config_path.write_text(json.dumps({
                "paths": {"data_dir": "state", "reports": "state/reading"},
                "daily_research": {"db_path": "state/history/custom.db"},
            }), encoding="utf-8")
            report = root / "state" / "reading" / "report.html"
            report.parent.mkdir(parents=True)
            report.write_text("<p>Archived paper</p>", encoding="utf-8")
            keywords = root / "state" / "keywords" / "keywords_cache.json"
            keywords.parent.mkdir()
            keywords.write_text("{}", encoding="utf-8")
            database = root / "state" / "history" / "custom.db"
            store = DailyResearchStore(database)
            store.set_app_state("seed", "backed up")
            store._connect().close()

            sync = _sync_shell(root, legacy=False)
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            sync._base_url = "https://dav.example.test"

            with ExitStack() as patches:
                patches.enter_context(patch("utils.config_io.PROJECT_ROOT", root))
                if thin_webui:
                    patches.enter_context(patch.dict(sys.modules, {"config": None}))
                else:
                    worker_settings = Settings(PROJECT_ROOT=root)
                    worker_settings.load_from_search_config(config_path)
                    patches.enter_context(patch("config.settings", worker_settings))
                upload = sync.sync_all(direction="upload", include_reports=True)
                self.assertEqual(upload["success"], upload["total"])
                expected = [
                    "configs/config.json",
                    "data/keywords/",
                    "data/reports/",
                    "data/daily_research/daily_research.db",
                ]
                manifest = json.loads(server.files[sync._remote(".adr-snapshots/current.json")])
                self.assertEqual(set(manifest["artifacts"]), set(expected))

                # Restoring the config changes the target paths for the data
                # downloaded by this same operation.
                prior_config = json.dumps({
                    "paths": {"data_dir": "previous"},
                    "daily_research": {"db_path": "state/history/custom.db"},
                })
                config_path.write_text(prior_config, encoding="utf-8")
                if not thin_webui:
                    worker_settings.load_from_search_config(config_path)
                with database_restore_activity_gate(data_dir=root / "previous"):
                    with self.assertRaisesRegex(RuntimeError, "有运行中的任务"):
                        sync.sync_all(direction="download", include_reports=True)
                self.assertEqual(config_path.read_text(encoding="utf-8"), prior_config)

                keywords.unlink()
                report.unlink()
                database.unlink()

                download = sync.sync_all(direction="download", include_reports=True)
                if not thin_webui:
                    self.assertEqual(worker_settings.DATA_DIR, root / "previous")

            self.assertEqual(download["success"], download["total"])
            self.assertTrue(database.is_file())
            restored = DailyResearchStore(database)
            try:
                self.assertEqual(restored.get_app_state("seed"), "backed up")
            finally:
                restored._connect().close()
            self.assertEqual(report.read_text(encoding="utf-8"), "<p>Archived paper</p>")
            self.assertEqual(keywords.read_text(encoding="utf-8"), "{}")
            self.assertFalse((root / "data").exists())
            self.assertEqual({path.name for path in (root / "previous").iterdir()}, {"run"})
            self.assertEqual(list(config_path.parent.glob("*.download")), [])

    def test_interrupted_snapshot_update_keeps_previous_database_and_reports_together(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            options = dict(include_configs=False, include_keywords=False, include_reports=True)
            report = paths.reports_dir / "report.html"
            report.parent.mkdir(parents=True)
            report.write_text("old report", encoding="utf-8")
            DailyResearchStore(paths.database).set_app_state("fixture", "old")
            manifest_path = sync._remote(".adr-snapshots/current.json")
            self.assertTrue(sync.sync_all(**options)["ok"])
            previous = server.files[manifest_path]

            DailyResearchStore(paths.database).set_app_state("fixture", "new")
            report.write_text("new report", encoding="utf-8")
            report_digest = hashlib.sha256(report.read_bytes()).hexdigest()
            remote_new_report = sync._remote(sync._object_path(report_digest))
            server.move_failed.add(remote_new_report)
            self.assertFalse(sync.sync_all(**options)["ok"])
            self.assertEqual(server.files[manifest_path], previous)
            server.move_failed.clear()
            server.move_failed.add(manifest_path)
            failed = sync.sync_all(**options)
            self.assertFalse(failed["ok"])
            self.assertEqual(failed["success"], 0)
            self.assertEqual(server.files[manifest_path], previous)
            self.assertTrue(sync.sync_all(direction="download", **options)["ok"])
            self.assertEqual(report.read_text(encoding="utf-8"), "old report")
            self.assertEqual(DailyResearchStore(paths.database).get_app_state("fixture"), "old")

            old_report = json.loads(previous)["artifacts"]["data/reports/"][0]
            remote_report = sync._remote(sync._object_path(old_report["sha256"]))
            server.files[remote_report] = b"bad report"
            report.write_text("local report", encoding="utf-8")
            self.assertFalse(sync.sync_all(direction="download", **options)["ok"])
            self.assertEqual(report.read_text(encoding="utf-8"), "local report")

    def test_upload_pairs_staged_config_with_its_storage_paths_during_settings_save(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch.dict(sys.modules, {"config": None}):
            root = Path(temp_dir)
            config_file = root / "runtime" / "config.json"
            config_file.parent.mkdir()
            for name in ("before", "after"):
                report = root / name / "reports" / f"{name}.html"
                report.parent.mkdir(parents=True)
                report.write_text(name, encoding="utf-8")
            config_file.write_text('{"paths":{"data_dir":"before"}}', encoding="utf-8")
            sync = _sync_shell(root, legacy=False)
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            sources = sync._snapshot_sources

            def change_after_resolving_paths(*args):
                config_file.write_text('{"paths":{"data_dir":"after"}}', encoding="utf-8")
                return sources(*args)

            with patch.object(sync, "_snapshot_sources", side_effect=change_after_resolving_paths):
                result = sync.sync_all(include_reports=True, include_history=False, include_keywords=False)
            self.assertTrue(result["ok"])
            manifest = json.loads(server.files[sync._remote(".adr-snapshots/current.json")])["artifacts"]
            config_hash = manifest["configs/config.json"][0]["sha256"]
            stored = json.loads(server.files[sync._remote(sync._object_path(config_hash))])
            self.assertEqual(stored["paths"]["data_dir"], "before")
            self.assertEqual([item["path"] for item in manifest["data/reports/"]], ["before.html"])

    def test_legacy_fallback_and_committed_archive_retention(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            request = dict(include_configs=False, include_history=False, include_keywords=False, include_reports=True)
            legacy_dir = sync._remote("data/reports")
            server.directories.add(legacy_dir)
            server.files[f"{legacy_dir}/report.html"] = b"legacy report"
            local_report = paths.reports_dir / "report.html"
            self.assertTrue(sync.sync_all(direction="download", **request)["ok"])
            self.assertEqual(local_report.read_bytes(), b"legacy report")
            local_report.write_bytes(b"new snapshot")
            self.assertTrue(sync.sync_all(**request)["ok"])

            local_report.unlink()
            self.assertTrue(sync.sync_all(**request)["ok"])
            self.assertTrue(sync.sync_all(direction="download", **request)["ok"])
            self.assertEqual(local_report.read_bytes(), b"new snapshot")
            self.assertTrue(sync.sync_all(direction="download", legacy_backup=True, **request)["ok"])
            self.assertEqual(local_report.read_bytes(), b"legacy report")

    def test_oversized_snapshot_fails_before_upload_or_restore_of_objects(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            options = dict(include_configs=False, include_history=False, include_keywords=False, include_reports=True)
            first = paths.reports_dir / "first.html"
            second = paths.reports_dir / "second.html"
            first.parent.mkdir(parents=True)
            first.write_bytes(b"12345678")
            self.assertTrue(sync.sync_all(**options)["ok"])
            manifest = sync._remote(".adr-snapshots/current.json")
            original = server.files.copy()

            for size in (9, 5):  # Per-file limit first, then combined limit.
                second.write_bytes(bytes(size))
                server.calls.clear()
                with (
                    patch("utils.webdav_sync.MAX_WEBDAV_FILE_DOWNLOAD_BYTES", 8),
                    patch("utils.webdav_sync.MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES", 12),
                ):
                    rejected = sync.sync_all(**options)
                self.assertFalse(rejected["ok"])
                self.assertEqual(rejected["error_code"], "backup_too_large")
                self.assertFalse(any(method in {"PUT", "MOVE"} for method, *_ in server.calls))
                self.assertEqual(server.files, original)

            self.assertTrue(sync.sync_all(**options)["ok"])
            first.write_bytes(b"local")
            server.calls.clear()
            with patch("utils.webdav_sync.MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES", 12):
                rejected = sync.sync_all(direction="download", **options)
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["error_code"], "backup_too_large")
            self.assertEqual(server.calls, [("GET", manifest, None)])
            self.assertEqual(first.read_bytes(), b"local")

    def test_sync_reads_existing_report_manifests_and_limits_selected_scopes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda *args, **kwargs: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            config = root / "runtime" / "config.json"
            config.parent.mkdir()
            config.write_text("{}\n", encoding="utf-8")
            report = paths.reports_dir / "report.html"
            report.parent.mkdir(parents=True)
            report.write_bytes(b"12345678901")
            options = dict(include_history=False, include_keywords=False)
            manifest = sync._remote(".adr-snapshots/current.json")
            with patch("utils.webdav_sync.MAX_WEBDAV_TOTAL_DOWNLOAD_BYTES", 12):
                self.assertTrue(sync.sync_all(**options, include_configs=False, include_reports=True)["ok"])
                document = json.loads(server.files[manifest])
                document["artifacts"]["data/reports/"][0]["modified_at"] = 1_700_000_000
                encoded = json.dumps(document).encode()
                archived = sync._remote(f".adr-snapshots/versions/{hashlib.sha256(encoded).hexdigest()}.json")
                server.files[manifest] = server.files[archived] = encoded

                self.assertTrue(sync.sync_all(**options, include_configs=True, include_reports=False)["ok"])
                result = sync.sync_all(direction="download", **options, include_configs=True, include_reports=True)
                self.assertEqual(result["error_code"], "backup_too_large")
                report.write_bytes(b"local")
                self.assertTrue(sync.sync_all(direction="download", **options, include_configs=False, include_reports=True)["ok"])
                self.assertEqual(report.read_bytes(), b"12345678901")
                self.assertEqual(server.files[archived], encoded)

    def test_snapshot_rejects_missing_retained_objects_and_repairs_bad_digests(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            options = dict(include_configs=False, include_history=False, include_keywords=False, include_reports=True)
            report = paths.reports_dir / "report.html"
            report.parent.mkdir(parents=True)
            report.write_bytes(b"good")
            report_hash = hashlib.sha256(b"good").hexdigest()
            manifest = sync._remote(".adr-snapshots/current.json")
            remote = sync._remote(sync._object_path(report_hash))
            self.assertTrue(sync.sync_all(**options)["ok"])
            before = server.files[manifest]

            report.unlink()
            del server.files[remote]
            rejected = sync.sync_all(**options)
            self.assertFalse(rejected["ok"])
            self.assertEqual(rejected["error_code"], "backup_object_unavailable")
            self.assertEqual(server.files[manifest], before)
            report.write_bytes(b"good")
            self.assertTrue(sync.sync_all(**options)["ok"])
            self.assertEqual(server.files[remote], b"good")

            server.files[remote] = b"bad!"
            self.assertFalse(sync.sync_all(direction="download", **options)["ok"])
            self.assertEqual(report.read_bytes(), b"good")
            self.assertTrue(sync.sync_all(**options)["ok"])
            self.assertEqual(server.files[remote], b"good")
            self.assertTrue(sync.sync_all(direction="download", **options)["ok"])

    def test_automatic_sync_reuses_recent_verification_until_expiry_or_repair(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            selection = dict(include_configs=False, include_history=False, include_keywords=False, include_reports=True)
            report = paths.reports_dir / "report.html"
            report.parent.mkdir(parents=True)
            report.write_bytes(b"good")
            manifest = sync._remote(".adr-snapshots/current.json")
            digest = hashlib.sha256(b"good").hexdigest()
            remote = sync._remote(sync._object_path(digest))

            self.assertTrue(sync.sync_all(automatic=True, **selection)["ok"])
            self.assertTrue(sync.sync_all(automatic=True, **selection)["ok"])
            server.calls.clear()
            self.assertTrue(sync.sync_all(automatic=True, **selection)["ok"])
            self.assertEqual(server.calls, [("GET", manifest, None)])

            with sync._snapshot_repair_index(paths.data_dir) as index:
                index.execute("UPDATE snapshot_verifications SET verified_at = 0")
            self.assertTrue(sync.sync_all(automatic=True, **selection)["ok"])
            self.assertTrue(any(method == "PROPFIND" for method, *_ in server.calls))
            server.calls.clear()
            self.assertTrue(sync.sync_all(**selection)["ok"])
            self.assertTrue(any(method == "PROPFIND" for method, *_ in server.calls))

            server.files[remote] = b"bad!"
            self.assertFalse(sync.sync_all(direction="download", **selection)["ok"])
            self.assertTrue(sync.sync_all(automatic=True, **selection)["ok"])
            self.assertEqual(server.files[remote], b"good")

    def test_snapshot_handles_case_renames_and_replaced_archive_paths(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            sync._http = sync.client = server = _ArchiveDAVSession(self._dav_directory_xml)
            options = dict(include_configs=False, include_history=False, include_keywords=False, include_reports=True)
            reports = paths.reports_dir
            for name in ("Old/one.html", "Old/retained.html", "plain", "nested/item.html"):
                report = reports / name
                report.parent.mkdir(parents=True, exist_ok=True)
                report.write_text(name, encoding="utf-8")
            self.assertTrue(sync.sync_all(**options)["ok"])

            (reports / "Old" / "retained.html").unlink()
            (reports / "Old").rename(reports / "middle")
            (reports / "middle").rename(reports / "old")
            (reports / "plain").unlink()
            (reports / "plain").mkdir()
            (reports / "plain" / "item.html").write_text("new file", encoding="utf-8")
            (reports / "nested" / "item.html").unlink()
            (reports / "nested").rmdir()
            (reports / "nested").write_text("new standalone file", encoding="utf-8")
            self.assertTrue(sync.sync_all(**options)["ok"])

            manifest = json.loads(server.files[sync._remote(".adr-snapshots/current.json")])
            keys = {item["path"] for item in manifest["artifacts"]["data/reports/"]}
            self.assertEqual(keys, {"old/one.html", "old/retained.html", "plain/item.html", "nested"})
            self.assertTrue(sync.sync_all(direction="download", **options)["ok"])
            self.assertEqual((reports / "old" / "retained.html").read_text(), "Old/retained.html")

    def test_snapshot_retries_a_manifest_changed_by_another_installation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            server = _ArchiveDAVSession(self._dav_directory_xml)

            def installation(name):
                project = root / name
                sync = _sync_shell(project, legacy=False)
                paths = sync._local_storage_paths(project / "state")
                sync._local_storage_paths = lambda: paths
                sync._base_url = "https://dav.example.test"
                sync._http = sync.client = server
                return sync, paths

            first, first_paths = installation("first")
            other, other_paths = installation("other")
            initial = first_paths.reports_dir / "before.html"
            initial.parent.mkdir(parents=True)
            initial.write_bytes(b"first report")
            requested = dict(include_configs=False, include_history=False)
            self.assertTrue(first.sync_all(**requested, include_reports=True, include_keywords=False)["ok"])
            initial.write_bytes(b"updated report")
            keyword = other_paths.data_dir / "keywords" / "keywords.json"
            keyword.parent.mkdir(parents=True)
            keyword.write_bytes(b"{}")
            manifest = first._remote(".adr-snapshots/current.json")

            def replace_between_read_and_move(destination, _content):
                if destination == manifest:
                    server.before_move = lambda *_: None
                    self.assertTrue(other.sync_all(**requested, include_keywords=True)["ok"])

            server.before_move = replace_between_read_and_move
            self.assertTrue(first.sync_all(**requested, include_reports=True, include_keywords=False)["ok"])
            items = json.loads(server.files[manifest])["artifacts"]
            self.assertEqual(set(items), {"data/reports/", "data/keywords/"})
            report_hash = items["data/reports/"][0]["sha256"]
            self.assertEqual(server.files[first._remote(first._object_path(report_hash))], b"updated report")

    def test_manifest_update_requires_a_lock_when_the_server_omits_etag(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            sync = _sync_shell(root, legacy=False)
            paths = sync._local_storage_paths(root / "state")
            sync._local_storage_paths = lambda: paths
            sync._base_url = "https://dav.example.test"
            server = _ArchiveDAVSession(self._dav_directory_xml)
            server.use_etag = False
            sync._http = sync.client = server
            report = paths.reports_dir / "before.html"
            report.parent.mkdir(parents=True)
            report.write_bytes(b"first report")
            options = dict(include_configs=False, include_history=False, include_reports=True, include_keywords=False)
            self.assertTrue(sync.sync_all(**options)["ok"])
            remote = sync._remote(".adr-snapshots/current.json")
            previous = server.files[remote]
            report.write_bytes(b"updated report")
            self.assertEqual(sync.sync_all(**options)["error_code"], "backup_lock_unavailable")
            self.assertEqual(server.files[remote], previous)
            server.allow_lock = True
            self.assertTrue(sync.sync_all(**options)["ok"])
            self.assertNotEqual(server.files[remote], previous)
            self.assertEqual(server.locks, {})

    def test_unsafe_webdav_config_download_keeps_the_existing_config(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "runtime" / "config.json"
            config_path.parent.mkdir(parents=True)
            config_path.write_text('{"old": true}\n', encoding="utf-8")
            remote_content = '{paths: {reports: "../outside"}}'
            remote_file = root / "unsafe-config-response"
            remote_file.write_text(remote_content, encoding="utf-8")

            sync = _sync_shell(root)
            sync._base_url = "https://dav.example.test"
            sync._http = _FakeDownloadSession(remote_file)
            sync._check_remote = lambda _remote: True
            sync._remote = lambda relative: relative

            with patch.dict(sys.modules, {"config": None}):
                result = sync.download_configs()

            self.assertFalse(result["configs/config.json"])
            self.assertEqual(config_path.read_text(encoding="utf-8"), '{"old": true}\n')

    def test_controlled_directory_download_never_uses_client_pull(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            listing = self._dav_directory_xml("data/history", [("seen.json", False, 2)])
            sync = self._directory_sync_shell(
                root,
                [
                    _StreamingResponse(207, listing),
                    _StreamingResponse(200, b"{}", {"Content-Length": "2"}),
                ],
            )

            downloaded = sync._download_directory_safely("data/history", root / "history")

            self.assertEqual(downloaded, 2)
            self.assertEqual((root / "history" / "seen.json").read_bytes(), b"{}")
            self.assertEqual(sync._http.calls[0][0][0], "PROPFIND")
            self.assertEqual(sync._http.calls[1][0][0], "GET")

    def test_controlled_directory_download_rejects_traversal_before_writing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            listing = self._dav_directory_xml("data/history", [("%2e%2e", False, 4)])
            sync = self._directory_sync_shell(root, [_StreamingResponse(207, listing)])
            local_dir = root / "history"

            with self.assertRaisesRegex(ValueError, "不安全|目录外"):
                sync._download_directory_safely("data/history", local_dir)

            self.assertFalse((root / "outside.txt").exists())
            self.assertEqual(list(local_dir.iterdir()), [])

    def test_controlled_directory_download_rejects_cross_platform_filename_collisions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            listing = self._dav_directory_xml(
                "data/history",
                [("State.json", False, 1), ("state.json", False, 1)],
            )
            sync = self._directory_sync_shell(root, [_StreamingResponse(207, listing)])

            with self.assertRaisesRegex(ValueError, "重复目录项"):
                sync._download_directory_safely("data/history", root / "history")

    def test_controlled_directory_download_rejects_server_length_mismatch_without_replacing_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            local_dir = root / "history"
            local_dir.mkdir()
            target = local_dir / "state.json"
            target.write_text("old", encoding="utf-8")
            listing = self._dav_directory_xml("data/history", [("state.json", False, 5)])
            sync = self._directory_sync_shell(
                root,
                [
                    _StreamingResponse(207, listing),
                    _StreamingResponse(200, b"new", {"Content-Length": "3"}),
                ],
            )

            with self.assertRaisesRegex(RuntimeError, "长度与 PROPFIND 声明不一致"):
                sync._download_directory_safely("data/history", local_dir)

            self.assertEqual(target.read_text(encoding="utf-8"), "old")
            self.assertEqual(list(local_dir.glob("*.download")), [])

    def test_controlled_directory_download_rejects_symlink_destination(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            local_dir = root / "history"
            local_dir.mkdir()
            outside = root / "outside.txt"
            outside.write_text("outside", encoding="utf-8")
            (local_dir / "state.json").symlink_to(outside)
            listing = self._dav_directory_xml("data/history", [("state.json", False, 2)])
            sync = self._directory_sync_shell(root, [_StreamingResponse(207, listing)])

            with self.assertRaisesRegex(ValueError, "符号链接"):
                sync._download_directory_safely("data/history", local_dir)

            self.assertEqual(outside.read_text(encoding="utf-8"), "outside")

    def test_remote_root_and_base_url_reject_traversal_credentials_and_query_syntax(self):
        self.assertEqual(
            normalize_webdav_remote_path(" /research/physics/ "), "research/physics"
        )
        self.assertEqual(
            normalize_webdav_base_url("https://dav.example.test/dav/root/"),
            "https://dav.example.test/dav/root",
        )
        for unsafe_path in ("../other", "data/%2e%2e/private", "a/%252e%252e/b", "a?x=1"):
            with self.subTest(unsafe_path=unsafe_path):
                with self.assertRaisesRegex(ValueError, "WebDAV 远程路径"):
                    normalize_webdav_remote_path(unsafe_path)
        for unsafe_url in (
            "https://user:pass@dav.example.test/root",
            "https://dav.example.test/root?token=1",
            "https://dav.example.test/root#fragment",
        ):
            with self.subTest(unsafe_url=unsafe_url):
                with self.assertRaisesRegex(ValueError, "WebDAV URL"):
                    normalize_webdav_base_url(unsafe_url)

    def test_propfind_is_bounded_non_redirecting_and_closes_response(self):
        sync = WebDAVSync.__new__(WebDAVSync)
        sync._base_url = "https://dav.example.test/root"
        response = _PropfindResponse(207)
        sync._http = _PropfindSession(response)

        self.assertTrue(sync._check_remote("workspace/report"))
        args, kwargs = sync._http.calls[0]
        self.assertEqual(args, ("PROPFIND", "https://dav.example.test/root/workspace/report"))
        self.assertEqual(kwargs["headers"], {"Depth": "0"})
        self.assertEqual(kwargs["timeout"], DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS)
        self.assertFalse(kwargs["allow_redirects"])
        self.assertTrue(response.closed)

    def test_ensure_remote_dir_fails_when_mkdir_cannot_be_confirmed(self):
        sync = WebDAVSync.__new__(WebDAVSync)
        sync._check_remote = lambda _remote: False
        sync.client = type("Client", (), {"mkdir": lambda *_args, **_kwargs: None})()

        self.assertFalse(sync._ensure_remote_dir("workspace/reports/"))

    def test_constructor_sets_timeout_and_proxy_on_both_webdav_sessions(self):
        with patch.dict(
            sys.modules,
            {
                "webdav3": type("Module", (), {})(),
                "webdav3.client": type("Module", (), {"Client": _WebDavLibraryClient})(),
            },
        ):
            sync = WebDAVSync(
                "https://dav.example.test/root/",
                "user",
                "password",
                remote_path="research",
                proxy_url="http://proxy.example.test:3128",
            )

        expected_proxy = {
            "http": "http://proxy.example.test:3128",
            "https": "http://proxy.example.test:3128",
        }
        self.assertEqual(sync.client.options["webdav_timeout"], DEFAULT_WEBDAV_REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(sync.client.session.proxies, expected_proxy)
        self.assertEqual(sync._http.proxies, expected_proxy)

    def test_scheduled_cron_matching_supports_ranges_steps_names_and_cron_day_rules(self):
        self.assertTrue(
            cron_schedule_matches("*/15 8-18 * jan,jun mon-fri", datetime(2026, 6, 1, 9, 15))
        )
        self.assertFalse(
            cron_schedule_matches("*/15 8-18 * jan,jun mon-fri", datetime(2026, 6, 1, 9, 14))
        )
        self.assertTrue(cron_schedule_matches("0 8 2 * mon", datetime(2026, 6, 1, 8, 0)))
        self.assertTrue(cron_schedule_matches("0 8 2 * mon", datetime(2026, 6, 2, 8, 0)))
        self.assertEqual(validate_cron_schedule("@hourly"), "0 * * * *")
        with self.assertRaisesRegex(ValueError, "5 个字段"):
            validate_cron_schedule("0 8 * *")
        with self.assertRaisesRegex(ValueError, "超出范围"):
            validate_cron_schedule("61 8 * * *")

    def test_latest_cron_match_handles_missed_years_and_calendar_rules(self):
        start = datetime(2020, 1, 1)
        end = datetime(2027, 12, 31, 23, 11)
        self.assertEqual(latest_cron_schedule_match("* * * * *", start, end), end)
        self.assertEqual(
            latest_cron_schedule_match("15 8 29 feb *", start, end),
            datetime(2024, 2, 29, 8, 15),
        )
        self.assertEqual(
            latest_cron_schedule_match("0 8 1 * 7", datetime(2026, 6, 1), datetime(2026, 6, 8)),
            datetime(2026, 6, 7, 8),
        )
        self.assertIsNone(latest_cron_schedule_match("0 0 31 feb *", start, end))

    def test_scheduled_sync_is_idempotent_and_retries_without_daily_report_state(self):
        store = self._store()
        settings = self._settings(
            WEBDAV_SYNC_MODE="scheduled",
            WEBDAV_CRON_SCHEDULE="0 23 * * *",
        )
        now = datetime(2026, 8, 12, 23, 0)
        calls = []

        def offline(_log):
            calls.append("offline")
            raise RuntimeError("remote offline")

        first = run_scheduled_webdav_sync(
            now,
            store=store,
            settings_override=settings,
            sync_callable=offline,
        )
        self.assertEqual(first["matched"], True)
        self.assertEqual(first["queued"], True)
        self.assertEqual(first["claimed"], 1)
        self.assertEqual(first["deferred"], 1)
        task_key = "webdav_scheduled:202608122300"
        failed_task = store.get_maintenance_task(task_key)
        self.assertEqual(failed_task["status"], "pending")
        self.assertEqual(failed_task["attempt_count"], 1)

        # A duplicate cron invocation in the same minute cannot queue or call
        # WebDAV again before the persisted retry delay is due.
        duplicate = run_scheduled_webdav_sync(
            now,
            store=store,
            settings_override=settings,
            sync_callable=offline,
        )
        self.assertEqual(duplicate["queued"], False)
        self.assertEqual(duplicate["claimed"], 0)
        self.assertEqual(calls, ["offline"])

        with store._connect() as conn:
            conn.execute(
                "UPDATE maintenance_outbox SET next_attempt_at = ? WHERE task_key = ?",
                ("2000-01-01T00:00:00", task_key),
            )

        succeeded = run_scheduled_webdav_sync(
            datetime(2026, 8, 12, 23, 1),
            store=store,
            settings_override=settings,
            sync_callable=lambda _log: {"results": {"snapshot": True}},
        )
        self.assertEqual(succeeded["matched"], False)
        self.assertEqual(succeeded["claimed"], 1)
        self.assertEqual(succeeded["completed"], 1)
        self.assertEqual(store.get_maintenance_task(task_key)["status"], "completed")

    def test_scheduled_sync_does_not_enqueue_when_mode_is_not_scheduled(self):
        store = self._store()
        settings = self._settings(WEBDAV_SYNC_MODE="after_report")
        result = run_scheduled_webdav_sync(
            datetime(2026, 8, 12, 23, 0),
            store=store,
            settings_override=settings,
            sync_callable=lambda _log: self.fail("should not sync"),
        )
        self.assertEqual(result, {
            "enabled": False,
            "matched": False,
            "queued": False,
            "claimed": 0,
            "completed": 0,
            "deferred": 0,
        })

    def test_scheduled_sync_keeps_existing_tasks_pending_after_mode_change(self):
        store = self._store()
        store.enqueue_maintenance_task(
            "webdav_scheduled:202608122300", {"task_type": "webdav_scheduled"}
        )
        settings = self._settings(WEBDAV_SYNC_MODE="manual")
        result = run_scheduled_webdav_sync(
            datetime(2026, 8, 12, 23, 1),
            store=store,
            settings_override=settings,
            sync_callable=lambda _log: self.fail("should not sync"),
        )
        self.assertEqual(result["claimed"], 0)
        self.assertEqual(
            store.get_maintenance_task("webdav_scheduled:202608122300")["status"], "pending"
        )


class WebDAVSchedulerEntrypointTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "runtime").mkdir()
        self.config_path = self.root / "runtime" / "config.json"
        self.webdav = {
            "enabled": True,
            "sync_mode": "scheduled",
            "cron_schedule": "0 23 * * *",
        }
        self._save_config()
        self.settings = _scheduler_settings(self.root)
        settings_patch = patch("config.settings", self.settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        self.now = datetime(2026, 8, 12, 23, 0)
        self.clock = self.root / "data" / "run" / ".webdav_scheduler.json"

    def _save_config(self, **changes):
        self.webdav.update(changes)
        self.config_path.write_text(json.dumps({"webdav": self.webdav}), encoding="utf-8")

    def _main(self, current=None, transfer=None):
        if transfer is None:
            transfer = lambda _log: {"results": {"snapshot": True}}
        with patch.object(
            webdav_scheduler, "_current_minute", return_value=current or self.now
        ), patch("utils.webdav_sync.sync_scheduled", side_effect=transfer):
            return webdav_scheduler.main()

    def _store(self):
        if self.settings.WEBDAV_SYNC_MODE == "scheduled":
            return webdav_scheduler._scheduled_store(self.settings.DATA_DIR, self.settings.DAILY_RESEARCH_DB_PATH)
        return DailyResearchStore(self.settings.DAILY_RESEARCH_DB_PATH)

    def test_scheduled_receipts_migrate_and_keep_the_research_snapshot_unchanged(self):
        from utils.backup import _create_consistent_snapshot

        database = self.settings.DAILY_RESEARCH_DB_PATH
        history = DailyResearchStore(database)
        key = "webdav_scheduled:202608122259"
        history.enqueue_maintenance_task(key, {"task_type": "webdav_scheduled"})
        first = self.root / "before.sqlite"
        second = self.root / "after.sqlite"
        _create_consistent_snapshot(database, first)
        self.assertEqual(self._main(), 0)
        _create_consistent_snapshot(database, second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(self._store().get_maintenance_task(key)["status"], "completed")

    def _join(self, process, timeout=5):
        process.join(timeout)
        if process.is_alive():
            process.terminate()
            process.join(5)
            self.fail("synthetic scheduler process remained blocked")
        self.assertEqual(process.exitcode, 0)

    def test_disabled_or_other_modes_clear_clock_before_loading_database_or_import_gate(self):
        for changes in (
            {"enabled": False},
            {"enabled": True, "sync_mode": "manual"},
            {"enabled": True, "sync_mode": "after_report"},
        ):
            with self.subTest(changes=changes):
                self.clock.parent.mkdir(parents=True, exist_ok=True)
                self.clock.write_text("old plan", encoding="utf-8")
                self._save_config(**changes)
                self.settings.load_from_search_config()
                with patch("utils.run_lock.legacy_import_activity_gate") as gate, patch(
                    "utils.daily_research_store.DailyResearchStore"
                ) as store:
                    self.assertEqual(self._main(), 0)
                gate.assert_not_called()
                store.assert_not_called()
                self.assertFalse(self.clock.exists())

    def test_after_report_only_ignores_scheduled_mode(self):
        with patch("utils.daily_research_store.DailyResearchStore") as store:
            self.assertEqual(webdav_scheduler.main(after_report_only=True), 0)
        store.assert_not_called()
        self.assertFalse(self.clock.exists())

    def test_standalone_report_finishes_with_one_outbox_tick(self):
        import main as cli

        self._save_config(sync_mode="after_report")
        self.settings.load_from_search_config()
        with (
            patch.object(cli, "settings", self.settings),
            patch.object(cli, "_run_mode", return_value=3),
            patch.object(webdav_scheduler, "main") as tick,
        ):
            self.assertEqual(cli.main([], finish_after_report_sync=False), 3)
            tick.assert_not_called()
            self.assertEqual(cli.main([], finish_after_report_sync=True), 3)
            tick.assert_called_once_with(after_report_only=True)

    def test_after_report_tick_batches_due_receipts_and_retries_independently(self):
        self._save_config(sync_mode="after_report")
        self.settings.load_from_search_config()
        store = self._store()
        keys = []
        for _ in range(3):
            run_id = store.start_run(0)
            task = after_report_sync_maintenance_entry(run_id)
            store.finalize_report_delivery(run_id, {}, {}, maintenance_entries=[task])
            keys.append(task["task_key"])

        with store._connect() as connection:
            connection.execute(
                "UPDATE maintenance_outbox SET attempt_count = 2 WHERE task_key = ?", (keys[0],)
            )
            connection.execute(
                "UPDATE maintenance_outbox SET next_attempt_at = ? WHERE task_key = ?",
                ("2099-01-01T00:00:00", keys[2]),
            )
        with patch("utils.webdav_sync.sync_after_report", side_effect=RuntimeError("offline")) as failed:
            self.assertEqual(self._main(), 0)
            failed.assert_called_once()

        old, recent, deferred = [store.get_maintenance_task(key) for key in keys]
        self.assertEqual([task["status"] for task in (old, recent, deferred)], ["pending"] * 3)
        self.assertEqual([task["attempt_count"] for task in (old, recent, deferred)], [3, 1, 0])
        self.assertGreater(old["next_attempt_at"], recent["next_attempt_at"])

        with store._connect() as connection:
            connection.executemany(
                "UPDATE maintenance_outbox SET next_attempt_at = ? WHERE task_key = ?",
                [("2000-01-01T00:00:00", key) for key in keys[:2]],
            )
        with patch("utils.webdav_sync.sync_after_report", return_value={"results": {"snapshot": True}}) as uploaded:
            self.assertEqual(self._main(self.now + timedelta(minutes=1)), 0)
            self.assertEqual(self._main(self.now + timedelta(minutes=2)), 0)
            uploaded.assert_called_once()
        self.assertEqual([store.get_maintenance_task(k)["status"] for k in keys], ["completed", "completed", "pending"])
        self.assertFalse(self.clock.exists())

    def test_main_queues_matching_minute_once_and_writes_clock_as_current_user(self):
        transfers = []
        transfer = lambda _log: transfers.append(True) or {"results": {"snapshot": True}}
        self.assertEqual(self._main(transfer=transfer), 0)
        self.assertEqual(self._main(transfer=transfer), 0)
        self.assertEqual(transfers, [True])
        task = self._store().get_maintenance_task("webdav_scheduled:202608122300")
        self.assertEqual(task["status"], "completed")
        self.assertEqual(json.loads(self.clock.read_text())["next_minute"], "2026-08-12T23:01:00")
        self.assertEqual(self.clock.stat().st_uid, os.getuid())
        self.assertEqual(self.clock.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.clock.parent.glob(f"{self.clock.name}.*")), [])

    def test_main_retries_persisted_failure_on_a_nonmatching_minute(self):
        def offline(_log):
            raise RuntimeError("synthetic remote offline")

        self.assertEqual(self._main(transfer=offline), 0)
        store = self._store()
        key = "webdav_scheduled:202608122300"
        self.assertEqual(store.get_maintenance_task(key)["status"], "pending")
        with store._connect() as connection:
            connection.execute(
                "UPDATE maintenance_outbox SET next_attempt_at = ? WHERE task_key = ?",
                ("2000-01-01T00:00:00", key),
            )
        self.assertEqual(self._main(self.now + timedelta(minutes=1)), 0)
        task = store.get_maintenance_task(key)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["attempt_count"], 2)

    def test_busy_import_gate_defers_and_queues_the_latest_matching_minute(self):
        from utils.run_lock import legacy_import_activity_gate

        self._save_config(cron_schedule="0,2 23 * * *")
        self.settings.load_from_search_config()
        with legacy_import_activity_gate(exclusive=True):
            self.assertEqual(self._main(), 0)
        self.assertFalse(self.settings.DAILY_RESEARCH_DB_PATH.exists())
        self.assertEqual(json.loads(self.clock.read_text())["next_minute"], self.now.isoformat())
        transfers = []
        def upload(_log):
            transfers.append(True)
            return {"results": {"snapshot": True}}
        self.assertEqual(self._main(self.now + timedelta(minutes=3), transfer=upload), 0)
        self.assertEqual(transfers, [True])
        store = self._store()
        self.assertEqual(store.get_maintenance_task("webdav_scheduled:202608122302")["status"], "completed")
        self.assertIsNone(store.get_maintenance_task("webdav_scheduled:202608122300"))
        self.assertIsNone(store.get_maintenance_task("webdav_scheduled:202608122301"))

    def test_database_restore_defers_without_entering_import_gate(self):
        with database_restore_activity_gate(exclusive=True, data_dir=self.settings.DATA_DIR):
            with patch("utils.run_lock.legacy_import_activity_gate") as gate:
                self.assertEqual(self._main(), 0)
            gate.assert_not_called()
        self.assertFalse(self.settings.DAILY_RESEARCH_DB_PATH.exists())
        self.assertTrue(self.clock.exists())
        self.assertEqual(self._main(), 0)

    def test_enqueue_failure_preserves_window_for_restart(self):
        self._save_config(cron_schedule="* * * * *")
        self.settings.load_from_search_config()
        self.clock.parent.mkdir(parents=True)
        webdav_scheduler._write_checkpoint(self.clock, "* * * * *", self.now)
        with patch.object(DailyResearchStore, "enqueue_maintenance_task", side_effect=RuntimeError("interrupted")):
            self.assertEqual(self._main(self.now + timedelta(minutes=2)), 1)
        self.assertEqual(json.loads(self.clock.read_text())["next_minute"], self.now.isoformat())
        self.assertEqual(self._main(self.now + timedelta(minutes=3)), 0)
        store = self._store()
        for minute in range(3):
            self.assertIsNone(store.get_maintenance_task(f"webdav_scheduled:20260812230{minute}"))
        self.assertEqual(store.get_maintenance_task("webdav_scheduled:202608122303")["status"], "completed")

    def test_one_successful_upload_covers_the_older_scheduled_backlog(self):
        store = self._store()
        old = [f"webdav_scheduled:older-{index:03d}" for index in range(103)]
        for key in old:
            store.enqueue_maintenance_task(key, {"task_type": "webdav_scheduled"})
        other = "webdav_after_report:synthetic"
        newer = "webdav_scheduled:newer"
        store.enqueue_maintenance_task(other, {"task_type": "webdav_after_report"})

        def upload(_log):
            store.enqueue_maintenance_task(newer, {"task_type": "webdav_scheduled"})
            return {"results": {"snapshot": True}}

        result = run_scheduled_webdav_sync(
            self.now, store=store, settings_override=self.settings, sync_callable=upload,
        )
        self.assertEqual(result["claimed"], 100)
        self.assertEqual(result["completed"], 104)
        self.assertTrue(all(store.get_maintenance_task(key)["status"] == "completed" for key in old))
        self.assertEqual(store.get_maintenance_task(newer)["status"], "pending")
        self.assertEqual(store.get_maintenance_task(other)["status"], "pending")

    def test_enqueue_committed_before_clock_write_failure_is_deduplicated_on_restart(self):
        original = webdav_scheduler._write_checkpoint
        writes = 0

        def write(*args, **kwargs):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise RuntimeError("synthetic clock interruption")
            return original(*args, **kwargs)

        with patch.object(webdav_scheduler, "_write_checkpoint", side_effect=write):
            self.assertEqual(self._main(), 1)
        self.assertEqual(self._store().get_maintenance_task("webdav_scheduled:202608122300")["status"], "pending")
        self.assertEqual(self._main(), 0)
        self.assertEqual(self._store().get_maintenance_task("webdav_scheduled:202608122300")["attempt_count"], 1)

    def test_real_flock_allows_one_transfer_and_duplicate_processes_exit(self):
        context = multiprocessing.get_context("fork")
        results = context.Queue()
        started, release = context.Event(), context.Event()
        leader = context.Process(
            target=_scheduler_process,
            args=(str(self.root), self.now, results, None, started, release),
        )
        leader.start()
        try:
            self.assertTrue(started.wait(5))
            duplicates = [
                context.Process(target=_scheduler_process, args=(str(self.root), self.now, results))
                for _ in range(3)
            ]
            for duplicate in duplicates:
                duplicate.start()
            for duplicate in duplicates:
                self._join(duplicate, timeout=2)
            self.assertTrue(leader.is_alive())
            self.assertEqual([results.get(timeout=2) for _ in duplicates], [0, 0, 0])
        finally:
            release.set()
            self._join(leader)
        self.assertEqual(results.get(timeout=2), 0)
        self.assertEqual(self._store().get_maintenance_task("webdav_scheduled:202608122300")["attempt_count"], 1)

    def test_waiter_reads_real_runtime_file_and_cancels_disabled_or_changed_plan(self):
        from utils.run_lock import legacy_import_activity_gate

        context = multiprocessing.get_context("fork")
        for changes in (
            {"enabled": False},
            {"sync_mode": "manual"},
            {"cron_schedule": "1 23 * * *"},
        ):
            with self.subTest(changes=changes):
                self._save_config(enabled=True, sync_mode="scheduled", cron_schedule="0 23 * * *")
                self.settings.load_from_search_config()
                self.clock.unlink(missing_ok=True)
                results, started = context.Queue(), context.Event()
                with legacy_import_activity_gate(exclusive=True):
                    process = context.Process(
                        target=_scheduler_process,
                        args=(str(self.root), self.now, results, started),
                    )
                    process.start()
                    self.assertTrue(started.wait(5))
                    self._save_config(**changes)
                self._join(process)
                self.assertEqual(results.get(timeout=2), 0)
                if changes.get("cron_schedule"):
                    self.assertEqual(json.loads(self.clock.read_text())["schedule"], "1 23 * * *")
                else:
                    self.assertFalse(self.clock.exists())
                if not changes.get("cron_schedule"):
                    self.assertFalse(self.settings.DAILY_RESEARCH_DB_PATH.exists())
                if self.settings.DAILY_RESEARCH_DB_PATH.exists():
                    self.assertIsNone(self._store().get_maintenance_task("webdav_scheduled:202608122300"))



    def test_default_port_href_and_identity_download_and_no_proxy(self):
        from unittest.mock import MagicMock
        client = WebDAVSync(
            url="https://dav.example.test/dav/",
            username="u",
            password="p",
            remote_path="/arxiv/",
            proxy_url="http://127.0.0.1:7890",
            no_proxy="dav.example.test",
        )
        # no_proxy bypasses app and ambient proxies
        self.assertEqual(client._http.proxies.get("https"), "")
        self.assertEqual(client._http.proxies.get("http"), "")

        # Explicit default port :443 in PROPFIND href matches implicit https origin
        rel = client._href_to_remote_path(
            "https://dav.example.test:443/dav/arxiv/backup.db.gz", "arxiv"
        )
        self.assertEqual(rel, "arxiv/backup.db.gz")

        # Download requests Accept-Encoding: identity so .gz archives stay raw
        resp = MagicMock()
        resp.status_code = 200
        resp.headers = {"Content-Length": "4", "Content-Encoding": "identity"}
        resp.iter_content.return_value = [b"data"]
        client._http.request = MagicMock(return_value=resp)
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / "backup.db.gz"
            client._download_remote_file_to_path("arxiv/backup.db.gz", dest, maximum_bytes=1024)
        self.assertEqual(
            client._http.request.call_args.kwargs.get("headers"),
            {"Accept-Encoding": "identity"},
        )

if __name__ == "__main__":
    unittest.main()
