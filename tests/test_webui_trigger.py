import io
import json
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils import webui_trigger  # noqa: E402
from utils.webui_trigger import (  # noqa: E402
    TriggerValidationError,
    build_main_command,
    build_trigger_payload,
    enqueue_trigger,
    execute_trigger_request,
    next_eligible_trigger_request,
    read_trigger_payload,
    rotate_restart_request_markers,
    rotate_trigger_statuses,
    sanitize_task_error_summary,
    trigger_status_directory,
    validate_trigger_payload,
)


class _CompletedProcess:
    def __init__(self, return_code: int):
        self.return_code = return_code
        self.pid = 4321

    def wait(self, timeout=None):
        return self.return_code

    def poll(self):
        return self.return_code


class _OutputProcess(_CompletedProcess):
    def __init__(self, return_code: int, output: str):
        super().__init__(return_code)
        self.stdout = io.StringIO(output)


class WebUITriggerTests(unittest.TestCase):
    def test_startup_retries_recovery_before_accepting_work(self):
        from utils.run_lock import DatabaseRestoreBusyError

        with tempfile.TemporaryDirectory() as directory, patch.object(
            webui_trigger, "recover_worker_state", side_effect=[DatabaseRestoreBusyError("busy"), (1, 1)]
        ) as recover:
            result = webui_trigger.main(["--recover-worker-state", "--wait-for-activity", "--data-dir", directory])
        self.assertEqual(result, 0)
        self.assertEqual(recover.call_count, 2)
        self.assertTrue(recover.call_args.kwargs["wait_for_activity"])

    def test_worker_startup_closes_abandoned_runs_and_recovers_only_pending_claims(self):
        from utils.daily_research_store import DailyResearchStore
        from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate

        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            db_path = data_dir / "daily.db"
            store = DailyResearchStore(db_path)
            pending = store.start_run(0)
            store.prepare_scan(pending, 1, ["arxiv"])
            store.defer_daily_run(pending, 1.0, "synthetic cooldown", max_retries=3)
            self.assertEqual(store.claim_daily_retry(2.0)["retry_attempt"], 1)
            orphan = store.start_run(0, "backfill")
            store.record_run_phase(orphan, "scan")
            terminal = enqueue_trigger(data_dir, "daily_research")
            unfinished = enqueue_trigger(data_dir, "daily_research")
            claimed_terminal = terminal.rename(terminal.with_suffix(".running"))
            claimed_unfinished = unfinished.rename(unfinished.with_suffix(".running"))
            webui_trigger._write_status(data_dir, read_trigger_payload(claimed_terminal), "succeeded")
            with database_restore_activity_gate(data_dir=data_dir):
                with self.assertRaises(DatabaseRestoreBusyError):
                    webui_trigger.recover_worker_state(data_dir, data_dir, db_path)
            self.assertEqual(webui_trigger.recover_worker_state(data_dir, data_dir, db_path), (1, 1))
            self.assertEqual(webui_trigger.recover_worker_state(data_dir, data_dir, db_path), (0, 0))
            states = {row["run_id"]: row["status"] for row in store.get_recent_runs()}
            self.assertEqual(states, {orphan: "interrupted", pending: "running"})
            self.assertEqual(store.claim_daily_retry(2.0)["retry_attempt"], 1)
            self.assertIsNone(store.get_app_state("daily_run_phase"))
            self.assertFalse(claimed_terminal.exists())
            self.assertFalse(terminal.exists())
            self.assertFalse(claimed_unfinished.exists())
            self.assertTrue(unfinished.exists())

    def test_backfill_resume_is_exclusive_and_builds_a_list_only_command(self):
        payload = build_trigger_payload("backfill_run", resume_pending=True)
        command = build_main_command(payload, Path("/worker"))
        self.assertEqual(command[-1], "--resume-pending")
        self.assertNotIn("--date-from", command)
        for args in ({"resume_pending": "true"}, {"resume_pending": False},
                     {"resume_pending": True, "date_from": "2026-01-01"}):
            with self.subTest(args=args), self.assertRaises(TriggerValidationError):
                build_trigger_payload("backfill_run", **args)

    def test_backfill_cooldown_is_deferred_instead_of_failed_or_skipped_busy(self):
        from utils import webui_trigger
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text("raise SystemExit(69)\n")
            path = enqueue_trigger(root / "data", "backfill_run", resume_pending=True)
            claimed = path.with_suffix(".running")
            path.rename(claimed)
            self.assertEqual(execute_trigger_request(claimed, project_root=root), 69)
            receipts = list(trigger_status_directory(root / "data").glob("*.json"))
            receipt = json.loads(receipts[0].read_text())
            self.assertEqual(receipt["state"], "deferred")
            self.assertIn("冷却", receipt["error_summary"])

    def test_retry_reference_survives_trigger_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = enqueue_trigger(
                Path(directory),
                "legacy_import",
                retry_of="a" * 32,
                full_repair=True,
            )
            payload = read_trigger_payload(path)

        self.assertEqual(payload["retry_of"], "a" * 32)
        self.assertEqual(payload["args"], {"full_repair": True})

    def test_history_omission_scan_partial_exit_has_partial_receipt(self):
        code = webui_trigger.HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").write_text(f"raise SystemExit({code})\n")
            path = enqueue_trigger(root / "data", "history_omission_scan")
            claimed = path.with_suffix(".running")
            path.rename(claimed)

            self.assertEqual(execute_trigger_request(claimed, project_root=root), code)
            receipt_path, = trigger_status_directory(root / "data").glob("*.json")
            receipt = json.loads(receipt_path.read_text())
            self.assertEqual(receipt["state"], "partial")
            self.assertIn("日期待补", receipt["result_summary"])

    def test_daily_request_is_atomic_and_has_no_arguments(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            request_path = enqueue_trigger(data_dir, "daily_research")
            self.assertTrue(request_path.is_file())
            self.assertEqual(list(request_path.parent.glob("*.tmp")), [])
            payload = read_trigger_payload(request_path)
            self.assertEqual(payload["mode"], "daily_research")
            self.assertEqual(payload["args"], {})
            self.assertEqual(oct(request_path.stat().st_mode & 0o777), "0o600")


    def test_legacy_import_accepts_optional_full_repair_switch(self):
        payload = build_trigger_payload("legacy_import")
        self.assertEqual(payload["mode"], "legacy_import")
        self.assertEqual(payload["args"], {})
        command = build_main_command(payload, Path("/worker"))
        self.assertEqual(command[:4], [sys.executable, "/worker/main.py", "--mode", "legacy_import"])
        full = build_trigger_payload("legacy_import", full_repair=True)
        self.assertEqual(full["args"], {"full_repair": True})
        self.assertIn("--legacy-full-repair", build_main_command(full, Path("/worker")))
        light = build_trigger_payload("legacy_import", full_repair=False)
        self.assertEqual(light["args"], {"full_repair": False})
        self.assertIn("--no-legacy-full-repair", build_main_command(light, Path("/worker")))
        with self.assertRaises(TriggerValidationError):
            build_trigger_payload("legacy_import", full_repair="yes")
        with self.assertRaises(TriggerValidationError):
            build_trigger_payload("legacy_import", anything=1)

    def test_sqlite_history_maintenance_modes_have_no_arguments(self):
        for mode in (
            "history_data_repair",
            "history_omission_scan",
            "history_url_repair",
        ):
            payload = build_trigger_payload(mode)
            self.assertEqual(payload["args"], {})
            command = build_main_command(payload, Path("/worker"))
            self.assertEqual(command[-1], mode)
            with self.assertRaises(TriggerValidationError):
                build_trigger_payload(mode, unsafe=True)

    def test_trend_request_uses_argument_list_and_preserves_quoted_phrase(self):
        payload = build_trigger_payload(
            "trend_research",
            keywords=["quantum error correction", "surface code"],
            date_from="2025-01-01",
            date_to="2025-12-31",
            categories=["quant-ph", "cs.AI"],
            sort_order="descending",
            max_results=123,
        )
        command = build_main_command(payload, Path("/worker"))
        self.assertEqual(command[:4], [sys.executable, "/worker/main.py", "--mode", "trend_research"])
        keywords_index = command.index("--keywords")
        self.assertEqual(command[keywords_index + 1 : keywords_index + 3], [
            "quantum error correction",
            "surface code",
        ])
        self.assertIn("--categories", command)
        self.assertIn("quant-ph", command)
        self.assertIn("123", command)

    def test_trend_analysis_prompt_is_optional_bounded_and_forwarded(self):
        base = dict(
            keywords=["quantum"],
            sort_order="ascending",
            max_results=10,
        )
        # 缺省：不带 --analysis-prompt
        command = build_main_command(
            build_trigger_payload("trend_research", **base), Path("/worker")
        )
        self.assertFalse(any(arg.startswith("--analysis-prompt") for arg in command))

        prompt = "---\n请重点分析纠错码实验进展，按主题分节输出。"
        payload = build_trigger_payload("trend_research", analysis_prompt=prompt, **base)
        self.assertEqual(payload["args"]["analysis_prompt"], prompt.strip())
        command = build_main_command(payload, Path("/worker"))
        self.assertIn(f"--analysis-prompt={prompt}", command)

        with self.assertRaises(TriggerValidationError):
            build_trigger_payload(
                "trend_research", analysis_prompt="x" * 8001, **base
            )
        with self.assertRaises(TriggerValidationError):
            build_trigger_payload("trend_research", analysis_prompt=42, **base)

    def test_invalid_request_is_rejected_before_a_command_can_be_built(self):
        payload = {
            "schema_version": 1,
            "request_id": "00000000-0000-0000-0000-000000000001",
            "created_at": "now",
            "mode": "trend_research",
            "args": {
                "keywords": ["valid"],
                "categories": ["quant-ph; rm -rf /"],
                "sort_order": "ascending",
                "max_results": 10,
            },
        }
        with self.assertRaises(TriggerValidationError):
            validate_trigger_payload(payload)

    def test_failed_or_malformed_request_is_consumed_and_records_durable_status(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            request_path = enqueue_trigger(data_dir, "daily_research")
            claimed_path = request_path.with_suffix(".running")
            os.replace(request_path, claimed_path)
            (root / "main.py").write_text("# worker placeholder\n", encoding="utf-8")

            with patch("utils.webui_trigger.subprocess.Popen", return_value=_CompletedProcess(1)):
                self.assertEqual(execute_trigger_request(claimed_path, project_root=root), 1)

            self.assertFalse(claimed_path.exists())
            statuses = list(trigger_status_directory(data_dir).glob("*.json"))
            self.assertEqual(len(statuses), 1)
            status = json.loads(statuses[0].read_text(encoding="utf-8"))
            self.assertEqual(status["state"], "failed")
            self.assertEqual(status["return_code"], 1)
            self.assertTrue(status.get("started_at"))
            self.assertTrue(status.get("updated_at"))

            malformed = claimed_path.with_name("malformed.running")
            malformed.write_text("not json", encoding="utf-8")
            self.assertEqual(execute_trigger_request(malformed, project_root=root), 1)
            self.assertFalse(malformed.exists())
            statuses = list(trigger_status_directory(data_dir).glob("*.json"))
            self.assertEqual(len(statuses), 2)
            self.assertIn("rejected", {json.loads(path.read_text())["state"] for path in statuses})

    def test_trend_arguments_reach_worker_and_stay_out_of_receipts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").touch()
            data_dir = root / "data"
            keyword = "synthetic fixture keyword"
            prompt = "synthetic fixture prompt"
            queued = enqueue_trigger(
                data_dir, "trend_research", keywords=[keyword], analysis_prompt=prompt, max_results=5,
            )
            claim = queued.rename(queued.with_suffix(".running"))
            with (
                patch.object(webui_trigger.subprocess, "Popen", return_value=_CompletedProcess(0)) as spawn,
                patch.object(webui_trigger, "_atomic_write_json", wraps=webui_trigger._atomic_write_json) as write,
            ):
                self.assertEqual(execute_trigger_request(claim, project_root=root), 0)
            command = spawn.call_args.args[0]
            self.assertIn(keyword, command)
            self.assertIn(f"--analysis-prompt={prompt}", command)
            receipts = [
                call.args[1] for call in write.call_args_list
                if call.args[0].parent == trigger_status_directory(data_dir)
            ]
            self.assertEqual([record["state"] for record in receipts], ["running", "running", "succeeded"])
            for receipt in receipts:
                self.assertNotIn("command", receipt)
                self.assertEqual(receipt["args"], {})

    def test_startup_scrubs_retained_trend_commands_and_preserves_receipt_age(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status_dir = trigger_status_directory(root)
            status_dir.mkdir(parents=True)
            trend = status_dir / f"{'a' * 32}.json"
            daily = status_dir / f"{'b' * 32}.json"
            for path, mode in ((trend, "trend_research"), (daily, "daily_research")):
                path.write_text(json.dumps({
                    "request_id": path.stem, "mode": mode, "state": "succeeded",
                    "command": ["synthetic fixture"], "updated_at": "2026-08-29T00:00:00+00:00",
                }), encoding="utf-8")
            original_mtime = trend.stat().st_mtime_ns
            self.assertEqual(webui_trigger.recover_worker_state(root, root, root / "missing.db"), (0, 0))
            receipt = json.loads(trend.read_text(encoding="utf-8"))
            self.assertEqual(trend.stat().st_mtime_ns, original_mtime)
            self.assertEqual(receipt["state"], "succeeded")
            self.assertNotIn("command", receipt)
            self.assertIn("command", json.loads(daily.read_text(encoding="utf-8")))

    def test_recovery_republishes_success_without_rerunning_a_finished_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "main.py").touch()
            data_dir = root / "data"
            queued = enqueue_trigger(data_dir, "daily_research")
            claimed = queued.rename(queued.with_suffix(".running"))
            request_id = read_trigger_payload(claimed)["request_id"]
            receipt_path = trigger_status_directory(data_dir) / f"{request_id}.json"
            write_status = webui_trigger._write_status

            def unavailable(data_dir, payload, state, **details):
                if state != "running":
                    raise OSError("synthetic receipt directory failure")
                return write_status(data_dir, payload, state, **details)

            with (
                patch.object(webui_trigger, "_write_status", side_effect=unavailable),
                patch.object(webui_trigger.subprocess, "Popen", return_value=_CompletedProcess(0)) as spawn,
            ):
                self.assertEqual(execute_trigger_request(claimed, project_root=root), 0)
                spawn.assert_called_once()
            self.assertTrue(claimed.exists())
            self.assertEqual(json.loads(receipt_path.read_text())["state"], "running")

            self.assertEqual(webui_trigger.recover_worker_state(data_dir, data_dir, root / "missing.db"), (0, 0))
            self.assertFalse(claimed.exists())
            self.assertFalse(queued.exists())
            self.assertEqual(json.loads(receipt_path.read_text())["state"], "succeeded")

    def test_failed_request_records_sanitized_stage_summary_from_worker_output(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            request_path = enqueue_trigger(data_dir, "daily_research")
            claimed_path = request_path.with_suffix(".running")
            os.replace(request_path, claimed_path)
            (root / "main.py").write_text("# worker placeholder\n", encoding="utf-8")
            output = (
                "2026-08-27 10:00:00 | INFO | Main | >>> 阶段3: 从数据源抓取论文\n"
                "2026-08-27 10:01:00 | ERROR | Main | 任务失败: "
                "api_key=supersecret https://hooks.example.test/path?token=leak\n"
            )

            with patch(
                "utils.webui_trigger.subprocess.Popen",
                return_value=_OutputProcess(1, output),
            ):
                self.assertEqual(execute_trigger_request(claimed_path, project_root=root), 1)

            status = json.loads(
                next(trigger_status_directory(data_dir).glob("*.json")).read_text(
                    encoding="utf-8"
                )
            )
            summary = status["error_summary"]
            self.assertIn("阶段", summary)
            self.assertIn("<凭据已隐藏>", summary)
            self.assertIn("<链接已隐藏>", summary)
            self.assertNotIn("supersecret", summary)
            self.assertNotIn("https://", summary)

    def test_error_summary_sanitizer_bounds_request_like_text(self):
        summary = sanitize_task_error_summary(
            "password: hidden-value; Bearer abcdefghijklmnopqrstuvwxyz "
            "https://example.test/webhook?token=leak "
            + "x" * 2000
        )
        self.assertLessEqual(len(summary), 420)
        self.assertNotIn("hidden-value", summary)
        self.assertNotIn("abcdefghijklmnopqrstuvwxyz", summary)
        self.assertNotIn("https://", summary)

    def test_trigger_status_and_restart_audits_are_rotated_by_count_and_age(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            status_dir = trigger_status_directory(data_dir)
            status_dir.mkdir(parents=True)
            status_names = [f"{index:032x}.json" for index in range(1, 4)]
            for index, name in enumerate(status_names, start=1):
                path = status_dir / name
                path.write_text('{"state":"succeeded"}\n', encoding="utf-8")
                os.utime(path, (index, index))

            removed = rotate_trigger_statuses(
                data_dir, max_records=2, retention_days=0
            )
            self.assertEqual(removed, [status_names[0]])
            self.assertEqual(
                {path.name for path in status_dir.glob("*.json")},
                set(status_names[1:]),
            )

            restart_names = [
                f"restart_worker.request.done-20260101T00000{index}"
                for index in range(1, 4)
            ]
            queue_dir = data_dir / "run" / "webui_triggers"
            for index, name in enumerate(restart_names, start=1):
                path = queue_dir / name
                path.write_text("requested\n", encoding="utf-8")
                os.utime(path, (index, index))

            removed = rotate_restart_request_markers(
                data_dir, max_records=2, retention_days=0
            )
            self.assertEqual(removed, [restart_names[0]])
            self.assertEqual(
                {
                    path.name
                    for path in queue_dir.glob("restart_worker.request.done-*")
                },
                set(restart_names[1:]),
            )

            # Filename timestamps are audit labels; expiry intentionally uses
            # filesystem age so manually restored records remain meaningful.
            for name in restart_names[1:]:
                os.utime(queue_dir / name, None)

            expired = queue_dir / "restart_worker.request.done-20200101T000000"
            expired.write_text("old\n", encoding="utf-8")
            old_timestamp = 1
            os.utime(expired, (old_timestamp, old_timestamp))
            self.assertEqual(
                rotate_restart_request_markers(
                    data_dir, max_records=0, retention_days=1
                ),
                [expired.name],
            )

    def test_pid_file_is_removed_after_worker_exits(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            data_dir = root / "data"
            request_path = enqueue_trigger(data_dir, "daily_research")
            claimed_path = request_path.with_suffix(".running")
            os.replace(request_path, claimed_path)
            (root / "main.py").write_text("# worker placeholder\n", encoding="utf-8")
            pid_file = data_dir / "run" / "webui_triggered.pid"

            with patch("utils.webui_trigger.subprocess.Popen", return_value=_CompletedProcess(0)), patch(
                "utils.webui_trigger._write_status", wraps=webui_trigger._write_status
            ) as write_status:
                self.assertEqual(
                    execute_trigger_request(claimed_path, project_root=root, pid_file=pid_file), 0
                )
            self.assertFalse(pid_file.exists())
            self.assertTrue(any(
                call.kwargs.get("worker_pid") == 4321 and call.args[2] == "running"
                for call in write_status.call_args_list
            ))
            receipts = list(trigger_status_directory(data_dir).glob("*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertNotIn("worker_pid", json.loads(receipts[0].read_text(encoding="utf-8")))

    def test_normal_request_passes_waiting_history_maintenance(self):
        """A history request outside its window cannot block normal research."""
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            history = enqueue_trigger(data_dir, "legacy_import", full_repair=False)
            normal = enqueue_trigger(data_dir, "daily_research")

            selected = next_eligible_trigger_request(
                data_dir,
                now=datetime(2026, 8, 31, 12, 0),
                history_schedule=("time_window", "00:00", "06:00"),
            )

        self.assertEqual(selected, normal)
        self.assertNotEqual(selected, history)

    def test_queue_only_parses_through_the_first_ordinary_request(self):
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory)
            background = enqueue_trigger(data_dir, "history_data_repair")
            normal = enqueue_trigger(data_dir, "daily_research")
            tail = enqueue_trigger(data_dir, "daily_research")
            self.assertLess(background.name, normal.name)
            self.assertLess(normal.name, tail.name)
            with patch.object(webui_trigger, "read_trigger_payload", wraps=read_trigger_payload) as read:
                self.assertEqual(next_eligible_trigger_request(data_dir), normal)
            self.assertEqual([call.args[0] for call in read.call_args_list], [background, normal])

    def test_history_maintenance_waits_for_idle_and_respects_time_window(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            request = enqueue_trigger(data_dir, "history_data_repair")

            with patch(
                "utils.webui_trigger._worker_has_active_lock", return_value=True
            ):
                self.assertIsNone(
                    next_eligible_trigger_request(
                        data_dir,
                        now=datetime(2026, 8, 31, 1, 0),
                        history_schedule=("idle", "00:00", "06:00"),
                    )
                )

            self.assertIsNone(
                next_eligible_trigger_request(
                    data_dir,
                    now=datetime(2026, 8, 31, 12, 0),
                    history_schedule=("time_window", "00:00", "06:00"),
                )
            )
            self.assertEqual(
                next_eligible_trigger_request(
                    data_dir,
                    now=datetime(2026, 8, 31, 1, 0),
                    history_schedule=("time_window", "00:00", "06:00"),
                ),
                request,
            )

    def test_invalid_queued_request_is_still_selected_for_rejection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            queue_dir = data_dir / "run" / "webui_triggers"
            queue_dir.mkdir(parents=True)
            malformed = queue_dir / "00000000_invalid.json"
            malformed.write_text("not json", encoding="utf-8")
            enqueue_trigger(data_dir, "daily_research")

            selected = next_eligible_trigger_request(
                data_dir,
                history_schedule=("idle", "00:00", "06:00"),
            )

        self.assertEqual(selected, malformed)


if __name__ == "__main__":
    unittest.main()


class StopRequestTests(unittest.TestCase):
    request_id = "a" * 32
    started_at = "2026-08-29T00:00:03+00:00"

    def test_monitor_stop_requests_signals_matching_child(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            # Model the Worker mapping SIGTERM to an orderly interrupt.
            child_code = (
                "import signal, sys, time\n"
                "signal.signal(signal.SIGTERM, lambda *a: sys.exit(130))\n"
                "print('ready', flush=True)\n"
                "time.sleep(60)\n"
            )
            with subprocess.Popen(
                [sys.executable, "-c", child_code],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            ) as child:
                try:
                    self.assertEqual(child.stdout.readline(), "ready\n")
                    target = webui_trigger.request_stop(
                        data_dir, child.pid, request_id=self.request_id, started_at=self.started_at,
                    )
                    monitor = threading.Thread(
                        target=webui_trigger._monitor_stop_requests,
                        args=(child, data_dir, self.request_id, self.started_at),
                        kwargs={"poll_seconds": 0.02},
                        daemon=True,
                    )
                    monitor.start()
                    self.assertEqual(child.wait(timeout=5), 130)
                    monitor.join(timeout=2)
                    self.assertFalse(target.exists())
                finally:
                    if child.poll() is None:
                        child.kill()

    def test_stop_monitor_ignores_preceding_executions_with_the_same_pid(self):
        for incoming_id, incoming_start in (
            ("b" * 32, self.started_at),
            (self.request_id, "2026-08-29T00:00:00+00:00"),
        ):
            with self.subTest(incoming_id=incoming_id, incoming_start=incoming_start):
                with tempfile.TemporaryDirectory() as temp_dir:
                    data_dir = Path(temp_dir)
                    child = Mock(pid=4242)
                    child.poll.side_effect = [None, 0]
                    webui_trigger.request_stop(
                        data_dir, child.pid, request_id=incoming_id, started_at=incoming_start,
                    )
                    webui_trigger._monitor_stop_requests(
                        child, data_dir, self.request_id, self.started_at, poll_seconds=0,
                    )
                child.send_signal.assert_not_called()

    def test_expired_stop_requests_are_removed_by_maintenance(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            target = webui_trigger.request_stop(
                data_dir, 4242, request_id=self.request_id, started_at=self.started_at,
            )
            legacy = target.parent / "stop_4242.json"
            legacy.write_text('{"schema_version": 1, "pid": 4242}', encoding="utf-8")
            old = datetime(2026, 1, 1).timestamp()
            for path in (target, legacy):
                os.utime(path, (old, old))
            self.assertCountEqual(
                webui_trigger.run_trigger_maintenance(data_dir)["stop_requests_removed"],
                [target.name, legacy.name],
            )
            self.assertEqual(list(target.parent.iterdir()), [])


class SkippedBusyMappingTests(unittest.TestCase):
    def test_exit_75_maps_to_skipped_busy_status(self):
        """被锁跳过的触发不得伪装成 succeeded。"""
        from utils import webui_trigger
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            from utils.webui_trigger import trigger_directory

            requests = trigger_directory(data_dir)
            requests.mkdir(parents=True, exist_ok=True)
            request_path = requests / "20260101T000000000000Z_c0ffee0000000000000000000000eeee.json"
            webui_trigger._atomic_write_json(
                request_path,
                {
                    "schema_version": 1,
                    "request_id": "c0ffee0000000000000000000000eeee",
                    "created_at": "2026-01-01T00:00:00+00:00",
                    "mode": "daily_research",
                    "args": {},
                },
            )
            claimed = request_path.with_suffix(".running")
            request_path.rename(claimed)

            # 伪造一个总是以 75 退出的 main.py。
            with patch.object(
                webui_trigger.subprocess, "Popen"
            ) as popen:
                popen.return_value.returncode = 75
                popen.return_value.poll.return_value = 75
                popen.return_value.pid = 4242
                popen.return_value.wait.return_value = 75
                with patch.object(webui_trigger.threading, "Thread"):
                    rc = webui_trigger.execute_trigger_request(
                        claimed, project_root=Path.cwd()
                    )
            self.assertEqual(rc, 75)
            status_dir = trigger_status_directory(data_dir)
            status_files = list(status_dir.glob("c0ffee0000000000000000000000eeee.json"))
            self.assertEqual(len(status_files), 1)
            state = json.loads(status_files[0].read_text(encoding="utf-8"))["state"]
            self.assertEqual(state, "skipped_busy")


class ChildOutputForwardingTests(unittest.TestCase):
    def test_short_flushed_output_is_forwarded_before_child_exits(self):
        from utils import webui_trigger

        received_text = threading.Event()
        received_line = threading.Event()
        tail = []

        class _Capture(io.StringIO):
            def write(self, value):
                written = super().write(value)
                text = self.getvalue()
                if text == "ready":
                    received_text.set()
                elif text == "ready\n":
                    received_line.set()
                return written

        child = subprocess.Popen(
            [
                sys.executable, "-u", "-c",
                "import sys\n"
                "print('ready', end='', flush=True)\n"
                "sys.stdin.read(1)\n"
                "print(flush=True)\n"
                "sys.stdin.read(1)\n",
            ],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", bufsize=1,
        )
        capture = _Capture()
        forwarder = threading.Thread(
            target=lambda: tail.extend(webui_trigger._forward_child_output(child)),
            daemon=True,
        )
        with patch("sys.stdout", capture):
            forwarder.start()
            try:
                self.assertTrue(received_text.wait(5), "short output waited for the newline")
                child.stdin.write("x")
                child.stdin.flush()
                self.assertTrue(received_line.wait(5), "complete line waited for child EOF")
                self.assertIsNone(child.poll())
                child.stdin.close()
                self.assertEqual(child.wait(timeout=2), 0)
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=2)
                if child.stdin and not child.stdin.closed:
                    child.stdin.close()
                forwarder.join(timeout=2)
        self.assertFalse(forwarder.is_alive())
        self.assertEqual(tail, ["ready\n"])

    def test_utf8_characters_split_between_pipe_reads_are_preserved(self):
        from types import SimpleNamespace

        from utils import webui_trigger

        class _ChunkedBuffer:
            def __init__(self):
                self.chunks = [b"hello \xe4", b"\xbd\xa0\xe5", b"\xa5\xbd\n", b""]

            def read1(self, _size):
                return self.chunks.pop(0)

        class _ChunkedTextStream(io.TextIOBase):
            def __init__(self):
                self.buffer = _ChunkedBuffer()

            @property
            def encoding(self):
                return "utf-8"

        output = io.StringIO()
        with patch("sys.stdout", output):
            tail = webui_trigger._forward_child_output(
                SimpleNamespace(stdout=_ChunkedTextStream())
            )

        self.assertEqual(output.getvalue(), "hello 你好\n")
        self.assertEqual(tail, ["hello 你好\n"])

    def test_output_is_forwarded_in_chunks_with_a_bounded_tail(self):
        """A redraw-only progress stream must not grow the retained buffer."""
        from types import SimpleNamespace

        from utils import webui_trigger

        stream = io.StringIO("first\nsecond\n" + "progress\r" * 2000)
        child = SimpleNamespace(stdout=stream)
        forwarded = io.StringIO()
        with patch("sys.stdout", forwarded):
            tail = webui_trigger._forward_child_output(child)

        self.assertIn("first\nsecond\n", forwarded.getvalue())
        self.assertEqual(tail[0], "first\n")
        self.assertEqual(tail[1], "second\n")
        self.assertLessEqual(len(tail), webui_trigger._STATUS_OUTPUT_TAIL_LINES)
        self.assertTrue(all(isinstance(line, str) for line in tail))

    def test_an_unterminated_line_is_retained_like_readline_did(self):
        from types import SimpleNamespace

        from utils import webui_trigger

        child = SimpleNamespace(stdout=io.StringIO("complete\npartial"))
        with patch("sys.stdout", io.StringIO()):
            tail = webui_trigger._forward_child_output(child)

        self.assertEqual(tail, ["complete\n", "partial"])
