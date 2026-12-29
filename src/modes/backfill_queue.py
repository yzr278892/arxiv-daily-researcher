"""Durable queue runner for historical daily-report date ranges.

The WebUI sends one validated range request. This module expands it into one
SQLite queue row per calendar day, then runs those rows strictly in date order.
Completed days remain auditable; an interrupted or rate-limited worker returns
the active day to pending so the queue can resume safely after recovery.
"""

from __future__ import annotations

from contextlib import closing

import logging
from datetime import date, datetime
from typing import Any, Callable, Optional

from config import settings
from notifications import NotifierAgent, WorkflowResult
from utils.arxiv_request import ArxivRequestDeferred
from utils.daily_research_store import DailyResearchStore

logger = logging.getLogger("BackfillQueue")
# 75 already denotes a busy mode lock in the Worker trigger protocol.
DEFERRED_EXIT_CODE = 69


def _result_success(result: Any) -> bool:
    """Accept only an explicit successful pipeline result."""
    return getattr(result, "success", None) is True


def _resolve_batch_exit_codes(
    store: DailyResearchStore,
    batch_ids: set[str],
    default_code: int,
) -> dict[str, int]:
    """Derive each touched batch's result from its own durable queue state."""
    try:
        summaries = store.backfill_batch_outcomes(list(batch_ids))
    except Exception as exc:
        logger.error("过去日报队列无法读取批次结果: %s", exc)
        return dict.fromkeys(batch_ids, default_code or 1)

    results: dict[str, int] = {}
    for batch_id in batch_ids:
        summary = summaries.get(batch_id)
        if summary is None:
            results[batch_id] = default_code or 1
        elif summary["pending"] or summary["running"]:
            results[batch_id] = default_code or DEFERRED_EXIT_CODE
        elif summary["failed"]:
            results[batch_id] = 1
            if default_code == 0:
                logger.error(
                    "过去日报补跑批次 %s 仍有 %s 天失败，已保留供后续补跑",
                    batch_id,
                    summary["failed"],
                )
        else:
            results[batch_id] = 0
    return results


def drain_backfill_queue(
    store: DailyResearchStore,
    *,
    pipeline_factory: Optional[Callable[[], Any]] = None,
    batch_results: Optional[dict[str, int]] = None,
) -> int:
    """Run every pending historical date sequentially.

    A failure is recorded against its individual day and does not discard the
    remaining dates. A source cooldown persists its deadline and stops the
    whole queue, leaving later dates pending. An interruption restores its day to
    ``pending`` and the trigger exits with code 130 so the worker/UI can show
    a resumable interruption rather than a completed queue.

    A completed drain reports failure if any date in its batches failed,
    including dates from earlier attempts. ``batch_results`` optionally receives
    the separate exit code for each batch.
    """
    batch_ids: set[str] = set()
    exit_code = 1
    try:
        exit_code = _drain_backfill_queue(
            store, pipeline_factory=pipeline_factory, batch_ids=batch_ids,
        )
    except KeyboardInterrupt:
        exit_code = 130
        raise
    finally:
        resolved = _resolve_batch_exit_codes(store, batch_ids, exit_code)
        if batch_results is not None:
            batch_results.update(resolved)
    return exit_code or max(resolved.values(), default=0)


