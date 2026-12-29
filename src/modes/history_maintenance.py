"""Run one queued history maintenance task in its recorded step order."""

from __future__ import annotations

from contextlib import closing

import logging
from datetime import datetime, timezone
from typing import Any

from config import settings
from notifications import NotifierAgent, WorkflowResult
from utils.daily_research_store import DailyResearchStore
from utils.history_maintenance import (
    HISTORY_MAINTENANCE_MODE,
    HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE,
    HISTORY_MAINTENANCE_STEPS,
)
from utils.run_lock import daily_workflow_gate, legacy_import_activity_gate, run_lock
from utils.secret_redaction import redact_credentials

logger = logging.getLogger("HistoryMaintenance")
_EXIT_CODES = {
    "succeeded": 0,
    "partial": HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE,
    "failed": 1,
    "interrupted": 130,
}


def _run_step(
    step: str, args: dict[str, Any], store: DailyResearchStore
) -> tuple[int, dict[str, Any]]:
    if step == "legacy_import":
        from modes.legacy_import import finish_import_run, run_import

        code, run_id, summary = run_import(args["import_scope"] == "all", store=store)
        summary["workflow_scope"] = "import_only"
        for phase in ("history_repair", "supplement", "omission_scan"):
            summary[phase] = {"state": "skipped"}
        finish_import_run(store, run_id, summary, code)
        return code, summary

    if step == "legacy_supplement":
        from modes.legacy_import import run_legacy_supplement

        return run_legacy_supplement(store, paper_limit=args["max_papers_per_step"])

    if step == "supplement_report_migration":
        from utils.supplement_report_migration import migrate_supplement_reports

        return 0, migrate_supplement_reports(settings.REPORTS_DIR, store)

    if step == "history_data_repair":
        from modes.history_data_repair import run_history_data_repair

        code, _, summary = run_history_data_repair(
            store=store, notify=False, paper_limit=args["max_papers_per_step"]
        )
    elif step == "history_omission_scan":
        from modes.history_omission_scan import run_history_omission_scan

        code, _, summary = run_history_omission_scan(
            store=store, notify=False, paper_limit=args["max_papers_per_step"]
        )
    elif step == "history_url_repair":
        from modes.history_url_repair import run_history_url_repair

        code, _, summary = run_history_url_repair(store=store, notify=False)
    elif step == "history_html_template_convert":
        from modes.history_html_template_convert import run_history_html_template_convert

        code, _, summary = run_history_html_template_convert(
            store=store, notify=False, target_version=args["target_version"]
        )
    else:
        raise ValueError("未知历史维护项目。")
    return code, summary


def _step_result(code: int, summary: dict[str, Any]) -> dict[str, str]:
    details = summary.get("issues") or summary.get("errors") or []
    issue = summary.get("error") or (details[0] if isinstance(details, list) and details else "")
    pending = summary.get("pending_after") or 0
    if code == 130:
        state = "interrupted"
        issue = issue or "该步骤已中断。"
    elif code not in (0, HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE):
        state = "failed"
        issue = issue or "该步骤失败，请查看运行日志。"
    elif code == HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE or pending > 0 or issue:
        state = "partial"
        if not issue and pending:
            issue = f"剩余 {pending} 篇待处理"
            if summary.get("deferred_by_limit"):
                issue = f"已达到论文上限，{issue}"
    else:
        state = "succeeded"
    result = {"state": state}
    if issue:
        result["issue"] = redact_credentials(issue, hide_urls=True, limit=300)
    return result


