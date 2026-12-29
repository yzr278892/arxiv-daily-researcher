"""Container health checks stay local, permission-aware and task-safe."""

from contextlib import contextmanager, redirect_stdout
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.container_health import (  # noqa: E402
    ContainerHealthError,
    _check_worker_processes,
    _check_sqlite,
    _check_trigger_consumer,
    _check_writable_directory,
    _lightweight_worker_checks,
    _parse_args,
    _webui_checks,
    _worker_checks,
    main,
)


def _damage_data_page(database: Path) -> None:
    """Keep the SQLite header/schema valid but corrupt an ordinary table page."""
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE state (value TEXT)")
        connection.execute("INSERT INTO state VALUES ('synthetic data')")
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        root_page = connection.execute(
            "SELECT rootpage FROM sqlite_master WHERE name='state'"
        ).fetchone()[0]
    connection.close()
    with database.open("r+b") as stream:
        stream.seek((root_page - 1) * page_size)
        stream.write(b"\x00")


class ContainerHealthTests(unittest.TestCase):
    def test_manual_worker_requires_the_optional_zotero_clock(self):
        with patch.dict(os.environ, {"MODE": "manual"}, clear=False), patch(
            "utils.container_health._process_named",
            return_value=False,
        ):
            with self.assertRaisesRegex(ContainerHealthError, "cron daemon is not running"):
                _check_worker_processes("adr")

    def test_default_worker_health_check_uses_lightweight_liveness_checks(self):
        with patch("utils.container_health._check_worker_processes"), patch(
            "utils.container_health._drop_to_runtime_user"
        ), patch("utils.container_health._lightweight_worker_checks") as lightweight:
            _worker_checks("adr")

        lightweight.assert_called_once_with()

    def test_full_worker_diagnostic_remains_an_explicit_cli_option(self):
        self.assertFalse(_parse_args(["worker"]).full)
        self.assertTrue(_parse_args(["worker", "--full"]).full)

    def test_lightweight_worker_check_keeps_runtime_paths_and_queue_healthy(self):
        with tempfile.TemporaryDirectory() as temporary:
            project_root = Path(temporary)
            data_dir = project_root / "data"
            with patch("utils.container_health.PROJECT_ROOT", project_root), patch(
                "utils.container_health._check_writable_directory"
            ) as writable, patch(
                "utils.container_health._check_trigger_consumer"
            ) as trigger_consumer:
                _lightweight_worker_checks()

        self.assertEqual(
            {call.args[0] for call in writable.call_args_list},
            {
                data_dir,
                project_root / "logs",
                project_root / "configs",
                project_root / "runtime",
            },
        )
        trigger_consumer.assert_called_once_with(data_dir)

    def test_writable_directory_uses_and_removes_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            _check_writable_directory(directory)
            self.assertEqual(list(directory.iterdir()), [])

    def test_sqlite_quick_check_accepts_valid_database(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.db"
            with sqlite3.connect(database) as connection:
                connection.execute("CREATE TABLE state (value TEXT)")
            _check_sqlite(database)

    def test_sqlite_quick_check_rejects_corrupt_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.db"
            database.write_bytes(b"not a sqlite database")
            for full in (False, True):
                with self.subTest(full=full), self.assertRaises(ContainerHealthError):
                    _check_sqlite(database, full=full)

    def test_sqlite_checks_do_not_create_missing_database(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.db"
            for full in (False, True):
                with self.subTest(full=full):
                    _check_sqlite(database, full=full)
                    self.assertFalse(database.exists())

    def test_full_check_detects_data_damage_beyond_readable_schema(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.db"
            _damage_data_page(database)
            original = database.read_bytes()
            _check_sqlite(database, full=False)
            self.assertEqual(database.read_bytes(), original)
            # The existing helper default remains the full integrity check.
            with self.assertRaises(ContainerHealthError):
                _check_sqlite(database)

    def test_fresh_watcher_heartbeat_is_healthy(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            queue = data / "run" / "webui_triggers"
            (queue / "status").mkdir(parents=True)
            (queue / ".watcher-heartbeat").touch()
            _check_trigger_consumer(data, max_age_seconds=5)

    def test_stale_heartbeat_allows_live_claimed_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            queue = data / "run" / "webui_triggers"
            (queue / "status").mkdir(parents=True)
            heartbeat = queue / ".watcher-heartbeat"
            heartbeat.touch()
            old = time.time() - 120
            os.utime(heartbeat, (old, old))
            (queue / "request.running").write_text("{}", encoding="utf-8")
            (data / "run" / "webui_triggered.pid").write_text(
                "PID=123, started=2026-08-27T00:00:00Z\n", encoding="utf-8"
            )
            with patch("utils.container_health._pid_alive", return_value=True):
                _check_trigger_consumer(data, max_age_seconds=5)

    def test_stale_idle_watcher_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            queue = data / "run" / "webui_triggers"
            (queue / "status").mkdir(parents=True)
            heartbeat = queue / ".watcher-heartbeat"
            heartbeat.touch()
            old = time.time() - 120
            os.utime(heartbeat, (old, old))
            with self.assertRaises(ContainerHealthError):
                _check_trigger_consumer(data, max_age_seconds=5)


class WebUIHealthTests(unittest.TestCase):
    @contextmanager
    def configured_webui(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for relative in ("data/run/webui_triggers", "logs", "configs"):
                (root / relative).mkdir(parents=True)
            database = root / "data/nested/state.db"
            with patch("utils.container_health.PROJECT_ROOT", root), patch(
                "utils.config_io.read_config_json",
                return_value={"daily_research": {"db_path": "data/nested/state.db"}},
            ), patch("utils.config_io.read_env", return_value={}), patch(
                "utils.container_health._drop_to_runtime_user"
            ) as drop_user, patch(
                "utils.container_health.urllib.request.urlopen"
            ) as urlopen:
                response = urlopen.return_value.__enter__.return_value
                response.status = 200
                response.read.return_value = b"ok"
                yield database, drop_user, urlopen

    def test_fresh_install_checks_permissions_and_http_without_creating_database(self):
        with self.configured_webui() as (database, drop_user, urlopen):
            self.assertFalse(database.parent.exists())
            _webui_checks("http://localhost/health", "adr")
            self.assertTrue(database.parent.is_dir())
            self.assertFalse(database.exists())
            drop_user.assert_called_once_with("adr")
            urlopen.assert_called_once_with("http://localhost/health", timeout=5)

    def test_custom_data_root_uses_inherited_database_and_shared_trigger_queue(self):
        with self.configured_webui() as (default_database, _drop_user, _urlopen):
            root = default_database.parents[2]
            custom = root / "portable-state"
            custom.mkdir()
            with patch(
                "utils.config_io.read_config_json",
                return_value={"paths": {"data_dir": "portable-state"}},
            ):
                _webui_checks("http://localhost/health", "adr")

            self.assertTrue((custom / "daily_research").is_dir())
            self.assertFalse(default_database.parent.exists())
            self.assertFalse((custom / "run").exists())

    def test_cli_full_diagnostic_scans_beyond_readable_schema(self):
        with self.configured_webui() as (database, _drop_user, urlopen):
            database.parent.mkdir(parents=True)
            _damage_data_page(database)
            for options, expected_code in (([], 0), (["--full"], 1)):
                with self.subTest(options=options), redirect_stdout(io.StringIO()) as output:
                    code = main(["webui", "--url", "http://localhost/health", *options])
                self.assertEqual(code, expected_code)
                self.assertEqual(json.loads(output.getvalue())["healthy"], code == 0)
            # The full diagnostic fails at SQLite, before reaching HTTP.
            urlopen.assert_called_once_with("http://localhost/health", timeout=5)

    def test_lightweight_probe_still_requires_healthy_http_response(self):
        for status, body in ((503, b"ok"), (200, b"unavailable")):
            with self.subTest(status=status, body=body), self.configured_webui() as (
                _database, _drop_user, urlopen
            ):
                response = urlopen.return_value.__enter__.return_value
                response.status = status
                response.read.return_value = body
                with self.assertRaisesRegex(ContainerHealthError, "endpoint is not ready"):
                    _webui_checks("http://localhost/health", "adr")


class WorkerEntrypointLayoutTests(unittest.TestCase):
    """Fresh bind mounts must include parents checked by worker health."""

    def test_entrypoint_creates_default_sqlite_parent_directories(self):
        project_root = Path(__file__).resolve().parents[1]
        entrypoint = (project_root / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
        dockerfile = (project_root / "docker" / "Dockerfile").read_text(encoding="utf-8")

        for directory in (
            "/app/data/daily_research",
            "/app/data/keywords",
            "/app/data/reports/other_reports/supplement/markdown",
            "/app/data/reports/other_reports/supplement/html",
        ):
            self.assertIn(directory, entrypoint)
            self.assertIn(directory, dockerfile)

    def test_notification_dispatch_has_an_independent_clock_in_both_modes(self):
        entrypoint = (Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn("-m utils.notification_dispatcher", entrypoint)
        self.assertEqual(entrypoint.count('echo "* * * * * $NOTIFICATION_CRON_CMD"'), 2)

    def test_cron_schedule_separates_default_config_diagnostics(self):
        entrypoint = (Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh").read_text(
            encoding="utf-8"
        )
        schedule = entrypoint.split("CRON_SCHEDULE=$(", 1)[1].split("<<'PYEOF'\n", 1)[1].split("\nPYEOF", 1)[0]
        with tempfile.TemporaryDirectory() as temp_dir:
            package = Path(temp_dir) / "utils"
            package.mkdir()
            (package / "__init__.py").touch()
            (package / "config_io.py").write_text(
                "print('Using default settings')\n"
                "class ConfigMigrationError(Exception):\n    pass\n"
                "def read_config_json():\n    return {}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "-c", schedule], cwd=temp_dir,
                env={"PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True, text=True, check=True,
            )
        self.assertEqual(result.stdout, "0 12 * * *\n")
        self.assertEqual(result.stderr, "Using default settings\n")

    def test_webui_trigger_uses_importable_module_path(self):
        project_root = Path(__file__).resolve().parents[1]
        entrypoint = (project_root / "docker" / "entrypoint.sh").read_text(encoding="utf-8")

        self.assertIn(
            "adr_run_as_user env PYTHONPATH=/app/src /usr/local/bin/python -m utils.webui_trigger",
            entrypoint,
        )
        self.assertNotIn("python /app/src/utils/webui_trigger.py", entrypoint)
        self.assertIn(
            'PYTHONPATH=/app/src exec /usr/local/bin/python -m utils.webui_trigger "$1" --pid-file "$2"',
            entrypoint,
        )

    def test_trigger_selector_is_guarded_by_a_queued_json_check(self):
        project_root = Path(__file__).resolve().parents[1]
        entrypoint = (project_root / "docker" / "entrypoint.sh").read_text(encoding="utf-8")

        self.assertIn("has_queued_trigger() {", entrypoint)
        self.assertIn('for request_path in "$TRIGGER_DIR"/*.json; do', entrypoint)
        watcher = entrypoint[entrypoint.index("trigger_watcher() {") :]
        guard_index = watcher.index("if has_queued_trigger; then")
        selector_index = watcher.index("REQUEST_FILE=$(webui_trigger")
        self.assertLess(guard_index, selector_index)
        self.assertIn(
            "--next-eligible-request --data-dir /app/data",
            watcher[guard_index : selector_index + 160],
        )

    def test_trigger_watcher_claims_waiting_request_after_heartbeat_write_recovers(self):
        entrypoint = (Path(__file__).resolve().parents[1] / "docker" / "entrypoint.sh").read_text(
            encoding="utf-8"
        )
        functions = []
        for name in ("has_queued_trigger", "trigger_watcher"):
            signature = f"{name}() {{\n"
            body = entrypoint.split(signature, 1)[1].split("\n}\n", 1)[0]
            functions.append(f"{signature}{body}\n}}\n")
        # A missing parent makes the real touch fail even if tests run as root.
        # Replace the waits and the Python dispatch to exercise the Bash queue
        # claim without starting a research job or writing to container paths.
        harness = """
set -e
TRIGGER_DIR=$1
WATCHER_HEARTBEAT="$TRIGGER_DIR/heartbeat-path/.watcher-heartbeat"
PID_FILE="$TRIGGER_DIR/trigger.pid"
adr_run_as_user() {
    if [ "$1" = bash ]; then
        test -f "$5"
    else
        "$@"
    fi
}
webui_trigger() {
    printf '%s\\n' "$TRIGGER_DIR/request.json"
}
polls=0
sleep() {
    polls=$((polls + 1))
    case "$polls" in
        1) test -f "$TRIGGER_DIR/request.json" ;;
        2)
            test -f "$TRIGGER_DIR/request.json"
            mkdir "$TRIGGER_DIR/heartbeat-path"
            ;;
        3) exit 0 ;;
    esac
}
trigger_watcher &
wait "$!"
"""
        with tempfile.TemporaryDirectory() as temporary:
            queue = Path(temporary)
            request = queue / "request.json"
            request.write_text("{}", encoding="utf-8")
            result = subprocess.run(
                ["bash", "-s", "--", str(queue)],
                input="".join(functions) + harness,
                capture_output=True,
                text=True,
                timeout=10,
                env={"PATH": os.defpath},
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue((queue / "heartbeat-path" / ".watcher-heartbeat").is_file())
            self.assertFalse(request.exists())
            self.assertEqual((queue / "request.running").read_text(encoding="utf-8"), "{}")
        self.assertEqual(result.stdout.count("Could not write the queue heartbeat"), 1)
        self.assertEqual(result.stdout.count("Queue heartbeat restored"), 1)
        self.assertIn("Request finished with exit=0", result.stdout)


if __name__ == "__main__":
    unittest.main()
