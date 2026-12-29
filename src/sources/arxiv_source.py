"""
ArXiv 论文数据源

从 ArXiv 预印本服务器抓取论文，支持 PDF 下载和深度分析。
支持两种搜索模式：
- 分类搜索（daily_report）：按领域分类 + 时间范围
- 关键词搜索（trend_research）：按关键词 + 时间段
"""

import arxiv
import logging
import re
import signal
import time
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from email.utils import parsedate_to_datetime
import math
from typing import Any, Callable, Dict, Iterator, List, Optional

from .base_source import BasePaperSource, PaperMetadata, split_arxiv_version
from utils.arxiv_request import ArxivRequestDeferred

logger = logging.getLogger(__name__)


_ARXIV_CATEGORY_PATTERN = re.compile(r"^[A-Za-z0-9]+(?:[.-][A-Za-z0-9-]+)*$")
ARXIV_ID_LOOKUP_BATCH_SIZE = 50


def normalize_arxiv_domains(domains: Optional[List[str]]) -> List[str]:
    """Return a safe, non-empty arXiv category list.

    ``None`` retains the long-standing direct-source default.  An explicit
    empty list is different: it almost always means a configuration mistake,
    and treating it as a successful zero-result scan would advance the daily
    checkpoint while querying no arXiv category at all.

    Category values are also kept deliberately narrow before they are placed
    in an arXiv query string.  This turns malformed UI/manual configuration
    into a visible error instead of a surprising broad or empty query.
    """
    if domains is None:
        return ["quant-ph"]
    if isinstance(domains, (str, bytes)):
        raise ValueError("ArXiv 目标领域必须是分类列表，不能是单个字符串")

    try:
        configured_domains = list(domains)
    except TypeError as exc:
        raise ValueError("ArXiv 目标领域必须是非空分类列表") from exc

    normalized = []
    seen = set()
    for configured_domain in configured_domains:
        if not isinstance(configured_domain, str):
            raise ValueError(
                f"ArXiv 领域代码必须是非空字符串: {configured_domain!r}"
            )
        domain = configured_domain.strip()
        if not domain or not _ARXIV_CATEGORY_PATTERN.fullmatch(domain):
            raise ValueError(
                f"无效的 ArXiv 领域代码: {configured_domain!r}。"
                "示例: quant-ph、cs.AI、physics.optics"
            )
        if domain not in seen:
            normalized.append(domain)
            seen.add(domain)

    if not normalized:
        raise ValueError(
            "ArXiv 已启用但未配置目标领域；请至少设置一个分类，例如 quant-ph 或 cs.AI"
        )
    return normalized


class _ArxivTimeoutError(TimeoutError):
    """ArXiv 抓取超时异常。"""


# Use one response for typical daily date windows. This reduces requests and the
# chance of joining pages from different index snapshots without weakening validation.
_ARXIV_QUERY_PAGE_SIZE = 1000

# Keep each daily query within the first 10,000 results. Larger windows are
# divided into smaller queries before the client attempts a deeper offset.
_ARXIV_MAX_DAILY_QUERY_PAGES = 10_000 // _ARXIV_QUERY_PAGE_SIZE
_ARXIV_SUBMISSION_HISTORY_START = datetime(1991, 1, 1, tzinfo=timezone.utc)

# SIGALRM 看门狗只能在 POSIX 主线程安装；不可用时原实现会静默失效，
# 因此改为首次禁用时记录一条明确 WARNING（进程内只记一次）。
_TIMEOUT_GUARD_WARNED = False


class ArxivFetchError(RuntimeError):
    """ArXiv 抓取失败异常。

    查询参数、响应或扫描发生错误时抛出；来源冷却使用 ArxivRequestDeferred，
    由调用方保留任务参数，后续任务在共享冷却结束后复用成功页继续扫描。
    """


class ArxivScanReceiptError(ArxivFetchError):
    """Raised when a complete arXiv scan cannot produce an audit receipt."""


class ArxivPageLimitError(ArxivFetchError):
    """A bounded query ended before it reached its time boundary."""


