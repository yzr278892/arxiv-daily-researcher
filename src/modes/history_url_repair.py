"""Upgrade HTTP links in already generated reports to HTTPS.

Archived Markdown and HTML reports can contain ``http://`` links created by
older data sources.  This maintenance task scans the configured report root,
rewrites only link targets, and leaves the surrounding report content intact.
It is idempotent: a second run reports zero changes and completes normally.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

from config import settings
from notifications import NotifierAgent, WorkflowResult
from utils.daily_research_store import DailyResearchStore
from utils.history_report_patch import write_text_atomic

logger = logging.getLogger("HistoryUrlRepair")

HISTORY_URL_REPAIR_STATE_KEY = "history_url_repair_summary"

# Only link targets are rewritten.  ``data-href`` and other attributes are
# deliberately excluded, and plain text references are left untouched.
_HTML_HREF_HTTP_RE = re.compile(
    r"(?P<prefix>(?<![\w-])href\s*=\s*[\"']?)http://", re.IGNORECASE
)
_MARKDOWN_TARGET_HTTP_RE = re.compile(
    r"(?P<prefix>\]\(\s*<?)http://", re.IGNORECASE
)
_MARKDOWN_REFERENCE_HTTP_RE = re.compile(
    r"(?m)(?P<prefix>^\s*\[[^\]]+\]:\s*)http://", re.IGNORECASE
)
_MARKDOWN_AUTOLINK_HTTP_RE = re.compile(
    r"(?P<prefix><)http://(?=[^>\s]+>)", re.IGNORECASE
)


def repair_report_links(text: str) -> Tuple[str, int]:
    """Return ``(updated_text, changed_link_count)`` for one report."""
    total = 0
    for pattern in (
        _HTML_HREF_HTTP_RE,
        _MARKDOWN_TARGET_HTTP_RE,
        _MARKDOWN_REFERENCE_HTTP_RE,
        _MARKDOWN_AUTOLINK_HTTP_RE,
    ):
        text, changed = pattern.subn(
            lambda match: f"{match.group('prefix')}https://", text
        )
        total += changed
    return text, total


def _report_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".md", ".html"}
    )


def _relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _save_summary(store: DailyResearchStore, summary: Dict[str, object]) -> None:
    try:
        store.set_app_state(
            HISTORY_URL_REPAIR_STATE_KEY,
            json.dumps(summary, ensure_ascii=False),
        )
    except Exception as exc:  # pragma: no cover - observability must not lose queue state
        logger.warning("历史报告链接修复汇总写入失败: %s", exc)


def _notify_result(
    store: DailyResearchStore,
    run_id: str,
    summary: Dict[str, object],
    exit_code: int,
) -> None:
    if not settings.ENABLE_NOTIFICATIONS:
        return
    issues = list(summary.get("issues") or [])
    result = WorkflowResult(
        workflow="历史报告链接修复",
        run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        success=exit_code == 0,
        interrupted=exit_code == 130,
        summary={
            "扫描文件": int(summary.get("scanned_files", 0) or 0),
            "修改文件": int(summary.get("changed_files", 0) or 0),
            "升级链接": int(summary.get("changed_links", 0) or 0),
            "报告目录": str(summary.get("reports_dir") or ""),
        },
        issues=issues,
        error_message=str(summary.get("error") or "") or None,
    )
    try:
        notifier = NotifierAgent()
        created = notifier.enqueue_workflow_result(store, run_id, result)
        delivery = notifier.deliver_pending_workflow_results(store)
        logger.info(
            "历史报告链接修复通知：新建 %s，发送 %s，待补发 %s",
            created,
            delivery["sent"],
            delivery["deferred"],
        )
    except Exception as exc:
        logger.warning("历史报告链接修复通知写入/发送失败: %s", exc)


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
            logger.debug("历史报告链接修复进度写入失败: %s", exc)

    return emit


def run_history_url_repair(
    *,
    store: Optional[DailyResearchStore] = None,
    notify: bool = True,
    reports_dir: Optional[Path] = None,
) -> tuple[int, str, Dict[str, object]]:
    """Scan archived reports and upgrade HTTP link targets in place.

    Callers exposing this as a user task must hold the daily workflow gate and
    the legacy-import activity gate, matching the other history maintenance
    jobs.
    """
    owns_store = store is None
    store = store or DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)
    root = Path(reports_dir or settings.REPORTS_DIR)
    run_id = store.start_run(0, run_kind="history_url_repair")
    progress = _progress_callback(store, run_id)
    summary: Dict[str, object] = {
        "started_at": datetime.now().isoformat(),
        "finished_at": None,
        "reports_dir": str(root),
        "scanned_files": 0,
        "changed_files": 0,
        "changed_links": 0,
        "issues": [],
    }

    try:
        files = _report_files(root)
        summary["scanned_files"] = len(files)
        store.set_run_total(run_id, len(files))
        logger.info(
            "[HistoryUrlRepair] 扫描 %s 份报告，目录 %s", len(files), root
        )

        for index, path in enumerate(files, 1):
            progress(
                phase="history_url_repair",
                detail=f"检查 {_relative(path, root)}",
                current=index,
                total=len(files),
            )
            try:
                original = path.read_text(encoding="utf-8")
            except Exception as exc:
                summary["issues"].append(
                    f"{_relative(path, root)}：读取失败：{exc}"
                )
                continue

            updated, changed = repair_report_links(original)
            if not changed:
                continue
            try:
                write_text_atomic(path, updated)
            except Exception as exc:
                summary["issues"].append(
                    f"{_relative(path, root)}：写入失败：{exc}"
                )
                continue
            summary["changed_files"] = int(summary["changed_files"]) + 1
            summary["changed_links"] = int(summary["changed_links"]) + changed
            logger.info(
                "[HistoryUrlRepair] %s：升级 %s 个链接",
                _relative(path, root),
                changed,
            )

        summary["finished_at"] = datetime.now().isoformat()
        exit_code = 0 if not summary["issues"] else 1
        if exit_code:
            summary["error"] = "部分历史报告链接修复失败；可重试本任务"
            store.fail_run(run_id, str(summary["error"]))
        else:
            store.complete_run(run_id, {})
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, exit_code)
        logger.info(
            "[HistoryUrlRepair] 完成：修改 %s/%s 份文件，升级 %s 个链接，问题 %s 个",
            summary["changed_files"],
            summary["scanned_files"],
            summary["changed_links"],
            len(summary["issues"]),
        )
        return exit_code, run_id, summary
    except KeyboardInterrupt:
        summary["error"] = "用户中断历史报告链接修复；已完成的文件保持已修复状态"
        summary["finished_at"] = datetime.now().isoformat()
        try:
            store.fail_run(run_id, str(summary["error"]))
        except Exception:
            logger.warning("历史报告链接修复中断状态写入失败", exc_info=True)
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, 130)
        return 130, run_id, summary
    except Exception as exc:
        summary["error"] = str(exc)
        summary["finished_at"] = datetime.now().isoformat()
        logger.exception("历史报告链接修复异常终止")
        try:
            store.fail_run(run_id, str(exc))
        except Exception:
            logger.warning("历史报告链接修复失败状态写入失败", exc_info=True)
        _save_summary(store, summary)
        if notify:
            _notify_result(store, run_id, summary, 1)
        return 1, run_id, summary
    finally:
        if owns_store:
            store.close()
