import json
import os
from datetime import datetime

import pytest

from modes import history_maintenance
from utils.daily_research_store import DailyResearchStore
from utils.history_maintenance import HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
from utils.supplement_report_migration import migrate_supplement_reports
from utils.webui_trigger import (
    TriggerValidationError,
    build_main_command,
    build_trigger_payload,
    enqueue_trigger,
    next_eligible_trigger_request,
)


def _request(*steps, **args):
    return build_trigger_payload("history_maintenance", steps=list(steps), **args)


def test_task_snapshots_validated_parameters_in_execution_order(tmp_path):
    request = _request(
        "history_html_template_convert", "history_omission_scan", "legacy_import",
        "legacy_supplement", import_scope="all", target_version="v1",
        max_papers_per_step=5, run_mode="time_window",
        time_window_start="22:00", time_window_end="6:00",
    )
    assert request["args"] == {
        "steps": ["legacy_import", "legacy_supplement", "history_omission_scan", "history_html_template_convert"],
        "run_mode": "time_window", "time_window_start": "22:00", "time_window_end": "06:00",
        "import_scope": "all", "target_version": "v1", "max_papers_per_step": 5,
    }
    command = build_main_command(request, tmp_path)
    assert command[2:5] == ["--mode", "history_maintenance", "--history-request-json"]
    assert json.loads(command[5]) == request


@pytest.mark.parametrize(
    ("steps", "parameters"),
    [
        ([], {}),
        (["history_url_repair", "history_url_repair"], {}),
        (["daily_research"], {}),
        (["history_data_repair"], {"max_papers_per_step": True}),
        (["history_data_repair"], {"max_papers_per_step": -4}),
        (["history_data_repair"], {"max_papers_per_step": 10**30}),
        (["legacy_supplement"], {"max_papers_per_step": 5}),
        (["legacy_import", "legacy_supplement"], {"import_scope": "html", "max_papers_per_step": 5}),
        (["history_html_template_convert"], {"target_version": "v3"}),
        (["history_url_repair"], {"target_version": "v2"}),
        (["history_url_repair"], {"run_mode": "time_window", "time_window_start": "06:00", "time_window_end": "06:00"}),
    ],
)
def test_task_rejects_invalid_steps_and_inapplicable_parameters(steps, parameters):
    with pytest.raises(TriggerValidationError):
        _request(*steps, **parameters)