class _timeout_guard:
    """使用 SIGALRM 对阻塞调用设置硬超时（Linux 主线程可用）。

    超时语义是"无进展"看门狗：只要持续收到结果（``touch()`` 重置闹钟），
    多页完整扫描可以合法地跑超过 ``seconds``；只有真正停摆（单次请求
    卡死、分页间无响应）才触发超时。arxiv 客户端在分页之间强制 6 秒
    间隔，把整个扫描窗口当成单次请求的硬超时会在大时间窗下必然误杀。
    """

    def __init__(self, seconds: int):
        self.seconds = max(0, int(seconds or 0))
        self._old_handler = None
        self._enabled = False

    def _disable(self, reason: str) -> None:
        """标记看门狗不可用并说明原因（每个进程只报告一次）。"""
        global _TIMEOUT_GUARD_WARNED
        self._enabled = False
        if _TIMEOUT_GUARD_WARNED:
            return
        _TIMEOUT_GUARD_WARNED = True
        logger.warning(
            "⚠️  [ArXiv] 抓取超时看门狗不可用（%s）：本次抓取不会在请求无进展时"
            "强制超时，卡住的请求只能依赖 arXiv 客户端自身的重试与网络超时。",
            reason,
        )

    def __enter__(self):
        if self.seconds <= 0:
            return self
        if not hasattr(signal, "SIGALRM"):
            self._disable("当前平台不支持 signal.SIGALRM")
            return self
        try:
            self._old_handler = signal.getsignal(signal.SIGALRM)

            def _handler(signum, frame):
                raise _ArxivTimeoutError(f"ArXiv 请求超时（>{self.seconds}s 无进展）")

            signal.signal(signal.SIGALRM, _handler)
            signal.alarm(self.seconds)
            self._enabled = True
        except Exception as exc:
            # ``signal.signal`` only works on the main thread; a silently
            # missing watchdog would hide the loss of that protection.
            self._disable(f"无法安装 SIGALRM 处理器（可能不在主线程）：{exc}")
        return self

    def touch(self):
        """有新结果到达时重置倒计时（仅在启用时生效）。"""
        if self._enabled:
            signal.alarm(self.seconds)

    def __exit__(self, exc_type, exc, tb):
        if self._enabled:
            signal.alarm(0)
            if self._old_handler is not None:
                signal.signal(signal.SIGALRM, self._old_handler)
        return False


def _is_rate_limit_error(exc: BaseException) -> bool:
    """识别 arXiv 限流（429 / Too Many Requests）。"""
    if getattr(exc, "status_code", getattr(exc, "status", getattr(exc, "code", None))) == 429:
        return True
    error_msg = str(exc)
    return "429" in error_msg or "Too Many Requests" in error_msg


def _retry_after_seconds(exc: BaseException) -> Optional[int]:
    """从 HTTPError 风格异常里提取 Retry-After 提示（秒）。"""
    headers = getattr(exc, "headers", None)
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None
    for key in ("Retry-After", "retry-after"):
        try:
            raw = getter(key)
        except Exception:
            raw = None
        if raw:
            try:
                return max(1, int(str(raw).strip()))
            except ValueError:
                try:
                    deadline = parsedate_to_datetime(str(raw))
                    if deadline.tzinfo is None:
                        deadline = deadline.replace(tzinfo=timezone.utc)
                    return max(0, math.ceil((deadline - datetime.now(timezone.utc)).total_seconds()))
                except (TypeError, ValueError, OverflowError):
                    continue
    return None


def _arxiv_retry_wait(exc: BaseException, retry_count: int) -> int:
    """按错误类别计算下一次重试前的等待秒数（含 Retry-After 遵从）。

    - 超时/一般错误（含 503 服务端错误）：线性 30s×n，封顶 90s
    - 速率限制：指数 60s×2^(n-1)，封顶 480s
    - 响应头带 Retry-After 且更长时，完整遵从服务端冷却时间
    """
    if isinstance(exc, _ArxivTimeoutError):
        wait = min(30 * retry_count, 90)
    elif _is_rate_limit_error(exc):
        wait = min(60 * (2 ** (retry_count - 1)), 480)
    else:
        wait = min(30 * retry_count, 90)
    retry_after = _retry_after_seconds(exc)
    if retry_after is not None:
        wait = max(wait, retry_after)
    return wait