def _drain_backfill_queue(
    store: DailyResearchStore,
    *,
    batch_ids: set[str],
    pipeline_factory: Optional[Callable[[], Any]] = None,
) -> int:
    if pipeline_factory is None:
        from modes.daily_research import DailyResearchPipeline

        pipeline_factory = DailyResearchPipeline

    restored = store.recover_interrupted_backfill_jobs()
    if restored:
        logger.info("过去日报队列恢复 %s 个被中断的日期", restored)

    batch_ids.update(request["batch_id"] for request in store.pending_backfill_requests())
    processed = 0
    failed = 0
    while True:
        job = store.claim_next_backfill_job()
        if job is None:
            break

        batch_ids.add(job["batch_id"])
        target_date = date.fromisoformat(job["target_date"])
        processed += 1
        try:
            batch_progress = store.backfill_batch_summary(job["batch_id"])
            batch_total = int(batch_progress.get("total", 0) or 0)
            # This row has already been claimed as running. Completed +
            # failed + running is the visible ordinal in this user request.
            batch_current = (
                int(batch_progress.get("completed", 0) or 0)
                + int(batch_progress.get("failed", 0) or 0)
                + int(batch_progress.get("running", 0) or 0)
            )
        except Exception as exc:
            batch_total = 0
            batch_current = processed
            logger.warning("过去日报队列无法读取批次进度: %s", exc)
        logger.info(
            "[Backfill] 批次 %s：处理第 %s/%s 天（本次第 %s 个任务）：%s",
            job["batch_id"],
            batch_current,
            batch_total or "?",
            processed,
            target_date.isoformat(),
        )
        try:
            result = pipeline_factory().run(
                run_kind="backfill", target_date=target_date
            )
        except KeyboardInterrupt:
            store.requeue_backfill_job(
                job["backfill_id"], "用户中断；该日期将在下次运行时重试"
            )
            logger.warning("过去日报队列被中断，已回退日期 %s", target_date)
            return 130
        except ArxivRequestDeferred as exc:
            store.defer_backfill_job(job["backfill_id"], exc.retry_at, str(exc))
            logger.warning(
                "过去日报来源冷却，保留日期 %s 及后续队列：%s；冷却结束后继续队列",
                target_date, exc,
            )
            return DEFERRED_EXIT_CODE
        except Exception as exc:
            failed += 1
            store.fail_backfill_job(job["backfill_id"], str(exc))
            logger.exception("过去日报 %s 失败，继续处理后续日期", target_date)
            continue

        if getattr(result, "interrupted", False):
            store.requeue_backfill_job(
                job["backfill_id"], "运行被中断；该日期将在下次运行时重试"
            )
            logger.warning("过去日报 %s 被中断，已回退队列", target_date)
            return 130
        if _result_success(result):
            remaining = max(
                0, int(getattr(result, "deferred_paper_count", 0) or 0)
            )
            if remaining:
                store.requeue_backfill_job(
                    job["backfill_id"],
                    f"当日仍有 {remaining} 篇论文，已自动续跑下一批",
                )
                logger.info(
                    "[Backfill] 日期 %s 本批完成，仍有 %s 篇待处理；已自动续跑同一天",
                    target_date,
                    remaining,
                )
                continue
            store.complete_backfill_job(job["backfill_id"])
            logger.info(
                "[Backfill] 日期 %s 已完成（批次 %s 当前 %s/%s 天）",
                target_date,
                job["batch_id"],
                batch_current,
                batch_total or "?",
            )
            continue

        failed += 1
        store.fail_backfill_job(
            job["backfill_id"],
            str(getattr(result, "error_message", "过去日报运行失败")),
        )
        logger.error("过去日报 %s 未成功完成，已记录为失败", target_date)

    summary = store.backfill_queue_summary()
    logger.info(
        "过去日报队列收尾：本次处理 %s 天，失败 %s 天；待处理 %s，已完成 %s，失败累计 %s",
        processed,
        failed,
        summary["pending"],
        summary["completed"],
        summary["failed"],
    )
    if summary["pending"]:
        logger.warning("过去日报队列仍在冷却，允许重试时间：%s", summary["next_retry_at"])
        return DEFERRED_EXIT_CODE
    return 0 if failed == 0 else 1


