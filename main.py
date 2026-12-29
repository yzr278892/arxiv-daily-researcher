"""
多数据源论文研究系统入口

运行模式（通过 --mode 参数选择）：
- daily_research（默认）：每日论文监控与研究
- trend_research：关键词驱动的研究趋势分析
"""

import argparse
import json
import os
import sys
from pathlib import Path
from datetime import date, datetime, timedelta
from time import time
from typing import Any, Optional, Sequence

# 将 src 目录加入 Python 模块搜索路径
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from config import settings
from utils.logger import setup_logger, setup_run_log
from utils.config_io import read_env
from utils.history_maintenance import HISTORY_MAINTENANCE_MODE
from utils.run_lock import RunLockWaitTimeout, daily_workflow_gate, legacy_import_activity_gate, run_lock
from utils.webui_trigger import PAPER_RESCORE_MODE, bind_trigger_daily_run

logger = setup_logger("Main")


def parse_args(argv: Optional[Sequence[str]] = None):
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description="ArXiv Daily Researcher — 多数据源论文研究系统",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
运行示例:
  python main.py                                        # 每日研究模式（默认）
  python main.py --mode trend_research --keywords "quantum error correction"
  python main.py --mode trend_research --keywords "quantum error correction" "fault tolerant" \\
                 --date-from 2024-01-01 --date-to 2024-12-31
        """,
    )
    parser.add_argument(
        "--mode",
        default="daily_research",
        choices=[
            "daily_research",
            "trend_research",
            "legacy_import",
            HISTORY_MAINTENANCE_MODE,
            "history_data_repair",
            "history_omission_scan",
            "history_url_repair",
            "history_html_template_convert",
            "supplement_run",
            "backfill_run",
            "zotero_keyword_sync",
            PAPER_RESCORE_MODE,
        ],
        help=(
            "运行模式：daily_research（每日研究，默认）、trend_research（研究趋势分析）、"
            "legacy_import（旧版本历史导入）、history_data_repair（历史数据补全）、"
            "history_maintenance（历史维护任务）、"
            "history_omission_scan（历史遗漏扫描）、history_url_repair（历史报告链接修复）、"
            "history_html_template_convert（历史 HTML 报告模板转换）、"
            "supplement_run（补充报告）或 backfill_run（过去时间段每日报告）或 "
            "zotero_keyword_sync（同步 Zotero 关键词）、paper_rescore（重评指定论文）"
        ),
    )
    parser.add_argument(
        "--target-template-version",
        type=str,
        choices=["v1", "v2"],
        default="v2",
        help="[history_html_template_convert] 目标 HTML 报告模板版本：v2（新版）或 v1（旧版）",
    )
    parser.add_argument(
        "--retry-due",
        action="store_true",
        help="[daily_research] 仅接手已到重试时间的日报",
    )
    legacy_repair_group = parser.add_mutually_exclusive_group()
    legacy_repair_group.add_argument(
        "--legacy-full-repair",
        dest="legacy_full_repair",
        action="store_true",
        help="[legacy_import] 覆盖配置，导入后执行历史数据补全、遗漏扫描和补充报告",
    )
    legacy_repair_group.add_argument(
        "--no-legacy-full-repair",
        dest="legacy_full_repair",
        action="store_false",
        help="[legacy_import] 覆盖配置，只登记旧 HTML 中已有的 arXiv 论文",
    )
    parser.set_defaults(legacy_full_repair=None)
    parser.add_argument("--history-request-json", help=argparse.SUPPRESS)
    parser.add_argument("--paper-rescore-request-json", help=argparse.SUPPRESS)
    parser.add_argument(
        "--resume-pending",
        action="store_true",
        help="[backfill_run] 继续已有待处理队列，不重新加入日期",
    )
    parser.add_argument("--backfill-request-id", help=argparse.SUPPRESS)
    parser.add_argument(
        "--target-date",
        type=str,
        default=None,
        help="[backfill_run] 单个要补跑的过去日期，格式 YYYY-MM-DD（必须早于今天）",
    )
    parser.add_argument(
        "--keywords",
        nargs="+",
        help="[trend_research] 搜索关键词，多个用空格分隔",
    )
    parser.add_argument(
        "--date-from",
        type=str,
        default=None,
        help="[trend_research/backfill_run] 起始日期，格式 YYYY-MM-DD",
    )
    parser.add_argument(
        "--date-to",
        type=str,
        default=None,
        help="[trend_research/backfill_run] 结束日期，格式 YYYY-MM-DD",
    )
    parser.add_argument(
        "--sort-order",
        type=str,
        choices=["ascending", "descending"],
        default=None,
        help="[trend_research] 时间排序方向：ascending（旧→新）或 descending（新→旧）",
    )
    parser.add_argument(
        "--max-results",
        type=int,
        default=None,
        help="[trend_research] 最大论文数（安全上限，默认使用配置文件值）",
    )
    parser.add_argument(
        "--categories",
        nargs="+",
        default=None,
        help="[trend_research] 限制搜索的 ArXiv 分类，多个用空格分隔，如 quant-ph cond-mat.mes-hall；不指定则不限制分类",
    )
    parser.add_argument(
        "--analysis-prompt",
        default=None,
        help="[trend_research] 自定义深度分析提示词；不指定则使用配置文件或技能库内置指令",
    )
    parser.add_argument(
        "--zotero-request-id",
        default="",
        help=argparse.SUPPRESS,
    )
    return parser.parse_args(argv)


def _result_exit_code(result: Any) -> int:
    """Map an explicit pipeline result to a shell-compatible exit code.

    Both pipelines return a result object with a boolean ``success`` field.
    Treating a missing or malformed result as failure is intentional: a cron
    task must not look healthy merely because an implementation path forgot to
    return its outcome.
    """
    if getattr(result, "interrupted", False):
        logger.warning("任务已中断")
        return 130

    success = getattr(result, "success", None)
    if success is True:
        return 0
    if success is False:
        error = getattr(result, "error_message", None)
        if error:
            logger.error("任务失败: %s", error)
        else:
            logger.error("任务失败，但未提供错误信息")
        return 1

    logger.error("任务未返回有效运行结果，按失败处理: %r", result)
    return 1


def _notify_standalone_supplement_result(
    workflow_id: str,
    result: Any,
    exit_code: int,
    error: str = "",
) -> None:
    """Send one summary when the CLI-only supplement mode is used directly.

    Automatic supplement processing remains part of the legacy-import notice;
    this branch only covers an explicit ``--mode supplement_run`` invocation.
    """
    if not settings.ENABLE_NOTIFICATIONS:
        return
    try:
        from notifications import NotifierAgent, WorkflowResult
        from utils.daily_research_store import DailyResearchStore

        result_error = str(getattr(result, "error_message", "") or error or "")
        summary = {
            "处理论文": int(getattr(result, "total_papers_fetched", 0) or 0),
            "合格论文": int(getattr(result, "total_qualified", 0) or 0),
            "深度分析": int(getattr(result, "total_analyzed", 0) or 0),
            "生成报告": len(getattr(result, "report_paths", {}) or {}),
            "剩余待重试": int(getattr(result, "deferred_paper_count", 0) or 0),
        }
        issues = list(getattr(result, "issues", []) or [])
        if summary["剩余待重试"] and not any("留待后续" in str(item) for item in issues):
            issues.append(f"仍有 {summary['剩余待重试']} 篇留待后续补充运行")
        workflow_result = WorkflowResult(
            workflow="补充报告",
            run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            success=exit_code == 0,
            interrupted=exit_code == 130,
            summary=summary,
            issues=issues,
            error_message=result_error or None,
        )
        store = DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)
        notifier = NotifierAgent()
        created = notifier.enqueue_workflow_result(store, workflow_id, workflow_result)
        delivery = notifier.deliver_pending_workflow_results(store)
        logger.info(
            "补充报告通知：新建 %s，发送 %s，待补发 %s",
            created,
            delivery["sent"],
            delivery["deferred"],
        )
    except Exception as exc:
        logger.warning("补充报告通知写入/发送失败: %s", exc)


def _notify_zotero_sync_result(
    request_id: str, result: Any, error: str | None, *, interrupted: bool = False
) -> None:
    """Queue one compact notification for an explicitly queued library sync."""
    if not request_id or not settings.ENABLE_NOTIFICATIONS:
        return
    try:
        from notifications import NotifierAgent, WorkflowResult
        from utils.daily_research_store import DailyResearchStore
        from utils.webui_trigger import sanitize_task_error_summary

        result_data = result if isinstance(result, dict) else {}
        issues = [sanitize_task_error_summary(error)] if error else []
        if result_data.get("truncated"):
            issues.append(sanitize_task_error_summary(
                result_data.get("limit_summary") or "已达本次读取上限，未读取的旧文献已保留。"
            ))
        workflow_result = WorkflowResult(
            workflow="Zotero 关键词同步",
            run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            success=not bool(error),
            interrupted=interrupted,
            summary={
                "文件夹": int(result_data.get("collections", 0) or 0),
                "文献": int(result_data.get("items", 0) or 0),
                "重新提取": int(result_data.get("extracted", 0) or 0),
                "词条": int(result_data.get("terms", 0) or 0),
            } if isinstance(result, dict) else {},
            issues=issues,
            error_message=sanitize_task_error_summary(error) if error else None,
        )
        store = DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)
        notifier = NotifierAgent()
        created = notifier.enqueue_workflow_result(store, request_id, workflow_result)
        delivery = notifier.deliver_pending_workflow_results(store)
        logger.info(
            "Zotero 同步通知：新建 %s，发送 %s，待补发 %s",
            created,
            delivery["sent"],
            delivery["deferred"],
        )
    except Exception:
        logger.warning("Zotero 同步通知写入或发送失败；同步状态已保留")


def _backfill_date_range_from_args(args: argparse.Namespace) -> Optional[tuple[date, date]]:
    """Normalize a legacy single day or a user-selected inclusive date range."""
    target = args.target_date
    date_from = args.date_from
    date_to = args.date_to
    if getattr(args, "resume_pending", False):
        if target or date_from or date_to or getattr(args, "backfill_request_id", None):
            raise ValueError("继续队列不能同时指定补跑日期或请求 ID")
        return None
    if target and (date_from or date_to):
        raise ValueError("backfill_run 不能同时使用 --target-date 与 --date-from/--date-to")

    if target:
        start = end = date.fromisoformat(target)
    else:
        if not date_from or not date_to:
            raise ValueError("backfill_run 必须指定 --target-date 或完整的 --date-from/--date-to")
        start = date.fromisoformat(date_from)
        end = date.fromisoformat(date_to)

    if start > end:
        raise ValueError("过去日报起始日期不能晚于结束日期")
    if end >= date.today():
        raise ValueError("过去日报日期必须早于今天")
    if start < date(1991, 1, 1):
        raise ValueError("过去日报日期早于 arXiv 可用范围")
    return start, end


def main(argv: Optional[Sequence[str]] = None, *, finish_after_report_sync: bool = False) -> int:
    """Run one selected pipeline and return its process exit code."""
    args = parse_args(argv)
    if not finish_after_report_sync or args.mode not in {"daily_research", "supplement_run", "backfill_run"}:
        return _run_mode(args)
    try:
        return _run_mode(args)
    finally:
        if settings.WEBDAV_ENABLED and settings.WEBDAV_SYNC_MODE == "after_report":
            from utils.webdav_scheduler import main as sync_tick

            sync_tick(after_report_only=True)


def _run_mode(args: argparse.Namespace) -> int:
    if args.retry_due:
        if args.mode != "daily_research":
            logger.error("--retry-due 只能用于 daily_research")
            return 1
        return _run_daily_research(retry_only=True)
    if args.mode == PAPER_RESCORE_MODE:
        return _run_queued_paper_rescore(args.paper_rescore_request_json)
    settings.ensure_directories()

    # 自动更新检查
    if settings.AUTO_UPDATE_ENABLED:
        try:
            from utils.updater import check_for_updates

            check_for_updates(logger)
        except Exception as e:
            logger.warning(f"自动更新检查失败: {e}")

    if args.legacy_full_repair is not None and args.mode != "legacy_import":
        logger.error("--legacy-full-repair / --no-legacy-full-repair 只能用于 legacy_import")
        return 1

    if args.mode == HISTORY_MAINTENANCE_MODE:
        from modes.history_maintenance import run_history_maintenance
        from utils.webui_trigger import validate_trigger_payload

        try:
            request = validate_trigger_payload(json.loads(args.history_request_json or "null"))
            if request["mode"] != HISTORY_MAINTENANCE_MODE:
                raise ValueError("任务类型必须为历史维护")
        except ValueError as exc:
            logger.error("历史维护参数无效: %s", exc)
            return 1
        log_file = setup_run_log(HISTORY_MAINTENANCE_MODE)
        logger.info("历史维护任务日志文件: %s", log_file)
        return run_history_maintenance(request)

    if args.mode == "zotero_keyword_sync":
        from modes.zotero_keyword_sync import (
            run_zotero_keyword_sync,
            safe_error_summary,
        )
        from utils.webui_trigger import safe_zotero_progress

        setup_run_log("zotero_keyword_sync")
        result = None
        error = None
        exit_code = 0
        try:
            with run_lock("zotero_keyword_sync"):
                with daily_workflow_gate(
                    logger=logger,
                    wait_note="Zotero 同步等待每日研究、补充报告或过去日报完成",
                ):
                    with legacy_import_activity_gate(
                        exclusive=True,
                        logger=logger,
                        wait_note="Zotero 同步等待趋势分析及历史维护完成",
                    ):
                        result = run_zotero_keyword_sync(request_id=args.zotero_request_id)
        except KeyboardInterrupt:
            exit_code = 130
            error = "Zotero 关键词同步已中断；旧关键词库和已完成的提取缓存已保留，可重新同步继续处理。"
            logger.warning(error)
        except Exception as exc:
            exit_code = 1
            key = str(read_env().get("ZOTERO_API_KEY") or "").strip()
            error = safe_error_summary(exc, api_key=key)
            logger.error("Zotero 关键词同步失败：%s", error)
        if error:
            if args.zotero_request_id:
                safe_zotero_progress(
                    Path(__file__).resolve().parent / "data",
                    args.zotero_request_id,
                    phase="interrupted" if exit_code == 130 else "failed",
                    result_summary=error if exit_code == 130 else "",
                    error_summary=error,
                )
        # Notify outside the execution handler so a notification problem cannot
        # reclassify the sync or trigger a second terminal notification.
        _notify_zotero_sync_result(args.zotero_request_id, result, error, interrupted=exit_code == 130)
        return exit_code

    if args.mode == "trend_research":
        # 研究趋势分析模式
        log_file = setup_run_log("trend_research")
        logger.info(f"趋势研究日志文件: {log_file}")

        if not args.keywords:
            print("错误: trend_research 模式必须指定 --keywords 参数")
            return 1

        date_to = date.today()
        if args.date_to:
            date_to = date.fromisoformat(args.date_to)

        date_from = date_to - timedelta(days=settings.RESEARCH_DEFAULT_DATE_RANGE_DAYS)
        if args.date_from:
            date_from = date.fromisoformat(args.date_from)

        sort_order = args.sort_order or settings.RESEARCH_SORT_ORDER
        max_results = (
            args.max_results if args.max_results is not None else settings.RESEARCH_MAX_RESULTS
        )
        # 面板传入的自定义深度分析提示词优先于配置文件
        if args.analysis_prompt:
            settings.RESEARCH_ANALYSIS_PROMPT = args.analysis_prompt

        from modes.trend_research import TrendResearchPipeline

        with run_lock(
            "trend_research",
            keywords=args.keywords,
            date_from=date_from,
            date_to=date_to,
            categories=args.categories,
        ):
            # 历史导入以独占 gate 排队；趋势任务持共享 gate，确保导入不会
            # 与它同时写入 SQLite 的 token/状态数据。
            with legacy_import_activity_gate(logger=logger):
                result = TrendResearchPipeline(
                    settings=settings,
                    keywords=args.keywords,
                    date_from=date_from,
                    date_to=date_to,
                    sort_order=sort_order,
                    max_results=max_results,
                    categories=args.categories,
                ).run()
        return _result_exit_code(result)

    if args.mode == "legacy_import":
        # 旧版本（v3.2）历史导入：面板触发，等待主流程空闲后运行。
        log_file = setup_run_log("legacy_import")
        logger.info(f"旧历史导入日志文件: {log_file}")

        from modes.legacy_import import main as legacy_import_main

        return legacy_import_main(full_repair=args.legacy_full_repair)

    if args.mode == "history_data_repair":
        log_file = setup_run_log("history_data_repair")
        logger.info(f"历史数据补全日志文件: {log_file}")
        from modes.history_data_repair import run_history_data_repair

        with run_lock("history_data_repair"):
            with daily_workflow_gate(
                logger=logger,
                wait_note="历史数据补全等待每日研究、补充报告或过去日报完成",
            ):
                with legacy_import_activity_gate(
                    exclusive=True,
                    logger=logger,
                    wait_note="历史数据补全等待趋势分析及其他任务空闲",
                ):
                    exit_code, _run_id, _summary = run_history_data_repair()
        return exit_code

    if args.mode == "history_omission_scan":
        log_file = setup_run_log("history_omission_scan")
        logger.info(f"历史遗漏扫描日志文件: {log_file}")
        from modes.history_omission_scan import run_history_omission_scan

        with run_lock("history_omission_scan"):
            with daily_workflow_gate(
                logger=logger,
                wait_note="历史遗漏扫描等待每日研究、补充报告或过去日报完成",
            ):
                with legacy_import_activity_gate(
                    exclusive=True,
                    logger=logger,
                    wait_note="历史遗漏扫描等待趋势分析及其他任务空闲",
                ):
                    exit_code, _run_id, _summary = run_history_omission_scan()
        return exit_code

    if args.mode == "history_url_repair":
        log_file = setup_run_log("history_url_repair")
        logger.info(f"历史报告链接修复日志文件: {log_file}")
        from modes.history_url_repair import run_history_url_repair

        with run_lock("history_url_repair"):
            with daily_workflow_gate(
                logger=logger,
                wait_note="历史报告链接修复等待每日研究、补充报告或过去日报完成",
            ):
                with legacy_import_activity_gate(
                    exclusive=True,
                    logger=logger,
                    wait_note="历史报告链接修复等待趋势分析及其他任务空闲",
                ):
                    exit_code, _run_id, _summary = run_history_url_repair()
        return exit_code

    if args.mode == "history_html_template_convert":
        log_file = setup_run_log("history_html_template_convert")
        logger.info(f"HTML 报告模板转换日志文件: {log_file}")
        from modes.history_html_template_convert import (
            run_history_html_template_convert,
        )

        with run_lock("history_html_template_convert"):
            with daily_workflow_gate(
                logger=logger,
                wait_note="HTML 报告模板转换等待每日研究、补充报告或过去日报完成",
            ):
                with legacy_import_activity_gate(
                    exclusive=True,
                    logger=logger,
                    wait_note="HTML 报告模板转换等待趋势分析及其他任务空闲",
                ):
                    exit_code, _run_id, _summary = run_history_html_template_convert(
                        target_version=args.target_template_version
                    )
        return exit_code

    if args.mode == "supplement_run":
        # 补充报告：重跑旧历史缺失/遗漏论文，产出一份补充报告。
        log_file = setup_run_log("supplement_run")
        logger.info(f"补充运行日志文件: {log_file}")

        from modes.daily_research import DailyResearchPipeline

        workflow_id = f"supplement_run_{datetime.now():%Y%m%d_%H%M%S_%f}"
        result = None
        exit_code = 1
        error = ""
        try:
            with run_lock("supplement_run"):
                with daily_workflow_gate(
                    logger=logger, wait_note="补充运行等待每日研究/过去日报完成"
                ):
                    with legacy_import_activity_gate(
                        logger=logger, wait_note="补充运行等待旧历史导入完成"
                    ):
                        result = DailyResearchPipeline().run(run_kind="supplement")
            exit_code = _result_exit_code(result)
        except KeyboardInterrupt:
            exit_code = 130
            error = "用户中断补充报告；未完成论文会保留供后续重试"
            logger.warning(error)
        except Exception as exc:
            error = str(exc)
            logger.exception("补充报告异常终止")
        finally:
            _notify_standalone_supplement_result(workflow_id, result, exit_code, error)
        return exit_code

    if args.mode == "backfill_run":
        # 过去时间段每日报告：把用户选中的每个过去日期持久化进队列，
        # 再按日期逐日重跑当天的每日研究。
        log_file = setup_run_log("backfill_run")
        logger.info(f"过去日报补跑日志文件: {log_file}")
        try:
            date_range = _backfill_date_range_from_args(args)
        except ValueError as exc:
            logger.error("backfill_run 参数无效: %s", exc)
            return 1

        from modes.backfill_queue import enqueue_and_run_backfill_range, resume_pending_backfill_queue

        with run_lock("backfill_run"):
            with daily_workflow_gate(
                logger=logger, wait_note="过去日报补跑等待每日研究/补充运行完成"
            ):
                with legacy_import_activity_gate(
                    logger=logger, wait_note="过去日报补跑等待旧历史导入完成"
                ):
                    if date_range is None:
                        return resume_pending_backfill_queue()
                    try:
                        return enqueue_and_run_backfill_range(
                            *date_range, request_id=args.backfill_request_id
                        )
                    except ValueError as exc:
                        logger.error("backfill_run 参数无效: %s", exc)
                        return 1

    return _run_daily_research()


def _run_queued_paper_rescore(request_json: str | None) -> int:
    from modes.paper_rescore import PaperRescoreError, run_paper_rescore
    from utils.daily_research_store import PaperRevisionConflict
    from utils.webui_trigger import validate_trigger_payload

    try:
        request = validate_trigger_payload(json.loads(request_json or "null"))
        if request["mode"] != PAPER_RESCORE_MODE:
            raise ValueError("Expected a paper rescore request")
    except ValueError:
        logger.error("论文重评失败：任务参数无效。")
        return 1
    setup_run_log(PAPER_RESCORE_MODE)
    try:
        with (
            run_lock(PAPER_RESCORE_MODE),
            daily_workflow_gate(logger=logger, wait_note="论文重评等待每日研究、补充报告或过去日报完成"),
            legacy_import_activity_gate(logger=logger, wait_note="论文重评等待旧历史导入完成"),
        ):
            run_paper_rescore(request)
    except PaperRevisionConflict:
        logger.error("论文重评失败：论文版本已更新，请读取当前记录并重试。")
        return 1
    except PaperRescoreError as exc:
        logger.error("论文重评失败：%s", exc)
        return 1
    except KeyboardInterrupt:
        logger.warning("论文重评已中断")
        return 130
    except Exception as exc:
        logger.error("论文重评失败：检查评分设置和 SQLite 历史库后重试（%s）。", type(exc).__name__)
        return 1
    logger.info("论文重评 %s 已完成，评分已保存。", request["request_id"])
    return 0


def _run_daily_research(*, retry_only: bool = False) -> int:
    from utils.arxiv_request import ArxivRequestDeferred
    from utils.daily_research_store import DailyResearchStore
    from utils.daily_retry import DAILY_DEFERRED_EXIT_CODE

    db_path = settings.DAILY_RESEARCH_DB_PATH
    if retry_only:
        pending = DailyResearchStore.peek_daily_retry(db_path)
        if pending is None or pending["retry_at"] > time():
            return 0
    else:
        logger.info("每日研究日志文件: %s", setup_run_log("daily_research"))

    timeout = 1 if retry_only else None
    gate_logger = None if retry_only else logger
    try:
        with (
            run_lock("daily_research"),
            daily_workflow_gate(
                logger=gate_logger, wait_note="每日研究等待补充运行/过去日报完成",
                wait_timeout_seconds=timeout,
            ),
            legacy_import_activity_gate(
                logger=gate_logger, wait_note="每日研究等待旧历史导入完成",
                wait_timeout_seconds=timeout,
            ),
        ):
            pending = DailyResearchStore.peek_daily_retry(db_path)
            if pending is None and retry_only:
                return 0
            if pending is not None:
                bind_trigger_daily_run(pending["run_id"])
            if pending is not None and pending["retry_at"] > time():
                logger.info("日报 %s 已排队，等待下次重试时间", pending["run_id"])
                return DAILY_DEFERRED_EXIT_CODE
            retry = DailyResearchStore(db_path).claim_daily_retry(time()) if pending else None
            if pending is not None and retry is None:
                return 0 if retry_only else DAILY_DEFERRED_EXIT_CODE
            if retry_only:
                logger.info("日报重试日志文件: %s", setup_run_log("daily_research"))

            from modes.daily_research import DailyResearchPipeline

            try:
                pipeline = DailyResearchPipeline()
                result = pipeline.run(daily_retry=retry) if retry else pipeline.run()
            except ArxivRequestDeferred:
                if DailyResearchStore.peek_daily_retry(db_path) is None:
                    raise
                return DAILY_DEFERRED_EXIT_CODE
    except RunLockWaitTimeout:
        if retry_only:
            return 0
        raise
    return _result_exit_code(result)


if __name__ == "__main__":
    try:
        sys.exit(main(finish_after_report_sync=os.environ.get("ADR_WEBDAV_SCHEDULER") != "1"))
    except KeyboardInterrupt:
        logger.warning("任务被用户或停止信号中断")
        sys.exit(130)