class ArxivSource(BasePaperSource):
    """
    ArXiv 论文数据源。

    特点：
    - 支持按领域分类（如 quant-ph, cs.AI）抓取
    - 支持 PDF 下载，可进行深度分析
    - 使用官方 arxiv Python 库
    - 支持网络代理
    """

    def __init__(
        self,
        history_dir: Path,
        max_results: int = 100,
        proxy_dict: dict = None,
        announcement_lookback_grace_days: int = 2,
        load_legacy_history: bool = True,
    ):
        """
        初始化 ArXiv 数据源。

        参数:
            history_dir: 历史记录存储目录
            max_results: 兼容旧配置的参数。日报抓取不再按数量截断，始终扫描时间窗口内的全部结果。
            proxy_dict: 代理配置字典，如 {"http": "...", "https": "..."}
            announcement_lookback_grace_days: 为公告/API 索引延迟额外回看的天数。
        """
        super().__init__(
            "arxiv", history_dir, load_legacy_history=load_legacy_history
        )
        self.max_results = max_results
        self.announcement_lookback_grace_days = max(
            0, int(announcement_lookback_grace_days)
        )
        # arXiv API 对分页请求有严格的速率要求。max_results 只保留用于兼容旧配置，
        # 日报查询使用 max_results=None，不能因为候选数量达到配置值而漏掉论文。
        self.client = arxiv.Client(
            page_size=_ARXIV_QUERY_PAGE_SIZE, delay_seconds=0, num_retries=0
        )
        from utils.arxiv_client import create_arxiv_transport

        self.client._session = create_arxiv_transport(proxy_dict=proxy_dict)
        if self.client._session.proxies:
            logger.info("[ArXiv] 已配置网络代理")

    @property
    def display_name(self) -> str:
        return "ArXiv"

    def can_download_pdf(self) -> bool:
        return True

    @staticmethod
    def _format_api_timestamp(value: datetime) -> str:
        """格式化为 arXiv API 使用的 UTC 时间戳。"""
        return value.astimezone(timezone.utc).strftime("%Y%m%d%H%M")

    def _submission_date_search(
        self, domain: str, start: datetime, end: datetime, sort_by: arxiv.SortCriterion
    ) -> arxiv.Search:
        return arxiv.Search(
            query=(
                f"cat:{domain} AND submittedDate:"
                f"[{self._format_api_timestamp(start)} TO {self._format_api_timestamp(end)}]"
            ),
            max_results=None,
            sort_by=sort_by,
            sort_order=arxiv.SortOrder.Descending,
        )

    @staticmethod
    def _metadata_from_result(result) -> PaperMetadata:
        """将 arXiv 客户端结果转换为统一元数据。"""
        return PaperMetadata(
            paper_id=result.get_short_id(),
            title=result.title,
            authors=[author.name for author in result.authors],
            abstract=result.summary,
            published_date=result.published,
            url=result.entry_id,
            source="arxiv",
            pdf_url=result.pdf_url,
            doi=result.doi,
            categories=list(result.categories) if result.categories else [],
            updated_date=result.updated,
        )

    def _fetch_query_results(
        self,
        search: arxiv.Search,
        cutoff_date: datetime,
        boundary_field: str,
        fetch_timeout_seconds: int,
        page_size: Optional[int] = None,
        max_pages: Optional[int] = None,
        context: str = "",
        window_end: Optional[datetime] = None,
    ) -> tuple[list, Dict[str, Any]]:
        """
        获取排序时间窗口内的查询结果。

        arxiv.Client 会按 page_size 自动分页；这里仅在排序字段早于时间边界时
        停止，因此不会因为历史记录数量或 max_results 配置提前结束。
        ``max_pages`` 为 None 时保持该行为。达到页数预算且未读到时间下界时，
        记录为未完成，避免通过下一个分页偏移量探测边界。
        """
        results = []
        api_total = 0
        page_count = 0
        truncated = False
        # arxiv.py does not expose page callbacks.  Its Client results iterator
        # still walks pages in fixed ``client.page_size`` chunks, so derive the
        # number of observed result pages from consumed API entries.  This is
        # exact for full pages and intentionally reports one final
        # partial/boundary page when we stop at the first older record.
        configured_page_size = max(
            1, int(page_size or getattr(self.client, "page_size", 100))
        )
        entry_budget = max_pages * configured_page_size if max_pages is not None else None
        guard = _timeout_guard(fetch_timeout_seconds)
        with guard:
            for result in self.client.results(search):
                guard.touch()
                api_total += 1
                page_count = ((api_total - 1) // configured_page_size) + 1
                boundary = getattr(result, boundary_field)
                if boundary < cutoff_date:
                    break
                if window_end is None or boundary <= window_end:
                    results.append(result)
                if api_total == entry_budget:
                    truncated = True
                    logger.warning(
                        "    ⚠️  [ArXiv] 领域 %s 的查询达到页数上限 %d 页，"
                        "已停止继续分页（已检查约 %d 条 API 条目，截止日期 %s）",
                        context or "?",
                        max_pages,
                        api_total,
                        cutoff_date.isoformat(),
                    )
                    break
        return results, {
            "api_entries_checked": api_total,
            "pages_observed": page_count,
            "window_entries": len(results),
            "truncated": truncated,
        }

    def _iter_daily_query_results(
        self,
        search: arxiv.Search,
        cutoff_date: datetime,
        boundary_field: str,
        fetch_timeout_seconds: int,
        *,
        domain: str,
        submission_window: tuple[datetime, datetime],
        query_receipt: Dict[str, Any],
        window_end: Optional[datetime],
        first_split_at: Optional[datetime] = None,
    ) -> Iterator[arxiv.Result]:
        """Recover a dense query using API-supported submission date ranges."""
        pending = [(search, *submission_window, first_split_at)]
        minute = timedelta(minutes=1)
        while pending:
            current, start, end, midpoint = pending.pop()
            query_receipt["attempts"] += 1
            results, page_receipt = self._fetch_query_results(
                current,
                cutoff_date,
                boundary_field,
                fetch_timeout_seconds,
                max_pages=_ARXIV_MAX_DAILY_QUERY_PAGES,
                context=domain,
                window_end=window_end,
            )
            for field in ("api_entries_checked", "pages_observed"):
                query_receipt[field] += page_receipt[field]
            if not page_receipt["truncated"]:
                query_receipt["window_entries"] += page_receipt["window_entries"]
                yield from results
                continue

            query_receipt["truncated"] = True
            # submittedDate is the API's only date filter. Keep sorting by the
            # requested field, and use the same exact cutoff in every subquery.
            # Split at whole minutes and share the inclusive boundary to avoid
            # gaps. The current domain's version deduplication absorbs overlaps.
            # Use only the original scan bounds to keep cache keys stable on replay.
            if midpoint is None or not start < midpoint < end:
                midpoint = start + ((end - start) // minute // 2) * minute
            if not start < midpoint < end:
                raise ArxivPageLimitError(
                    f"领域 {domain} 的最小提交时间区间 {start.isoformat()} 至 {end.isoformat()} "
                    f"达到 {_ARXIV_MAX_DAILY_QUERY_PAGES} 页上限，时间窗口未扫描完整"
                )
            logger.info(
                "    领域 %s 将提交时间区间 %s 至 %s 分段重新扫描",
                domain, start.isoformat(), end.isoformat(),
            )
            for child_start, child_end in ((start, midpoint), (midpoint, end)):
                child = self._submission_date_search(
                    domain, child_start, child_end, current.sort_by
                )
                pending.append((child, child_start, child_end, None))
        query_receipt["truncated"] = False

    @staticmethod
    def _new_domain_receipt(domain: str, searches: tuple) -> Dict[str, Any]:
        """Build a JSON-safe receipt before any request is attempted."""
        return {
            "domain": domain,
            "status": "running",
            "queries": {
                query_kind: {
                    "boundary_field": boundary_field,
                    "api_entries_checked": 0,
                    "pages_observed": 0,
                    "window_entries": 0,
                    "attempts": 0,
                    "error": None,
                }
                for query_kind, _search, boundary_field, _submission_window in searches
            },
            "deduplicated_within_domain": 0,
            "skipped_legacy_history": 0,
            "skipped_already_collected": 0,
            "new_candidates": 0,
            "error": None,
        }

    @staticmethod
    def _build_scan_receipt(
        *,
        fetched_at: datetime,
        normal_days: int,
        effective_days: int,
        cutoff_date: datetime,
        window_end: datetime,
        domains: List[str],
        domain_receipts: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Return a complete, non-secret receipt for one arXiv source scan."""
        return {
            "source": "arxiv",
            "status": "succeeded"
            if all(item.get("status") == "succeeded" for item in domain_receipts)
            else "failed",
            "scanned_at": fetched_at.isoformat(),
            # ``requested_scan_days`` is the recovery-aware interval passed by
            # the daily pipeline.  The source-level announcement grace below
            # is additional and is deliberately shown separately.
            "requested_scan_days": normal_days,
            "announcement_lookback_grace_days": effective_days - normal_days,
            "effective_days": effective_days,
            "window_start": cutoff_date.isoformat(),
            "window_end": window_end.isoformat(),
            "domains": list(domains),
            "domain_receipts": domain_receipts,
            "total_new_candidates": sum(
                int(item.get("new_candidates", 0)) for item in domain_receipts
            ),
        }

    @staticmethod
    def _notify_scan_receipt(
        callback: Optional[Callable[[Dict[str, Any]], None]], receipt: Dict[str, Any]
    ) -> None:
        """Persist a receipt through the caller without hiding callback errors."""
        if callback is not None:
            callback(receipt)

    def fetch_papers(
        self,
        days: int,
        domains: List[str] = None,
        *,
        scan_started_at: Optional[datetime] = None,
        split_submitted: bool = False,
        announcement_lookback_grace_days: Optional[int] = None,
        **kwargs,
    ) -> List[PaperMetadata]:
        """
        从 ArXiv 抓取指定领域最近 N 天的论文。

        参数:
            days: 搜索最近 N 天的论文
            domains: ArXiv 领域分类列表，如 ["quant-ph", "cs.AI"]
            scan_started_at: 日报首次扫描时间，用于固定查询边界。
            split_submitted: 分成两个提交时间区间，分别校验完整分页。
            announcement_lookback_grace_days: 初次扫描时配置的公告延迟回看天数。

        返回:
            List[PaperMetadata]: 论文元数据列表
        """
        domains = normalize_arxiv_domains(domains)

        all_papers = {}
        fetched_at = datetime.now(timezone.utc)
        if scan_started_at is not None:
            if not isinstance(scan_started_at, datetime) or scan_started_at.utcoffset() is None:
                raise ValueError("arXiv 扫描时间需要包含时区")
            scan_started_at = scan_started_at.astimezone(timezone.utc)
        window_end = scan_started_at or fetched_at
        normal_days = max(1, int(days))
        grace = (
            self.announcement_lookback_grace_days
            if announcement_lookback_grace_days is None else announcement_lookback_grace_days
        )
        effective_days = normal_days + grace
        cutoff_date = window_end - timedelta(days=effective_days)
        # Replay retains the UTC-day query envelope and exact time bounds.
        query_start = cutoff_date.replace(hour=0, minute=0, second=0, microsecond=0)
        query_end = window_end.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        submitted_windows = [(query_start, query_end)]
        if split_submitted:
            # The API accepts inclusive minute bounds. Include the shared
            # boundary in both queries and deduplicate exact versions below.
            midpoint = query_start + (query_end - query_start) / 2
            submitted_windows = [(midpoint, query_end), (query_start, midpoint)]
            logger.info("arXiv 提交时间查询分成两个区间，逐段校验完整分页")

        try:
            from config import settings as _settings

            fetch_timeout_seconds = int(
                kwargs.get(
                    "fetch_timeout_seconds",
                    getattr(_settings, "ARXIV_FETCH_TIMEOUT_SECONDS", 180),
                )
            )
        except Exception:
            fetch_timeout_seconds = int(kwargs.get("fetch_timeout_seconds", 180))

        logger.info("[ArXiv] 开始抓取论文")
        logger.info(f"  目标领域: {domains}")
        logger.info(
            "  时间范围: %s 至 %s（配置 %s 天 + 公告延迟回看 %s 天）",
            cutoff_date.isoformat(),
            window_end.isoformat(),
            normal_days,
            grace,
        )
        logger.info("  抓取策略: 按提交时间和最后更新时间完整分页（不受 max_results 限制）")

        scan_receipt_callback = kwargs.get("scan_receipt_callback")
        domain_receipts: List[Dict[str, Any]] = []

        # 记录因严重错误失败的领域及其最后错误信息
        failed_domains: list = []
        deferred_error: Optional[ArxivRequestDeferred] = None

        for domain in domains:
            logger.info(f"  正在抓取领域 {domain}...")

            # 第一个查询覆盖时间窗口内首次提交的论文。查询本身带边界，且
            # max_results=None 让 arxiv.Client 继续请求全部分页。
            submitted_searches = tuple(
                (
                    "submitted",
                    self._submission_date_search(
                        domain, start, end, arxiv.SortCriterion.SubmittedDate
                    ),
                    "published",
                    (start, end),
                )
                for start, end in submitted_windows
            )
            searches = submitted_searches + (
                (
                    "updated",
                    arxiv.Search(
                        query=f"cat:{domain}",
                        max_results=None,
                        sort_by=arxiv.SortCriterion.LastUpdatedDate,
                        sort_order=arxiv.SortOrder.Descending,
                    ),
                    "updated",
                    # All arXiv submissions date from 1991 onward. A revision
                    # within the scan window can belong to an earlier paper.
                    (_ARXIV_SUBMISSION_HISTORY_START, query_end),
                ),
            )
            domain_receipt = self._new_domain_receipt(domain, searches)
            domain_receipts.append(domain_receipt)

            domain_failed = False
            last_error_msg = ""
            try:
                domain_papers = {}
                count = 0
                skipped_processed = 0
                skipped_already_collected = 0
                duplicate_within_domain = 0
                active_query_kind = None
                for query_kind, search, boundary_field, submission_window in searches:
                    active_query_kind = query_kind
                    query_receipt = domain_receipt["queries"][query_kind]
                    query_results = self._iter_daily_query_results(
                        search,
                        cutoff_date,
                        boundary_field,
                        fetch_timeout_seconds,
                        domain=domain,
                        submission_window=submission_window,
                        query_receipt=query_receipt,
                        window_end=scan_started_at,
                        first_split_at=query_start if query_kind == "updated" else None,
                    )
                    for result in query_results:
                        paper_id = result.get_short_id()

                        # 重叠区间和提交/更新查询可能返回同一版本。
                        if paper_id in domain_papers:
                            duplicate_within_domain += 1
                            continue

                        # 历史记录只跳过已经成功处理的精确版本；不能用连续已处理
                        # 的数量作为早停条件，否则会漏掉后续的新版本。
                        if self.is_processed(paper_id):
                            skipped_processed += 1
                            continue

                        # A paper can belong to more than one configured
                        # category.  Retain it once but report that cross-
                        # domain de-duplication explicitly, instead of
                        # making a lower per-domain result look mysterious.
                        if paper_id in all_papers:
                            skipped_already_collected += 1
                            continue

                        domain_papers[paper_id] = self._metadata_from_result(result)
                    query_receipt["error"] = None

                all_papers.update(domain_papers)
                count = len(domain_papers)
                domain_receipt.update(
                    {
                        "status": "succeeded",
                        "deduplicated_within_domain": duplicate_within_domain,
                        "skipped_legacy_history": skipped_processed,
                        "skipped_already_collected": skipped_already_collected,
                        "new_candidates": count,
                        "error": None,
                    }
                )

                api_total = sum(
                    query["api_entries_checked"]
                    for query in domain_receipt["queries"].values()
                )

                # 增强诊断日志
                logger.info(f"    领域 {domain}: 发现 {count} 篇新论文（提交/更新查询 API 结果 {api_total} 条）")
                if api_total > 0 and count == 0:
                    logger.info(
                        f"    诊断信息: API 返回 {api_total} 篇，"
                        f"已处理跳过 {skipped_processed} 篇，"
                        f"跨领域去重 {skipped_already_collected} 篇"
                    )
                domain_failed = False

            except Exception as exc:
                last_error_msg = str(exc)
                if active_query_kind is not None:
                    domain_receipt["queries"][active_query_kind]["error"] = last_error_msg[:1000]
                domain_failed = True
                if isinstance(exc, ArxivRequestDeferred):
                    deferred_error = exc
                    exc.submitted_pagination_conflict = (
                        exc.pagination_conflict and active_query_kind == "submitted"
                    )
                    domain_receipt["next_retry_at"] = datetime.fromtimestamp(
                        exc.retry_at, timezone.utc
                    ).isoformat()
                logger.warning("    领域 %s 抓取已停止: %s", domain, last_error_msg)

            if domain_failed:
                domain_receipt.update(
                    {
                        "status": "failed",
                        "error": last_error_msg or "ArXiv domain scan failed",
                    }
                )
                failed_domains.append((domain, last_error_msg))
                if deferred_error is not None:
                    # The same upstream cooldown covers every category. Keep
                    # the receipt failed, preserving the scan watermark.
                    break

        # The per-domain `new_candidates` counters intentionally show how
        # many entries were unique at the point that category was scanned.
        # The source-level count below is the authoritative cross-category
        # total, because one paper may be listed in several categories.

        papers = list(all_papers.values())
        receipt = self._build_scan_receipt(
            fetched_at=fetched_at,
            normal_days=normal_days,
            effective_days=effective_days,
            cutoff_date=cutoff_date,
            window_end=window_end,
            domains=domains,
            domain_receipts=domain_receipts,
        )
        receipt["total_new_candidates"] = len(papers)
        try:
            self._notify_scan_receipt(scan_receipt_callback, receipt)
        except Exception as exc:
            # Without the receipt there is no durable evidence that every
            # configured category was scanned.  Fail closed before reports or
            # watermarks can be committed.
            raise ArxivScanReceiptError(f"无法持久化 ArXiv 扫描收据: {exc}") from exc
        logger.info(f"[ArXiv] 总计发现 {len(papers)} 篇新论文")

        # 任意领域失败都必须明确报错。部分领域成功不能伪装成完整日报，
        # 否则漏抓会被当作“当天没有论文”，并在之后失去补抓机会。
        if deferred_error is not None:
            raise deferred_error
        if failed_domains:
            domain_errors = "; ".join(f"{d}({e})" for d, e in failed_domains)
            raise ArxivFetchError(
                f"ArXiv 抓取未完成，失败领域及错误: {domain_errors}；"
                f"已暂存 {len(papers)} 篇结果，下一次运行应重试失败领域"
            )

        return papers

    def search_by_keywords(
        self,
        keywords: List[str],
        date_from: date,
        date_to: date,
        sort_order: str = "ascending",
        max_results: int = 500,
        categories: Optional[List[str]] = None,
    ) -> List[PaperMetadata]:
        """
        按关键词和时间范围搜索 ArXiv 论文（研究趋势模式专用）。

        使用 all: 字段搜索（标题+摘要+全文），多个关键词用 AND 连接。
        时间范围通过 submittedDate:[YYYYMMDD TO YYYYMMDD] 过滤。
        可选地通过 cat: 限制搜索分类，多个分类用 OR 连接。
        不查询历史记录，不去重，每次独立执行。

        参数:
            keywords: 搜索关键词列表
            date_from: 开始日期
            date_to: 结束日期
            sort_order: 排序方向，"ascending"(旧→新) 或 "descending"(新→旧)
            max_results: 最大结果数（0 = 不限制）
            categories: ArXiv 分类列表，如 ["quant-ph", "cond-mat"]；空列表则不限制分类

        返回:
            按发表时间排序的论文列表
        """
        # 构建查询：多个关键词用 AND 连接，每个关键词用 all: 搜索
        keyword_parts = []
        for kw in keywords:
            # 如果关键词包含空格，用引号包裹做短语匹配
            if " " in kw:
                keyword_parts.append(f'all:"{kw}"')
            else:
                keyword_parts.append(f"all:{kw}")
        keyword_query = " AND ".join(keyword_parts)

        # 分类过滤（可选）：多个分类用 OR 连接
        if categories:
            cat_parts = [f"cat:{c}" for c in categories]
            if len(cat_parts) == 1:
                cat_query = cat_parts[0]
            else:
                cat_query = f"({' OR '.join(cat_parts)})"
            keyword_query = f"({keyword_query}) AND {cat_query}"

        # 时间范围过滤（ArXiv 格式：YYYYMMDDTTTT）
        date_from_str = date_from.strftime("%Y%m%d") + "0000"
        date_to_str = date_to.strftime("%Y%m%d") + "2359"
        date_filter = f"submittedDate:[{date_from_str} TO {date_to_str}]"

        full_query = f"({keyword_query}) AND {date_filter}"

        arxiv_sort_order = (
            arxiv.SortOrder.Ascending if sort_order == "ascending" else arxiv.SortOrder.Descending
        )

        logger.debug(f"[ArXiv] 关键词查询: {full_query}")

        search = arxiv.Search(
            query=full_query,
            max_results=max_results if max_results > 0 else None,
            sort_by=arxiv.SortCriterion.SubmittedDate,
            sort_order=arxiv_sort_order,
        )

        papers = []
        try:
            from config import settings as _settings

            fetch_timeout_seconds = int(getattr(_settings, "ARXIV_FETCH_TIMEOUT_SECONDS", 180))
        except Exception:
            fetch_timeout_seconds = 180

        try:
            guard = _timeout_guard(fetch_timeout_seconds)
            with guard:
                for result in self.client.results(search):
                    guard.touch()
                    paper_id = result.get_short_id()

                    metadata = PaperMetadata(
                        paper_id=paper_id,
                        title=result.title,
                        authors=[author.name for author in result.authors],
                        abstract=result.summary,
                        published_date=result.published,
                        url=result.entry_id,
                        source="arxiv",
                        pdf_url=result.pdf_url,
                        doi=result.doi,
                        categories=list(result.categories) if result.categories else [],
                    )
                    papers.append(metadata)
        except ArxivRequestDeferred:
            raise
        except Exception as exc:
            raise ArxivFetchError(f"ArXiv 关键词搜索失败: {exc}") from exc
        logger.info("[ArXiv] 关键词搜索完成: 共 %s 篇论文", len(papers))

        return papers

    def fetch_domain_papers_between(
        self,
        date_from: date,
        date_to: date,
        domains: Optional[List[str]] = None,
    ) -> List[PaperMetadata]:
        """按提交日期闭区间完整扫描领域论文（旧历史时间段扫描/过去日期补跑）。

        与每日抓取同一套退避策略和分页看门狗；结果按 paper_id 跨领域去重，
        不做任何已处理过滤（调用方负责与账本比对）。
        """
        domains = normalize_arxiv_domains(domains)
        window_start = datetime.combine(
            date_from, datetime.min.time(), tzinfo=timezone.utc
        )
        date_to_str = date_to.strftime("%Y%m%d") + "2359"
        date_from_str = date_from.strftime("%Y%m%d") + "0000"

        try:
            from config import settings as _settings

            fetch_timeout_seconds = int(getattr(_settings, "ARXIV_FETCH_TIMEOUT_SECONDS", 180))
        except Exception:
            fetch_timeout_seconds = 180

        logger.info(
            "[ArXiv] 时间段扫描: %s 至 %s（领域: %s）",
            date_from.isoformat(), date_to.isoformat(), domains,
        )

        all_papers: Dict[str, PaperMetadata] = {}
        for domain in domains:
            try:
                search = arxiv.Search(
                    query=(
                        f"cat:{domain} AND submittedDate:"
                        f"[{date_from_str} TO {date_to_str}]"
                    ),
                    max_results=None,
                    sort_by=arxiv.SortCriterion.SubmittedDate,
                    sort_order=arxiv.SortOrder.Descending,
                )
                results, _receipt = self._fetch_query_results(
                    search, window_start, "published", fetch_timeout_seconds
                )
                for result in results:
                    paper_id = result.get_short_id()
                    if paper_id in all_papers:
                        continue
                    all_papers[paper_id] = self._metadata_from_result(result)
            except ArxivRequestDeferred:
                raise
            except Exception as exc:
                raise ArxivFetchError(
                    f"ArXiv 时间段扫描失败（领域 {domain}）: {exc}"
                ) from exc

        logger.info("[ArXiv] 时间段扫描完成: 共 %s 篇", len(all_papers))
        return list(all_papers.values())

    def fetch_papers_by_ids(
        self, paper_ids: List[str]
    ) -> Dict[str, PaperMetadata]:
        """按 arXiv ID 批量抓取元数据（补充积压重试缺卡片论文）。

        以请求的 ID 为键返回元数据。指定版本时仅接受该版本，未指定
        版本时返回 API 提供的最新版本。未找到的 ID 不在结果里。
        """
        wanted = list(dict.fromkeys(
            str(pid).strip() for pid in paper_ids if str(pid).strip()
        ))
        if not wanted:
            return {}

        try:
            from config import settings as _settings

            fetch_timeout_seconds = int(getattr(_settings, "ARXIV_FETCH_TIMEOUT_SECONDS", 180))
        except Exception:
            fetch_timeout_seconds = 180

        found: Dict[str, PaperMetadata] = {}
        # One request per ID batch. Deferred work reuses the shared page
        # cache on the next scheduled or manual invocation.
        for offset in range(0, len(wanted), ARXIV_ID_LOOKUP_BATCH_SIZE):
            chunk = wanted[offset : offset + ARXIV_ID_LOOKUP_BATCH_SIZE]
            requested = set(chunk)
            try:
                search = arxiv.Search(id_list=chunk)
                guard = _timeout_guard(fetch_timeout_seconds)
                with guard:
                    for result in self.client.results(search):
                        guard.touch()
                        metadata = self._metadata_from_result(result)
                        canonical, version = split_arxiv_version(metadata.paper_id)
                        if version is not None and metadata.paper_id in requested:
                            found[metadata.paper_id] = metadata
                        if canonical in requested:
                            previous = found.get(canonical)
                            if previous is None or (version or 0) > (previous.version or 0):
                                found[canonical] = metadata
            except ArxivRequestDeferred:
                raise
            except Exception as exc:
                raise ArxivFetchError(f"ArXiv 按 ID 抓取失败: {exc}") from exc
        return found
