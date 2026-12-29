"""
研究趋势分析主流程

独立于每日研究模式（modes/daily_research.py），实现完整的研究趋势分析流水线：
1. 按关键词 + 时间范围从 ArXiv 搜索论文
2. 为每篇论文生成 LLM TLDR（无评分）
3. 使用 Skills 系统进行整体趋势分析
4. 生成 Markdown + HTML 报告
5. 发送通知
"""

from contextlib import closing
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, date
from pathlib import Path
from typing import List, Dict, Any

from tqdm import tqdm

from config import settings
from utils.logger import setup_logger
from utils.token_counter import token_counter
from utils.daily_research_store import DailyResearchStore
from utils.llm_health import make_database_llm_health_recorder
from sources.arxiv_source import ArxivSource
from agents.trend_agent import TrendAgent
from report.trend.reporter import TrendReporter
from notifications import NotifierAgent
from notifications.notifier import TrendRunResult
from utils.webui_trigger import sanitize_task_error_summary
from utils.trend_request import validate_trend_dates, validate_trend_keywords

logger = setup_logger("TrendResearch")


class TrendResearchPipeline:
    """
    研究趋势分析流水线。

    参数:
        settings: 全局配置对象
        keywords: 搜索关键词列表
        date_from: 搜索起始日期
        date_to: 搜索截至日期
        sort_order: 排序方向 (ascending / descending)
        max_results: 最大论文数
    """

    def __init__(
        self,
        settings,
        keywords: List[str],
        date_from: date,
        date_to: date,
        sort_order: str = "ascending",
        max_results: int = 500,
        categories: List[str] = None,
    ):
        self.settings = settings
        self.keywords = keywords
        self.date_from = date_from
        self.date_to = date_to
        self.sort_order = sort_order
        self.max_results = max_results
        self.categories = categories or []
        self._tldr_issues: List[str] = []

    def run(self) -> TrendRunResult:
        """Execute the trend pipeline and always return an explicit result."""
        self._tldr_issues: List[str] = []
        papers = []
        tldr_count = analysis_count = 0
        report_paths = {}
        failure_stage = "参数校验"
        try:
            self.keywords = validate_trend_keywords(self.keywords)
            validate_trend_dates(self.date_from, self.date_to)
            failure_stage = "初始化"
            print("\n" + "=" * 80)
            print("🔬 研究趋势分析模式启动")
            print("=" * 80 + "\n")

            logger.info("=" * 80)
            logger.info("启动研究趋势分析模式")
            logger.info(f"  关键词: {self.keywords}")
            logger.info(f"  时间范围: {self.date_from} ~ {self.date_to}")
            logger.info(f"  排序方式: {self.sort_order}")
            logger.info(f"  最大结果数: {self.max_results}")
            if self.categories:
                logger.info(f"  ArXiv 分类: {self.categories}")
            logger.info("=" * 80)

            if settings.TOKEN_TRACKING_ENABLED:
                token_counter.reset()

            # Trend reports make real cheap/smart calls too.  Reuse the main
            # SQLite ledger for passive health observations; no probe request
            # is issued and a health-write failure cannot stop the report.
            health_db_path = getattr(settings, "DAILY_RESEARCH_DB_PATH", None)
            llm_health_recorder = (
                make_database_llm_health_recorder(health_db_path)
                if health_db_path is not None
                else None
            )
            source_health_store = None
            if health_db_path is not None:
                try:
                    source_health_store = DailyResearchStore(health_db_path)
                except Exception:
                    logger.debug("趋势研究来源健康账本不可用", exc_info=True)

            def record_source_health(success: bool, error=None, count=None) -> None:
                if source_health_store is None:
                    return
                try:
                    source_health_store.record_source_health_event(
                        "arxiv",
                        success,
                        task_kind="trend_research",
                        candidate_count=count,
                        error_summary=error,
                    )
                except Exception:
                    logger.debug("趋势研究来源健康事件写入失败", exc_info=True)

            # ==================== 阶段1: 搜索论文 ====================
            failure_stage = "论文检索"
            logger.info(">>> 阶段1: 从 ArXiv 搜索论文...")

            arxiv_source = ArxivSource(
                history_dir=self.settings.HISTORY_DIR,
                max_results=self.max_results,
                # v3.2 JSON files are import-only input.  Trend runs must use
                # the same SQLite-only history semantics as daily research.
                load_legacy_history=False,
            )

            try:
                papers = arxiv_source.search_by_keywords(
                    keywords=self.keywords,
                    date_from=self.date_from,
                    date_to=self.date_to,
                    sort_order=self.sort_order,
                    max_results=self.max_results,
                    categories=self.categories,
                )
            except Exception as exc:
                record_source_health(False, error=exc)
                raise
            record_source_health(True, count=len(papers))

            if not papers:
                logger.info("未搜索到任何论文。")
                print("\n未搜索到任何论文，程序退出。")
                self._send_result_notification(total_papers=0, report_paths={}, success=True)
                return TrendRunResult(
                    run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    keywords=self.keywords,
                    date_from=str(self.date_from),
                    date_to=str(self.date_to),
                    success=True,
                )

            logger.info(f"搜索到 {len(papers)} 篇论文")
            print(f"  搜索到 {len(papers)} 篇论文")

            # ==================== 阶段2: 生成 TLDR ====================
            tldrs: Dict[str, str] = {}
            failure_stage = "模型初始化"
            trend_agent = TrendAgent()
            attach_health_recorder = getattr(trend_agent, "set_health_recorder", None)
            if callable(attach_health_recorder):
                attach_health_recorder(llm_health_recorder)

            if self.settings.RESEARCH_GENERATE_TLDR:
                failure_stage = "TL;DR 生成"
                logger.info(">>> 阶段2: 生成论文 TLDR...")

                if self.settings.ENABLE_CONCURRENCY and len(papers) > 1:
                    tldrs = self._generate_tldrs_concurrent(trend_agent, papers)
                else:
                    tldrs = self._generate_tldrs_sequential(trend_agent, papers)
            else:
                logger.info(">>> 阶段2: 跳过 TLDR 生成（配置关闭）")

            tldr_count = sum(1 for v in tldrs.values() if v)
            if self.settings.RESEARCH_GENERATE_TLDR:
                logger.info(f"  TLDR 生成完成: {tldr_count}/{len(papers)} 篇成功")

            # ==================== 阶段3: 趋势分析 ====================
            failure_stage = "综合分析"
            logger.info(">>> 阶段3: 执行趋势分析...")
            print(f"  执行趋势分析 ({len(self.settings.RESEARCH_ENABLED_SKILLS)} 个技能)...")

            trend_analysis = trend_agent.analyze_trends(
                keywords=self.keywords,
                papers=papers,
                date_from=self.date_from,
                date_to=self.date_to,
                tldrs=tldrs,
            )

            analysis_count = len(trend_analysis)
            logger.info(f"  趋势分析完成: {analysis_count} 个技能产生了结果")

            issues = []
            if self.settings.RESEARCH_GENERATE_TLDR and tldr_count < len(papers):
                issues.append(f"TL;DR 未完成：{len(papers) - tldr_count}/{len(papers)} 篇。")
                issues.extend(self._tldr_issues[:6])
                if len(self._tldr_issues) > 6:
                    issues.append(f"另有 {len(self._tldr_issues) - 6} 篇 TL;DR 失败，请查看运行日志。")
            analysis_issues = list(getattr(trend_analysis, "issues", []))
            if not analysis_count and not analysis_issues:
                analysis_issues.append("综合分析未完成：未返回任何可用分析。")
            issues.extend(analysis_issues)
            success = not issues
            error_message = None
            if issues:
                counts = [f"综合分析 {analysis_count} 项"]
                if self.settings.RESEARCH_GENERATE_TLDR:
                    counts.insert(0, f"TL;DR {tldr_count}/{len(papers)} 篇")
                details = analysis_issues[:1] + self._tldr_issues[:1]
                summary = "；".join(counts + (details or issues[:1]))
                error_message = sanitize_task_error_summary(
                    f"趋势研究{'部分完成' if tldr_count or analysis_count else '失败'}："
                    f"{summary}；已保留报告，可按相同参数重新运行。"
                )

            # ==================== 阶段4: 生成报告 ====================
            failure_stage = "报告生成"
            logger.info(">>> 阶段4: 生成研究趋势报告...")

            reporter = TrendReporter()
            report_paths = reporter.render(
                papers=papers,
                tldrs=tldrs,
                trend_analysis=trend_analysis,
                keywords=self.keywords,
                date_from=self.date_from,
                date_to=self.date_to,
                sort_order=self.sort_order,
                token_usage=(
                    token_counter.get_summary() if settings.TOKEN_TRACKING_ENABLED else None
                ),
                issues=issues,
                categories=self.categories,
                max_results=self.max_results,
            )

            # ==================== 阶段5: 发送通知 ====================
            logger.info(">>> 阶段5: 发送通知...")
            self._send_result_notification(
                total_papers=len(papers),
                report_paths=report_paths,
                success=success,
                trend_skills_count=analysis_count,
                tldr_count=tldr_count,
                token_usage=(
                    token_counter.get_summary() if settings.TOKEN_TRACKING_ENABLED else None
                ),
                error_message=error_message,
            )

            # ==================== 完成 ====================
            logger.info(">>> 阶段6: 汇总趋势研究结果")
            logger.info("=" * 80)
            if success:
                logger.info("研究趋势分析完成")
            else:
                logger.error("趋势研究任务未完成，存在失败步骤：%s", error_message)
            logger.info("=" * 80)

            print("\n" + "=" * 80)
            print("研究趋势分析完成" if success else f"趋势研究任务未完成，存在失败步骤：{error_message}")
            print("=" * 80)
            print("📊 统计信息:")
            print(f"   • 关键词: {', '.join(self.keywords)}")
            print(f"   • 时间范围: {self.date_from} ~ {self.date_to}")
            if self.categories:
                print(f"   • ArXiv 分类: {', '.join(self.categories)}")
            print(f"   • 搜索到论文: {len(papers)} 篇")
            print(f"   • TLDR 生成: {tldr_count} 篇")
            print(f"   • 趋势分析维度: {analysis_count} 个")
            print("\n📁 报告位置:")
            for fmt, path in report_paths.items():
                print(f"   • [{fmt}] {path}")
            print("=" * 80 + "\n")

            return TrendRunResult(
                run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                keywords=self.keywords,
                date_from=str(self.date_from),
                date_to=str(self.date_to),
                total_papers=len(papers),
                tldr_count=tldr_count,
                trend_skills_count=analysis_count,
                report_paths={key: str(value) for key, value in report_paths.items()},
                success=success,
                error_message=error_message,
                token_usage=(
                    token_counter.get_summary() if settings.TOKEN_TRACKING_ENABLED else {}
                ),
            )

        except KeyboardInterrupt:
            logger.warning("\n用户中断程序执行")
            print("\n⚠️  程序已被用户中断")
            return TrendRunResult(
                run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                keywords=self.keywords,
                date_from=str(self.date_from),
                date_to=str(self.date_to),
                success=False,
                interrupted=True,
                error_message="用户中断程序执行",
            )
        except Exception as e:
            error_message = sanitize_task_error_summary(f"趋势研究{failure_stage}失败：{e}")
            logger.error("%s", error_message)
            print(f"\n{error_message}")
            self._send_result_notification(
                total_papers=len(papers), report_paths=report_paths, success=False,
                trend_skills_count=analysis_count, tldr_count=tldr_count,
                error_message=error_message,
            )
            return TrendRunResult(
                run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                keywords=self.keywords,
                date_from=str(self.date_from),
                date_to=str(self.date_to),
                total_papers=len(papers),
                tldr_count=tldr_count,
                trend_skills_count=analysis_count,
                report_paths={key: str(value) for key, value in report_paths.items()},
                success=False,
                error_message=error_message,
            )
        finally:
            # 趋势运行不在 daily_runs 里，用合成 run_id 落库 token 用量；
            # 统计失败绝不影响主流程。
            try:
                if settings.TOKEN_TRACKING_ENABLED:
                    usage = token_counter.get_summary()
                    if usage.get("by_model"):
                        with closing(DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)) as store:
                            synthetic_run_id = (
                                f"trend_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
                            )
                            store.record_token_usage(
                                synthetic_run_id,
                                usage["by_model"],
                                mode="trend_research",
                            )
            except Exception:
                logger.debug("Token 用量记录失败", exc_info=True)
            for resource in (locals().get("source_health_store"), locals().get("llm_health_recorder")):
                close_fn = getattr(resource, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

    # ==================== TLDR 生成辅助 ====================

    def _generate_tldrs_sequential(self, agent: TrendAgent, papers: list) -> Dict[str, str]:
        """顺序生成 TLDR"""
        tldrs = {}
        total = len(papers)
        with tqdm(total=total, desc="📝 生成 TLDR", unit="篇", ncols=100) as pbar:
            for idx, paper in enumerate(papers, 1):
                try:
                    tldr = agent.generate_tldr(paper)
                    if not isinstance(tldr, str) or not tldr.strip():
                        raise ValueError("TL;DR 生成未返回可用正文")
                    tldrs[paper.paper_id] = tldr
                    logger.info(f"  [{idx}/{total}] {paper.title[:55]}...")
                except Exception as exc:
                    self._record_tldr_failure(paper, exc)
                pbar.update(1)
        return tldrs

    def _generate_tldrs_concurrent(self, agent: TrendAgent, papers: list) -> Dict[str, str]:
        """并发生成 TLDR"""
        tldrs = {}
        workers = min(self.settings.CONCURRENCY_WORKERS, self.settings.RESEARCH_TLDR_BATCH_SIZE)
        logger.info(f"  使用并发模式 (workers={workers})")

        with tqdm(total=len(papers), desc="📝 生成 TLDR", unit="篇", ncols=100) as pbar:
            executor = ThreadPoolExecutor(max_workers=workers)
            interrupted = False
            try:
                futures = {executor.submit(agent.generate_tldr, paper): paper for paper in papers}
                for future in as_completed(futures):
                    paper = futures[future]
                    try:
                        tldr = future.result()
                        if not isinstance(tldr, str) or not tldr.strip():
                            raise ValueError("TL;DR 生成未返回可用正文")
                        tldrs[paper.paper_id] = tldr
                    except Exception as e:
                        self._record_tldr_failure(paper, e)
                    pbar.update(1)
            except KeyboardInterrupt:
                interrupted = True
                executor.shutdown(wait=False, cancel_futures=True)
                raise
            finally:
                if not interrupted:
                    executor.shutdown(wait=True)
        return tldrs

    def _record_tldr_failure(self, paper, error: Exception) -> None:
        detail = sanitize_task_error_summary(error, max_chars=180)
        issue = f"TL;DR [{paper.paper_id}] 失败：{detail}"
        self._tldr_issues.append(issue)
        logger.warning("%s", issue)

    # ==================== 通知 ====================

    def _send_result_notification(
        self,
        total_papers: int,
        report_paths: Dict[str, Any],
        success: bool,
        trend_skills_count: int = 0,
        tldr_count: int = 0,
        token_usage: Dict[str, Any] = None,
        error_message: str | None = None,
    ):
        """发送研究趋势分析结果通知"""
        if not self.settings.ENABLE_NOTIFICATIONS:
            return

        try:
            from notifications.notifier import _load_template, _render_template, TrendRunResult

            result = TrendRunResult(
                run_timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                keywords=self.keywords,
                date_from=str(self.date_from),
                date_to=str(self.date_to),
                total_papers=total_papers,
                tldr_count=tldr_count,
                trend_skills_count=trend_skills_count,
                report_paths={k: str(v) for k, v in report_paths.items()},
                success=success,
                error_message=error_message,
                token_usage=token_usage or {},
            )

            notifier = NotifierAgent()
            notifier.notify_trend(result)
            logger.info("通知发送完成")
        except Exception as e:
            logger.warning(f"通知发送失败: {e}")
