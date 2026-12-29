"""Zotero terminal notifications and real Worker stop/retry integration."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))


# Loaded by the copied entrypoint's Python process before main.py. All remote
# boundaries are replaced; the mode, locks, cache, usage and notifier wrapper
# remain real. The fixture never imports application code from the live repo.
CHILD_SETUP = r'''
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

from agents.analysis_agent import AnalysisAgent
from config import settings
from modes import zotero_keyword_sync as sync_mode
from utils import config_io
from utils.llm_model_identity import ModelConfiguration
from utils.webui_trigger import trigger_status_directory
from utils.zotero_keyword_library import ZoteroKeywordLibrary
import notifications

root = Path(os.environ["ADR_ZOTERO_STOP_TEST_ROOT"])
settings.AUTO_UPDATE_ENABLED = False
settings.DAILY_MAX_PAPERS_PER_RUN = 5
settings.ZOTERO_KEYWORDS_ENABLED = True
settings.ENABLE_NOTIFICATIONS = True
settings.TOKEN_TRACKING_ENABLED = True
settings.DATA_DIR = root / "data"
settings.DAILY_RESEARCH_DB_PATH = root / "data" / "daily.db"
config_io.read_config_json = lambda: {}
config_io.flatten_config_dict = lambda _: {
    "zotero_library_kind": "user", "zotero_library_id": "123",
    "zotero_collection_keys": ["ROOT0001"], "zotero_max_papers_per_sync": 5,
}
config_io.read_env = lambda: {"ZOTERO_API_KEY": "synthetic-zotero-key"}
sync_mode.read_env = config_io.read_env
items = [{
    "identity": f"item:TEST{index:04d}", "key": f"TEST{index:04d}",
    "title": f"Synthetic research {index}", "abstract": "Synthetic abstract.",
} for index in range(1, 6)]
sync_mode.ZoteroClient = lambda *a, **kw: SimpleNamespace(
    collections=lambda *a: [], selected_items=lambda *a: (items, 1),
    session=SimpleNamespace(close=lambda: None),
)
completed_calls = 0

def llm(prompt, **kwargs):
    global completed_calls
    if os.environ["ADR_ZOTERO_STOP_TEST_ACTION"] == "stop" and completed_calls == 1:
        (root / "ready").write_text(str(os.getpid()))
        time.sleep(20)
        raise RuntimeError("synthetic stop request timed out")
    AnalysisAgent._record_token_usage("synthetic-model", 0, {
        "prompt_tokens": 130, "completion_tokens": 20,
        "prompt_tokens_details": {"cached_tokens": 30},
    })
    completed_calls += 1
    return json.dumps({"items": [{
        "identity": row["identity"], "terms": [{"term": "sensing", "weight": 0.8}],
    } for row in json.loads(prompt)["records"]]})

agent = SimpleNamespace(
    cheap_model_config=ModelConfiguration(
        api_key="synthetic-key", base_url="https://llm.example.test/v1", model_name="synthetic-model",
    ),
    _call_cheap_llm=llm, cheap_client=SimpleNamespace(close=lambda: None),
    smart_client=SimpleNamespace(close=lambda: None),
)
import agents.analysis_agent
agents.analysis_agent.AnalysisAgent = lambda: agent
sync_mode.ZoteroKeywordLibrary = lambda *a, **kw: ZoteroKeywordLibrary(*a, batch_size=2, **kw)

class FakeNotifier:
    def enqueue_workflow_result(self, store, request_id, result):
        status = json.loads((trigger_status_directory(root / "data") / f"{request_id}.json").read_text())
        with (root / "notifications.jsonl").open("a") as output:
            output.write(json.dumps({
                "request_id": request_id, "success": result.success, "interrupted": result.interrupted,
                "summary": result.summary, "error": result.error_message,
                "state_at_notification": status["state"], "progress": status["progress"],
            }, ensure_ascii=False) + "\n")
        return 1

    def deliver_pending_workflow_results(self, store):
        return {"sent": 1, "deferred": 0}

notifications.NotifierAgent = FakeNotifier
'''


class ZoteroSyncNotificationTests(unittest.TestCase):
    def setUp(self):
        import main
        from config import settings
        from modes import zotero_keyword_sync

        self.main = main
        self.sync_mode = zotero_keyword_sync
        self.stack = self.enterContext(ExitStack())
        self.stack.enter_context(patch.object(settings, "AUTO_UPDATE_ENABLED", False))
        self.stack.enter_context(patch.object(type(settings), "ensure_directories"))
        self.stack.enter_context(patch.object(main, "setup_run_log"))
        self.stack.enter_context(patch.object(main, "read_env", return_value={}))
        for name in ("run_lock", "daily_workflow_gate", "legacy_import_activity_gate"):
            self.stack.enter_context(patch.object(main, name, side_effect=lambda *a, **kw: nullcontext()))
        self.progress = self.stack.enter_context(patch("utils.webui_trigger.safe_zotero_progress"))

    def test_each_outcome_notifies_once_with_the_original_exit_code(self):
        for failure, expected_code in ((None, 0), (RuntimeError("synthetic failure"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(code=expected_code), patch.object(
                self.sync_mode, "run_zotero_keyword_sync", return_value={"items": 5}, side_effect=failure,
            ), patch.object(self.main, "_notify_zotero_sync_result") as notify:
                self.progress.reset_mock()
                code = self.main.main(["--mode", "zotero_keyword_sync", "--zotero-request-id", "a" * 32])
                self.assertEqual(code, expected_code)
                notify.assert_called_once()
                self.assertEqual(notify.call_args.args[0], "a" * 32)
                self.assertEqual(notify.call_args.kwargs["interrupted"], expected_code == 130)
                if expected_code == 130:
                    message = notify.call_args.args[2]
                    self.assertIn("已中断", message)
                    self.assertIn("旧关键词库", message)
                    self.assertIn("重新同步", message)
                    self.assertEqual(self.progress.call_args.kwargs["phase"], "interrupted")

    def test_transport_failure_does_not_change_the_sync_result_or_duplicate_notification(self):
        from config import settings

        notifier = Mock()
        notifier.enqueue_workflow_result.return_value = 1
        notifier.deliver_pending_workflow_results.side_effect = RuntimeError("synthetic transport failure")
        with patch.object(settings, "ENABLE_NOTIFICATIONS", True), patch(
            "utils.daily_research_store.DailyResearchStore", return_value=Mock(),
        ), patch("notifications.NotifierAgent", return_value=notifier):
            for failure, expected_code in ((None, 0), (KeyboardInterrupt(), 130)):
                with self.subTest(code=expected_code), patch.object(
                    self.sync_mode, "run_zotero_keyword_sync", return_value={"items": 5}, side_effect=failure,
                ):
                    notifier.reset_mock()
                    self.assertEqual(self.main.main([
                        "--mode", "zotero_keyword_sync", "--zotero-request-id", "a" * 32,
                    ]), expected_code)
                    notifier.enqueue_workflow_result.assert_called_once()
                    notifier.deliver_pending_workflow_results.assert_called_once()
                    result = notifier.enqueue_workflow_result.call_args.args[2]
                    self.assertEqual(result.success, expected_code == 0)
                    self.assertEqual(result.interrupted, expected_code == 130)
                    if expected_code == 130:
                        self.assertEqual(result.summary, {})

    def test_unqueued_or_disabled_notification_does_not_create_a_notifier(self):
        from config import settings

        for request_id, enabled in (("", True), ("a" * 32, False)):
            with self.subTest(request_id=request_id, enabled=enabled), patch.object(
                settings, "ENABLE_NOTIFICATIONS", enabled,
            ), patch("notifications.NotifierAgent") as notifier, patch.object(
                self.sync_mode, "run_zotero_keyword_sync", side_effect=KeyboardInterrupt(),
            ):
                self.assertEqual(self.main.main([
                    "--mode", "zotero_keyword_sync", "--zotero-request-id", request_id,
                ]), 130)
                notifier.assert_not_called()


class ZoteroSyncStopIntegrationTests(unittest.TestCase):
    def test_real_queue_stop_preserves_cache_usage_and_notifies_before_retry(self):
        from utils.daily_research_store import DailyResearchStore
        from utils.webui_trigger import (
            enqueue_trigger_once, execute_trigger_request, read_trigger_payload,
            request_stop, trigger_status_directory,
        )

        with tempfile.TemporaryDirectory(prefix="zotero-stop-integration-") as directory:
            root = Path(directory)
            shutil.copyfile(PROJECT_ROOT / "main.py", root / "main.py")
            shutil.copytree(PROJECT_ROOT / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__"))
            hooks = root / "hooks"
            hooks.mkdir()
            (hooks / "sitecustomize.py").write_text(CHILD_SETUP, encoding="utf-8")
            data = root / "data"
            store = DailyResearchStore(data / "daily.db")
            store.replace_keyword_library_snapshot("zotero", "user:123:ROOT0001", [{
                "item_key": "item:OLD0001", "terms": [{"term": "old sensing", "weight": 0.8}],
            }])
            original = store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")
            pid_file = root / "child.pid"
            stop_errors = []

            def stop_after_committed_batch():
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    if (root / "ready").exists() and pid_file.exists():
                        pid = int((root / "ready").read_text())
                        recorded = re.search(r"PID=(\d+)", pid_file.read_text())
                        status_path = trigger_status_directory(data) / f"{request['request_id']}.json"
                        if recorded and int(recorded.group(1)) == pid and status_path.exists():
                            status = json.loads(status_path.read_text(encoding="utf-8"))
                            if status.get("worker_pid") == pid:
                                request_stop(
                                    data, pid, request_id=request["request_id"],
                                    started_at=status["started_at"],
                                )
                                return
                    time.sleep(0.05)
                stop_errors.append("synthetic child did not reach its second batch")

            environment = {
                "PYTHONPATH": os.pathsep.join((str(hooks), str(root / "src"))),
                "ADR_ZOTERO_STOP_TEST_ROOT": str(root),
                "ADR_ZOTERO_STOP_TEST_ACTION": "stop",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
            with patch.dict(os.environ, environment):
                path, created = enqueue_trigger_once(data, "zotero_keyword_sync")
                self.assertTrue(created)
                request = read_trigger_payload(path)
                running = path.with_suffix(".running")
                path.rename(running)
                stopper = threading.Thread(target=stop_after_committed_batch, daemon=True)
                stopper.start()
                code = execute_trigger_request(running, project_root=root, pid_file=pid_file)
                stopper.join(timeout=1)
                self.assertFalse(stop_errors)
                self.assertEqual(code, 130)
                status = json.loads((trigger_status_directory(data) / f"{request['request_id']}.json").read_text())
                self.assertEqual(status["state"], "interrupted")
                self.assertEqual(status["progress"]["phase"], "interrupted")
                self.assertEqual(status["progress"]["papers_total"], 5)
                self.assertEqual(status["progress"]["papers_reextracted"], 2)
                self.assertEqual(store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001"), original)
                self.assertEqual(store.get_token_usage_summary(), {
                    "prompt": 100, "cached_prompt": 30, "completion": 20, "total": 150, "runs": 1,
                })
                with store._connect() as connection:
                    self.assertEqual(connection.execute("SELECT COUNT(*) FROM zotero_keyword_extraction_cache").fetchone()[0], 2)
                notices = [json.loads(line) for line in (root / "notifications.jsonl").read_text().splitlines()]
                self.assertEqual(len(notices), 1)
                self.assertEqual(notices[0]["request_id"], request["request_id"])
                self.assertFalse(notices[0]["success"])
                self.assertTrue(notices[0]["interrupted"])
                self.assertIn("已中断", notices[0]["error"])
                self.assertEqual(notices[0]["state_at_notification"], "interrupted")
                self.assertEqual(notices[0]["progress"]["papers_reextracted"], 2)

                os.environ["ADR_ZOTERO_STOP_TEST_ACTION"] = "retry"
                retry_path, created = enqueue_trigger_once(data, "zotero_keyword_sync")
                self.assertTrue(created)
                retry_request = read_trigger_payload(retry_path)
                retry_running = retry_path.with_suffix(".running")
                retry_path.rename(retry_running)
                self.assertEqual(execute_trigger_request(retry_running, project_root=root), 0)
                status = json.loads((trigger_status_directory(data) / f"{retry_request['request_id']}.json").read_text())
                self.assertEqual(status["state"], "succeeded")
                self.assertEqual(status["progress"]["papers_reused"], 2)
                self.assertEqual(status["progress"]["papers_reextracted"], 3)
                self.assertEqual(store.get_token_usage_summary(), {
                    "prompt": 300, "cached_prompt": 90, "completion": 60, "total": 450, "runs": 2,
                })
                self.assertEqual(len(store.get_keyword_library_snapshot("zotero", "user:123:ROOT0001")), 5)
                notices = [json.loads(line) for line in (root / "notifications.jsonl").read_text().splitlines()]
                self.assertEqual(len(notices), 2)
                self.assertEqual(notices[1]["request_id"], retry_request["request_id"])
                self.assertTrue(notices[1]["success"])


if __name__ == "__main__":
    unittest.main()