def _queue_notice(
    store: DailyResearchStore, request_id: str, progress: dict[str, Any], *, started: bool = False
) -> None:
    if not settings.ENABLE_NOTIFICATIONS:
        return
    state, steps = progress["state"], progress["steps"]
    result = WorkflowResult(
        workflow="历史维护任务",
        run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        success=state == "succeeded",
        interrupted=state == "interrupted",
        started=started,
        partial=state == "partial",
        summary=(
            {"维护项目": "、".join(HISTORY_MAINTENANCE_STEPS[step] for step in steps)}
            if started else {
                "已完成": sum(item["state"] == "succeeded" for item in steps.values()),
                "总步骤": len(steps),
            }
        ),
        issues=[
            f"{HISTORY_MAINTENANCE_STEPS[step]}：{item['issue']}"
            for step, item in steps.items() if item.get("issue")
        ] if not started else [],
    )
    try:
        # Start and result each have one stable outbox key. The independent
        # dispatcher sends/retries them without holding the maintenance gates.
        key = f"{request_id}:start" if started else request_id
        NotifierAgent().enqueue_workflow_result(store, key, result)
    except Exception:
        logger.warning("历史维护任务通知未能加入发送队列", exc_info=True)


def _execute_task(store: DailyResearchStore, request: dict[str, Any]) -> int:
    request_id, args = request["request_id"], request["args"]
    retry_of = request.get("retry_of")
    previous = store.history_maintenance_progress([request_id, retry_of] if retry_of else [request_id])
    progress = previous.get(request_id)
    if progress and progress["state"] in _EXIT_CODES:
        # A container can stop after the last commit and before the trigger
        # receipt is written. Finish the hand-off without replaying any work.
        _queue_notice(store, request_id, progress)
        return _EXIT_CODES[progress["state"]]

    if not progress:
        original = previous.get(retry_of, {})
        original_steps = original.get("steps", {}) if original.get("args") == args else {}
        progress = {
            "state": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "args": args,
            "steps": {
                key: (original_steps[key] if original_steps.get(key, {}).get("state") == "succeeded"
                      else {"state": "pending"})
                for key in args["steps"]
            },
        }
    # Resume checkpoints from older versions with the original request metadata.
    if request.get("created_at"):
        progress.setdefault("created_at", request["created_at"])
    if retry_of:
        progress.setdefault("retry_of", retry_of)
    store.save_history_maintenance_progress(request_id, progress)
    _queue_notice(store, request_id, progress, started=True)

    steps = progress["steps"]
    for index, key in enumerate(args["steps"], start=1):
        if steps[key]["state"] in {"succeeded", "partial"}:
            continue
        steps[key] = {"state": "running"}
        store.save_history_maintenance_progress(request_id, progress)
        label = HISTORY_MAINTENANCE_STEPS[key]
        logger.info("历史维护任务 %s：步骤 %s/%s %s", request_id, index, len(steps), label)
        try:
            code, summary = _run_step(key, args, store)
        except KeyboardInterrupt:
            code, summary = 130, {}
        except Exception as exc:
            code, summary = 1, {"error": str(exc)}
            logger.exception("历史维护步骤失败：%s", label)
        steps[key] = _step_result(code, summary)
        outcome = steps[key]["state"]
        issue = steps[key].get("issue", "")
        logger.log(
            logging.WARNING if issue else logging.INFO,
            "历史维护步骤 %s：%s%s", label, outcome, f" · {issue}" if issue else "",
        )
        if outcome in {"failed", "interrupted"}:
            break
        store.save_history_maintenance_progress(request_id, progress)

    states = {item["state"] for item in steps.values()}
    if "interrupted" in states:
        state = "interrupted"
    elif states == {"succeeded"}:
        state = "succeeded"
    elif states & {"partial", "succeeded"}:
        state = "partial"
    else:
        state = "failed"
    progress["state"] = state
    progress["completed_at"] = datetime.now(timezone.utc).isoformat()
    store.save_history_maintenance_progress(request_id, progress)
    _queue_notice(store, request_id, progress)
    return _EXIT_CODES[state]


def run_history_maintenance(request: dict[str, Any]) -> int:
    """Hold the same workflow gates for the entire selected sequence."""
    with run_lock(HISTORY_MAINTENANCE_MODE):
        with daily_workflow_gate(logger=logger, wait_note="历史维护等待每日研究或补充报告完成"):
            with legacy_import_activity_gate(
                exclusive=True, logger=logger, wait_note="历史维护等待其他任务完成",
            ):
                with closing(DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)) as store:
                    return _execute_task(store, request)
