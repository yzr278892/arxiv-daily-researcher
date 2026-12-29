"""Batch convert archived HTML reports between template v1 and v2.

Scans all ``*.html`` files under the configured reports directory (daily
research, supplement, research trend, keyword trend), converts recognized
reports to ``target_version`` (``v2`` or ``v1``) atomically while preserving
file permissions, and records a durable summary in ``app_state``.

The task is idempotent: running it again for the same target version leaves
already-matching reports untouched and reports zero conversions.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

from config import settings
from notifications import NotifierAgent, WorkflowResult
from utils.daily_research_store import DailyResearchStore
from utils.history_report_patch import write_text_atomic
from utils.html_report_templates import (
    DEFAULT_HTML_REPORT_TEMPLATE_VERSION,
    convert_report_html,
    normalize_template_version,
)

logger = logging.getLogger("HistoryHtmlTemplateConvert")

HISTORY_HTML_TEMPLATE_CONVERT_STATE_KEY = "history_html_template_convert_summary"


def _html_report_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(
        path
        for path in root.rglob("*.html")
        if path.is_file()
    )


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _save_summary(store: DailyResearchStore, summary: Dict[str, object]) -> None:
    try:
        store.set_app_state(
            HISTORY_HTML_TEMPLATE_CONVERT_STATE_KEY,
            json.dumps(summary, ensure_ascii=False),
        )
    except Exception as exc:  # pragma: no cover - observability must not lose queue state
        logger.warning("HTML 报告模板转换汇总写入失败: %s", exc)


def _notify_result(
    store: DailyResearchStore,
    run_id: str,
    summary: Dict[str, object],
    exit_code: int,
) -> None:
    if not settings.ENABLE_NOTIFICATIONS:
        return
    issues = list(summary.get("issues") or [])
    target = str(summary.get("target_version") or DEFAULT_HTML_REPORT_TEMPLATE_VERSION)
    result = WorkflowResult(
        workflow=f"HTML 报告模板转换（目标 {target}）",
        run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        success=exit_code == 0,
        interrupted=exit_code == 130,
        summary={
            "目标模板": target,
            "扫描报告": int(summary.get("scanned_files", 0) or 0),
            "已转换": int(summary.get("converted_files", 0) or 0),
            "无需转换": int(summary.get("unchanged_files", 0) or 0),
            "已跳过": int(summary.get("skipped_files", 0) or 0),
        },
        issues=issues,
        error_message=str(summary.get("error") or "") or None,
    )
    try:
        notifier = NotifierAgent()
        created = notifier.enqueue_workflow_result(store, run_id, result)
        delivery = notifier.deliver_pending_workflow_results(store)
        logger.info(
            "HTML 报告模板转换通知：新建 %s，发送 %s，待补发 %s",
            created,
            delivery["sent"],
            delivery["deferred"],
        )
    except Exception as exc:
        logger.warning("HTML 报告模板转换通知写入/发送失败: %s", exc)


def _progress_callback(store: DailyResearchStore, run_id: str):
    def emit(*, phase: str, detail: str = "", current=None, total=None) -> None:
        try:
            store.record_run_phase(
                run_id,
                phase,
                detail=detail,
                current=current,
                total=total,
            )
        except Exception as exc:  # pragma: no cover - UI heartbeat is optional
            logger.debug("HTML 报告模板转换进度写入失败: %s", exc)

    return emit


def run_history_html_template_convert(
    *,
    target_version: str = DEFAULT_HTML_REPORT_TEMPLATE_VERSION,
    store: Optional[DailyResearchStore] = None,
    notify: bool = True,
    reports_dir: Optional[Path] = None,
) -> tuple[int, str, Dict[str, object]]:
    """Convert all archived HTML reports under ``reports_dir`` to ``v1`` or ``v2``."""
    target = normalize_template_version(target_version)
    owns_store = store is None
    store = store or DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)
    root = Path(reports_dir or settings.REPORTS_DIR)
    run_id = store.start_run(0, run_kind="history_html_template_convert")
    progress = _progress_callback(store, run_id)
    summary: Dict[str, object] = {
        "target_version": target,
        "started_at": datetime.now().isoformat(),
        "finished_at": None,
        "reports_dir": str(root),
        "scanned_files": 0,
        "converted_files": 0,
        "unchanged_files": 0,
        "skipped_files": 0,
        "by_kind": {"daily": 0, "trend": 0, "keyword_trend": 0},
        "issues": [],
    }

    try:
        files = _html_report_files(root)
        summary["scanned_files"] = len(files)
        store.set_run_total(run_id, len(files))
        logger.info(
            "[HistoryHtmlTemplateConvert] 开始转换为 %s，扫描 %s 份 HTML 报告，目录 %s",
            target,
            len(files),
            root,
        )

        for index, path in enumerate(files, 1):
            rel = _relative(path, root)
            progress(
                phase="history_html_template_convert",
                detail=f"转换 {rel} → {target}",
                current=index,
                total=len(files),
            )
            try:
                original = path.read_text(encoding="utf-8")
            except Exception as exc:
                summary["issues"].append(f"{rel}：读取失败：{exc}")
                continue

            try:
                updated, changed, kind = convert_report_html(
                    original, target, path=path
                )
            except Exception as exc:
                summary["issues"].append(f"{rel}：转换失败：{exc}")
                continue

            if kind is None:
                summary["skipped_files"] = int(summary["skipped_files"]) + 1
                continue
            if not changed:
                summary["unchanged_files"] = int(summary["unchanged_files"]) + 1
                continue

            try:
                write_text_atomic(path, updated)
            except Exception as exc:
                summary["issues"].append(f"{rel}：写入失败：{exc}")
                continue

            summary["converted_files"] = int(summary["converted_files"]) + 1
            by_kind = summary["by_kind"]
            if isinstance(by_kind, dict):
                by_kind[kind] = int(by_kind.get(kind, 0)) + 1

        summary["finished_at"] = datetime.now().isoformat()
        exit_code = 0 if not summary["issues"] else 1
        if exit_code:
            summary["error"] = f"部分 HTML 报告转换为 {target} 失败；可重试本任务"
            store.fail_run(run_id, str(summary["error"]))
        else:
            store.complete_run(run_id, {})
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, exit_code)
        logger.info(
            "[HistoryHtmlTemplateConvert] 完成（目标 %s）：转换 %s/%s，无需转换 %s，跳过 %s，问题 %s",
            target,
            summary["converted_files"],
            summary["scanned_files"],
            summary["unchanged_files"],
            summary["skipped_files"],
            len(summary["issues"]),
        )
        return exit_code, run_id, summary
    except KeyboardInterrupt:
        summary["error"] = f"用户中断 HTML 报告模板转换（目标 {target}）；已完成文件已保留"
        summary["finished_at"] = datetime.now().isoformat()
        try:
            store.fail_run(run_id, str(summary["error"]))
        except Exception:
            logger.warning("HTML 报告模板转换中断状态写入失败", exc_info=True)
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, 130)
        return 130, run_id, summary
    except Exception as exc:
        summary["error"] = str(exc)
        summary["finished_at"] = datetime.now().isoformat()
        logger.exception("HTML 报告模板转换异常终止")
        try:
            store.fail_run(run_id, str(exc))
        except Exception:
            logger.warning("HTML 报告模板转换失败状态写入失败", exc_info=True)
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, 1)
        return 1, run_id, summary
    finally:
        if owns_store:
            store.close()