def test_dispatch_uses_each_task_window_and_prioritizes_normal_work(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.webui_trigger._worker_has_active_lock", lambda _: False)
    waiting = enqueue_trigger(
        tmp_path, "history_maintenance", steps=["history_url_repair"],
        run_mode="time_window", time_window_start="22:00", time_window_end="06:00",
    )
    idle = enqueue_trigger(tmp_path, "history_maintenance", steps=["history_url_repair"])
    usual = enqueue_trigger(tmp_path, "daily_research")
    noon = datetime(2026, 9, 1, 12)
    night = datetime(2026, 9, 1, 1)
    assert next_eligible_trigger_request(tmp_path, now=night) == usual
    usual.unlink()
    assert next_eligible_trigger_request(tmp_path, now=noon) == idle
    assert next_eligible_trigger_request(tmp_path, now=night) == waiting
    monkeypatch.setattr("utils.webui_trigger._worker_has_active_lock", lambda _: True)
    assert next_eligible_trigger_request(tmp_path, now=night) is None


def test_retry_reuses_parameters_and_skips_completed_steps(tmp_path, monkeypatch):
    store = DailyResearchStore(tmp_path / "test.sqlite")
    attempted = []
    failed = True

    def run_step(key, args, _store):
        attempted.append(key)
        assert args["target_version"] == "v1"
        if key == "supplement_report_migration" and failed:
            return 1, {"error": "迁移目标已存在"}
        return 0, {}

    monkeypatch.setattr(history_maintenance, "_run_step", run_step)
    monkeypatch.setattr(history_maintenance.settings, "ENABLE_NOTIFICATIONS", False)
    original = _request(
        "history_url_repair", "supplement_report_migration",
        "history_html_template_convert", target_version="v1",
    )
    assert history_maintenance._execute_task(store, original) == HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
    progress = store.history_maintenance_progress([original["request_id"]])[original["request_id"]]
    assert progress["state"] == "partial"
    assert progress["steps"] == {
        "history_url_repair": {"state": "succeeded"},
        "supplement_report_migration": {"state": "failed", "issue": "迁移目标已存在"},
        "history_html_template_convert": {"state": "pending"},
    }

    failed = False
    retry = build_trigger_payload("history_maintenance", retry_of=original["request_id"], **original["args"])
    assert history_maintenance._execute_task(store, retry) == 0
    assert history_maintenance._execute_task(store, retry) == 0
    assert attempted == [
        "history_url_repair", "supplement_report_migration",
        "supplement_report_migration", "history_html_template_convert",
    ]


def test_recovered_task_does_not_repeat_a_capped_step_or_send_duplicate_notices(tmp_path, monkeypatch):
    store = DailyResearchStore(tmp_path / "test.sqlite")
    request = _request("history_data_repair", "history_url_repair", max_papers_per_step=5)
    attempted = []
    stop = True

    def run_step(key, args, _store):
        attempted.append(key)
        if key == "history_data_repair":
            assert args["max_papers_per_step"] == 5
            return 0, {"pending_after": 8, "deferred_by_limit": True}
        if stop:
            raise SystemExit("interrupted process")
        return 0, {}

    class Outbox:
        def enqueue_workflow_result(self, target, run_id, result):
            target.enqueue_notification(run_id, "workflow_result", "local-test", {
                "started": result.started, "partial": result.partial, "issues": result.issues,
            })

    monkeypatch.setattr(history_maintenance, "_run_step", run_step)
    monkeypatch.setattr(history_maintenance.settings, "ENABLE_NOTIFICATIONS", True)
    monkeypatch.setattr(history_maintenance, "NotifierAgent", Outbox)
    with pytest.raises(SystemExit):
        history_maintenance._execute_task(store, request)
    stop = False
    assert history_maintenance._execute_task(store, request) == HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
    assert attempted == ["history_data_repair", "history_url_repair", "history_url_repair"]
    with store._connect() as connection:
        notices = [
            json.loads(row["payload_json"])
            for row in connection.execute("SELECT payload_json FROM notification_outbox ORDER BY outbox_id")
        ]
    assert notices[0] == {"started": True, "partial": False, "issues": []}
    assert len(notices) == 2
    assert notices[1]["partial"] and "剩余 8 篇" in notices[1]["issues"][0]


def test_supplement_move_recovers_files_and_references_after_process_exit(tmp_path, monkeypatch):
    store = DailyResearchStore(tmp_path / "test.sqlite")
    root = tmp_path / "reports"
    report = "ARXIV_Report_2026-09-01_13-14-15"
    html = root / "daily_research" / "html" / "arxiv" / f"{report}.html"
    markdown = root / "daily_research" / "markdown" / "arxiv" / f"{report}.md"
    for path in (html, markdown):
        path.parent.mkdir(parents=True)
    html.write_text("<html><title>Supplement Report</title></html>")
    markdown.write_text("# Supplement Report")
    run_id = store.start_run(0, "supplement")
    store.complete_run(run_id, {"html": str(html), "markdown": str(markdown)})
    original_replace = os.replace

    def interrupted_replace(source, destination):
        if source == markdown:
            raise SystemExit("interrupted process")
        original_replace(source, destination)

    with monkeypatch.context() as overrides:
        overrides.setattr(os, "replace", interrupted_replace)
        with pytest.raises(SystemExit):
            migrate_supplement_reports(root, store)
    assert not html.exists() and markdown.exists()
    assert str(html) in store.supplement_report_paths()
    outcome = migrate_supplement_reports(root, store)
    assert outcome["html_moved"] == outcome["markdown_moved"] == outcome["database_runs"] == 1
    assert not markdown.exists()
    assert all("/other_reports/supplement/" in path for path in store.supplement_report_paths())
    assert migrate_supplement_reports(root, store)["html_moved"] == 0