def _notify_backfill_result(
    store: DailyResearchStore,
    request: dict[str, Any],
    batch: dict[str, Any],
    exit_code: int,
    error: str = "",
) -> None:
    """Send one durable summary for the whole user-selected date range."""
    if not settings.ENABLE_NOTIFICATIONS:
        return

    first_error = str(batch.get("first_error") or error or "")
    summary = {
        "日期范围": f"{request['date_from']} 至 {request['date_to']}",
        "排队天数": request.get("queued", 0),
        "已完成日期": batch.get("completed", 0),
        "失败日期": batch.get("failed", 0),
        "仍待处理": batch.get("pending", 0),
    }
    if batch.get("first_failed_date"):
        summary["首个失败日期"] = batch["first_failed_date"]
    if batch.get("next_retry_at"):
        summary["允许重试时间（UTC）"] = batch["next_retry_at"]
    issues = []
    if batch.get("failed"):
        issues.append(f"{batch['failed']} 个日期未生成完整报告，已保留失败状态供后续补跑")
    if batch.get("pending"):
        issues.append(f"{batch['pending']} 个日期仍在队列中，可继续待处理队列")
    if exit_code == DEFERRED_EXIT_CODE:
        first_error = first_error or "数据来源冷却中，未完成日期已保留；冷却结束后继续待处理队列"
    result = WorkflowResult(
        workflow="过去日报补跑",
        run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        success=exit_code == 0,
        interrupted=exit_code == 130,
        summary=summary,
        issues=issues,
        error_message=first_error or None,
    )
    try:
        notifier = NotifierAgent()
        # Intermediate outcomes must leave room for the final notification.
        # Repeated resumes of the same state reuse its key.
        batch_id = request["batch_id"]
        if exit_code == DEFERRED_EXIT_CODE:
            notification_id = f"{batch_id}:cooldown:{batch.get('next_retry_at') or 'pending'}"
        elif exit_code == 130:
            notification_id = f"{batch_id}:interrupted"
        else:
            notification_id = f"{batch_id}:result"
        created = notifier.enqueue_workflow_result(store, notification_id, result)
        delivery = notifier.deliver_pending_workflow_results(store)
        logger.info(
            "过去日报队列通知：新建 %s，发送 %s，待补发 %s",
            created,
            delivery["sent"],
            delivery["deferred"],
        )
    except Exception as exc:
        # Queue state is already durable and must remain unaffected by a
        # temporary webhook/email failure.
        logger.warning("过去日报队列通知写入/发送失败: %s", exc)


def enqueue_and_run_backfill_range(
    date_from: date | str, date_to: date | str, *, request_id: Optional[str] = None
) -> int:
    """Persist or recover a requested range, then drain the durable queue."""
    with closing(DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)) as store:
        request = store.enqueue_backfill_range(date_from, date_to, request_id=request_id)
        if request_id is not None:
            batch = store.backfill_batch_summary(request["batch_id"])
            if not (batch["pending"] or batch["running"]):
                exit_code = 1 if batch["failed"] else 0
                _notify_backfill_result(store, request, batch, exit_code)
                return exit_code
        logger.info(
            "过去日报队列共 %s 天：%s 至 %s（批次 %s）",
            request["queued"],
            request["date_from"],
            request["date_to"],
            request["batch_id"],
        )
        return _run_backfill_request(store, request)


def resume_pending_backfill_queue() -> int:
    """Resume the persisted queue without creating duplicate date rows."""
    with closing(DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)) as store:
        request = store.pending_backfill_request()
        if request is None:
            logger.info("过去日报队列中没有待处理日期")
            return 0
        logger.info("继续过去日报待处理队列（批次 %s）", request["batch_id"])
        return _run_backfill_request(store, request)


def _run_backfill_request(store: DailyResearchStore, request: dict[str, Any]) -> int:
    exit_code = 1
    error = ""
    requests: list[dict[str, Any]] = []
    batch_results: dict[str, int] = {}
    try:
        requests = store.pending_backfill_requests()
        exit_code = drain_backfill_queue(store, batch_results=batch_results)
    except KeyboardInterrupt:
        exit_code = 130
        error = "用户中断；未完成日期已保留在队列中"
        logger.warning(error)
    except Exception as exc:
        error = str(exc)
        logger.exception("过去日报队列异常终止")
    finally:
        if not any(item["batch_id"] == request["batch_id"] for item in requests):
            requests.append(dict(request))
        for pending in requests:
            batch_id = pending["batch_id"]
            batch_error = error if batch_id == request["batch_id"] else ""
            try:
                batch = store.backfill_batch_summary(batch_id)
            except Exception as exc:
                batch = {}
                batch_error = batch_error or f"无法读取过去日报队列状态: {exc}"
            _notify_backfill_result(
                store, pending, batch, batch_results.get(batch_id, exit_code), batch_error,
            )
    return exit_code
