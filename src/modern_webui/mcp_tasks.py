"""Submit and inspect the same Worker tasks that the WebUI uses."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, UUID, uuid5

from utils.history_maintenance import HISTORY_MAINTENANCE_STEPS
from utils.trend_request import MAX_TREND_KEYWORDS, MAX_TREND_KEYWORD_LENGTH
from utils.webui_trigger import (
    TriggerIdempotencyConflict, read_trigger_request_status, sanitize_task_error_summary, trigger_daily_run_id,
)

from . import backend
from .mcp_common import McpError, spec

_RUN_MODES = {
    "run_daily_research": "daily_research",
    "run_past_daily": "backfill_run",
    "resume_past_daily": "backfill_run",
    "run_trend_research": "trend_research",
    "run_history_maintenance": "history_maintenance",
    "run_zotero_keyword_sync": "zotero_keyword_sync",
}
_DATE_RANGE = {
    "date_from": {"type": "string", "format": "date", "description": "First day, inclusive (YYYY-MM-DD)."},
    "date_to": {"type": "string", "format": "date", "description": "Last day, inclusive (YYYY-MM-DD)."},
}
_TASK_ID = {
    "request_id": {
        "type": "string", "minLength": 32, "maxLength": 36,
        "description": "UUID from a Worker queue receipt or list_tasks.",
    },
}
_IDEMPOTENCY_KEY = {
    "idempotency_key": {
        "type": "string", "minLength": 32, "maxLength": 36,
        "description": "Optional client-generated UUID. Resend the same key and arguments to recover this submission.",
    },
}
_CLOCK_TIME = {"type": "string", "pattern": r"^[0-9]{2}:[0-9]{2}$"}

TOOLS = [
    spec("run_daily_research", "Run daily research",
         "Queue one daily research run using the saved settings. Check the request ID with get_task_status.",
         "tasks:run", _IDEMPOTENCY_KEY, write=True, group="tasks", open_world=True),
    spec("run_past_daily", "Run past daily reports",
         "Queue past daily reports for an inclusive range. Both dates must precede today on the server.",
         "tasks:run", {**_DATE_RANGE, **_IDEMPOTENCY_KEY}, tuple(_DATE_RANGE),
         write=True, group="tasks", open_world=True),
    spec("resume_past_daily", "Resume past daily reports",
         "Ask the Worker to resume the unfinished dates in the existing past-report queue.",
         "tasks:run", _IDEMPOTENCY_KEY, write=True, group="tasks", open_world=True),
    spec("run_trend_research", "Run trend research",
         "Queue trend research for the selected keywords and date range. Omit analysis_prompt to use the saved prompt.",
         "tasks:run", {
             **_DATE_RANGE,
             **_IDEMPOTENCY_KEY,
             "keywords": {
                 "type": "array", "minItems": 1, "maxItems": MAX_TREND_KEYWORDS,
                 "items": {"type": "string", "minLength": 1, "maxLength": MAX_TREND_KEYWORD_LENGTH},
             },
             "categories": {
                 "type": "array", "maxItems": 64,
                 "items": {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9.-]{0,63}$"},
             },
             "sort_order": {"enum": ["ascending", "descending"], "default": "ascending"},
             "max_results": {"type": "integer", "minimum": 1, "maximum": 5000},
             "analysis_prompt": {"type": "string", "maxLength": 8000},
         }, (*_DATE_RANGE, "keywords", "max_results"), write=True, group="tasks", open_world=True),
    spec("run_history_maintenance", "Run history maintenance",
         "Queue selected maintenance steps in the same order as WebUI. "
         "Import scope all and legacy_import are required with legacy_supplement. "
         "Provide max_papers_per_step for repair, omission scan, or supplement generation, "
         "and target_version for report template conversion.",
         "tasks:run", {
             **_IDEMPOTENCY_KEY,
             "steps": {"type": "array", "minItems": 1, "uniqueItems": True,
                       "items": {"enum": list(HISTORY_MAINTENANCE_STEPS)}},
             "run_mode": {"enum": ["idle", "time_window"], "default": "idle"},
             "time_window_start": {**_CLOCK_TIME, "description": "Start time in server local time for time_window."},
             "time_window_end": {**_CLOCK_TIME, "description": "End time in server local time for time_window."},
             "max_papers_per_step": {"type": "integer", "minimum": 0, "description": "0 removes the paper limit."},
             "import_scope": {"enum": ["html", "all"], "description": "Scope for legacy_import."},
             "target_version": {"enum": ["v1", "v2"], "description": "Report template version for conversion."},
         }, ("steps",), write=True, group="tasks", open_world=True),
    spec("run_zotero_keyword_sync", "Sync Zotero keywords",
         "Queue a Zotero keyword refresh using the saved library, folders, and key. "
         "An existing sync is reused if it is still queued or running.",
         "tasks:run", _IDEMPOTENCY_KEY, write=True, group="tasks", open_world=True),
    spec("list_tasks", "List Worker tasks",
         "List recent task requests and their states, newest first, with an optional WebUI task kind filter.",
         "tasks:read", {
             "kind": {"enum": ["daily", "past", "trend", "history", "zotero"]},
             "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
         }, group="tasks"),
    spec("get_task_status", "Check Worker task status",
         "Read one retained Worker request by ID, including its state and any available result or failure summary.",
         "tasks:read", _TASK_ID, ("request_id",), group="tasks"),
    spec("retry_history_task", "Retry a history task",
         "Retry a failed or incomplete history request with its original parameters. "
         "A queued, running, or successful retry is reused. Retry its most recent request ID if that attempt fails.",
         "tasks:run", _TASK_ID, ("request_id",), write=True, group="tasks", open_world=True),
    spec("stop_task", "Stop a running research task",
         "Request a graceful stop for the running daily, past-report, or trend task identified by its queue ID.",
         "tasks:run", _TASK_ID, ("request_id",), write=True, group="tasks"),
]


def _task_id(value: str, field: str = "request_id") -> str:
    try:
        return UUID(value).hex
    except ValueError as exc:
        raise McpError("INVALID_ARGUMENT", "请提供有效的 UUID。", field=field) from exc


def _task_records():
    rows = backend.task_records(limit=None)
    locks = backend.active_locks() if any(
        row["state"] in {"starting", "running", "deferred", "interrupted"} for row in rows
    ) else []
    return list(backend._task_activity_records(rows, locks)), locks


def _counts(source: dict, keys: tuple[str, ...]) -> dict:
    return {key: source[key] for key in keys if type(source.get(key)) is int and source[key] >= 0}


def _phase_progress(heartbeat: dict | None) -> dict:
    if heartbeat is None:
        return {}
    phase = heartbeat.get("phase")
    result = _counts(heartbeat, ("current", "total", "registered", "scored", "analyzed", "completed", "failed"))
    if isinstance(phase, str) and phase in backend.PHASE_LABELS:
        result["phase"] = phase
    return result


def _retry_time(timestamp: int | float | None) -> str | None:
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc).isoformat() if timestamp else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _outcome_time(value: str | None, fallback: str) -> str:
    parsed = backend.DailyResearchStore._parse_checkpoint_timestamp(value)
    return parsed.isoformat() if parsed else fallback


def _apply_daily_result(row: dict, daily: dict, locks: list[dict]) -> dict:
    ledger_state = daily["status"]
    if row["state"] not in {"deferred", "interrupted"}:
        return row
    state = row["state"]
    if ledger_state == "running":
        if daily.get("run_owner") and any(lock.get("owner") == daily["run_owner"] for lock in locks):
            state = "running"
        elif daily.get("retry_at"):
            state = "deferred"
    elif ledger_state in {"deferred", "completed", "failed", "interrupted"}:
        state = "succeeded" if ledger_state == "completed" else ledger_state
    issue = {
        "failed": "日报重试失败，请查看工作进程日志。",
        "interrupted": "日报运行已中断。",
    }.get(state)
    continuation = None
    if row["state"] == "deferred" or daily.get("retry_at") or daily["retry_attempt"]:
        continuation = {
            "kind": "daily_retry", "run_id": daily["run_id"], "attempt": daily["retry_attempt"],
            "next_retry_at": _retry_time(daily.get("retry_at")) if state == "deferred" else None,
        }
    return {
        **row, "state": state, "issue": row["issue"] if state == "deferred" else issue,
        "updated_at": _outcome_time(daily.get("completed_at"), row["updated_at"]),
        "continuation": continuation,
    }


def _apply_backfill_result(row: dict, batch: dict, active_batch: bool) -> dict:
    state = row["state"]
    issue = row["issue"]
    updated_at = row["updated_at"]
    if not batch["pending"] and not batch["running"]:
        state = "failed" if batch["failed"] else "succeeded"
        issue = "部分或全部日期未完成，请查看工作进程日志。" if batch["failed"] else None
        updated_at = _outcome_time(batch["completed_at"], updated_at)
    elif active_batch:
        state, issue = "running", None
    return {
        **row, "state": state, "issue": issue, "updated_at": updated_at,
        "continuation": {
            "kind": "backfill_queue", "batch_id": batch["batch_id"],
            "next_retry_at": _retry_time(batch["retry_at"]) if state == "deferred" else None,
        },
    }


def _history_steps(row: dict, heartbeat: dict | None, checkpoints: dict) -> dict:
    if row["mode"] != backend.HISTORY_MAINTENANCE_MODE:
        return {}
    try:
        steps = backend._composed_history_task_row(row, heartbeat, checkpoints)["steps"]
    except (AttributeError, KeyError, TypeError):
        return {}
    states = ("pending", "running", "succeeded", "partial", "failed", "interrupted")
    visible_steps = [
        {"key": step["key"], "state": step["state"] if step["state"] in states else "unknown"}
        for step in steps
    ]
    return {
        "steps": visible_steps,
        "steps_completed": sum(step["state"] == "succeeded" for step in visible_steps),
        "steps_total": len(visible_steps),
    }


def _task_details(rows: list[dict], locks: list[dict]) -> list[dict]:
    """Add safe Worker progress and results proven by the exact run or date batch."""
    daily_ids = {}
    for row in rows:
        if row["mode"] != "daily_research":
            continue
        run_id = row.get("daily_run_id")
        if not run_id and row["state"] == "running":
            # The running receipt may predate the child's first ledger write.
            claim = read_trigger_request_status(backend.DEFAULT_DATA_DIR, row["request_id"], row["mode"])
            run_id = trigger_daily_run_id(claim or {})
        if run_id:
            daily_ids[row["request_id"]] = run_id
    batch_ids = [
        row["request_id"] for row in rows
        if row["mode"] == "backfill_run" and row["state"] not in {"queued", "starting"}
    ]
    history_ids = list(dict.fromkeys(
        request_id for row in rows if row["mode"] == backend.HISTORY_MAINTENANCE_MODE
        for request_id in (row["request_id"], row.get("retry_of")) if request_id
    ))
    store = None
    daily_runs, batches, checkpoints = {}, {}, {}
    try:
        if daily_ids or batch_ids or history_ids or any(row.get("worker_pid") for row in rows):
            store = backend.open_store()
        if store is not None:
            daily_runs = store.daily_run_outcomes(list(daily_ids.values()))
            batches = store.backfill_batch_outcomes(batch_ids)
            checkpoints = store.history_maintenance_progress(history_ids)
    except (OSError, ValueError, sqlite3.Error, backend.ModernWebUIError):
        # The shared queue remains observable while the ledger is unavailable.
        pass

    results = []
    for row in rows:
        heartbeat = None
        request_id = row["request_id"]
        kind = backend._mode_kind(row["mode"])
        candidates = backend._locks_for_kind(locks, kind) if kind else []
        worker_pid = row.get("worker_pid")
        owned_locks = [lock for lock in candidates if type(worker_pid) is int and worker_pid == lock.get("pid")]
        if (daily := daily_runs.get(daily_ids.get(request_id))) is not None:
            row = _apply_daily_result(row, daily, candidates)
            if row["state"] == "running" and daily.get("run_owner"):
                owned_locks = [lock for lock in candidates if lock.get("owner") == daily["run_owner"]]
        elif (batch := batches.get(request_id)) is not None:
            started_at = batch.get("started_at")
            owned_locks = [
                lock for lock in candidates
                if started_at and lock.get("started_at") and started_at >= lock["started_at"]
            ]
            row = _apply_backfill_result(row, batch, bool(owned_locks))
        if owned_locks and store is not None and row["state"] == "running":
            try:
                heartbeat = backend._active_run_progress(store, owned_locks)
            except (OSError, ValueError, sqlite3.Error, backend.ModernWebUIError):
                pass

        if row["mode"] == "zotero_keyword_sync":
            source = row.get("progress") or {}
            progress = _counts(source, ("collections", "papers_total", "papers_reextracted", "papers_reused", "terms_total"))
            phase = source.get("phase")
            if phase in ("connect", "extract", "completed", "failed", "interrupted"):
                progress["phase"] = phase
        else:
            progress = _phase_progress(heartbeat)
            progress.update(_history_steps(row, heartbeat, checkpoints))
            if request_id in batches:
                progress["days"] = _counts(batches[request_id], ("total", "pending", "running", "completed", "failed"))
        results.append({**row, "safe_progress": progress or None})
    return results


def _public_record(row: dict, retried: set[str]) -> dict:
    return {
        "request_id": row["request_id"],
        "kind": backend._mode_kind(row["mode"]),
        "mode": row["mode"],
        "state": row["state"],
        "created_at": row["created_at"] or None,
        "started_at": row["started_at"] or None,
        "updated_at": row["updated_at"] or None,
        "retry_of": row.get("retry_of") or None,
        "issue": row.get("issue") or None,
        "result_summary": row.get("result_summary") or None,
        "progress": row.get("safe_progress"),
        "continuation": row.get("continuation"),
        "retryable": (
            row["mode"] in backend.HISTORY_MODES and row["request_id"] not in retried
            and row["state"] in backend.HISTORY_RETRYABLE_TASK_STATES
        ),
    }


def call(name: str, args: dict, actor: dict) -> dict:
    if name in {"list_tasks", "get_task_status"}:
        request_id = _task_id(args["request_id"]) if name == "get_task_status" else None
        records, locks = _task_records()
        lookup_history = (
            args.get("kind") in {None, "history"} if request_id is None else
            not any(row["request_id"] == request_id and row["mode"] != backend.HISTORY_MAINTENANCE_MODE
                    for row in records)
        )
        if lookup_history:
            try:
                records, _ = backend._history_maintenance_records(records, backend.open_store(), request_id=request_id)
            except (OSError, ValueError, sqlite3.Error, backend.ModernWebUIError):
                # File receipts remain available while SQLite is offline.
                pass
        retried = {record["retry_of"] for record in records if record.get("retry_of")}
    if name == "list_tasks":
        kind = args.get("kind")
        limit = args.get("limit", 20)
        selected = [row for row in records if kind is None or backend._mode_kind(row["mode"]) == kind][:limit]
        return {"items": [_public_record(row, retried) for row in _task_details(selected, locks)]}

    if name == "get_task_status":
        for record in records:
            if record["request_id"] == request_id:
                (row,) = _task_details([record], locks)
                return _public_record(row, retried)
        raise McpError("TASK_NOT_FOUND", "未找到该任务的队列记录。")

    authorize = actor["recheck"]
    try:
        if name in _RUN_MODES:
            options = dict(args)
            key = options.pop("idempotency_key", None)
            request_id = None
            if key is not None:
                key = _task_id(key, "idempotency_key")
                scope = json.dumps(["arxiv-daily-researcher/task", actor["username"], name, key])
                request_id = uuid5(NAMESPACE_URL, scope).hex
            if name == "resume_past_daily":
                options["resume_pending"] = True
            return backend.enqueue_task(
                _RUN_MODES[name], options, authorize=authorize, idempotent_request_id=request_id,
            )
        if name == "retry_history_task":
            request_id = _task_id(args["request_id"])
            return backend.retry_history_task(request_id, authorize=authorize)
        if name == "stop_task":
            request_id = _task_id(args["request_id"])
            backend.stop_active_tasks(request_id=request_id, authorize=authorize)
            return {"request_id": request_id, "stop_requested": True}
    except TriggerIdempotencyConflict as exc:
        raise McpError("IDEMPOTENCY_CONFLICT", str(exc), field="idempotency_key") from exc
    except backend.ModernWebUIError as exc:
        raise McpError("TASK_REJECTED", sanitize_task_error_summary(exc)) from exc
    raise McpError("UNKNOWN_TOOL", "工具不存在，请刷新工具列表。")
