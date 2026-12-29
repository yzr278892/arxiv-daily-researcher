"""Shared read/write operations for the lightweight management WebUI.

The module deliberately uses the same configuration files, SQLite ledger, and
durable Worker trigger queue as CLI and scheduled jobs.  It never creates a
second settings store or background process.
"""

from __future__ import annotations

import base64
from bisect import bisect_left
from collections import Counter, OrderedDict
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
import hashlib
from html import unescape
import inspect
import json
import logging
import math
import mimetypes
import os
import re
import sqlite3
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePath
from stat import S_ISLNK, S_ISREG
from threading import Lock, RLock
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Mapping, Sequence
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from utils.backup import (
    LOCAL_BACKUP_RETENTION_DAYS,
    LOCAL_BACKUP_SAME_DAY_MAX_COUNT,
    MAX_BACKUP_UPLOAD_BYTES,
    LocalBackupBusyError,
    create_backup,
    delete_backup_archive,
    export_backup_zip,
    export_backup_zip_to_file,
    import_backup_archive,
    list_local_backups,
    open_backup_archive,
    rename_backup_archive,
    restore_backup_archive,
)
from utils.subscription_state import public_status as subscription_public_status
from utils.config_io import (
    ARXIV_COLLECTOR_ENV_FIELDS,
    DEFAULT_CONFIG_PATH,
    DEFAULT_ENV_PATH,
    STORAGE_PATH_FIELDS,
    _resolve_project_relative_config_path,
    build_config_dict,
    ensure_runtime_config_path,
    flatten_config_dict,
    read_config_json,
    read_env,
    rollback_settings_on_error,
    settings_snapshot_lock,
    settings_write_lock,
    storage_path_settings,
    validate_config_document,
    validate_llm_connection,
    validate_mineru_connection,
    validate_openalex_connection,
    validate_semantic_scholar_connection,
    validate_smtp_connection,
    write_config_json,
    write_env,
)
from utils.daily_research_store import DailyResearchStore
from utils.llm_health import llm_health_connection_fingerprint
from utils.llm_providers import (
    migrate_legacy_workspace,
    normalize_llm_workspace,
    normalize_provider_base_url,
    provider_secret_key,
    resolve_workspace_roles,
)
from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate, is_lock_held
from utils.safe_url import safe_external_http_url, safe_http_url
from utils.source_registry import (
    HUGGINGFACE_PAPERS_SOURCE_NAME,
    OPENALEX_JOURNAL_CATALOG,
    OPENALEX_JOURNAL_TYPE,
    builtin_extra_source_definitions,
    source_display_names,
)
from utils.supplement_report_migration import (
    SupplementReportMigrationError,
    migrate_supplement_reports as relocate_supplement_reports,
    legacy_supplement_marked,
    read_legacy_supplement,
    report_source as _report_source,
    safe_report_source as _safe_report_source,
)
from utils.webdav_sync import WebDAVSync
from utils import updater
from utils.zotero import ZoteroClient, ZoteroError, validate_scope
from utils.webui_trigger import (
    HISTORY_MAINTENANCE_MODES,
    IDLE_BACKGROUND_MODES,
    SUPPORTED_MODES,
    TriggerIdempotencyConflict,
    enqueue_idempotent_trigger,
    enqueue_trigger,
    enqueue_trigger_once,
    read_trigger_payload,
    read_trigger_request_status,
    request_stop,
    sanitize_task_error_summary,
    trigger_daily_run_id,
    trigger_directory,
    trigger_enqueue_guard,
    trigger_status_directory,
)
from notifications.notifier import send_test_notification
from utils.history_maintenance import (
    DEFAULT_HISTORY_MAINTENANCE_RUN_MODE,
    DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_END,
    DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_START,
    HISTORY_MAINTENANCE_MODE,
    HISTORY_MAINTENANCE_STEPS,
    normalize_history_maintenance_task,
    resolve_history_maintenance_schedule,
)
from modern_webui.arxiv_categories import ARXIV_CATEGORIES, format_arxiv_category


PROJECT_ROOT = Path(__file__).resolve().parents[2]
from . import report_archive

logger = logging.getLogger(__name__)
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_REPORTS_DIR = DEFAULT_DATA_DIR / "reports"
DEFAULT_DB_RELATIVE_PATH = Path("daily_research") / "daily_research.db"
LOGS_DIR = PROJECT_ROOT / "logs"
TREND_PROMPT_TEMPLATES_PATH = DEFAULT_DATA_DIR / "trend_prompt_templates.json"
DEFAULT_TREND_PROMPT_TEMPLATE_NAME = "综合分析"
BUILTIN_TREND_PROMPT_TEMPLATES: dict[str, str] = {
    DEFAULT_TREND_PROMPT_TEMPLATE_NAME: """请对以下论文集合进行综合趋势分析，用 Markdown 格式输出，包含以下五个部分：

## 1. 热点话题
识别 3-5 个主要研究子方向；每个子方向列出代表性论文（论文标识 + 标题），评估热度（高/中/低）和趋势（上升/稳定/下降）。

## 2. 时间演变
将时间段分为前期和后期，概述研究重心的变化，标注关键转折点和代表性论文。

## 3. 核心研究者
列出论文数量最多的 Top-5 研究者及其主要研究方向，简要描述主要合作团队。

## 4. 研究空白与机会
指出覆盖较少的方向和潜在的交叉研究机会（2-3 个即可）。

## 5. 方法论趋势
列出最常见的研究方法（Top-5），标注新兴方法。

要求：
- 分析必须基于提供的论文数据，不要引用外部论文
- 每个部分简洁明了，避免冗长论述
- 提及论文时标注论文标识""",
    "研究脉络综述": """请基于本次收集到的论文，写一份面向研究者的趋势综述。

按以下结构组织：研究问题与范围、关键进展（按主题或时间线）、代表性方法与结果、不同路线之间的联系、已知局限，以及下一步值得跟踪的问题。只使用论文中可核实的信息；证据不足时明确说明，不要补充未给出的实验结果、结论或引用。""",
    "方法与证据比较": """请比较本次论文采用的方法与证据强度，帮助研究者快速判断每条路线的成熟度。

说明每类方法解决的核心问题、使用的理论/实验/数据证据、主要优势和局限、可复现性或验证条件，以及不同论文之间可直接比较与不可直接比较的部分。最后给出简洁的对比结论。仅依据已提供的论文信息，不推断未报告的指标。""",
    "前沿机会与风险": """请提炼本次论文反映出的研究机会、技术瓶颈和潜在风险。

先概括共识与分歧，再区分近期可验证的问题和中长期方向；对每项机会或风险说明它对应的论文证据、依赖条件和不确定性。最后给出不超过五条优先跟踪建议。避免把推测写成事实，也不要添加论文未支持的应用前景。""",
}
HISTORY_MODES = HISTORY_MAINTENANCE_MODES
_IDLE_QUEUE_MODES = HISTORY_MODES | IDLE_BACKGROUND_MODES
OPERATING_MODES = frozenset({"daily_research", "backfill_run", "trend_research"})
LOCK_NAMES = (
    "daily_research.lock",
    "legacy_import.lock",
    "history_data_repair.lock",
    "history_omission_scan.lock",
    "history_url_repair.lock",
    "history_html_template_convert.lock",
    "history_maintenance.lock",
    "supplement_run.lock",
    "backfill_run.lock",
    "zotero_keyword_sync.lock",
)
# Lock names are also used for status presentation.  Trend jobs intentionally
# use parameterized filenames (``trend_research_<hash>.lock``), which are
# matched by prefix rather than appearing in the fixed compatibility tuple.
_LOCK_KIND_PREFIXES = {
    "daily": ("daily_research.lock", "supplement_run.lock"),
    "past": ("backfill_run.lock",),
    "trend": ("trend_research.lock", "trend_research_"),
    "history": (
        "legacy_import.lock",
        "history_data_repair.lock",
        "history_omission_scan.lock",
        "history_url_repair.lock",
        "history_html_template_convert.lock",
        "history_maintenance.lock",
    ),
    "zotero": ("zotero_keyword_sync.lock",),
}
_STOPPABLE_TASK_KINDS = frozenset(_LOCK_KIND_PREFIXES)
_WEBUI_RESEARCH_STOP_KINDS = frozenset({"daily", "past", "trend"})
_LIVE_LOG_PREFIXES = {
    "daily_research.lock": ("daily_", "cron_", "startup_"),
    "legacy_import.lock": ("legacy_import_",),
    "history_data_repair.lock": ("history_data_repair_",),
    "history_omission_scan.lock": ("history_omission_scan_",),
    "history_url_repair.lock": ("history_url_repair_",),
    "history_html_template_convert.lock": ("history_html_template_convert_",),
    "history_maintenance.lock": ("history_maintenance_",),
    "supplement_run.lock": ("supplement_run_", "supplement_"),
    "backfill_run.lock": ("backfill_run_", "backfill_"),
    "zotero_keyword_sync.lock": ("zotero_keyword_sync_", "zotero_"),
}
MODE_LABELS = {
    "daily": "每日研究",
    "daily_research": "每日研究",
    "backfill": "过去日报",
    "backfill_run": "过去日报",
    "trend": "趋势任务",
    "trend_research": "趋势任务",
    "legacy_import": "旧版本历史导入",
    "history_data_repair": "历史数据补全",
    "history_omission_scan": "历史遗漏扫描",
    "history_url_repair": "历史报告链接修复",
    "history_html_template_convert": "HTML 报告模板转换",
    HISTORY_MAINTENANCE_MODE: "历史维护任务",
    "supplement": "补充报告",
    "supplement_run": "补充报告",
    "zotero_keyword_sync": "Zotero 关键词同步",
}
PHASE_LABELS = {
    "prepare": "准备运行",
    "scan": "扫描数据源",
    "score": "评分筛选",
    "analyze": "深度分析",
    "report": "生成报告",
    "legacy_import": "导入旧历史",
    "legacy_history": "读取历史记录",
    "legacy_keywords": "整理关键词",
    "legacy_reports": "读取历史报告",
    "legacy_write": "写入 SQLite",
    "legacy_backlog": "整理补充任务",
    "legacy_scan": "扫描遗漏论文",
    "legacy_supplement": "生成补充报告",
    "history_repair": "补全历史数据",
    "history_omission_scan": "扫描历史遗漏",
    "history_omission_week": "生成周补充报告",
    "history_url_repair": "修复报告链接",
    "history_html_template_convert": "转换报告模板",
}
HISTORY_TASK_LABELS = {
    "legacy_import": "旧版本历史导入",
    "history_data_repair": "历史数据补全",
    "history_omission_scan": "历史遗漏扫描",
    "history_url_repair": "历史报告链接修复",
    "history_html_template_convert": "HTML 报告模板转换",
    HISTORY_MAINTENANCE_MODE: "历史维护任务",
}
HISTORY_RUN_KINDS = {
    "legacy_import": "legacy_import",
    "history_data_repair": "history_data_repair",
    "history_omission_scan": "history_omission_scan",
    "history_url_repair": "history_url_repair",
    "history_html_template_convert": "history_html_template_convert",
    "legacy_supplement": "supplement",
}
_LIVE_TASK_STATES = frozenset({"queued", "starting", "running"})
_HISTORY_CHECKPOINT_TERMINAL_STATES = frozenset({"succeeded", "partial", "failed", "interrupted"})
_HISTORY_TASK_LIMIT = 200
HISTORY_RETRYABLE_TASK_STATES = frozenset({"failed", "rejected", "interrupted", "skipped_busy", "partial"})
_RETRYABLE_TASK_STATES = HISTORY_RETRYABLE_TASK_STATES | {"deferred"}
_TRIGGER_STALE_AFTER_SECONDS = 30
_TRIGGER_CLAIM_GRACE_SECONDS = 120
_INTERRUPTED_RUN_ISSUE = "工作进程已退出，未完成的处理阶段已保留。"

# Secrets never leave the server.  An empty form input therefore keeps the
# existing value; explicit clearing is available through ``clear_env``.
SECRET_ENV_FIELDS = frozenset(
    {
        "CHEAP_LLM__API_KEY",
        "SMART_LLM__API_KEY",
        "MINERU_API_KEY",
        "OPENALEX_API_KEY",
        "SEMANTIC_SCHOLAR_API_KEY",
        "ZOTERO_API_KEY",
        "SMTP_PASSWORD",
        "WECHAT_WEBHOOK_URL",
        "DINGTALK_WEBHOOK_URL",
        "DINGTALK_SECRET",
        "TELEGRAM_BOT_TOKEN",
        "SLACK_WEBHOOK_URL",
        "GENERIC_WEBHOOK_URL",
        "WEBDAV_PASSWORD",
        "ARXIV_COLLECTOR_TOKEN",
    }
)
PUBLIC_ENV_FIELDS = frozenset(
    {
        "ARXIV_COLLECTOR_ENABLED",
        "ARXIV_COLLECTOR_URL",
        "CHEAP_LLM__BASE_URL",
        "CHEAP_LLM__MODEL_NAME",
        "CHEAP_LLM__TEMPERATURE",
        "CHEAP_LLM__PROVIDER_ID",
        "CHEAP_LLM__AUTH_MODE",
        "CHEAP_LLM__SUBSCRIPTION_PROVIDER",
        "CHEAP_LLM__PARAMETER_MODE",
        "CHEAP_LLM__REASONING_EFFORT",
        "SMART_LLM__BASE_URL",
        "SMART_LLM__MODEL_NAME",
        "SMART_LLM__TEMPERATURE",
        "SMART_LLM__AUTH_MODE",
        "SMART_LLM__SUBSCRIPTION_PROVIDER",
        "SMART_LLM__PARAMETER_MODE",
        "SMART_LLM__REASONING_EFFORT",
        "SMART_LLM__PROVIDER_ID",
        "ENABLE_OPENALEX",
        "ENABLE_SEMANTIC_SCHOLAR_TLDR",
        "TRANSLATE_SEMANTIC_SCHOLAR_TLDR",
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USER",
        "SMTP_FROM",
        "SMTP_TO",
        "SMTP_USE_TLS",
        "TELEGRAM_CHAT_ID",
        "WEBDAV_URL",
        "WEBDAV_USERNAME",
    }
)
WRITABLE_ENV_FIELDS = SECRET_ENV_FIELDS | PUBLIC_ENV_FIELDS
_CONFIG_FIELDS = frozenset(inspect.signature(build_config_dict).parameters)
_PID_RE = re.compile(r"(?:^|\b)PID=(\d+)(?:\b|,)")
_LOCK_OWNER_RE = re.compile(r"\bowner=([0-9a-f]{32})\b")
_LOCK_STARTED_RE = re.compile(r"\bstarted=(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\b")
_NOTIFICATION_TEST_FIELDS = {
    "email": (
        "SMTP_HOST",
        "SMTP_PORT",
        "SMTP_USE_TLS",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM",
        "SMTP_TO",
    ),
    "wechat_work": ("WECHAT_WEBHOOK_URL",),
    "dingtalk": ("DINGTALK_WEBHOOK_URL", "DINGTALK_SECRET"),
    "telegram": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
    "slack": ("SLACK_WEBHOOK_URL",),
    "generic": ("GENERIC_WEBHOOK_URL",),
}

# The panel handles many short, read-only requests in one long-lived process.
# Parsing the commented JSON5 runtime config and recreating ``DailyResearchStore``
# for each one dominated page-load time on a populated SQLite database.  Keep
# only in-process, file-backed caches here: external edits are noticed through
# the runtime config file signature, while explicit UI writes/restores clear
# their relevant entries immediately.
_RUNTIME_CACHE_LOCK = RLock()
_FLAT_CONFIG_CACHE: dict[str, Any] | None = None
_FLAT_CONFIG_CACHE_SIGNATURE: tuple[Path, int | None, int | None, int | None] | None = None
_STORE_CACHE: dict[Path, DailyResearchStore] = {}
_STORE_OPEN_LOCK = Lock()
_ReportFileRevision = report_archive.Revision
_ReportPosition = tuple[int, int, str, str]


@dataclass(frozen=True, slots=True)
class _ReportArchiveEntry:
    revision: tuple[_ReportFileRevision, _ReportFileRevision | None, bool] | None
    sort_key: tuple[int, int, str]
    row: dict[str, Any]

    @property
    def position(self) -> _ReportPosition:
        return (*self.sort_key, self.row["id"])


@dataclass(frozen=True, slots=True)
class _ReportDirectory:
    inventory: report_archive.Inventory | None
    labels: dict[str, str]
    supplement_references: set[str]
    artifacts: dict[Path, _ReportArchiveEntry]
    categories: dict[str, list[dict[str, Any]]]
    source_groups: dict[str, dict[str, list[int]]]
    group_positions: dict[str, list[_ReportPosition]]
    report_locations: dict[str, tuple[str, str, int]]
    metadata_complete: bool


class _ReportDirectoryCache:
    def __init__(self):
        self.lock = Lock()
        self.current: _ReportDirectory | None = None


@lru_cache(maxsize=8)
def _report_directory_cache(root: Path, show_non_arxiv: bool) -> _ReportDirectoryCache:
    return _ReportDirectoryCache()


@dataclass(frozen=True, slots=True)
class _LogDirectorySnapshot:
    root: Path
    completed_at: float
    rows: tuple[dict[str, Any], ...]
    version: str


_LEGACY_SUPPLEMENT_CACHE_LIMIT = 8192
_LEGACY_SUPPLEMENT_CACHE: dict[Path, tuple[_ReportFileRevision, bool]] = {}
_REPORT_PAPERS_CACHE: dict[
    tuple[Path, str], tuple[tuple[_ReportFileRevision, _ReportFileRevision | None], list[dict[str, Any]]]
] = {}
_REPORT_ROOT_RESOLVE_CACHE: dict[Path, Path] = {}
# Parsed trigger-queue and status-receipt rows, keyed by the queue and status
# directory signatures that produced them.
_TASK_RECORDS_CACHE: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None
# Very short-lived ``run_status`` result, keyed by page kind.  The status cards
# poll every five seconds while the endpoint globs and parses the trigger queue
# and lock files, so a short window collapses a burst without hiding a task
# that was just started or stopped (those write paths clear it eagerly).
_RUN_STATUS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_RUN_STATUS_CACHE_TTL_SECONDS = 1.5
# The history page prefetches its own queue/lock snapshot and therefore
# bypasses ``run_status``'s debounce cache, only to repeat roughly nine SQL
# queries plus a log-tree scan on every five-second poll.  Debounce the whole
# payload with the same short window and eager invalidation as ``run_status``.
_HISTORY_STATUS_CACHE: tuple[float, dict[str, Any]] | None = None
_HISTORY_STATUS_CACHE_TTL_SECONDS = 1.5
# Newest-run-log lookup, keyed by the requested name prefixes.  A busy status
# card re-runs the recursive log scan on every poll; a short window collapses
# that burst, and a newly started task invalidates it through the trigger
# write path anyway.
_NEWEST_LOG_CACHE: dict[tuple[str, ...], tuple[float, Path | None]] = {}
_LOG_LIST_CACHE: _LogDirectorySnapshot | None = None
_LOG_LIST_SCAN: tuple[Path, Future[_LogDirectorySnapshot]] | None = None
_LOG_LIST_CACHE_TTL_SECONDS = 2.0
_LOG_PAGE_SNAPSHOTS: OrderedDict[str, tuple[float, _LogDirectorySnapshot]] = OrderedDict()
_LOG_PAGE_SNAPSHOT_LIMIT = 8
_LOG_PAGE_SNAPSHOT_IDLE_SECONDS = 15 * 60
_NEWEST_LOG_CACHE_TTL_SECONDS = 1.5
# Distinct paper sources shown by the search filter.  The list only changes
# when a run writes papers, so a half-minute window is invisible in practice.
_SOURCE_LIST_CACHE: tuple[DailyResearchStore, float, list[str]] | None = None
_SOURCE_LIST_CACHE_TTL_SECONDS = 30.0
_CONTAINER_WEBUI_CACHE: bool | None = None
_VERSION_STATUS_LOCK = RLock()
_VERSION_STATUS_CACHE: tuple[tuple[str, bool, str], float, dict[str, Any]] | None = None
_VERSION_SUCCESS_TTL_SECONDS = 6 * 60 * 60
_VERSION_FAILURE_TTL_SECONDS = 10 * 60


class ModernWebUIError(ValueError):
    """An expected, safe error to expose to an authenticated operator."""


class DatabaseUnavailableError(ModernWebUIError):
    """An existing SQLite path cannot be opened safely."""


def _coerce_bool(value: object, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _ensure_json_value(value: Any, *, depth: int = 0) -> None:
    """Reject oversized/non-JSON setting payloads before they reach a file."""
    if depth > 5:
        raise ModernWebUIError("配置层级过深。")
    if value is None or isinstance(value, (bool, int, float)):
        return
    if isinstance(value, str):
        if len(value) > 12_000 or "\x00" in value:
            raise ModernWebUIError("配置字段长度无效。")
        return
    if isinstance(value, list):
        if len(value) > 500:
            raise ModernWebUIError("配置列表过长。")
        for item in value:
            _ensure_json_value(item, depth=depth + 1)
        return
    if isinstance(value, dict):
        if len(value) > 100:
            raise ModernWebUIError("配置对象过大。")
        for key, item in value.items():
            # Subscription model preferences are keyed by registration IDs.
            if not isinstance(key, str) or len(key) > 256:
                raise ModernWebUIError("配置字段名无效。")
            _ensure_json_value(item, depth=depth + 1)
        return
    raise ModernWebUIError("配置包含不支持的数据类型。")


def _runtime_config_signature() -> tuple[Path, int | None, int | None, int | None]:
    """Return a cheap change token for the live portable configuration."""
    path = ensure_runtime_config_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return path, None, None, None
    return path, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _clear_runtime_caches() -> None:
    """Reset every short-lived in-process cache.

    Task write paths call this so a started, stopped, or cleared request is
    visible on the next poll.  Each entry here only survives for a short TTL,
    so clearing them together keeps every status surface consistent without
    waiting for expiry.  Tests also use it to observe their own mocks.
    """

    global _HISTORY_STATUS_CACHE, _SOURCE_LIST_CACHE, _LOG_LIST_CACHE, _LOG_LIST_SCAN
    with _RUNTIME_CACHE_LOCK:
        _RUN_STATUS_CACHE.clear()
        _HISTORY_STATUS_CACHE = None
        _NEWEST_LOG_CACHE.clear()
        _SOURCE_LIST_CACHE = None
        _LOG_LIST_CACHE = None
        _LOG_LIST_SCAN = None


def _invalidate_run_status_cache() -> None:
    """Drop the short-lived status results so a write shows up at once."""

    _clear_runtime_caches()


def _invalidate_runtime_caches(*, clear_config: bool = True, clear_store: bool = True) -> None:
    """Drop process-local read caches after an operation changes their source."""
    global _FLAT_CONFIG_CACHE, _FLAT_CONFIG_CACHE_SIGNATURE, _STORE_CACHE
    _clear_runtime_caches()
    evicted_stores: list[DailyResearchStore] = []
    with _RUNTIME_CACHE_LOCK:
        if clear_config:
            _FLAT_CONFIG_CACHE = None
            _FLAT_CONFIG_CACHE_SIGNATURE = None
        if clear_store:
            evicted_stores = list(_STORE_CACHE.values())
            _STORE_CACHE = {}
    for store in evicted_stores:
        try:
            store.close()
        except Exception:
            pass


def flat_config() -> dict[str, Any]:
    """Read the flattened runtime config, reusing it until the file changes.

    A copy is returned so a caller cannot accidentally mutate the shared cache
    and affect another authenticated browser request.
    """
    global _FLAT_CONFIG_CACHE, _FLAT_CONFIG_CACHE_SIGNATURE
    signature = _runtime_config_signature()
    with _RUNTIME_CACHE_LOCK:
        if (
            _FLAT_CONFIG_CACHE is not None
            and _FLAT_CONFIG_CACHE_SIGNATURE == signature
        ):
            return deepcopy(_FLAT_CONFIG_CACHE)

    raw = read_config_json(signature[0])
    flattened = flatten_config_dict(raw) if isinstance(raw, dict) else {}
    with _RUNTIME_CACHE_LOCK:
        _FLAT_CONFIG_CACHE = flattened
        _FLAT_CONFIG_CACHE_SIGNATURE = signature
    return deepcopy(flattened)


def configured_data_dir(flat: Mapping[str, Any] | None = None) -> Path:
    values = flat_config() if flat is None else flat
    try:
        return _resolve_project_relative_config_path(
            values.get("data_dir", "data"), label="paths.data_dir"
        )
    except (TypeError, ValueError):
        return DEFAULT_DATA_DIR


def configured_db_path(flat: Mapping[str, Any] | None = None) -> Path:
    values = flat_config() if flat is None else flat
    raw = values.get("daily_research_db_path")
    if isinstance(raw, str) and raw.strip():
        try:
            return _resolve_project_relative_config_path(
                raw, label="daily_research.db_path"
            )
        except ValueError:
            pass
    return configured_data_dir(values) / DEFAULT_DB_RELATIVE_PATH


def configured_reports_dir(
    flat: Mapping[str, Any] | None = None, *, follow_symlinks: bool = True
) -> Path:
    values = flat_config() if flat is None else flat
    raw = values.get("reports")
    if isinstance(raw, str) and raw.strip():
        try:
            resolved = _resolve_project_relative_config_path(raw, label="paths.reports")
            # MCP opens each lexical component with O_NOFOLLOW.
            return resolved if follow_symlinks else PROJECT_ROOT / raw.strip()
        except ValueError:
            pass
    return configured_data_dir(values) / "reports"


def _database_path_missing(path: Path) -> bool:
    """Distinguish a not-yet-created ledger from an existing unusable path."""
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise DatabaseUnavailableError(
            "SQLite 历史库不可用，请检查文件权限、磁盘状态或数据库完整性。"
        ) from exc
    if not path.is_file():
        raise DatabaseUnavailableError("SQLite 历史库不可用：配置路径不是可用文件。")
    return False


@contextmanager
def _ledger_activity_gate(data_dir: Path) -> Iterator[None]:
    with ExitStack() as locks:
        try:
            locks.enter_context(database_restore_activity_gate(nonblocking=True, data_dir=data_dir))
        except (BlockingIOError, DatabaseRestoreBusyError) as exc:
            raise ModernWebUIError("数据库正在恢复或维护，请稍后重试。") from exc
        yield


def open_store(
    flat: Mapping[str, Any] | None = None, *, create: bool = False, activity_locked: bool = False,
) -> DailyResearchStore | None:
    """Open the shared history store without changing ordinary empty-state UX.

    Read-only pages deliberately keep showing their existing ``no database``
    message until the worker has produced data.  A report's in-card preference
    controls are different: the UI initialises the small SQLite ledger on
    first use so an archived report can be marked before a daily run.  The
    explicit ``create`` flag keeps those two behaviours aligned without
    accidentally creating a database merely by opening a dashboard page.
    """
    flat = flat if flat is not None else flat_config()
    path = configured_db_path(flat)
    missing = _database_path_missing(path)
    if activity_locked:
        # Exclusive maintenance already owns the activity gate. Keep this
        # store local to the operation so it never bypasses the gate later.
        return DailyResearchStore(path) if create or not missing else None
    if not create and missing:
        with _RUNTIME_CACHE_LOCK:
            evicted = _STORE_CACHE.pop(path, None)
        if evicted is not None:
            try:
                evicted.close()
            except Exception:
                pass
        return None
    with _RUNTIME_CACHE_LOCK:
        cached = _STORE_CACHE.get(path)
    if cached is not None:
        return cached
    # Only one WebUI request should open or migrate the ledger. A
    # separate lock lets settings and other independent caches stay available.
    with _STORE_OPEN_LOCK:
        missing = _database_path_missing(path)
        if not create and missing:
            return None
        with _RUNTIME_CACHE_LOCK:
            cache = _STORE_CACHE
            cached = cache.get(path)
        if cached is not None:
            return cached
        try:
            state_dir = configured_data_dir(flat)
            store = DailyResearchStore(path, connection_gate=lambda: _ledger_activity_gate(state_dir))
        except ModernWebUIError:
            raise
        except Exception as exc:
            logger.warning("SQLite 历史库不可用 (%s)", type(exc).__name__)
            raise DatabaseUnavailableError(
                "SQLite 历史库不可用，请检查文件类型、权限、磁盘状态或数据库完整性。"
            ) from exc
        with _RUNTIME_CACHE_LOCK:
            # A restore or config change can invalidate this open's cache.
            if cache is _STORE_CACHE:
                cache[path] = store
        return store


def persistence_info(flat: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Report the configured SQLite ledger's footprint for the settings UI.

    Only the size and existence travel to the browser; the resolved absolute
    path stays server-side so the panel never leaks host or container paths.
    """

    path = configured_db_path(flat)
    try:
        if not path.is_file():
            return {"exists": False, "size_bytes": 0}
        return {"exists": True, "size_bytes": path.stat().st_size}
    except OSError:
        return {"exists": False, "size_bytes": 0}


def _effective_llm_workspace(flat: Mapping[str, Any], env: Mapping[str, str]) -> tuple[dict, dict]:
    """Compute the old settings' provider view without writing user files."""
    workspace = normalize_llm_workspace(flat.get("llm_workspace"))
    if workspace is None:
        client_id = ""
        if any(env.get(role + "_LLM__AUTH_MODE") == "subscription" for role in ("CHEAP", "SMART")):
            client_id = (subscription_public_status().get("active") or {}).get("client_id") or ""
        return migrate_legacy_workspace(env, subscription_client_id=client_id)
    return workspace, {}


def _provider_secret_fields(workspace: Mapping[str, Any]) -> set[str]:
    return {provider_secret_key(provider["id"]) for provider in workspace["api_providers"]}


def _project_llm_roles(workspace: Mapping[str, Any], env: dict[str, str]) -> None:
    """Keep legacy consumers compatible; the workspace remains authoritative."""
    for role, model in resolve_workspace_roles(workspace, env).items():
        prefix = role.upper() + "_LLM__"
        for field in ("auth_mode", "provider_id", "model_name", "base_url", "api_key"):
            env[prefix + field.upper()] = model[field]


def _collector_env(env: Mapping[str, str]) -> dict[str, str]:
    # Match Worker precedence. Reading startup values here does not
    # materialize process-only credentials in the mounted dotenv file.
    return {key: env.get(key, os.environ.get(key, "")) for key in ARXIV_COLLECTOR_ENV_FIELDS}


def public_settings() -> dict[str, Any]:
    """Return configuration plus redacted environment values for the UI."""
    with settings_snapshot_lock(DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
        env = read_env()
        flat = flat_config()
    workspace, migration_secrets = _effective_llm_workspace(flat, env)
    flat["llm_workspace"] = workspace
    effective_env = {**migration_secrets, **env, **_collector_env(env)}
    effective_env["ARXIV_COLLECTOR_ENABLED"] = effective_env["ARXIV_COLLECTOR_ENABLED"].strip()
    _project_llm_roles(workspace, effective_env)
    secret_fields = SECRET_ENV_FIELDS | _provider_secret_fields(workspace)
    return {
        "current_version": updater._get_local_version(),
        "config": flat,
        "env": {key: str(effective_env.get(key) or "") for key in PUBLIC_ENV_FIELDS},
        "secrets": {key: bool(str(effective_env.get(key) or "").strip()) for key in secret_fields},
        "persistence": persistence_info(flat),
        "builtin_sources": [
            {
                "type": OPENALEX_JOURNAL_TYPE,
                "code": "prl",
                "display_name": OPENALEX_JOURNAL_CATALOG["prl"]["display_name"],
                "full_name": OPENALEX_JOURNAL_CATALOG["prl"]["full_name"],
                "issn": list(OPENALEX_JOURNAL_CATALOG["prl"]["issn"]),
            },
            *builtin_extra_source_definitions(),
        ],
        # Keep both modern selectors on the same complete arXiv catalog as
        # the old presentation layer.  The display label is sent by the server so
        # category additions cannot silently diverge between two UIs.
        "arxiv_categories": [
            {"code": code, "label": format_arxiv_category(code)}
            for code in ARXIV_CATEGORIES
        ],
    }


def _version_status_result(current: str, release: tuple[str, str] | None = None) -> dict[str, Any]:
    latest, url = release or (None, None)
    return {
        "current_version": current,
        "latest_version": latest,
        "update_available": latest is not None and updater._is_remote_newer(latest, current) is True,
        "release_url": url,
        "checked": release is not None,
    }


def version_status() -> dict[str, Any]:
    """Return a cached, read-only GitHub Release check for the sidebar."""
    current = updater._get_local_version()
    config = flat_config()
    enabled = _coerce_bool(config.get("auto_update_enabled"), True)
    if not enabled or current == "unknown":
        return _version_status_result(current)
    if _is_container_webui():
        # The worker runs the GitHub check on its own network and publishes
        # the result on the shared data volume. A loopback proxy in its
        # configuration refers to a different address space in this container.
        release = updater.read_cached_release(configured_data_dir(config))
        return _version_status_result(current, release)

    import requests

    proxy_url = ""
    if _coerce_bool(config.get("proxy_enabled")) and _coerce_bool(
        config.get("proxy_update_check")
    ):
        proxy_url = str(config.get("proxy_url") or "").strip()
    cache_key = (current, enabled, proxy_url)
    global _VERSION_STATUS_CACHE
    with _VERSION_STATUS_LOCK:
        now = time.monotonic()
        cached = _VERSION_STATUS_CACHE
        if cached and cached[0] == cache_key and cached[1] > now:
            return dict(cached[2])

        release = None
        try:
            with requests.Session() as session:
                # The saved proxy scope is authoritative; do not inherit an
                # unrelated process-level HTTP(S)_PROXY for this request.
                session.trust_env = False
                if proxy_url:
                    session.proxies.update({"http": proxy_url, "https": proxy_url})
                fetched = updater._fetch_latest_release(session, lambda *_args: None)
            if fetched is not None:
                latest, url, _body = fetched
                release = updater._verified_release(latest, url)
        except Exception as exc:
            # Network and proxy errors may contain credentials; log only their type.
            logger.warning("WebUI version check failed (%s)", type(exc).__name__)

        result = _version_status_result(current, release)
        ttl = _VERSION_SUCCESS_TTL_SECONDS if result["checked"] else _VERSION_FAILURE_TTL_SECONDS
        _VERSION_STATUS_CACHE = (cache_key, time.monotonic() + ttl, dict(result))
        return result


def save_settings(
    config_updates: Mapping[str, Any] | None,
    env_updates: Mapping[str, Any] | None,
    clear_env: Iterable[object] | None = None,
) -> dict[str, Any]:
    """Persist a bounded partial update without exposing or dropping secrets."""
    with settings_write_lock(DEFAULT_CONFIG_PATH):
        return _save_settings_locked(config_updates, env_updates, clear_env)


def _prepare_config_update(
    current_flat: Mapping[str, Any],
    config_updates: Mapping[str, Any] | None,
    *,
    persisted: Mapping[str, Any],
) -> dict[str, Any]:
    """Build and validate the portable document used by WebUI settings."""
    if config_updates is not None and not isinstance(config_updates, Mapping):
        raise ModernWebUIError("配置更新必须是对象。")
    current_flat = dict(current_flat)
    incoming_config = config_updates or {}
    unknown = set(incoming_config).difference(_CONFIG_FIELDS)
    if unknown:
        raise ModernWebUIError("包含不支持的配置字段：" + ", ".join(sorted(unknown)))
    for key, value in incoming_config.items():
        _ensure_json_value(value)
        current_flat[key] = value
    if (
        "enabled_sources" in incoming_config
        and "extra_source_prl_selected" not in incoming_config
        and current_flat.get("extra_sources_enabled")
    ):
        # Older clients express active PRL selection in their submitted list.
        current_flat.pop("extra_source_prl_selected", None)

    # build_config_dict is deliberately the one portable round-trip path used
    # by the existing panel. It preserves validation and normalizes legacy
    # source definitions, backup policies and safe project-relative paths.
    config_args = {
        key: current_flat[key]
        for key in _CONFIG_FIELDS - STORAGE_PATH_FIELDS
        if key in current_flat
    }
    try:
        # Flattened UI settings contain effective values, including inherited
        # paths. Only persist overrides from disk or explicitly sent by the UI.
        config_args.update(storage_path_settings(persisted, include_defaults=False))
        config_args.update(
            {key: incoming_config[key] for key in incoming_config.keys() & STORAGE_PATH_FIELDS}
        )
        new_config = build_config_dict(**config_args)
        validate_config_document(new_config)
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(str(exc)) from exc
    return new_config


def _save_settings_locked(config_updates, env_updates, clear_env, *, allow_env_changes=True) -> dict[str, Any]:
    if env_updates is not None and not isinstance(env_updates, Mapping):
        raise ModernWebUIError("环境变量更新必须是对象。")
    current_flat = flat_config()
    current_env = read_env()
    previous_workspace, migration_secrets = _effective_llm_workspace(current_flat, current_env)
    previous_provider_keys = _provider_secret_fields(previous_workspace)
    new_config = _prepare_config_update(
        current_flat, config_updates, persisted=read_config_json(_runtime_config_signature()[0])
    )
    workspace = normalize_llm_workspace(new_config.get("llm_workspace"))
    provider_keys = _provider_secret_fields(workspace) if workspace is not None else set()
    managed_secrets = SECRET_ENV_FIELDS | previous_provider_keys | provider_keys
    # Only materialize migration keys when the user saves the provider view.
    # A missing or explicitly empty saved value never falls back to an old key.
    if workspace is not None and allow_env_changes:
        for key in provider_keys:
            if key not in current_env:
                current_env[key] = migration_secrets.get(key, "")
    incoming_env = env_updates or {}
    if not allow_env_changes and (incoming_env or clear_env):
        raise ModernWebUIError("普通用户不能修改环境配置。")
    unknown_env = set(incoming_env).difference(WRITABLE_ENV_FIELDS | provider_keys)
    if unknown_env:
        raise ModernWebUIError("包含不支持的环境变量字段。")
    for key, value in incoming_env.items():
        if not isinstance(value, (str, int, float, bool)):
            raise ModernWebUIError("环境变量值必须是文本、数字或开关。")
        text = str(value).strip() if key.endswith("_API_KEY") else str(value)
        if len(text) > 12_000 or any(char in text for char in ("\x00", "\r", "\n")):
            raise ModernWebUIError("环境变量值长度无效。")
        # A blank secret field is the safe default: retain the saved key.
        if key in managed_secrets and not text:
            continue
        current_env[key] = text.lower() if isinstance(value, bool) else text
    if clear_env is not None and (
        not isinstance(clear_env, (list, tuple, set))
        or not all(isinstance(key, str) for key in clear_env)
    ):
        raise ModernWebUIError("清除密钥字段必须是名称列表。")
    requested_clears = set(clear_env or [])
    if not requested_clears.issubset(managed_secrets):
        raise ModernWebUIError("只能清除受管理的密钥字段。")
    for key in requested_clears:
        current_env[key] = ""
    # The endpoint and its token share the credentials permission boundary.
    # Validate the effective values before either file can be changed.
    collector = _collector_env(current_env)
    if any(collector.values()):
        from utils.arxiv_collector import parse_collector_enabled, validate_collector_settings

        try:
            enabled = parse_collector_enabled(collector["ARXIV_COLLECTOR_ENABLED"])
            collector_url = validate_collector_settings(
                enabled, collector["ARXIV_COLLECTOR_URL"].strip(), collector["ARXIV_COLLECTOR_TOKEN"]
            )
        except ValueError as exc:
            raise ModernWebUIError(str(exc)) from exc
        if "ARXIV_COLLECTOR_URL" in current_env:
            current_env["ARXIV_COLLECTOR_URL"] = collector_url
        if "ARXIV_COLLECTOR_ENABLED" in incoming_env:
            current_env["ARXIV_COLLECTOR_ENABLED"] = "" if enabled is None else str(enabled).lower()
    if workspace is not None and allow_env_changes:
        for key in previous_provider_keys - provider_keys:
            current_env[key] = ""
        _validate_subscription_model_choices(workspace)
        _project_llm_roles(workspace, current_env)
    _persist_settings_locked(new_config, current_env if allow_env_changes else None)
    return public_settings()


def _persist_settings_locked(
    new_config: dict[str, Any],
    current_env: dict[str, str] | None = None,
    *,
    config_path: Path | None = None,
) -> None:
    """Write validated settings using the transaction held by the caller."""
    try:
        destination = DEFAULT_CONFIG_PATH if config_path is None else config_path
        paths = (destination, DEFAULT_ENV_PATH) if current_env is not None else (destination,)
        with rollback_settings_on_error(*paths):
            if current_env is not None:
                write_env(current_env)
            if config_path is None:
                write_config_json(new_config)
            else:
                write_config_json(new_config, path=config_path)
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(str(exc)) from exc
    except OSError as exc:
        # Paths, request payloads and credentials must stay out of diagnostics.
        message = "保存配置失败，已保留原设置。"
        if "rollback was incomplete" in str(exc):
            message = "保存失败且未能完整恢复原设置，请使用配置备份恢复。"
        raise ModernWebUIError(message) from exc
    finally:
        _invalidate_runtime_caches()


def request_worker_restart() -> None:
    marker = trigger_directory(DEFAULT_DATA_DIR) / "restart_worker.request"
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(
            f"requested_at={datetime.now().isoformat()}\n", encoding="utf-8"
        )
    except OSError as exc:
        raise ModernWebUIError(f"无法写入重启请求：{exc}") from exc


def _read_lock_activity(path: Path) -> dict[str, Any]:
    activity: dict[str, Any] = {"name": path.name, "pid": None}
    try:
        contents = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return activity
    if pid := _PID_RE.search(contents):
        activity["pid"] = int(pid.group(1))
    if owner := _LOCK_OWNER_RE.search(contents):
        activity["owner"] = owner.group(1)
    if started := _LOCK_STARTED_RE.search(contents):
        activity["started_at"] = started.group(1).replace(" ", "T")
    return activity


def active_locks(flat: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """Return every currently held worker lock from both supported data roots.

    Most modes use a fixed name, while trend research deliberately derives a
    parameter-specific ``trend_research_<hash>.lock``.  Enumerating only a
    small static list made an active trend task invisible to the modern panel
    and could offer a conflicting launch button.  The Streamlit panel scans
    the run directory, so keep the same behaviour here.
    """
    data_dir = configured_data_dir(flat)
    results: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for directory in (data_dir / "run", DEFAULT_DATA_DIR / "run"):
        try:
            paths = sorted(directory.glob("*.lock"), key=lambda item: item.name)
        except OSError:
            continue
        for path in paths:
            if path in seen:
                continue
            seen.add(path)
            try:
                held = path.exists() and is_lock_held(path)
            except OSError:
                held = path.exists()
            if held:
                results.append(_read_lock_activity(path))
    return results


def _is_container_webui() -> bool:
    """Whether this presentation process is the standalone Docker UI.

    The compatibility panel uses the same distinction: a source checkout can
    remove an abandoned local trigger, while a container must leave that
    request on the shared volume for the worker/watcher to inspect.  The
    answer is fixed for the process lifetime, so resolve it once instead of
    stat-ing the project root on every status poll.
    """
    global _CONTAINER_WEBUI_CACHE
    if _CONTAINER_WEBUI_CACHE is None:
        _CONTAINER_WEBUI_CACHE = not (PROJECT_ROOT / "main.py").is_file()
    return _CONTAINER_WEBUI_CACHE


def _foreground_trigger_files(queue_dir: Path) -> Iterator[tuple[float, Path]]:
    """Yield queued requests subject to the foreground hand-off timeout."""
    candidates = []
    for path in queue_dir.glob("*.json"):
        try:
            metadata = path.stat()
        except FileNotFoundError:
            continue
        if S_ISREG(metadata.st_mode):
            candidates.append((metadata.st_mtime, path))
    for mtime, path in sorted(candidates):
        try:
            if read_trigger_payload(path)["mode"] in _IDLE_QUEUE_MODES:
                continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            # An unreadable or invalid file still needs worker attention.
            pass
        yield mtime, path


def trigger_queue_state(
    active: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Describe the oldest request expected to be claimed promptly.

    Idle-time work remains queued until its own schedule and locks permit it.
    A foreground request can also wait behind an active Worker.
    """
    queue_dir = trigger_directory(DEFAULT_DATA_DIR)
    try:
        oldest = next(_foreground_trigger_files(queue_dir), None)
    except OSError:
        oldest = None
    oldest_mtime = oldest[0] if oldest is not None else None
    if oldest_mtime is None:
        return {
            "pending": False,
            "stale": False,
            "age_seconds": None,
            "can_clear": False,
            "container_managed": _is_container_webui(),
        }
    age_seconds = max(0, int(time.time() - oldest_mtime))
    locks = list(active) if active is not None else active_locks()
    stale = age_seconds > _TRIGGER_STALE_AFTER_SECONDS and not locks
    return {
        "pending": not stale,
        "stale": stale,
        "age_seconds": age_seconds,
        "can_clear": stale and not _is_container_webui(),
        "container_managed": _is_container_webui(),
    }


def clear_stale_triggers() -> dict[str, int]:
    """Remove only an abandoned local trigger queue after revalidation.

    Docker requests are worker-owned files on a shared volume.  Removing them
    from a WebUI container can race the watcher, so operators are directed to
    inspect/restart the research container there instead.
    """
    if _is_container_webui():
        raise ModernWebUIError("Docker 部署请保留请求并检查或重启研究容器。")
    locks = active_locks()
    state = trigger_queue_state(locks)
    if not state["stale"]:
        raise ModernWebUIError("当前没有可清除的过期请求。")
    queue_dir = trigger_directory(DEFAULT_DATA_DIR)
    removed = 0
    cutoff = time.time() - _TRIGGER_STALE_AFTER_SECONDS
    try:
        for mtime, path in _foreground_trigger_files(queue_dir):
            if mtime >= cutoff:
                break
            try:
                # The Worker can claim the file after the status check.
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
    except OSError as exc:
        raise ModernWebUIError(f"清除过期请求失败：{exc}") from exc
    _invalidate_run_status_cache()
    return {"removed": removed}


def _locks_for_kind(locks: Iterable[Mapping[str, Any]], kind: str) -> list[dict[str, Any]]:
    """Filter active lock metadata for one operation page."""
    prefixes = _LOCK_KIND_PREFIXES.get(kind, ())
    rows: list[dict[str, Any]] = []
    for lock in locks:
        name = str(lock.get("name") or "")
        if any(name == prefix or name.startswith(prefix) for prefix in prefixes):
            rows.append(dict(lock))
    return rows


def _lock_kind(name: object) -> str | None:
    """Map a lock filename to the presentation/control task kind."""
    value = str(name or "")
    for kind in _LOCK_KIND_PREFIXES:
        if _locks_for_kind(({"name": value},), kind):
            return kind
    return None


def _mode_kind(mode: object) -> str | None:
    """Map a durable trigger mode to the matching lock/control kind."""
    normalized = str(mode or "").strip().lower()
    if normalized in {"daily", "daily_research", "supplement", "supplement_run"}:
        return "daily"
    if normalized in {"backfill", "backfill_run"}:
        return "past"
    if normalized in {"trend", "trend_research"}:
        return "trend"
    if normalized in HISTORY_MODES:
        return "history"
    if normalized == "zotero_keyword_sync":
        return "zotero"
    return None


def _active_run_progress(store: DailyResearchStore, locks: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not locks:
        return None
    owners = {lock.get("owner") for lock in locks if lock.get("owner")}
    legacy_locks = [lock for lock in locks if not lock.get("owner")]

    def owner_is_active(run):
        if run["run_owner"]:
            return run["run_owner"] in owners
        aliases = {
            "daily": "daily_research", "backfill": "backfill_run",
            "supplement": "supplement_run", "trend": "trend_research",
        }
        mode = aliases.get(run["run_kind"], run["run_kind"])
        for lock in legacy_locks:
            name = lock["name"]
            if (
                name == f"{mode}.lock"
                or (mode in HISTORY_MODES and name == "history_maintenance.lock")
                or (mode == "trend_research" and name.startswith("trend_research_"))
            ) and run["started_at"] >= (lock.get("started_at") or ""):
                return True
        return False

    return store.active_run_progress(owner_is_active=owner_is_active)


def _is_history_lock(lock: Mapping[str, Any]) -> bool:
    """Whether a lock belongs exclusively to idle-time history maintenance."""
    return bool(_locks_for_kind((lock,), "history"))


def _label_for_lock(name: str) -> str:
    if name.startswith("trend_research_"):
        return MODE_LABELS["trend_research"]
    mapping = {
        "daily_research.lock": "daily_research",
        "supplement_run.lock": "supplement_run",
        "backfill_run.lock": "backfill_run",
        "legacy_import.lock": "legacy_import",
        "history_data_repair.lock": "history_data_repair",
        "zotero_keyword_sync.lock": "zotero_keyword_sync",
        "history_omission_scan.lock": "history_omission_scan",
    }
    return MODE_LABELS.get(mapping.get(name, ""), "正在运行")


def _newest_log_with_prefixes(prefixes: tuple[str, ...]) -> Path | None:
    """Return the newest matching local run log without exposing a path."""
    if not LOGS_DIR.is_dir():
        return None
    now = time.monotonic()
    with _RUNTIME_CACHE_LOCK:
        cached = _NEWEST_LOG_CACHE.get(prefixes)
    if cached is not None and now - cached[0] < _NEWEST_LOG_CACHE_TTL_SECONDS:
        return cached[1]
    try:
        matches = [
            path
            for path in LOGS_DIR.rglob("*.log")
            if path.is_file() and path.name.lower().startswith(prefixes)
        ]
        selected = max(matches, key=lambda path: path.stat().st_mtime) if matches else None
    except OSError:
        selected = None
    with _RUNTIME_CACHE_LOCK:
        _NEWEST_LOG_CACHE[prefixes] = (time.monotonic(), selected)
    return selected


def _read_log_tail_lines(
    path: Path,
    *,
    max_lines: int,
    chunk_size: int = 32 * 1024,
    max_bytes: int = 256 * 1024,
) -> tuple[list[str], bool, int | None]:
    """Read a bounded tail without loading an entire long-running log.

    The status cards poll while work is active, and a full ``read_text`` on a
    multi-megabyte task log turns each small refresh into unnecessary disk I/O
    and allocation.  Reading backwards keeps the final lines available with
    a fixed memory budget.  An exact hidden-line count is only known when the
    whole file fit in that bounded read; callers use a clear generic marker
    otherwise.
    """
    visible_limit = max(1, int(max_lines))
    block_size = max(1, int(chunk_size))
    byte_limit = max(block_size, int(max_bytes))
    chunks: list[bytes] = []
    newline_count = 0
    bytes_read = 0
    with path.open("rb") as handle:
        handle.seek(0, 2)
        position = handle.tell()
        while (
            position > 0
            and newline_count <= visible_limit
            and bytes_read < byte_limit
        ):
            size = min(block_size, position, byte_limit - bytes_read)
            if size <= 0:
                break
            position -= size
            handle.seek(position)
            block = handle.read(size)
            chunks.append(block)
            bytes_read += len(block)
            newline_count += block.count(b"\n")
    lines = b"".join(reversed(chunks)).decode("utf-8", errors="replace").splitlines()
    truncated = position > 0 or len(lines) > visible_limit
    skipped = len(lines) - visible_limit if position == 0 and len(lines) > visible_limit else None
    return lines[-visible_limit:], truncated, skipped


def _live_log_tail(locks: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Build the bounded live-log payload used by a running status card."""
    selected: Path | None = None
    for lock in locks:
        name = str(lock.get("name") or "")
        prefixes = _LIVE_LOG_PREFIXES.get(name)
        if prefixes is None and name.startswith("trend_research_"):
            prefixes = ("trend_",)
        if prefixes:
            selected = _newest_log_with_prefixes(prefixes)
            if selected is not None:
                break
    if selected is None:
        return None
    try:
        relative = selected.relative_to(LOGS_DIR).as_posix()
        max_lines = 15
        visible, truncated, skipped = _read_log_tail_lines(
            selected, max_lines=max_lines
        )
    except (OSError, ValueError):
        return None
    # Status cards refresh frequently while a task is active.  Fifteen recent
    # lines give useful progress and failure context without turning the
    # dashboard into a second full log viewer.
    if truncated:
        marker = (
            f"… 已隐藏较早的 {skipped} 行 …"
            if skipped is not None
            else f"… 已隐藏较早的内容，仅显示最后 {max_lines} 行 …"
        )
        visible.insert(0, marker)
    return {
        "name": relative,
        "content": "\n".join(visible),
        "truncated": truncated,
    }


def _read_status_file(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    mode = raw.get("mode") if isinstance(raw, dict) else None
    if not isinstance(mode, str) or mode not in SUPPORTED_MODES:
        return None
    request_id = str(raw.get("request_id") or "").strip()
    if not request_id:
        return None
    return {
        "request_id": request_id,
        "mode": str(raw["mode"]),
        "created_at": str(raw.get("created_at") or ""),
        "started_at": str(raw.get("started_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "state": str(raw.get("state") or "unknown"),
        "issue": sanitize_task_error_summary(raw.get("error_summary") or raw.get("error")),
        "progress": raw.get("progress") if isinstance(raw.get("progress"), dict) else {},
        "result_summary": sanitize_task_error_summary(raw.get("result_summary") or "", max_chars=300),
        "args": raw.get("args") if isinstance(raw.get("args"), dict) else {},
        "retry_of": str(raw.get("retry_of") or "").strip(),
        "daily_run_id": trigger_daily_run_id(raw),
        **(
            {"worker_pid": raw["worker_pid"]}
            if type(raw.get("worker_pid")) is int and raw["worker_pid"] > 0
            else {}
        ),
    }


def _running_webui_tasks(
    records: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, int], Mapping[str, Any]]:
    """Index live stop monitors by their task kind and Worker PID."""
    tasks = {}
    for row in records:
        pid = row.get("worker_pid")
        kind = _mode_kind(row.get("mode"))
        if (
            kind is not None
            and row.get("state") == "running"
            and type(pid) is int and pid > 0
            and re.fullmatch(r"[0-9a-f]{32}", str(row.get("request_id") or ""))
            and row.get("started_at")
        ):
            # The newest receipt comes first if an abandoned claim remains.
            tasks.setdefault((kind, pid), row)
    return tasks


def task_records(modes: Iterable[str] | None = None, *, limit: int | None = 200) -> list[dict[str, Any]]:
    """Combine durable queue entries and worker receipts into one safe list."""
    allowed = set(modes or SUPPORTED_MODES)
    allowed.intersection_update(SUPPORTED_MODES)
    rows = [row for row in _task_records_snapshot() if row["mode"] in allowed]
    rows.sort(key=lambda item: (item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    return rows if limit is None else rows[: max(1, min(int(limit), 500))]


def _directory_signature(path: Path) -> tuple[int, int, int] | None:
    """Return a cheap change token for a queue directory."""

    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size, stat.st_ino)


def _scan_task_records(queue_dir: Path, status_dir: Path) -> list[dict[str, Any]]:
    records: dict[str, dict[str, Any]] = {}
    for suffix, state in (("json", "queued"), ("running", "starting")):
        try:
            paths = list(queue_dir.glob(f"*.{suffix}"))
        except OSError:
            continue
        for path in paths:
            try:
                payload = read_trigger_payload(path)
                claim = {"claimed_at": path.stat().st_ctime} if state == "starting" else {}
            except FileNotFoundError:
                # The Worker can rename or finish a request while we enumerate.
                continue
            except (OSError, ValueError, RecursionError):
                continue
            request_id = str(payload["request_id"])
            records[request_id] = {
                "request_id": request_id,
                "mode": str(payload["mode"]),
                "created_at": str(payload.get("created_at") or ""),
                "started_at": "",
                "updated_at": "",
                "state": state,
                "issue": "",
                "args": payload.get("args") if isinstance(payload.get("args"), dict) else {},
                "retry_of": str(payload.get("retry_of") or "").strip(),
                **claim,
            }
    try:
        paths = list(status_dir.glob("*.json"))
    except OSError:
        paths = []
    receipts = []
    for path in paths:
        try:
            receipts.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, path in sorted(receipts, reverse=True):
        record = _read_status_file(path)
        if record is None:
            continue
        existing = records.get(record["request_id"])
        if existing is not None and existing["state"] == "queued" and (
            record["state"] == "running" or record["mode"] == HISTORY_MAINTENANCE_MODE
        ):
            # A request returned to the queue is waiting to be claimed again.
            continue
        if existing is None and record["state"] == "running":
            record.update(state="interrupted", issue=_INTERRUPTED_RUN_ISSUE)
            record.pop("worker_pid", None)
        if existing is not None and "claimed_at" in existing:
            record["claimed_at"] = existing["claimed_at"]
        records[record["request_id"]] = record
    return list(records.values())


def _task_activity_records(records, locks):
    """Expire abandoned hand-offs while allowing time for worker startup."""
    cutoff = time.time() - _TRIGGER_CLAIM_GRACE_SECONDS
    for record in records:
        claimed_at = record.get("claimed_at")
        if (
            record["state"] in {"starting", "running"}
            and claimed_at is not None and claimed_at < cutoff
        ):
            mode = record["mode"]
            pid = record.get("worker_pid")
            started = any(
                (lock["name"] == f"{mode}.lock"
                 or (mode == "trend_research" and lock["name"].startswith("trend_research_")))
                and (pid is None or lock.get("pid") == pid)
                for lock in locks
            )
            if not started:
                record = {**record, "state": "interrupted", "issue": _INTERRUPTED_RUN_ISSUE}
                record.pop("worker_pid", None)
        yield record


def _task_records_snapshot() -> list[dict[str, Any]]:
    """Reuse the parsed queue/receipt snapshot until a directory changes.

    Status pages poll ``task_records`` every few seconds and the history page
    needs the same rows for both its task table and its status card.  Globbing
    and parsing every trigger and receipt file on each call dominated a small
    poll on a populated queue.  Every producer writes those files through an
    atomic replace, which always updates the owning directory's mtime, so the
    signature is a truthful invalidation key.
    """
    global _TASK_RECORDS_CACHE
    queue_dir = trigger_directory(DEFAULT_DATA_DIR)
    status_dir = trigger_status_directory(DEFAULT_DATA_DIR)
    signature = (
        str(queue_dir),
        _directory_signature(queue_dir),
        str(status_dir),
        _directory_signature(status_dir),
    )
    with _RUNTIME_CACHE_LOCK:
        cached = _TASK_RECORDS_CACHE
    if cached is not None and cached[0] == signature:
        return cached[1]
    records = _scan_task_records(queue_dir, status_dir)
    with _RUNTIME_CACHE_LOCK:
        _TASK_RECORDS_CACHE = (signature, records)
    return records


def _latest_record(modes: Iterable[str]) -> dict[str, Any] | None:
    rows = task_records(modes, limit=100)
    return rows[0] if rows else None


def run_status(
    kind: str = "daily",
    *,
    records: list[dict[str, Any]] | None = None,
    locks: list[dict[str, Any]] | None = None,
    flat: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the durable state for a modern run page without starting work.

    ``history_status`` already holds the queue and lock snapshot for its own
    task table; it passes them in so one HTTP request no longer globs and
    parses the same trigger and receipt files twice.

    The unprompted poll repeats the remaining work (lock files, queue depth and
    a live log tail) every few seconds, so a plain call also reuses the result
    for ``_RUN_STATUS_CACHE_TTL_SECONDS``.  A caller that already holds a
    prefetched snapshot bypasses the cache entirely, and every write path calls
    :func:`_invalidate_run_status_cache`, so a task started or stopped by this
    panel is visible on the next request.
    """
    cache_key: str | None = None
    if records is None and locks is None:
        cache_key = str(kind)
        now = time.monotonic()
        with _RUNTIME_CACHE_LOCK:
            cached = _RUN_STATUS_CACHE.get(cache_key)
        if cached is not None and now - cached[0] < _RUN_STATUS_CACHE_TTL_SECONDS:
            return deepcopy(cached[1])
    if flat is None:
        flat = flat_config()
    if locks is None:
        locks = active_locks(flat)
    trigger = trigger_queue_state(locks)
    mode_map = {
        "daily": {"daily_research", "supplement_run"},
        "past": {"backfill_run"},
        "trend": {"trend_research"},
        "history": set(HISTORY_MODES),
        "zotero": {"zotero_keyword_sync"},
    }
    wanted = mode_map.get(kind, mode_map["daily"])
    # ``task_records`` globs and parses the trigger queue plus every status
    # receipt on disk.  The page kind and the launch guard both need the same
    # records, so collect the supported set once and filter in memory.
    # Limit only lists returned to the browser. A queued maintenance request
    # can be older than 200 newer receipts from other modes, but it must still
    # participate in launch and active-state decisions.
    all_records = records if records is not None else task_records(SUPPORTED_MODES, limit=None)
    all_records = list(_task_activity_records(all_records, locks))
    records = [row for row in all_records if row["mode"] in wanted]
    live_records = [row for row in records if row["state"] in {"queued", "starting", "running"}]
    # The Worker gives ordinary requests priority over queued idle-time work.
    # A claimed request still participates in the normal hand-off rules.
    all_live_records = [
        row for row in all_records
        if row["state"] in {"starting", "running"}
        or (row["state"] == "queued" and row["mode"] not in _IDLE_QUEUE_MODES)
    ]
    relevant_locks = _locks_for_kind(locks, kind)
    # The Streamlit daily landing page is an operational overview.  It keeps
    # idle-time history work out of sight, but it does show another active
    # research task (for example a past-date run) when that task prevents a
    # new daily run from starting.  Without this broader visible set the
    # modern page could misleadingly say “空闲” while its start button was
    # disabled.
    visible_locks = (
        [lock for lock in locks if not _is_history_lock(lock) and _lock_kind(lock.get("name")) != "zotero"]
        if kind == "daily"
        else relevant_locks
    )
    visible_live_records = (
        [
            row
            for row in all_live_records
            if row["mode"] not in HISTORY_MODES and row["mode"] != "zotero_keyword_sync"
        ]
        if kind == "daily"
        else live_records
    )
    store = open_store(flat)
    progress = None
    queue: dict[str, Any] = {}
    backfill: dict[str, Any] = {}
    daily_retry = None
    if store is not None:
        try:
            progress = _active_run_progress(store, visible_locks)
            queue = store.count_pending_papers()
            backfill = store.backfill_queue_summary()
        except Exception:
            progress = None
        if kind == "daily":
            try:
                daily_retry = DailyResearchStore.peek_daily_retry(configured_db_path(flat))
            except sqlite3.Error:
                logger.debug("Unable to read daily retry status", exc_info=True)

    progress_kind = str((progress or {}).get("run_kind") or "")
    progress_matches = (
        # Match Streamlit's daily operational card: an active ordinary run
        # remains visible there even when it is a queued past-date or trend
        # task.  History maintenance stays on its dedicated page.
        (kind == "daily" and progress_kind not in HISTORY_MODES and bool(progress_kind))
        or (kind == "past" and progress_kind in {"backfill", "backfill_run"})
        or (kind == "history" and progress_kind in HISTORY_MODES)
        or (kind == "trend" and progress_kind in {"trend", "trend_research"})
    )
    # The stop control belongs to the one task represented by this status
    # card.  A daily overview can intentionally show a running backfill or
    # trend job, so do not assume that the page kind itself owns the process.
    stop_kind: str | None = None
    if progress_matches:
        stop_kind = _mode_kind(progress_kind)
        task = {
            "state": "running",
            "label": MODE_LABELS.get(progress_kind, "正在运行"),
            "phase": PHASE_LABELS.get(str(progress.get("phase") or ""), str(progress.get("phase") or "处理中")),
            "detail": sanitize_task_error_summary(progress.get("detail"), max_chars=260),
            "current": progress.get("current"),
            "total": progress.get("total"),
            "started_at": progress.get("started_at"),
            "counters": {
                "registered": int(progress.get("registered") or 0),
                "scored": int(progress.get("scored") or 0),
                "analyzed": int(progress.get("analyzed") or 0),
                "completed": int(progress.get("completed") or 0),
                "failed": int(progress.get("failed") or 0),
            },
        }
    elif trigger["stale"]:
        task = {
            "state": "stale",
            "label": "等待工作进程的请求已过期",
            "phase": "请检查研究容器或清除本地过期请求",
            "detail": "",
            "current": None,
            "total": None,
            "started_at": "",
        }
    elif visible_live_records:
        latest = visible_live_records[0]
        stop_kind = _mode_kind(latest["mode"])
        task = {
            "state": latest["state"],
            "label": MODE_LABELS.get(latest["mode"], latest["mode"]),
            "phase": "等待工作进程接手" if latest["state"] != "running" else "正在运行",
            "detail": latest.get("issue") or "",
            "current": None,
            "total": None,
            "started_at": latest.get("created_at") or "",
        }
    elif visible_locks:
        primary = visible_locks[0]
        stop_kind = _lock_kind(primary.get("name"))
        task = {
            "state": "running",
            "label": _label_for_lock(str(primary.get("name") or "")),
            "phase": "正在运行，等待进度写入",
            "detail": "",
            "current": None,
            "total": None,
            "started_at": "",
        }
    elif daily_retry is not None:
        task = {
            "state": "deferred",
            "label": "日报待重试",
            "phase": "冷却结束后自动续跑",
            "detail": sanitize_task_error_summary(daily_retry.get("error"), max_chars=260),
            "current": None,
            "total": None,
            "started_at": daily_retry["started_at"],
            "next_retry_at": datetime.fromtimestamp(daily_retry["retry_at"], timezone.utc).isoformat(),
        }
    else:
        latest = records[0] if records else None
        # A daily trigger exits when its work is deferred. The database status
        # above supersedes that receipt once a scheduled retry finishes.
        if (
            latest and kind == "daily"
            and latest["mode"] == "daily_research" and latest["state"] == "deferred"
        ):
            latest = None
        if latest and latest["state"] in _RETRYABLE_TASK_STATES:
            task = {
                "state": latest["state"],
                "label": "来源冷却中" if latest["state"] == "deferred" else "上次任务未完成",
                "phase": "冷却结束后继续待处理队列" if latest["state"] == "deferred" else "请查看问题摘要后重试",
                "detail": latest.get("issue") or "",
                "current": None,
                "total": None,
                "started_at": latest.get("started_at") or latest.get("updated_at") or "",
            }
        else:
            task = {
                "state": "idle",
                "label": "空闲",
                "phase": "可以开始任务",
                "detail": "",
                "current": None,
                "total": None,
                "started_at": "",
            }
    active = bool(
        (visible_live_records and not trigger["stale"])
        or progress_matches
        or visible_locks
        or daily_retry is not None
    )
    stop_locks = _locks_for_kind(locks, stop_kind) if stop_kind else []
    webui_tasks = _running_webui_tasks(all_records)
    can_stop = bool(
        active
        and stop_kind in _STOPPABLE_TASK_KINDS
        and any((stop_kind, lock.get("pid")) in webui_tasks for lock in stop_locks)
    )
    if kind == "past":
        # A date range is a durable queue request.  As in the Streamlit
        # panel, it may be placed behind an already-running worker task; only
        # the short trigger hand-off window is held back to avoid writing a
        # confusing burst of requests before the watcher has claimed one.
        can_start = not trigger["stale"] and not any(
            row["state"] in {"queued", "starting"} for row in all_live_records
        )
    elif kind == "daily":
        can_start = not bool(trigger["stale"] or locks or all_live_records or daily_retry)
    elif kind == "trend":
        # Trend analysis uses its own parameterized lock and only shares the
        # legacy-import activity gate with the daily workflow.  It therefore
        # remains valid to queue a trend request while an ordinary daily or
        # past-date run is executing (the trigger watcher keeps FIFO order).
        # Match the Streamlit guard: hold the button only during a short
        # trigger hand-off, or while a trend job itself is already active.
        trigger_handoff_pending = any(
            row["state"] in {"queued", "starting"} for row in all_live_records
        )
        can_start = not bool(
            trigger["stale"] or trigger_handoff_pending or relevant_locks or live_records
        )
    else:
        # History maintenance is intentionally allowed to enter the durable
        # idle-time queue behind normal research, but duplicate history work
        # remains disabled until its preceding request has finished.
        can_start = not bool(live_records)
    # The compatibility panel intentionally keeps history-maintenance status
    # out of the normal daily/previous-date cards.  Its locks still take part
    # in launch safety above, but operators inspect their details only from
    # the dedicated History Maintenance page.
    display_locks = locks if kind == "history" else [
        lock for lock in locks if not _is_history_lock(lock)
    ]
    result = {
        "task": task,
        "is_active": active,
        "can_start": can_start,
        "stop_kind": stop_kind,
        "can_stop": can_stop,
        "queue": {
            "pending": int(queue.get("total") or 0),
            "retry": int(queue.get("failed_retry") or 0),
        },
        "backfill": backfill,
        "active_locks": display_locks,
        "relevant_locks": relevant_locks,
        "has_relevant_lock": bool(relevant_locks),
        "trigger": trigger,
        "live_log": _live_log_tail(visible_locks) if active else None,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if cache_key is not None:
        with _RUNTIME_CACHE_LOCK:
            _RUN_STATUS_CACHE[cache_key] = (time.monotonic(), deepcopy(result))
    return result


def enqueue_task(
    mode: str,
    args: Mapping[str, Any] | None = None,
    *,
    retry_of: str | None = None,
    authorize: Callable[[], Any] | None = None,
    idempotent_request_id: str | None = None,
) -> dict[str, Any]:
    if mode not in SUPPORTED_MODES:
        raise ModernWebUIError("不支持的任务类型。")
    safe_args = dict(args or {})
    _ensure_json_value(safe_args)
    if mode == "zotero_keyword_sync":
        if safe_args or retry_of:
            raise ModernWebUIError("Zotero 关键词同步不接受任务参数或重试引用。")
        if idempotent_request_id is None:
            return enqueue_zotero_keyword_sync(authorize=authorize)
    try:
        result = {"queued": True, "mode": mode}
        if idempotent_request_id is not None:
            request_id, created = enqueue_idempotent_trigger(
                DEFAULT_DATA_DIR, mode, idempotent_request_id, authorize=authorize,
                before_submit=_zotero_sync_scope if mode == "zotero_keyword_sync" else None,
                **safe_args,
            )
            result.update(request_id=request_id, created=created)
        else:
            path = enqueue_trigger(DEFAULT_DATA_DIR, mode, retry_of=retry_of, authorize=authorize, **safe_args)
            result["request_id"] = path.stem.rsplit("_", 1)[-1]
    except TriggerIdempotencyConflict:
        raise
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(str(exc)) from exc
    # The new request must be visible on the caller's next status poll.
    _invalidate_run_status_cache()
    return result


def _zotero_sync_scope(flat: Mapping[str, Any] | None = None) -> tuple[str, str, list[str]]:
    values = dict(flat) if flat is not None else flat_config()
    if not _coerce_bool(values.get("zotero_keywords_enabled"), default=True):
        raise ModernWebUIError("Zotero 关键词库已关闭，请先在设置中启用。")
    try:
        kind, library_id, selected = validate_scope(
            values.get("zotero_library_kind", "user"),
            values.get("zotero_library_id", ""),
            values.get("zotero_collection_keys", []),
        )
    except ZoteroError as exc:
        raise ModernWebUIError(str(exc)) from exc
    if not str(read_env().get("ZOTERO_API_KEY") or "").strip():
        raise ModernWebUIError("请先保存 Zotero API Key。")
    if not selected:
        raise ModernWebUIError("请至少选择一个 Zotero 文件夹并保存配置。")
    return kind, library_id, selected


def enqueue_zotero_keyword_sync(*, authorize: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Queue one Zotero refresh, returning the existing live request on repeats."""
    _zotero_sync_scope()
    try:
        path, created = enqueue_trigger_once(DEFAULT_DATA_DIR, "zotero_keyword_sync", authorize=authorize)
    except (OSError, TypeError, ValueError) as exc:
        raise ModernWebUIError(sanitize_task_error_summary(exc)) from exc
    _invalidate_run_status_cache()
    return {
        "queued": True,
        "request_id": path.stem.rsplit("_", 1)[-1],
        "mode": "zotero_keyword_sync",
        "already_active": not created,
    }


def stop_active_tasks(
    kind: str | None = None,
    *,
    request_id: str | None = None,
    authorize: Callable[[], Any] | None = None,
) -> list[int]:
    """Request a graceful stop for one displayed task scope.

    A modern status card may be rendered while an unrelated task is also
    active (most notably a trend task beside a daily/backfill operation).
    Scope the request to the card's matched lock instead of broadcasting a
    stop request to every Worker PID. A request ID limits a stop to the
    research process attached to that receipt.
    """
    normalized_kind = str(kind or "").strip().lower() or None
    if normalized_kind is not None and normalized_kind not in _STOPPABLE_TASK_KINDS:
        raise ModernWebUIError("不支持该任务的停止操作。")
    records = active_locks()
    selected = (
        _locks_for_kind(records, normalized_kind)
        if normalized_kind is not None
        else records
    )
    receipts = task_records(SUPPORTED_MODES, limit=None)
    if request_id is not None:
        receipts = [
            row for row in receipts
            if row["request_id"] == request_id and _mode_kind(row["mode"]) in _WEBUI_RESEARCH_STOP_KINDS
        ]
    webui_tasks = _running_webui_tasks(receipts)
    tasks = {}
    for lock in selected:
        pid = lock.get("pid")
        task = webui_tasks.get((_lock_kind(lock.get("name")), pid))
        if task is not None:
            tasks[pid] = task
    if not tasks:
        raise ModernWebUIError("仅 WebUI 触发且正在运行的进程支持面板停止；计划任务请等待结束。")
    if authorize is not None:
        authorize()
    for pid, task in tasks.items():
        # The stop monitor watches the shared queue even when the Worker
        # stores activity locks in a separately configured data path.
        request_stop(
            DEFAULT_DATA_DIR, pid, request_id=task["request_id"], started_at=task["started_at"],
        )
    _invalidate_run_status_cache()
    return list(tasks)


def _history_maintenance_records(
    records: list[dict[str, Any]], store: DailyResearchStore | None, *, request_id: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Use SQLite for completed history work and the file queue for hand-off."""
    if store is None:
        return records, {}
    file_records = [row for row in records if row["mode"] == HISTORY_MAINTENANCE_MODE]
    if request_id is None:
        checkpoints = dict(store.recent_history_maintenance_progress(_HISTORY_TASK_LIMIT))
        extra_ids = {
            key for row in file_records for key in (row["request_id"], row.get("retry_of"))
            if key and key not in checkpoints
        }
        if extra_ids:
            checkpoints.update(store.history_maintenance_progress(sorted(extra_ids)))
    else:
        receipt_parents = {row["request_id"]: row["retry_of"] for row in file_records if row.get("retry_of")}
        checkpoints = store.history_maintenance_retry_progress(request_id, receipt_parents)

    combined = {row["request_id"]: row for row in records}
    for key, checkpoint in checkpoints.items():
        if (row := _history_checkpoint_record(key, checkpoint, combined.get(key))) is not None:
            combined[key] = row
    rows = sorted(combined.values(), key=lambda row: row.get("updated_at") or row.get("created_at") or "", reverse=True)
    return rows, checkpoints


def _history_checkpoint_record(
    request_id: str, checkpoint: Mapping[str, Any], receipt: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(checkpoint, Mapping) or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        return None
    state = checkpoint.get("state")
    if not isinstance(state, str):
        return None
    if state == "running" and receipt is not None:
        return receipt
    if state != "running" and state not in _HISTORY_CHECKPOINT_TERMINAL_STATES:
        return None
    try:
        args = normalize_history_maintenance_task(checkpoint["args"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if state == "running":
        # An orphaned checkpoint still has enough state to resume safely.
        state = "interrupted"
    previous = receipt or {}
    same_state = previous.get("state") == state
    started_at = checkpoint.get("started_at") or previous.get("started_at") or ""
    return {
        **previous,
        "request_id": request_id,
        "mode": HISTORY_MAINTENANCE_MODE,
        "args": args,
        "state": state,
        "created_at": checkpoint.get("created_at") or previous.get("created_at") or started_at,
        "started_at": started_at,
        "updated_at": checkpoint.get("completed_at") or (previous.get("updated_at") if same_state else "") or "",
        "retry_of": checkpoint.get("retry_of") or previous.get("retry_of") or "",
        "issue": previous.get("issue", "") if same_state else (
            _INTERRUPTED_RUN_ISSUE if state == "interrupted" else ""
        ),
    }


def history_status() -> dict[str, Any]:
    """Return history tasks with retained results and live progress."""
    global _HISTORY_STATUS_CACHE
    now = time.monotonic()
    with _RUNTIME_CACHE_LOCK:
        cached = _HISTORY_STATUS_CACHE
    if cached is not None and now - cached[0] < _HISTORY_STATUS_CACHE_TTL_SECONDS:
        return deepcopy(cached[1])
    flat = flat_config()
    schedule = _history_maintenance_schedule(flat)
    store = open_store(flat)
    summary = None
    last_url_repair = None
    last_template_convert = None
    if store is not None:
        try:
            raw = store.get_app_state("legacy_import_summary")
            parsed = json.loads(raw) if raw else None
            summary = parsed if isinstance(parsed, dict) else None
        except Exception:
            summary = None
        try:
            raw = store.get_app_state("history_url_repair_summary")
            parsed = json.loads(raw) if raw else None
            last_url_repair = parsed if isinstance(parsed, dict) else None
        except Exception:
            last_url_repair = None
        try:
            raw = store.get_app_state("history_html_template_convert_summary")
            parsed = json.loads(raw) if raw else None
            last_template_convert = parsed if isinstance(parsed, dict) else None
        except Exception:
            last_template_convert = None
    locks = active_locks(flat)
    active_progress: Mapping[str, Any] | None = None
    if store is not None:
        try:
            candidate = _active_run_progress(store, _locks_for_kind(locks, "history"))
            active_progress = candidate if isinstance(candidate, Mapping) else None
        except Exception:
            active_progress = None
    file_records = list(_task_activity_records(task_records(HISTORY_MODES, limit=None), locks))
    try:
        all_records, checkpoints = _history_maintenance_records(file_records, store)
    except (OSError, ValueError, sqlite3.Error, ModernWebUIError):
        logger.warning("无法读取历史维护任务步骤", exc_info=True)
        all_records, checkpoints = file_records, {}
    retried_request_ids = {
        str(row.get("retry_of") or "").strip()
        for row in all_records
        if str(row.get("retry_of") or "").strip()
    }
    visible_records = [
        row for row in all_records
        if (row["mode"] == HISTORY_MAINTENANCE_MODE or row["state"] != "succeeded")
        and str(row.get("request_id") or "") not in retried_request_ids
    ][:_HISTORY_TASK_LIMIT]
    records = []
    for row in visible_records:
        if row["mode"] == HISTORY_MAINTENANCE_MODE:
            records.append(_composed_history_task_row(row, active_progress, checkpoints))
        else:
            records.append(_history_task_row(row, active_progress, schedule))
    payload = {
        "status": run_status(
            "history", records=all_records, locks=locks, flat=flat
        ),
        "schedule": {
            "run_mode": schedule[0],
            "time_window_start": schedule[1],
            "time_window_end": schedule[2],
        },
        "last_import": summary,
        "last_url_repair": last_url_repair,
        "last_template_convert": last_template_convert,
        "tasks": records,
    }
    with _RUNTIME_CACHE_LOCK:
        _HISTORY_STATUS_CACHE = (time.monotonic(), payload)
    return deepcopy(payload)


def _history_maintenance_schedule(flat: Mapping[str, Any]) -> tuple[str, str, str]:
    """Return saved scheduling values for history-page status wording."""
    return resolve_history_maintenance_schedule(
        flat.get("history_maintenance_run_mode", DEFAULT_HISTORY_MAINTENANCE_RUN_MODE),
        flat.get(
            "history_maintenance_time_window_start",
            DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_START,
        ),
        flat.get(
            "history_maintenance_time_window_end",
            DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_END,
        ),
    )


def _history_task_progress(
    record: Mapping[str, Any],
    progress: Mapping[str, Any] | None,
    schedule: tuple[str, str, str],
) -> tuple[str, dict[str, int] | None]:
    """Expose the phase text and any counts from the matching heartbeat."""
    state = str(record.get("state") or "")
    mode = str(record.get("mode") or "")
    if state == "queued":
        if schedule[0] == "time_window":
            return f"等待 {schedule[1]}–{schedule[2]} 时段及后端空闲", None
        return "等待后端空闲", None
    if state == "starting":
        return "工作进程正在接手任务", None
    if state != "running":
        return "", None
    run_kind = HISTORY_RUN_KINDS.get(mode)
    if not run_kind or not isinstance(progress, Mapping) or progress.get("run_kind") != run_kind:
        return "等待系统空闲后继续运行", None

    phase = PHASE_LABELS.get(
        str(progress.get("phase") or ""), str(progress.get("phase") or "处理中")
    )
    detail = sanitize_task_error_summary(progress.get("detail"), max_chars=160)
    parts = [phase]
    if detail:
        parts.append(detail)
    current = progress.get("current")
    total = progress.get("total")
    counts = None
    if (
        isinstance(current, int)
        and not isinstance(current, bool)
        and isinstance(total, int)
        and not isinstance(total, bool)
        and total > 0
    ):
        current = max(0, min(current, total))
        counts = {"current": current, "total": total}
        parts.append(f"{current}/{total}")
    return " · ".join(parts), counts


def _history_task_row(
    record: Mapping[str, Any],
    progress: Mapping[str, Any] | None,
    schedule: tuple[str, str, str],
) -> dict[str, Any]:
    """Provide the UI-only columns used by the history task table."""
    row = dict(record)
    state = str(row.get("state") or "unknown")
    row["label"] = HISTORY_TASK_LABELS.get(str(row.get("mode") or ""), str(row.get("mode") or "未知任务"))
    row["started_at"] = str(row.get("started_at") or "")
    row["completed_at"] = (
        str(row.get("updated_at") or "") if state not in _LIVE_TASK_STATES else ""
    )
    row["progress"], counts = _history_task_progress(row, progress, schedule)
    if counts is not None:
        row["progress_counts"] = counts
    row["retryable"] = state in _RETRYABLE_TASK_STATES
    return row


def _composed_history_task_row(
    record: Mapping[str, Any],
    active_progress: Mapping[str, Any] | None,
    checkpoints: Mapping[str, Any],
) -> dict[str, Any]:
    state = record["state"]
    args = record["args"]
    schedule = (
        args.get("run_mode", "idle"), args.get("time_window_start", ""), args.get("time_window_end", "")
    )
    row = _history_task_row(record, active_progress, schedule)
    checkpoint = checkpoints.get(record["request_id"], {})
    if not isinstance(checkpoint, Mapping):
        checkpoint = {}
    if checkpoint.get("started_at"):
        row["started_at"] = checkpoint["started_at"]
    previous = checkpoints.get(record.get("retry_of"), {})
    done_before_retry = (
        previous.get("steps", {}) if isinstance(previous, Mapping) and previous.get("args") == args else {}
    )
    steps = []
    for key in args.get("steps", []):
        result = checkpoint.get("steps", {}).get(key, {})
        if not result and done_before_retry.get(key, {}).get("state") == "succeeded":
            result = done_before_retry[key]
        step_state = result.get("state", "pending")
        if step_state == "running" and state != "running":
            step_state = "pending" if state in _LIVE_TASK_STATES else "interrupted"
        steps.append({
            "key": key,
            "label": HISTORY_MAINTENANCE_STEPS[key],
            "state": step_state,
            "issue": sanitize_task_error_summary(result.get("issue", ""), max_chars=300),
        })
    row["steps"] = steps
    if state == "running":
        for index, step in enumerate(steps, start=1):
            if step["state"] != "running":
                continue
            row["progress"] = f"{step['label']} · {index}/{len(steps)}"
            run_kind = HISTORY_RUN_KINDS.get(step["key"])
            if run_kind and active_progress and active_progress.get("run_kind") == run_kind:
                phase, counts = _history_task_progress(
                    {"mode": step["key"], "state": "running"}, active_progress, schedule
                )
                row["progress"] += f" · {phase}"
                if counts is not None:
                    step["progress_counts"] = counts
                    phase = phase.rsplit(" · ", 1)[0]
                step["progress_phase"] = phase
            break
    elif state not in _LIVE_TASK_STATES and steps:
        completed = sum(step["state"] == "succeeded" for step in steps)
        row["progress"] = f"{completed}/{len(steps)}"
        row["issue"] = next(
            (f"{step['label']} · {step['issue']}" for step in steps if step["issue"]),
            row["issue"],
        )
    return row


def retry_history_task(request_id: str, *, authorize: Callable[[], Any] | None = None) -> dict[str, Any]:
    flat = flat_config()
    with (
        _ledger_activity_gate(configured_data_dir(flat)),
        trigger_enqueue_guard(DEFAULT_DATA_DIR, HISTORY_MAINTENANCE_MODE),
    ):
        if authorize is not None:
            authorize()
        rows = task_records(HISTORY_MODES, limit=None)
        try:
            rows, checkpoints = _history_maintenance_records(rows, open_store(flat), request_id=request_id)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise ModernWebUIError("无法读取历史维护任务记录，请稍后重试。") from exc
        record = next((row for row in rows if row["request_id"] == request_id), None)
        if record is None:
            raise ModernWebUIError("未找到可重试的历史维护任务。")

        children: dict[str, list[str]] = {}
        for row in rows:
            if row.get("retry_of"):
                children.setdefault(row["retry_of"], []).append(row["request_id"])
        seen = {request_id}
        pending = list(children.get(request_id, ()))
        while pending:
            child_id = pending.pop()
            if child_id not in seen:
                seen.add(child_id)
                pending.extend(children.get(child_id, ()))

        latest_attempt = None
        for row in rows:
            child_id = row["request_id"]
            if child_id == request_id or child_id not in seen:
                continue
            state = _current_history_retry_state(row, checkpoints)
            if state in _LIVE_TASK_STATES or state == "succeeded":
                return {
                    "queued": True, "request_id": child_id, "mode": row["mode"],
                    "created": False, "retry_of": row["retry_of"],
                }
            if latest_attempt is None:
                latest_attempt = child_id
        if latest_attempt is not None:
            raise ModernWebUIError(f"请在最新一次历史维护任务 {latest_attempt} 上重试。")

        if _current_history_retry_state(record, checkpoints) not in HISTORY_RETRYABLE_TASK_STATES:
            raise ModernWebUIError("该历史维护任务当前不能重试。")
        result = enqueue_task(record["mode"], record.get("args") or {}, retry_of=request_id, authorize=authorize)
        return {**result, "created": True, "retry_of": request_id}


def _current_history_retry_state(row: dict[str, Any], checkpoints: Mapping[str, Any]) -> str:
    request_id = row["request_id"]
    checkpoint = checkpoints.get(request_id)
    if (
        isinstance(checkpoint, Mapping)
        and row["state"] in _HISTORY_CHECKPOINT_TERMINAL_STATES
        and checkpoint.get("state") == row["state"]
    ):
        return row["state"]
    current = read_trigger_request_status(DEFAULT_DATA_DIR, request_id, row["mode"])
    return (current or row)["state"]


def _source_list(store: DailyResearchStore) -> list[str]:
    global _SOURCE_LIST_CACHE
    now = time.monotonic()
    with _RUNTIME_CACHE_LOCK:
        cached = _SOURCE_LIST_CACHE
    if cached is not None and cached[0] is store and now - cached[1] < _SOURCE_LIST_CACHE_TTL_SECONDS:
        return list(cached[2])
    try:
        with store._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT source FROM daily_papers WHERE source != '' ORDER BY source"
            ).fetchall()
        sources = [str(row["source"]) for row in rows if row["source"]]
    except Exception:
        return []
    with _RUNTIME_CACHE_LOCK:
        _SOURCE_LIST_CACHE = (store, time.monotonic(), list(sources))
    return sources


def paper_search(filters: Mapping[str, Any]) -> dict[str, Any]:
    query = str(filters.get("query") or "")[:500]
    # Both filtered and unfiltered searches can backfill missing logical
    # papers. Text search can also advance the derived trigram index.
    with _paper_write_store() as store:
        return _paper_search(store, filters, query)


def _paper_search(
    store: DailyResearchStore | None, filters: Mapping[str, Any], query: str,
) -> dict[str, Any]:
    if store is None:
        return {"available": False, "sources": [], "total": 0, "items": []}
    if _coerce_bool(filters.get("sources_only")):
        return {"available": True, "sources": _source_list(store), "total": 0, "items": []}
    summary = _coerce_bool(filters.get("summary"))
    source = str(filters.get("source") or "").strip().lower() or None
    completed_from = str(filters.get("completed_from") or "").strip() or None
    completed_to = str(filters.get("completed_to") or "").strip() or None
    try:
        min_score_raw = filters.get("min_score")
        min_score = float(min_score_raw) if min_score_raw not in (None, "") else None
        if min_score is not None and not math.isfinite(min_score):
            raise ValueError
    except (TypeError, ValueError):
        raise ModernWebUIError("最低分数必须是数字。")
    try:
        limit = max(5, min(int(filters.get("limit", 10)), 100))
        offset = max(0, int(filters.get("offset", 0)))
        result = store.search_papers(
            query=query,
            source=source,
            liked_only=_coerce_bool(filters.get("liked_only")),
            min_score=min_score,
            completed_from=completed_from,
            completed_to=completed_to,
            limit=limit,
            offset=offset,
            include_details=not summary,
        )
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(f"检索失败：{exc}") from exc
    response = {"available": True, "sources": _source_list(store), **result}
    if summary:
        response["summary"] = True
    return response


def paper_detail(entity_id: str, source: str, paper_id: str) -> dict[str, Any] | None:
    if not (entity_id and source and paper_id):
        return None
    with _paper_write_store() as store:
        if store is None:
            return None
        return store.get_paper_entity(source, paper_id, expected_entity_id=entity_id)


def preferences_summary(
    *, liked_offset: int = 0, liked_limit: int = 50
) -> dict[str, Any]:
    store = open_store()
    if store is None:
        return {"available": False, "counts": {"like": 0, "dislike": 0}, "liked": [], "authors": [], "keywords": []}
    try:
        aggregate = store.aggregate_liked_preferences()
        counts = store.get_preference_counts()
        liked_offset = max(0, int(liked_offset))
        liked_limit = min(100, max(1, int(liked_limit)))
        liked = store.list_preferences(
            preference="like", limit=liked_limit, offset=liked_offset
        )
        urls = store.liked_paper_urls(
            (str(row.get("source") or ""), str(row.get("paper_id") or ""))
            for row in liked
        )
        for row in liked:
            row["url"] = urls.get(
                (str(row.get("source") or ""), str(row.get("paper_id") or ""))
            )
        return {
            "available": True,
            "counts": counts,
            "liked": liked,
            "liked_total": int(counts.get("like") or 0),
            "liked_offset": liked_offset,
            "liked_limit": liked_limit,
            "authors": aggregate.get("authors") or [],
            "keywords": store.aggregate_liked_keywords(limit=500),
        }
    except Exception as exc:
        raise ModernWebUIError(f"读取收藏数据失败：{exc}") from exc


@contextmanager
def _paper_write_store(*, create: bool = False) -> Iterator[DailyResearchStore | None]:
    """Coordinate paper data writes with operations that replace the ledger."""

    settings = flat_config()
    with _ledger_activity_gate(configured_data_dir(settings)):
        yield open_store(settings, create=create)


def collect_qualified_favorites() -> dict[str, Any]:
    """Add all persisted qualifying papers to 收藏 without changing reader marks."""
    with _paper_write_store() as store:
        if store is None:
            raise ModernWebUIError("SQLite 数据库尚未创建。")
        try:
            return {"ok": True, **store.collect_qualified_favorites()}
        except Exception as exc:
            raise ModernWebUIError(f"收藏通过论文失败：{exc}") from exc


def set_preference(payload: Mapping[str, Any]) -> dict[str, Any]:
    source = str(payload.get("source") or "").strip().lower()[:100]
    paper_id = str(payload.get("paper_id") or "").strip()[:500]
    title = str(payload.get("title") or paper_id).strip()[:4_000]
    preference = str(payload.get("preference") or "none")
    if not source or not paper_id:
        raise ModernWebUIError("论文来源和标识不能为空。")
    authors = payload.get("authors") if isinstance(payload.get("authors"), list) else []
    categories = payload.get("categories") if isinstance(payload.get("categories"), list) else []
    # Saved reports can be marked before a worker has created the history database.
    with _paper_write_store(create=True) as store:
        if store is None:
            raise ModernWebUIError("SQLite 数据库尚不可用。")
        try:
            store.set_paper_preference(
                source,
                paper_id,
                preference=preference,
                title=title,
                canonical_id=str(payload.get("canonical_id") or "")[:500] or None,
                version=int(payload["version"]) if payload.get("version") not in (None, "") else None,
                authors=[str(item)[:500] for item in authors[:100]],
                categories=[str(item)[:100] for item in categories[:100]],
            )
        except (TypeError, ValueError) as exc:
            raise ModernWebUIError(str(exc)) from exc
    return {"ok": True, "preference": preference}


def learned_preference_terms() -> dict[str, list[dict[str, Any]]]:
    store = open_store()
    if store is None:
        return {"keywords": [], "authors": []}
    rows = store.get_learned_preference_terms(limit=500)
    return {
        "keywords": [row for row in rows if row.get("term_type") == "keyword"],
        "authors": [row for row in rows if row.get("term_type") == "author"],
    }


def _zotero_client() -> tuple[ZoteroClient, str]:
    flat = flat_config()
    try:
        key = str(read_env().get("ZOTERO_API_KEY") or "").strip()
        proxy_url = str(flat.get("proxy_url") or "").strip() if (
            _coerce_bool(flat.get("proxy_enabled")) and _coerce_bool(flat.get("proxy_zotero"))
        ) else ""
        client = ZoteroClient(key, proxy_url=proxy_url)
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    return client, hashlib.sha256(key.encode("utf-8")).hexdigest()


def _zotero_safe_message(
    value: object, *, max_chars: int = 600, api_key: str | None = None
) -> str:
    """Redact the configured Zotero key even when a provider echoes it bare."""
    message = str(value or "")
    try:
        key = str(api_key or read_env().get("ZOTERO_API_KEY") or "").strip()
    except Exception:
        key = ""
    if key:
        message = message.replace(key, "<凭据已隐藏>")
    return sanitize_task_error_summary(message, max_chars=max_chars)


def _zotero_error(exc: Exception) -> ModernWebUIError:
    return ModernWebUIError(_zotero_safe_message(exc))


def _close_zotero_client(client: Any) -> None:
    close = getattr(getattr(client, "session", None), "close", None)
    if callable(close):
        close()


def _zotero_connection() -> tuple[ZoteroClient, tuple[str, str, list[str]], str]:
    flat = flat_config()
    try:
        scope = validate_scope(
            flat.get("zotero_library_kind", "user"),
            flat.get("zotero_library_id", ""),
            flat.get("zotero_collection_keys", []),
        )
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    client, key_digest = _zotero_client()
    # Retain only a digest so changing the key invalidates a pending preview.
    return client, scope, key_digest


def zotero_libraries(*, force_refresh: bool = False) -> dict[str, Any]:
    client, _key_digest = _zotero_client()
    try:
        return {"items": client.libraries(force_refresh=force_refresh)}
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    finally:
        _close_zotero_client(client)


def zotero_selected_collections() -> dict[str, Any]:
    """Return names for exactly the collection keys saved as the read scope."""
    flat = flat_config()
    try:
        kind, library_id, selected = validate_scope(
            flat.get("zotero_library_kind", "user"),
            flat.get("zotero_library_id", ""),
            flat.get("zotero_collection_keys", []),
        )
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    if not selected:
        return {"library_kind": kind, "library_id": library_id, "items": []}
    client, _key_digest = _zotero_client()
    try:
        available = client.collections(kind, library_id)
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    finally:
        _close_zotero_client(client)
    by_key = {
        str(row.get("key") or "").upper(): row
        for row in available
        if isinstance(row, Mapping) and row.get("key")
    }
    items = []
    for key in selected:
        collection = by_key.get(key, {})
        parent = str(collection.get("parent") or "").strip().upper()
        items.append({
            "key": key,
            "name": str(collection.get("name") or key)[:300],
            "parent_key": parent or None,
        })
    return {"library_kind": kind, "library_id": library_id, "items": items}


def save_report_paper(
    report_token: object, source: object, paper_id: object, *, card_token: object = None
) -> dict[str, Any]:
    """Save a report card into the explicitly configured Zotero collection.

    The browser only sends the report token and card identity. Paper metadata is
    reloaded from the server-side report so clients cannot substitute content
    or arbitrary URLs.
    """
    token = str(report_token or "").strip()
    source_name = str(source or "").strip().lower()
    identity = str(paper_id or "").strip()
    if not token or len(token) > 512 or len(identity) > 500 or not (identity or card_token):
        raise ModernWebUIError("报告论文信息无效，请重新打开报告后重试。")
    if card_token is not None and (
        not isinstance(card_token, str)
        or not _REPORT_CARD_TOKEN_RE.fullmatch(card_token)
        or source_name or identity
    ):
        raise ModernWebUIError("报告论文信息无效，请重新打开报告后重试。")
    flat = flat_config()
    try:
        kind, library_id, selected = validate_scope(
            flat.get("zotero_library_kind", "user"),
            flat.get("zotero_library_id", ""),
            flat.get("zotero_collection_keys", []),
        )
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    collection_key = str(flat.get("zotero_save_collection_key") or "").strip().upper()
    if not collection_key:
        raise ModernWebUIError("请先在 Zotero 设置中选择保存文件夹并保存配置。")
    if collection_key not in selected:
        raise ModernWebUIError("保存目标必须包含在已选 Zotero 文件夹中，请重新选择并保存配置。")

    try:
        path, _media_type = report_file(token)
        report_root = configured_reports_dir()
        report_source = _report_paper_source(path, report_root)
    except (ModernWebUIError, OSError) as exc:
        raise ModernWebUIError("报告已不存在，请重新打开报告后重试。") from exc
    rows = _report_paper_rows(path, report_source, report_root)
    paper = next(
        (
            row for row in rows
            if (
                row.get("card_token") == card_token if card_token
                else row.get("source") == source_name and row.get("paper_id") == identity
            )
        ),
        None,
    )
    if paper is None:
        raise ModernWebUIError("报告中找不到这篇论文，请刷新报告后重试。")
    client, _key_digest = _zotero_client()
    try:
        result = client.save_paper(kind, library_id, collection_key, paper)
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    finally:
        _close_zotero_client(client)
    pdf_attached = bool(result.get("pdf_attached"))
    pdf_message = str(result.get("pdf_message") or "")
    if pdf_attached:
        pdf_status = "attached"
    elif result.get("pdf_status") in {"unknown", "failed", "unavailable"}:
        pdf_status = result["pdf_status"]
    elif "无法确认" in pdf_message:
        pdf_status = "unknown"
    elif "上传失败" in pdf_message:
        pdf_status = "failed"
    else:
        pdf_status = "unavailable"
    return {**result, "pdf_attached": pdf_attached, "pdf_status": pdf_status}


def zotero_collections(
    kind: str | None = None, library_id: str | None = None, *, force_refresh: bool = False
) -> dict[str, Any]:
    flat = flat_config()
    if kind is None and library_id is None:
        try:
            kind, library_id, selected = validate_scope(
                flat.get("zotero_library_kind", "user"),
                flat.get("zotero_library_id", ""),
                flat.get("zotero_collection_keys", []),
            )
        except ZoteroError as exc:
            raise _zotero_error(exc) from None
    else:
        try:
            kind, library_id, _ = validate_scope(kind, library_id, [])
        except ZoteroError as exc:
            raise _zotero_error(exc) from None
        selected = flat.get("zotero_collection_keys", []) if (
            kind == flat.get("zotero_library_kind") and library_id == str(flat.get("zotero_library_id") or "")
        ) else []
    client, _key_digest = _zotero_client()
    try:
        collections = client.collections(kind, library_id, force_refresh=force_refresh)
    except ZoteroError as exc:
        raise _zotero_error(exc) from None
    finally:
        _close_zotero_client(client)
    return {"items": collections, "selected": selected}


def keyword_library(
    *,
    source: str | None = None,
    term_type: str | None = None,
    query: str = "",
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """Return a safe, paginated view of per-source keyword evidence."""
    allowed_sources = {"manual", "reference", "zotero"}
    normalized_source = str(source or "").strip().lower() or None
    if normalized_source is not None and normalized_source not in allowed_sources:
        raise ModernWebUIError("关键词库来源必须是 manual、reference 或 zotero。")
    normalized_type = str(term_type or "").strip().lower() or None
    if normalized_type is not None and normalized_type not in {"keyword", "author"}:
        raise ModernWebUIError("词条类型必须是 keyword 或 author。")
    text_query = str(query or "").strip()
    if len(text_query) > 200 or "\x00" in text_query:
        raise ModernWebUIError("关键词库搜索词长度无效。")
    try:
        bounded_page_size = max(1, min(int(page_size), 100))
        bounded_page = max(1, min(int(page), 100_001))
        bounded_offset = (bounded_page - 1) * bounded_page_size
    except (TypeError, ValueError, OverflowError) as exc:
        raise ModernWebUIError("关键词库分页参数无效。") from exc
    bounded_offset = min(bounded_offset, 10_000_000)

    current_zotero_scope: str | None = None
    if normalized_source == "zotero" or normalized_source is None:
        try:
            kind, library_id, selected = validate_scope(
                flat_config().get("zotero_library_kind", "user"),
                flat_config().get("zotero_library_id", ""),
                flat_config().get("zotero_collection_keys", []),
            )
            if selected:
                current_zotero_scope = f"{kind}:{library_id}:{','.join(sorted(selected))}"
        except ZoteroError:
            current_zotero_scope = None

    store = open_store()
    if store is None:
        empty_status = {
            name: {"items": 0, "terms": 0, "latest_updated_at": None}
            for name in ("manual", "reference", "zotero")
        }
        return {
            "items": [], "total": 0, "page": bounded_page,
            "page_size": bounded_page_size, "source": normalized_source,
            "term_type": normalized_type, "query": text_query,
            "status": empty_status[normalized_source] if normalized_source else empty_status,
        }

    clauses: list[str] = []
    params: list[Any] = []
    if normalized_source:
        clauses.append("e.source = ?")
        params.append(normalized_source)
        if normalized_source == "zotero":
            if current_zotero_scope:
                clauses.append("e.scope_key = ?")
                params.append(current_zotero_scope)
            else:
                clauses.append("1 = 0")
    else:
        if current_zotero_scope:
            clauses.append(
                "(e.source IN ('manual', 'reference') OR "
                "(e.source = 'zotero' AND e.scope_key = ?))"
            )
            params.append(current_zotero_scope)
        else:
            clauses.append("e.source IN ('manual', 'reference')")
    if normalized_type:
        clauses.append("e.term_type = ?")
        params.append(normalized_type)
    if text_query:
        clauses.append(
            "(instr(lower(e.term), lower(?)) > 0 "
            "OR instr(lower(e.item_key), lower(?)) > 0 "
            "OR instr(lower(COALESCE(json_extract(i.metadata_json, '$.title'), "
            "json_extract(i.metadata_json, '$.filename'), '')), lower(?)) > 0)"
        )
        params.extend((text_query, text_query, text_query))
    where_sql = " AND ".join(clauses)
    try:
        with store._connect() as conn:
            total = int(conn.execute(
                "SELECT COUNT(*) FROM keyword_library_entries e "
                "JOIN keyword_library_items i ON i.source = e.source "
                "AND i.scope_key = e.scope_key AND i.item_key = e.item_key "
                f"WHERE {where_sql}",
                params,
            ).fetchone()[0])
            rows = conn.execute(
                "SELECT e.source, e.scope_key, e.item_key, e.term, e.term_type, "
                "e.weight, i.observed_at, i.metadata_json "
                "FROM keyword_library_entries e JOIN keyword_library_items i "
                "ON i.source = e.source AND i.scope_key = e.scope_key "
                "AND i.item_key = e.item_key "
                f"WHERE {where_sql} "
                "ORDER BY i.updated_at DESC, e.source, e.scope_key, e.item_key, e.term_key "
                "LIMIT ? OFFSET ?",
                [*params, bounded_page_size, bounded_offset],
            ).fetchall()
        source_status = store.keyword_library_source_status()
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise ModernWebUIError("读取关键词库失败，请检查 SQLite 数据库状态。") from exc

    items = []
    for row in rows:
        try:
            metadata = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError, json.JSONDecodeError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        items.append({
            "term": str(row["term"]),
            "term_type": str(row["term_type"]),
            "weight": float(row["weight"]),
            "items": 1,
            "observed_at": str(row["observed_at"] or "") or None,
            "source": str(row["source"]),
            "scope_key": str(row["scope_key"]),
            "item_key": str(row["item_key"]),
            "item_title": str(metadata.get("title") or metadata.get("filename") or row["item_key"])[:500],
        })
    if normalized_source == "zotero" or normalized_source is None:
        try:
            with store._connect() as conn:
                scoped_status_row = conn.execute(
                    "SELECT COUNT(DISTINCT i.item_key) AS items, "
                    "COUNT(DISTINCT e.term_key || ':' || e.term_type) AS terms, "
                    "MAX(i.updated_at) AS latest_updated_at "
                    "FROM keyword_library_items i LEFT JOIN keyword_library_entries e "
                    "ON e.source = i.source AND e.scope_key = i.scope_key "
                    "AND e.item_key = i.item_key WHERE i.source = 'zotero' AND i.scope_key = ?",
                    (current_zotero_scope or "",),
                ).fetchone()
            scoped_zotero_status = {
                "items": int(scoped_status_row["items"] or 0),
                "terms": int(scoped_status_row["terms"] or 0),
                "latest_updated_at": scoped_status_row["latest_updated_at"],
            }
        except (OSError, sqlite3.Error) as exc:
            raise ModernWebUIError("读取关键词库状态失败，请检查 SQLite 数据库状态。") from exc
    else:
        scoped_zotero_status = {"items": 0, "terms": 0, "latest_updated_at": None}
    if normalized_source:
        public_status = (
            scoped_zotero_status if normalized_source == "zotero" else
            source_status.get(normalized_source, {"items": 0, "terms": 0, "latest_updated_at": None})
        )
    else:
        public_status = {**source_status, "zotero": scoped_zotero_status}
    return {
        "items": items, "total": total, "page": bounded_page,
        "page_size": bounded_page_size, "source": normalized_source,
        "term_type": normalized_type, "query": text_query,
        "status": public_status,
    }


def keyword_library_availability() -> dict[str, dict[str, Any]]:
    """Describe whether each keyword source can be used before a research run."""
    flat = flat_config()
    store = open_store()
    persisted = store.keyword_library_source_status() if store is not None else {
        name: {"items": 0, "terms": 0, "latest_updated_at": None}
        for name in ("manual", "reference", "zotero")
    }

    primary = flat.get("primary_keywords")
    primary_keywords = [
        value.strip() for value in primary
        if isinstance(value, str) and value.strip()
    ] if isinstance(primary, list) else []
    manual_status = dict(persisted["manual"])
    manual_status.update({
        "available": bool(primary_keywords),
        "configured": bool(primary_keywords),
        "enabled": _coerce_bool(flat.get("use_manual_keyword_library"), default=True),
        "reason": "" if primary_keywords else "请先配置手动关键词。",
    })

    reference_status = dict(persisted["reference"])
    reference_enabled = _coerce_bool(flat.get("enable_reference_extraction"))
    reference_pdfs = False
    raw_reference_dir = str(flat.get("reference_pdfs") or "data/reference_pdfs")
    try:
        reference_dir = _resolve_project_relative_config_path(
            raw_reference_dir, label="paths.reference_pdfs"
        )
        if reference_dir.is_dir():
            reference_pdfs = next(reference_dir.glob("*.pdf"), None) is not None
    except (OSError, TypeError, ValueError):
        reference_pdfs = False
    reference_cache = int(reference_status.get("items") or 0) > 0
    reference_available = reference_enabled and reference_pdfs
    reference_status.update({
        "available": reference_available,
        "configured": reference_enabled,
        "enabled": _coerce_bool(flat.get("use_reference_keyword_library"), default=True),
        "has_reference_pdfs": reference_pdfs,
        "has_cached_items": reference_cache,
        "reason": (
            "" if reference_available else
            "参考文献提取已关闭。" if not reference_enabled else
            "未找到参考 PDF。"
        ),
    })

    zotero_status = dict(persisted["zotero"])
    key_present = bool(str(read_env().get("ZOTERO_API_KEY") or "").strip())
    scope_configured = False
    try:
        _kind, _library_id, selected = validate_scope(
            flat.get("zotero_library_kind", "user"),
            flat.get("zotero_library_id", ""),
            flat.get("zotero_collection_keys", []),
        )
        scope_configured = bool(selected)
    except ZoteroError:
        selected = []
    zotero_configured = key_present and scope_configured
    current_scope = (
        f"{_kind}:{_library_id}:{','.join(sorted(selected))}"
        if scope_configured else ""
    )
    zotero_receipt = None
    if current_scope and store is not None:
        try:
            zotero_receipt = store.keyword_library_snapshot_status("zotero", current_scope)
        except (OSError, sqlite3.Error):
            zotero_receipt = None
    current_count = int((zotero_receipt or {}).get("items") or 0)
    current_terms = int((zotero_receipt or {}).get("terms") or 0)
    zotero_status["items"] = int(current_count or 0)
    zotero_status["terms"] = current_terms
    zotero_synced = zotero_receipt is not None
    if zotero_synced:
        zotero_status["synced_at"] = zotero_receipt.get("synced_at")
    zotero_status["synced"] = zotero_synced
    zotero_enabled = _coerce_bool(flat.get("zotero_keywords_enabled"), default=True)
    zotero_available = zotero_configured and zotero_synced and current_terms > 0 and zotero_enabled
    zotero_status.update({
        "available": zotero_available,
        "configured": zotero_configured,
        "enabled": _coerce_bool(flat.get("use_zotero_keyword_library"), default=True),
        "selected_collections": len(selected),
        "reason": (
            "" if zotero_available else
            "请先保存 Zotero API Key、文库和已选文件夹。" if not zotero_configured else
            "Zotero 关键词库尚未完成首次同步。" if not zotero_synced else
            "Zotero 关键词库已关闭。" if not zotero_enabled else
            "Zotero 关键词库已同步但无可用词条。" if current_terms <= 0 else
            "Zotero 关键词库暂不可用。"
        ),
    })
    return {"manual": manual_status, "reference": reference_status, "zotero": zotero_status}


def zotero_sync_task_status() -> dict[str, Any]:
    rows = task_records({"zotero_keyword_sync"}, limit=1)
    if not rows:
        return {
            "state": "idle", "request_id": "", "created_at": "",
            "started_at": "", "updated_at": "", "finished_at": "",
            "error_summary": "", "result_summary": "",
        }
    row = rows[0]
    state = str(row.get("state") or "unknown")
    issue = _zotero_safe_message(row.get("issue") or "")
    if state == "skipped_busy" and not issue:
        issue = "同步请求等待时检测到同类任务运行，本次未执行。"
    updated_at = str(row.get("updated_at") or "")
    progress = row.get("progress") if isinstance(row.get("progress"), dict) else {}
    result_summary = _zotero_safe_message(row.get("result_summary") or "", max_chars=300)
    return {
        "state": state,
        "request_id": str(row.get("request_id") or ""),
        "created_at": str(row.get("created_at") or ""),
        "started_at": str(row.get("started_at") or ""),
        "updated_at": updated_at,
        "finished_at": updated_at if state not in _LIVE_TASK_STATES else "",
        "error_summary": issue if state in _RETRYABLE_TASK_STATES else "",
        "result_summary": result_summary,
        "progress": {
            key: progress.get(key)
            for key in ("phase", "collections", "papers_total", "papers_reextracted", "papers_reused", "terms_total")
            if key in progress
        },
    }


def extracted_keywords() -> list[dict[str, Any]]:
    path = configured_data_dir() / "keywords" / "keywords_cache.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    keywords = raw.get("keywords") if isinstance(raw, dict) else None
    if not isinstance(keywords, dict):
        return []
    rows = []
    for name, weight in keywords.items():
        if not isinstance(name, str) or not isinstance(weight, (int, float)):
            continue
        rows.append({"keyword": name, "weight": float(weight)})
    return sorted(rows, key=lambda item: (-item["weight"], item["keyword"]))


def _read_trend_prompt_templates() -> dict[str, str]:
    """Read the small user-owned template library without failing the UI."""
    try:
        raw = json.loads(TREND_PROMPT_TEMPLATES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        name.strip(): text.strip()
        for name, text in raw.items()
        if isinstance(name, str)
        and isinstance(text, str)
        and name.strip()
        and len(name.strip()) <= 120
        and len(text.strip()) <= 8_000
    }


def list_trend_prompt_templates() -> list[dict[str, Any]]:
    """Return built-ins followed by saved templates and built-in overrides."""
    stored = _read_trend_prompt_templates()
    rows: list[dict[str, Any]] = []
    for name, default_text in BUILTIN_TREND_PROMPT_TEMPLATES.items():
        overridden = name in stored
        rows.append(
            {
                "name": name,
                "text": stored.get(name, default_text),
                "builtin": True,
                "overridden": overridden,
                "default": name == DEFAULT_TREND_PROMPT_TEMPLATE_NAME,
            }
        )
    rows.extend(
        {
            "name": name,
            "text": text,
            "builtin": False,
            "overridden": False,
            "default": False,
        }
        for name, text in sorted(stored.items(), key=lambda item: item[0].casefold())
        if name not in BUILTIN_TREND_PROMPT_TEMPLATES
    )
    return rows


def _write_trend_prompt_templates(templates: Mapping[str, str]) -> None:
    path = TREND_PROMPT_TEMPLATES_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(dict(templates), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise ModernWebUIError(f"保存趋势提示词模板失败：{exc}") from exc


_TREND_PROMPT_TEMPLATES_LOCK = Lock()


def save_trend_prompt_template(
    name: object, text: object, *, previous_name: str | None = None
) -> list[dict[str, Any]]:
    safe_name = str(name or "").strip()
    safe_text = str(text or "").strip()
    if not safe_name:
        raise ModernWebUIError("模板名称不能为空。")
    if len(safe_name) > 120 or any(char in safe_name for char in "\r\n\x00"):
        raise ModernWebUIError("模板名称长度或格式无效。")
    if not safe_text:
        raise ModernWebUIError("模板内容不能为空。")
    if len(safe_text) > 8_000 or "\x00" in safe_text:
        raise ModernWebUIError("模板内容长度或格式无效。")
    if previous_name is not None and not isinstance(previous_name, str):
        raise ModernWebUIError("模板名称长度或格式无效。")
    previous = previous_name.strip() if previous_name is not None else None
    builtins = BUILTIN_TREND_PROMPT_TEMPLATES
    with _TREND_PROMPT_TEMPLATES_LOCK:
        templates = _read_trend_prompt_templates()
        if previous and previous not in templates and previous not in builtins:
            raise ModernWebUIError("未找到该趋势提示词模板。")
        if previous is not None and previous != safe_name:
            if previous in builtins:
                raise ModernWebUIError("内置模板的名称固定。")
            if safe_name in templates or safe_name in builtins:
                raise ModernWebUIError("该模板名称已存在。")
        custom_count = sum(key not in builtins for key in templates)
        if not previous and safe_name not in templates and safe_name not in builtins and custom_count >= 50:
            raise ModernWebUIError("最多保存 50 个趋势提示词模板。")
        if previous and previous != safe_name:
            del templates[previous]
        templates[safe_name] = safe_text
        _write_trend_prompt_templates(templates)
        return list_trend_prompt_templates()


def delete_trend_prompt_template(name: object) -> list[dict[str, Any]]:
    safe_name = str(name or "").strip()
    with _TREND_PROMPT_TEMPLATES_LOCK:
        templates = _read_trend_prompt_templates()
        if safe_name not in templates:
            if safe_name in BUILTIN_TREND_PROMPT_TEMPLATES:
                raise ModernWebUIError("该内置模板尚未修改，无需恢复。")
            raise ModernWebUIError("未找到该趋势提示词模板。")
        del templates[safe_name]
        _write_trend_prompt_templates(templates)
        return list_trend_prompt_templates()


def _configured_llm_health_connections(workspace: dict[str, Any] | None) -> dict[str, tuple[str, str]]:
    # Only legacy role settings come from dotenv. The saved workspace has all
    # the metadata needed to identify its API connections without reading keys.
    legacy_env = {}
    if workspace is None:
        legacy_env = {
            key.upper(): value
            for source in (read_env(interpolate=True), os.environ)
            for key, value in source.items()
            if key.upper() in PUBLIC_ENV_FIELDS and key.upper().startswith(("CHEAP_LLM__", "SMART_LLM__"))
        }
    roles = resolve_workspace_roles(workspace, legacy_env)
    subscription = (
        subscription_public_status()
        if any(binding["auth_mode"] == "subscription" for binding in roles.values())
        else {}
    )
    active_registration = (subscription.get("active") or {}).get("client_id")
    current = {}
    for role, binding in roles.items():
        mode = binding["auth_mode"]
        provider_id = binding["provider_id"] or legacy_env.get(f"{role.upper()}_LLM__PROVIDER_ID", "")
        if mode == "subscription":
            if subscription.get("storage_error"):
                continue
            provider_id = "openai_siwc"
        elif provider_id:
            try:
                provider_secret_key(provider_id)
            except ValueError:
                provider_id = ""
        current[role] = (
            binding["model_name"],
            llm_health_connection_fingerprint(
                mode, provider_id, base_url=binding["base_url"],
                subscription_account_id=active_registration,
            ),
        )
    return current


def _diagnostic_llm_rows(
    store: DailyResearchStore, days: int | None,
) -> list[dict[str, Any]]:
    rows = store.get_llm_health_by_model(days)
    names = {}
    current = {}
    if any(row.get("connection_fingerprint") for row in rows):
        try:
            workspace = normalize_llm_workspace(flat_config().get("llm_workspace"))
            names = {provider["id"]: provider["name"] for provider in (workspace or {}).get("api_providers", [])}
            current = _configured_llm_health_connections(workspace)
        except (OSError, TypeError, ValueError):
            pass  # Keep showing saved observations if the current settings are unavailable.

    summaries = []
    for row in rows:
        fingerprint = row.get("connection_fingerprint")
        role = row.get("role")
        if not fingerprint:
            status = "unattributed"
        elif role not in current:
            status = "unverified"
        else:
            status = "current" if current[role] == (row["model"], fingerprint) else "historical"
        summary = {**row, "connection_status": status}
        if row.get("auth_mode") == "api_key" and row.get("provider_id"):
            summary["provider_name"] = names.get(row["provider_id"], row["provider_id"])
        summaries.append(summary)
    return summaries


def _diagnostic_source_rows(
    store: DailyResearchStore, days: int | None,
) -> list[dict[str, Any]]:
    try:
        source_labels = source_display_names(flat_config().get("extra_source_definitions", []))
    except (TypeError, ValueError):
        # Older installations may have hand-edited source declarations.
        source_labels = source_display_names()
    rows = [
        {
            "source": source,
            "name": source_labels.get(source, source),
            "last_status": value.get("last_status"),
            "last_event_at": value.get("last_scan_at"),
            "last_task_kind": value.get("last_task_kind"),
            "events": value.get("scans_in_window", 0),
            "succeeded": value.get("succeeded_in_window", 0),
            "success_rate": value.get("success_rate"),
            "last_new_candidates": value.get("last_new_candidates"),
            "last_error": value.get("last_error"),
            "last_error_at": value.get("last_error_at"),
        }
        for source, value in store.get_source_health_for_days(days).items()
    ]
    rows.sort(key=lambda item: str(item.get("last_event_at") or ""), reverse=True)
    return rows


def diagnostics(
    days: int | None, *, sections: Iterable[str] | None = None,
    run_limit: int | None = None, run_offset: int = 0,
) -> dict[str, Any]:
    if days is not None and days not in {3, 7, 14, 30}:
        raise ModernWebUIError("诊断时间范围无效。")
    names = ("llm", "sources", "runs")
    selected = set(names if sections is None else sections)
    if not selected or not selected.issubset(names):
        raise ModernWebUIError("诊断分区无效。")
    if (run_limit is not None and run_limit not in {5, 10, 20}) or run_offset < 0:
        raise ModernWebUIError("运行诊断分页参数无效。")
    store = open_store()
    payload: dict[str, Any] = {"available": store is not None}
    paginated = "runs" in selected and run_limit is not None
    if store is None:
        if paginated:
            payload["runs_pagination"] = {"total": 0, "offset": 0, "limit": run_limit}
        return {**payload, **{name: [] for name in names if name in selected}}
    try:
        if "llm" in selected:
            payload["llm"] = _diagnostic_llm_rows(store, days)
        if "sources" in selected:
            payload["sources"] = _diagnostic_source_rows(store, days)
        if "runs" in selected:
            if run_limit is None:
                payload["runs"] = store.get_recent_operational_runs(limit=None, days=days)
            else:
                page = store.get_operational_run_page(days=days, offset=run_offset, limit=run_limit)
                payload["runs"] = page.pop("items")
                payload["runs_pagination"] = page
        return payload
    except Exception as exc:
        raise ModernWebUIError(f"读取运行诊断失败：{exc}") from exc


def _analytics_window(
    range_key: object,
    date_from: object = None,
    date_to: object = None,
    *,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None, str, str]:
    """Resolve an analytics picker value into local-time bounds and a bucket."""

    key = str(range_key or "30d").strip().lower()
    if key == "all":
        return None, None, "month", key
    current = (now or datetime.now()).replace(microsecond=0)
    if key == "24h":
        return current - timedelta(hours=24), current, "hour", key
    if key == "today":
        return current.replace(hour=0, minute=0, second=0), current, "hour", key
    if key in {"3d", "7d", "14d", "30d"}:
        days = int(key[:-1])
        start = current.replace(hour=0, minute=0, second=0) - timedelta(days=days - 1)
        return start, current, "day", key
    if key == "1y":
        # 近一年：包含当天在内的连续 365 个自然日，仍按天聚合，由前端按月汇总成柱状图。
        start = current.replace(hour=0, minute=0, second=0) - timedelta(days=364)
        return start, current, "day", key
    if key != "custom":
        raise ModernWebUIError("用量统计时间范围无效。")
    try:
        start_date = datetime.strptime(str(date_from or ""), "%Y-%m-%d")
        end_date = datetime.strptime(str(date_to or ""), "%Y-%m-%d")
    except ValueError as exc:
        raise ModernWebUIError("自定义时间段需要有效的开始和结束日期。") from exc
    if end_date < start_date:
        raise ModernWebUIError("自定义时间段的结束日期不能早于开始日期。")
    # A date picker describes complete local dates, so an end date is
    # inclusive and the SQL range endpoint is the following midnight.
    end = end_date + timedelta(days=1)
    bucket = "hour" if end - start_date <= timedelta(days=1) else "day"
    return start_date, end, bucket, key


def analytics(
    range_key: object = "30d", date_from: object = None, date_to: object = None
) -> dict[str, Any]:
    start_at, end_at, bucket, normalized_key = _analytics_window(
        range_key, date_from, date_to
    )
    window = {
        "range": normalized_key,
        "start": start_at.isoformat() if start_at is not None else None,
        "end": end_at.isoformat() if end_at is not None else None,
        "bucket": bucket,
    }
    store = open_store()
    if store is None:
        return {
            "available": False,
            "series": [],
            "models": [],
            "summary": {
                "prompt": 0,
                "cached_prompt": 0,
                "completion": 0,
                "total": 0,
                "runs": 0,
            },
            "window": window,
            "heatmap_daily": [],
        }
    try:
        with store.read_snapshot() as conn:
            return {
                "available": True,
                "series": store.get_token_usage_series(
                    start_at=start_at, end_at=end_at, bucket=bucket, connection=conn,
                ),
                "models": store.get_token_usage_by_model_range(
                    start_at=start_at, end_at=end_at, connection=conn,
                ),
                "summary": store.get_token_usage_summary(
                    start_at=start_at, end_at=end_at, connection=conn,
                ),
                "window": window,
                # The activity heatmap covers a year independently of the selected range.
                "heatmap_daily": store.get_daily_token_totals(days=365, connection=conn),
            }
    except Exception as exc:
        raise ModernWebUIError(f"读取用量统计失败：{exc}") from exc


def _report_sort_key(path: Path, modified_at: float | None = None) -> tuple[int, int, str]:
    stem = path.stem
    match = re.search(r"(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-(\d{2})(?:_(\d+))?", stem)
    if match:
        micro = (match.group(5) or "").ljust(6, "0")
        digits = re.sub(r"\D", "", match.group(1) + match.group(2) + match.group(3) + match.group(4))
        return (1, int(digits + micro), path.name)
    if modified_at is not None:
        return (0, int(modified_at), path.name)
    try:
        return (0, int(path.stat().st_mtime), path.name)
    except OSError:
        return (0, 0, path.name)


def _report_token(path: Path, root: Path) -> str:
    # ``list_reports`` only hands us paths found below ``root``.  Avoid a
    # costly pair of filesystem resolves for every report; this list is read
    # frequently on NAS/WSL bind mounts.  The public token resolver retains
    # its strict resolved-path containment check before serving a file.
    try:
        relative = path.relative_to(root).as_posix().encode("utf-8")
    except ValueError:
        relative = path.resolve().relative_to(root.resolve()).as_posix().encode("utf-8")
    return base64.urlsafe_b64encode(relative).decode("ascii").rstrip("=")


def _resolved_report_root(root: Path) -> Path:
    """Cache the resolved report root shared by every file request.

    ``root.resolve()`` walks each path component on the filesystem.  Serving a
    report preview used to pay that cost twice per request, which is visible
    on network or bind-mounted report directories.
    """

    with _RUNTIME_CACHE_LOCK:
        cached = _REPORT_ROOT_RESOLVE_CACHE.get(root)
    if cached is not None:
        return cached
    resolved = root.resolve()
    with _RUNTIME_CACHE_LOCK:
        if len(_REPORT_ROOT_RESOLVE_CACHE) >= 16:
            _REPORT_ROOT_RESOLVE_CACHE.clear()
        return _REPORT_ROOT_RESOLVE_CACHE.setdefault(root, resolved)


def _report_path(token: str, root: Path) -> Path:
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", token):
        raise ModernWebUIError("报告标识无效。")
    try:
        raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ModernWebUIError("报告标识无效。") from None
    root = root.absolute()
    parts = tuple(raw.split("/"))
    if not all(report_archive.safe_component(part) for part in parts):
        raise ModernWebUIError("报告路径无效。")
    candidate = root.joinpath(*parts)
    if candidate.suffix.lower() == ".html" and _report_artifact(root, parts) is not None:
        return candidate
    raise ModernWebUIError("报告文件不存在。")


def _report_artifact(root: Path, parts: tuple[str, ...]) -> report_archive.Artifact | None:
    try:
        with report_archive.directory_fd(None, (*root.parts[1:], *parts[:-1])) as fd:
            return report_archive.artifact_at(fd, parts)
    except OSError:
        return None


_REPORT_TIMESTAMP_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:_\d+)?)"
)
_HISTORY_TOKEN_SUMMARY_RE = re.compile(
    r"(?:"
    r"(?:\*\*\s*)?(?:总计|total)(?:\s*\*\*)?\s*[:：]"
    r"|Token\s*(?:消耗(?:统计)?|usage(?:\s+statistics)?)\s*[:：]"
    r")\s*(?P<total>[\d,，\s]+)\s*tokens?\s*[（(]\s*"
    r"(?:输入|input)\s*(?P<prompt>[\d,，\s]+)\s*/\s*"
    r"(?:输出|output)\s*(?P<completion>[\d,，\s]+)\s*[）)]",
    re.IGNORECASE,
)
_HISTORY_TOKEN_SUMMARY_WITH_CACHE_RE = re.compile(
    r"(?:"
    r"(?:\*\*\s*)?(?:总计|total)(?:\s*\*\*)?\s*[:：]"
    r"|Token\s*(?:消耗(?:统计)?|usage(?:\s+statistics)?)\s*[:：]"
    r")\s*(?P<total>[\d,，\s]+)\s*tokens?\s*[（(]\s*"
    r"(?:普通|常规|正常|非缓存)?\s*(?:输入|input)\s*"
    r"(?P<prompt>[\d,，\s]+)\s*/\s*"
    r"(?:缓存输入|cached\s+input)\s*(?P<cached>[\d,，\s]+)\s*/\s*"
    r"(?:输出|output)\s*(?P<completion>[\d,，\s]+)\s*[）)]",
    re.IGNORECASE,
)
_HISTORY_TOKEN_USAGE_MARKER_RE = re.compile(
    r"(?:"
    r"(?:\*\*\s*)?(?:总计|total)(?:\s*\*\*)?\s*[:：].{0,64}?\btokens?\b"
    r"|Token\s*(?:消耗(?:统计)?|usage(?:\s+statistics)?)\s*[:：]"
    r"|class\s*=\s*['\"][^'\"]*\bnr-token-card\b"
    r")",
    re.IGNORECASE,
)
_HISTORY_TOKEN_GENERATED_AT_RE = re.compile(
    r"(?:生成(?:时间)?|generated(?:\s+(?:at|on))?|data-generated\s*=\s*['\"])\s*(?:[:：|]\s*)?"
    r"(\d{4}-\d{2}-\d{2})[ _](\d{2})[:-](\d{2})[:-](\d{2})(?:_(\d{1,6}))?",
    re.IGNORECASE,
)
_HISTORY_TOKEN_V2_CARD_OPEN_RE = re.compile(
    r"<div\b[^>]*class=[\"'][^\"']*\bnr-token-card\b[^\"']*[\"'][^>]*>",
    re.IGNORECASE,
)
_HISTORY_TOKEN_V2_MODEL_ROW_RE = re.compile(
    r"<tr\b[^>]*>\s*<td\b[^>]*>(.*?)</td>\s*<td\b[^>]*>(.*?)</td>\s*"
    r"<td\b[^>]*>(.*?)</td>\s*<td\b[^>]*>(.*?)</td>\s*<td\b[^>]*>(.*?)</td>\s*</tr>",
    re.IGNORECASE | re.DOTALL,
)
_HISTORY_TOKEN_REPORT_TAIL_BYTES = 262_144


def _read_report_tail(path: Path, *, limit: int = _HISTORY_TOKEN_REPORT_TAIL_BYTES) -> str:
    """Read the report footer without loading a large archive into memory."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max(1, limit)))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _token_number(value: object) -> int | None:
    text = re.sub(r"[\s,，]", "", str(value or ""))
    if not text or not text.isdigit():
        return None
    return int(text)


def _historical_token_models(markdown: str) -> dict[str, dict[str, int]]:
    """Parse old and cache-aware per-model Markdown usage tables."""
    lines = markdown.splitlines()
    header_index: int | None = None
    has_cached_input = False
    for index, line in enumerate(lines):
        cells = [cell.strip().casefold() for cell in line.strip().strip("|").split("|")]
        if not cells or cells[0] not in {"模型", "model"}:
            continue
        if len(cells) == 4 and cells[-1] in {"合计", "total"}:
            header_index = index
            break
        if len(cells) == 5 and cells[-1] in {"合计", "total"}:
            cache_header = cells[2].replace(" ", "")
            if cache_header in {"缓存输入", "cachedinput"}:
                header_index = index
                has_cached_input = True
                break
    if header_index is None:
        return {}

    rows: dict[str, dict[str, int]] = {}
    for line in lines[header_index + 1 :]:
        stripped = line.strip()
        if not stripped:
            break
        if not stripped.startswith("|"):
            break
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        expected_cells = 5 if has_cached_input else 4
        if len(cells) != expected_cells:
            continue
        # The Markdown divider is intentionally not a model row.
        if all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells):
            continue
        prompt = _token_number(cells[1])
        cached_prompt = _token_number(cells[2]) if has_cached_input else 0
        completion = _token_number(cells[3] if has_cached_input else cells[2])
        total = _token_number(cells[4] if has_cached_input else cells[3])
        model = cells[0].replace("\\|", "|").strip(" `")
        if (
            not model
            or prompt is None
            or cached_prompt is None
            or completion is None
            or total is None
        ):
            continue
        if total != prompt + cached_prompt + completion:
            continue
        values = rows.setdefault(
            model, {"prompt": 0, "cached_prompt": 0, "completion": 0}
        )
        values["prompt"] += prompt
        values["cached_prompt"] += cached_prompt
        values["completion"] += completion
    return rows


def _parse_historical_token_usage_v2_html(text: str) -> dict[str, Any] | None:
    """Parse structured token usage from a V2 HTML report's `.nr-token-card`."""
    open_match = _HISTORY_TOKEN_V2_CARD_OPEN_RE.search(text)
    if open_match is None:
        return None
    tag = open_match.group(0)

    def _attr_int(name: str) -> int | None:
        match = re.search(rf'\b{name}=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        return _token_number(match.group(1)) if match else None

    total = _attr_int("data-total")
    prompt = _attr_int("data-prompt")
    cached_prompt = _attr_int("data-cached")
    completion = _attr_int("data-completion")
    if cached_prompt is None:
        cached_prompt = 0
    if (
        total is None
        or prompt is None
        or completion is None
        or total != prompt + cached_prompt + completion
    ):
        return None

    by_model: dict[str, dict[str, int]] = {}
    tail_after_card = text[open_match.end() :]
    table_match = re.search(
        r'<div\b[^>]*class=["\'][^"\']*\bnr-token-model-wrap\b[^"\']*["\'][^>]*>(.*?)</table>',
        tail_after_card,
        re.IGNORECASE | re.DOTALL,
    )
    if table_match:
        tbody_match = re.search(
            r"<tbody\b[^>]*>(.*?)</tbody>",
            table_match.group(1),
            re.IGNORECASE | re.DOTALL,
        )
        tbody = tbody_match.group(1) if tbody_match else table_match.group(1)
        for row_match in _HISTORY_TOKEN_V2_MODEL_ROW_RE.finditer(tbody):
            model = unescape(re.sub(r"<[^>]+>", "", row_match.group(1))).strip()
            row_prompt = _token_number(re.sub(r"<[^>]+>", "", row_match.group(2)))
            row_cached = _token_number(re.sub(r"<[^>]+>", "", row_match.group(3)))
            row_completion = _token_number(re.sub(r"<[^>]+>", "", row_match.group(4)))
            row_total = _token_number(re.sub(r"<[^>]+>", "", row_match.group(5)))
            if (
                not model
                or row_prompt is None
                or row_cached is None
                or row_completion is None
                or row_total is None
                or row_total != row_prompt + row_cached + row_completion
            ):
                continue
            values = by_model.setdefault(
                model, {"prompt": 0, "cached_prompt": 0, "completion": 0}
            )
            values["prompt"] += row_prompt
            values["cached_prompt"] += row_cached
            values["completion"] += row_completion

    if by_model:
        model_prompt = sum(values["prompt"] for values in by_model.values())
        model_cached = sum(values.get("cached_prompt", 0) for values in by_model.values())
        model_completion = sum(values["completion"] for values in by_model.values())
        if (
            model_prompt != prompt
            or model_cached != cached_prompt
            or model_completion != completion
        ):
            by_model = {}
    if not by_model:
        by_model = {
            "historical_report": {
                "prompt": prompt,
                "cached_prompt": cached_prompt,
                "completion": completion,
            }
        }
    return {
        "prompt": prompt,
        "cached_prompt": cached_prompt,
        "completion": completion,
        "total": total,
        "by_model": by_model,
    }


def _parse_historical_token_usage(path: Path, text: str) -> dict[str, Any] | None:
    """Extract one report's aggregate and, when available, per-model tokens."""
    if not text:
        return None
    is_html = path.suffix.lower() == ".html"
    if is_html:
        v2_usage = _parse_historical_token_usage_v2_html(text)
        if v2_usage is not None:
            return v2_usage
    plain = unescape(re.sub(r"<[^>]+>", " ", text)) if is_html else text
    summary = _HISTORY_TOKEN_SUMMARY_WITH_CACHE_RE.search(plain)
    has_cached_input = summary is not None
    if summary is None:
        summary = _HISTORY_TOKEN_SUMMARY_RE.search(plain)
    if summary is None:
        return None
    total = _token_number(summary.group("total"))
    prompt = _token_number(summary.group("prompt"))
    cached_prompt = _token_number(summary.group("cached")) if has_cached_input else 0
    completion = _token_number(summary.group("completion"))
    if (
        total is None
        or prompt is None
        or cached_prompt is None
        or completion is None
        or total != prompt + cached_prompt + completion
    ):
        return None

    by_model = _historical_token_models(text) if path.suffix.lower() == ".md" else {}
    if by_model:
        model_prompt = sum(values["prompt"] for values in by_model.values())
        model_cached_prompt = sum(
            values.get("cached_prompt", 0) for values in by_model.values()
        )
        model_completion = sum(values["completion"] for values in by_model.values())
        if (
            model_prompt != prompt
            or model_cached_prompt != cached_prompt
            or model_completion != completion
        ):
            by_model = {}
    if not by_model:
        # Old HTML reports contain the aggregate only. Older reports without
        # a cache bucket retain all input as ordinary input; cache-aware
        # reports preserve the explicitly recorded split.
        by_model = {
            "historical_report": {
                "prompt": prompt,
                "cached_prompt": cached_prompt,
                "completion": completion,
            }
        }
    return {
        "prompt": prompt,
        "cached_prompt": cached_prompt,
        "completion": completion,
        "total": total,
        "by_model": by_model,
    }


def _historical_token_report_kind(path: Path, root: Path) -> str:
    relative = path.relative_to(root)
    parts = relative.parts
    if parts and parts[0] == "trend_research":
        return "trend_research"
    if len(parts) >= 2 and parts[:2] == ("other_reports", "supplement"):
        return "supplement_run"
    if parts and parts[0] == "daily_research" and _legacy_supplement_content(path):
        return "supplement_run"
    if parts and parts[0] == "daily_research":
        return "daily_research"
    return "historical_report"


def _historical_token_group_key(path: Path, root: Path, mode: str) -> str:
    """Group HTML/Markdown and cross-source copies of one report batch."""
    stamp = _REPORT_TIMESTAMP_RE.search(path.stem)
    if stamp and mode in {"daily_research", "supplement_run"}:
        return f"{mode}:{stamp.group(1)}".casefold()
    relative = path.relative_to(root)
    parts = ["{format}" if part in {"html", "markdown"} else part for part in relative.parts]
    normalized = Path(*parts).with_suffix("").as_posix()
    return f"{mode}:{normalized}".casefold()


def _historical_token_recorded_at(path: Path, text: str) -> datetime | None:
    """Prefer a batch timestamp, then the report footer, then file mtime."""
    stamp = _REPORT_TIMESTAMP_RE.search(path.stem)
    if stamp:
        value = stamp.group(1)
        try:
            return datetime.strptime(
                value,
                "%Y-%m-%d_%H-%M-%S_%f" if "_" in value[11:] else "%Y-%m-%d_%H-%M-%S",
            )
        except ValueError:
            pass
    generated = _HISTORY_TOKEN_GENERATED_AT_RE.search(text)
    if generated:
        value = "_".join(part for part in generated.groups() if part)
        try:
            return datetime.strptime(
                value,
                "%Y-%m-%d_%H_%M_%S_%f" if len(generated.groups()[-1] or "") else "%Y-%m-%d_%H_%M_%S",
            )
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).replace(microsecond=0)
    except OSError:
        return None


def _historical_token_run_id(group_key: str) -> str:
    digest = hashlib.sha256(group_key.encode("utf-8")).hexdigest()[:24]
    return f"historical_report_{digest}"


def import_historical_report_token_usage() -> dict[str, int | bool]:
    """Import token usage from archived reports without double counting runs."""
    settings = flat_config()
    root = configured_reports_dir(settings)
    if not root.is_dir():
        return {
            "ok": True,
            "reports": 0,
            "imported": 0,
            "updated": 0,
            "unchanged": 0,
            "already_recorded": 0,
            "conflicted": 0,
            "unreadable": 0,
        }

    data_dir = configured_data_dir(settings)
    database = configured_db_path(settings)
    groups: dict[str, dict[str, Any]] = {}
    observed: dict[Path, tuple[int, int, int, int]] = {}
    unreadable = 0

    def stamp(path: Path) -> tuple[int, int, int, int]:
        value = path.stat()
        return value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns

    try:
        for path in root.rglob("*"):
            if path.suffix.lower() not in {".md", ".html"} or not path.is_file():
                continue
            signature = stamp(path)
            text = _read_report_tail(path)
            if not text:
                continue
            parsed = _parse_historical_token_usage(path, text)
            if parsed is None:
                if _HISTORY_TOKEN_USAGE_MARKER_RE.search(text):
                    unreadable += 1
                continue
            mode = _historical_token_report_kind(path, root)
            group_key = _historical_token_group_key(path, root, mode)
            group = groups.setdefault(group_key, {"mode": mode, "items": [], "references": []})
            group["items"].append((path, parsed, _historical_token_recorded_at(path, text)))
            group["references"].append(path.relative_to(root).as_posix())
            observed[path] = signature
    except OSError as exc:
        raise ModernWebUIError(f"读取历史报告失败：{exc}") from exc

    try:
        with database_restore_activity_gate(
            exclusive=True, nonblocking=True, data_dir=data_dir
        ), settings_write_lock(DEFAULT_CONFIG_PATH):
            current_settings = flat_config()
            try:
                archive_changed = (
                    configured_reports_dir(current_settings) != root
                    or configured_data_dir(current_settings) != data_dir
                    or configured_db_path(current_settings) != database
                    or any(stamp(path) != previous for path, previous in observed.items())
                )
            except OSError:
                archive_changed = True
            if archive_changed:
                raise ModernWebUIError("历史报告或存储位置在导入期间发生变化，请重试。")
            store = open_store(settings, create=True, activity_locked=True)
            if store is None:
                raise ModernWebUIError("SQLite 数据库尚不可用。")
            references = [
                reference
                for group in groups.values()
                for reference in group["references"]
            ]
            tracked_references = store.token_usage_report_references(references)
            result: dict[str, int | bool] = {
                "ok": True,
                "reports": len(groups),
                "imported": 0,
                "updated": 0,
                "unchanged": 0,
                "already_recorded": 0,
                "conflicted": 0,
                "unreadable": unreadable,
            }
            for group_key, group in groups.items():
                items = sorted(
                    group["items"],
                    key=lambda item: (item[0].suffix.lower() != ".md", item[0].as_posix()),
                )
                summaries = {
                    (
                        item[1]["prompt"],
                        item[1].get("cached_prompt", 0),
                        item[1]["completion"],
                        item[1]["total"],
                    )
                    for item in items
                }
                if len(summaries) != 1:
                    result["conflicted"] = int(result["conflicted"]) + 1
                    continue
                normalized_references = {
                    DailyResearchStore.normalize_report_reference(reference).casefold()
                    for reference in group["references"]
                }
                if normalized_references.intersection(tracked_references):
                    result["already_recorded"] = int(result["already_recorded"]) + 1
                    continue
                _, usage, recorded_at = items[0]
                if recorded_at is None:
                    result["unreadable"] = int(result["unreadable"]) + 1
                    continue
                # Trend reports do not have daily_runs report-path entries.
                # Their runtime ledger uses this timestamp-based synthetic ID.
                if group["mode"] == "trend_research":
                    native_run_id = f"trend_{recorded_at.strftime('%Y%m%d_%H%M%S')}"
                    if store.has_token_usage_for_run(native_run_id):
                        result["already_recorded"] = int(result["already_recorded"]) + 1
                        continue
                outcome = store.upsert_historical_token_usage(
                    _historical_token_run_id(group_key),
                    usage["by_model"],
                    mode=str(group["mode"]),
                    recorded_at=recorded_at,
                )
                result[outcome] = int(result[outcome]) + 1
            return result
    except DatabaseRestoreBusyError as exc:
        raise ModernWebUIError(
            "有运行中的任务正在使用数据库，请等待任务完成后再导入历史报告用量。"
        ) from exc


def _source_from_artifact_relative(relative: PurePath) -> str:
    """Derive the source key from a path already relative to an artifact root.

    ``_report_source`` resolves both the file and each candidate root, which
    costs several filesystem calls per report during a directory rebuild.
    Directory listings already know the relative path, so reuse the exact same
    nested-or-filename rule without touching the filesystem.
    """

    if len(relative.parts) > 1:
        return _safe_report_source(relative.parts[0])
    match = re.match(r"(.+?)_Report_", Path(relative).stem, re.IGNORECASE)
    return _safe_report_source(match.group(1) if match else "arxiv")


def _report_file_revision(stat: os.stat_result) -> _ReportFileRevision:
    return report_archive.file_revision(stat)


def _legacy_supplement_content(
    path: Path, *, file_stat: os.stat_result | None = None, root_fd: int | None = None,
    artifact: report_archive.Artifact | None = None,
) -> bool | None:
    """Inspect a legacy title. A read failure leaves the result unknown."""
    try:
        revision = _report_file_revision(file_stat if file_stat is not None else path.stat())
    except OSError:
        return None
    with _RUNTIME_CACHE_LOCK:
        cached = _LEGACY_SUPPLEMENT_CACHE.get(path)
    if cached is not None and cached[0] == revision:
        return cached[1]
    if artifact is None:
        verdict = read_legacy_supplement(path)
    else:
        try:
            with report_archive.open_artifact(root_fd, artifact.parts, artifact.stamp) as stream:
                verdict = legacy_supplement_marked(stream.read(131_072), html=True)
        except OSError:
            return None
    if verdict is None:
        return None
    with _RUNTIME_CACHE_LOCK:
        _LEGACY_SUPPLEMENT_CACHE[path] = (revision, verdict)
        if len(_LEGACY_SUPPLEMENT_CACHE) > _LEGACY_SUPPLEMENT_CACHE_LIMIT:
            _LEGACY_SUPPLEMENT_CACHE.pop(next(iter(_LEGACY_SUPPLEMENT_CACHE)))
    return verdict


def migrate_supplement_reports() -> dict[str, int | bool]:
    """Compatibility API for moving legacy supplements during an idle period."""
    settings = flat_config()
    try:
        with database_restore_activity_gate(
            exclusive=True, nonblocking=True, data_dir=configured_data_dir(settings)
        ):
            return relocate_supplement_reports(
                configured_reports_dir(settings), open_store(settings, activity_locked=True),
                is_marked=_legacy_supplement_content,
            )
    except DatabaseRestoreBusyError as exc:
        raise ModernWebUIError("有运行中的任务正在使用数据库，请等待任务完成后再迁移补充报告。") from exc
    except SupplementReportMigrationError as exc:
        raise ModernWebUIError(str(exc)) from exc


def _report_archive_entry(
    root: Path,
    root_fd: int,
    artifact: report_archive.Artifact,
    sidecar: report_archive.Artifact | None,
    relative: PurePath,
    report_type: str,
    show_non_arxiv: bool,
    labels: Mapping[str, str],
    supplement_references: set[str],
    cached: _ReportArchiveEntry | None,
) -> _ReportArchiveEntry | None:
    if report_type in {"daily", "supplement"}:
        source = _source_from_artifact_relative(relative)
        if not show_non_arxiv and source != "arxiv":
            return None
    elif report_type == "trend":
        source = relative.parts[0] if len(relative.parts) > 1 else "trend"
    else:
        source = "keyword_trend"

    path = root.joinpath(*artifact.parts)
    recorded_as_supplement = (
        report_type == "daily" and "/".join(artifact.parts).casefold() in supplement_references
    )
    revision = (artifact.stamp, sidecar.stamp if sidecar else None, recorded_as_supplement)
    if cached is not None and cached.revision == revision:
        return cached

    metadata_complete = True
    if report_type == "daily":
        supplement = recorded_as_supplement or _legacy_supplement_content(
            path, file_stat=artifact.observed, root_fd=root_fd, artifact=artifact,
        )
        metadata_complete = supplement is not None
        if supplement:
            report_type = "supplement"
    row = _report_row(
        path, root, report_type, source, labels=labels, file_stat=artifact.observed,
    )
    if sidecar:
        try:
            with report_archive.open_artifact(root_fd, sidecar.parts, sidecar.stamp) as stream:
                content = stream.read()
        except OSError:
            # Retry transient reads. A successful read with malformed content
            # is definitive for this sidecar revision and can be cached.
            metadata_complete = False
        else:
            row["metadata"] = _trend_report_metadata(content)
    return _ReportArchiveEntry(revision if metadata_complete else None, row.pop("sort_key"), row)


def _known_supplement_references() -> set[str]:
    try:
        store = open_store()
        if store is None:
            return set()
        return {
            DailyResearchStore.normalize_report_reference(value).casefold()
            for value in store.supplement_report_paths()
        }
    except (DatabaseUnavailableError, sqlite3.Error, OSError, ValueError):
        logger.warning("无法读取补充报告 SQLite 路径；将使用报告标题识别旧文件")
        return set()


def _report_directory(show_non_arxiv: bool, *, refresh: bool) -> _ReportDirectory:
    root = configured_reports_dir(follow_symlinks=False).absolute()
    labels = _report_source_labels()
    supplement_references = _known_supplement_references()
    cache = _report_directory_cache(root, show_non_arxiv)
    alternate = _report_directory_cache(root, not show_non_arxiv)
    with cache.lock:
        cached = cache.current
        reusable = cached or alternate.current
        previous = reusable.artifacts if reusable and reusable.labels == labels else {}
        artifacts = {}
        inventory = None
        try:
            with report_archive.directory_fd(None, root.parts[1:]) as fd:
                inventory = report_archive.index_for(root).inventory(
                    fd, report_archive.WEB_LAYOUT, refresh=refresh,
                    include_source=lambda name: show_non_arxiv or _safe_report_source(name) == "arxiv",
                )
                if (
                    cached and inventory.same_files(cached.inventory) and cached.labels == labels
                    and cached.supplement_references == supplement_references
                    and cached.metadata_complete
                ):
                    return cached
                sidecars = {
                    artifact.parts: artifact
                    for artifact in inventory.artifacts(("trend_research", "markdown"))
                }
                for kind, base in report_archive.HTML_ROOTS:
                    for artifact in inventory.artifacts(base):
                        path = root.joinpath(*artifact.parts)
                        relative = PurePath(*artifact.parts[len(base):])
                        sidecar = sidecars.get(
                            (*base[:-1], "markdown", *relative.parts[:-1],
                             f"{relative.stem}_metadata.json")
                        ) if kind == "trend" else None
                        entry = _report_archive_entry(
                            root, fd, artifact, sidecar, relative, kind, show_non_arxiv, labels,
                            supplement_references, previous.get(path),
                        )
                        if entry is not None:
                            artifacts[path] = entry
        except FileNotFoundError:
            pass
        except (OSError, report_archive.ArchiveTooLarge) as exc:
            raise ModernWebUIError("报告归档暂时无法读取。") from exc

        grouped = {"daily": [], "trend": [], "other": []}
        for artifact in artifacts.values():
            report_type = artifact.row["type"]
            category = report_type if report_type in {"daily", "trend"} else "other"
            grouped[category].append(artifact)
        categories = {}
        source_groups = {category: {} for category in grouped}
        group_positions: dict[str, list[_ReportPosition]] = {}
        report_locations: dict[str, tuple[str, str, int]] = {}
        for category, entries in grouped.items():
            entries.sort(key=lambda entry: entry.position, reverse=True)
            rows = categories[category] = [entry.row for entry in entries]
            _disambiguate_report_labels(rows)
            for index, row in enumerate(rows):
                group = report_group_key(row)
                indices = source_groups[category].setdefault(group, [])
                report_locations[row["id"]] = (category, group, len(indices))
                indices.append(index)
                group_positions.setdefault(group, []).append(entries[index].position)
        for positions in group_positions.values():
            positions.reverse()
        current = _ReportDirectory(
            inventory, labels, supplement_references, artifacts, categories, source_groups,
            group_positions, report_locations, all(artifact.revision is not None for artifact in artifacts.values()),
        )
        cache.current = current
        return current


def list_reports(
    show_non_arxiv: bool = False, *, refresh: bool = False
) -> dict[str, list[dict[str, Any]]]:
    directory = _report_directory(bool(show_non_arxiv), refresh=refresh)
    return {category: list(rows) for category, rows in directory.categories.items()}


def _encode_report_cursor(group: str, show_non_arxiv: bool, position: _ReportPosition) -> str:
    data = json.dumps([group, show_non_arxiv, position], separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _decode_report_cursor(cursor: str, group: str, show_non_arxiv: bool) -> _ReportPosition:
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,8192}", cursor):
            raise ValueError
        source, non_arxiv, position = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        basis, timestamp, name, report_id = position
        if (
            source == group and non_arxiv is show_non_arxiv
            and type(basis) is int and basis in {0, 1} and type(timestamp) is int
            and isinstance(name, str) and isinstance(report_id, str)
        ):
            return basis, timestamp, name, report_id
    except (ValueError, TypeError, RecursionError):
        pass
    raise ModernWebUIError("报告分页参数无效。")


def _report_selection(directory: _ReportDirectory, selected: str) -> dict[str, Any] | None:
    location = directory.report_locations.get(selected)
    if location is None:
        return None
    category, group, index = location
    rows = directory.categories[category]
    indices = directory.source_groups[category][group]
    return {
        "item": rows[indices[index]],
        "previous": rows[indices[index + 1]] if index + 1 < len(indices) else None,
        "next": rows[indices[index - 1]] if index else None,
    }


def report_directory_selection(show_non_arxiv: bool, selected: str) -> dict[str, Any] | None:
    return _report_selection(_report_directory(show_non_arxiv, refresh=False), selected)


def report_directory_page(
    show_non_arxiv: bool = False,
    *,
    group_limit: int | None = None,
    group: str = "",
    offset: int = 0,
    cursor: str = "",
    limit: int = 100,
    refresh: bool = False,
    selected: str = "",
) -> dict[str, Any]:
    """Return a bounded first page or append one source group on demand."""
    directory = _report_directory(bool(show_non_arxiv), refresh=refresh)
    if group:
        start = max(0, offset)
        position = _decode_report_cursor(cursor, group, show_non_arxiv) if cursor else None
        page_size = min(500, max(1, limit))
        for category, sources in directory.source_groups.items():
            if group in sources:
                indices = sources[group]
                rows = directory.categories[category]
                positions = directory.group_positions[group]
                if position is not None:
                    start = len(positions) - bisect_left(positions, position)
                stop = min(len(indices), start + page_size)
                items = [rows[index] for index in indices[start:stop]]
                next_cursor = _encode_report_cursor(group, show_non_arxiv, positions[-stop]) if stop < len(indices) else None
                return {"items": items, "total": len(indices), "offset": start, "next_cursor": next_cursor}
        return {"items": [], "total": 0, "offset": start, "next_cursor": None}
    if cursor:
        raise ModernWebUIError("报告分页参数无效。")

    counts = {category: len(rows) for category, rows in directory.categories.items()}
    group_totals = {
        key: len(rows) for sources in directory.source_groups.values() for key, rows in sources.items()
    }
    if group_limit is None:
        config = flat_config()
        # One row per group keeps the selector and latest preview available.
        group_limit = (
            config.get("report_preload_count", 50)
            if config.get("report_preload_enabled", True)
            else 1
        )
    bounded = min(500, max(1, group_limit))
    cursors = {
        group: _encode_report_cursor(group, show_non_arxiv, positions[-bounded])
        for group, positions in directory.group_positions.items() if len(positions) > bounded
    }
    page: dict[str, Any] = {"category_totals": counts, "group_totals": group_totals, "group_cursors": cursors}
    if selected:
        page["selection"] = _report_selection(directory, selected)
    for category, rows in directory.categories.items():
        indices = sorted(
            index for group_indices in directory.source_groups[category].values()
            for index in group_indices[:bounded]
        )
        page[category] = [rows[index] for index in indices]
    return page


def report_group_key(row: Mapping[str, Any]) -> str:
    return f"{row.get('type', 'unknown')}:{row.get('source', 'unknown')}"


def _report_row(
    path: Path,
    root: Path,
    report_type: str,
    source: str,
    *,
    labels: Mapping[str, str] | None = None,
    file_stat: os.stat_result | None = None,
) -> dict[str, Any]:
    try:
        if file_stat is None:
            file_stat = path.stat()
        mtime = datetime.fromtimestamp(file_stat.st_mtime).isoformat(timespec="seconds")
        size = file_stat.st_size
        modified_at = file_stat.st_mtime
    except OSError:
        mtime, size, modified_at = "", 0, None
    date_match = re.search(r"\d{4}-\d{2}-\d{2}", path.stem)
    source_key = str(source or "unknown").strip().lower() or "unknown"
    labels = _report_source_labels() if labels is None else labels
    return {
        "id": _report_token(path, root),
        "name": path.name,
        "label": _report_label(path, report_type),
        "source": source_key,
        "source_label": labels.get(source_key, source),
        "type": report_type,
        "date": date_match.group(0) if date_match else "",
        "modified_at": mtime,
        "size_bytes": size,
        "metadata": None,
        "sort_key": _report_sort_key(path, modified_at),
    }


def _report_source_labels() -> dict[str, str]:
    """Use the same configured source names as Streamlit's report browser."""
    try:
        definitions = flat_config().get("extra_source_definitions", [])
        return source_display_names(definitions)
    except (TypeError, ValueError):
        return source_display_names()


def _report_label(path: Path, report_type: str) -> str:
    """Format report labels exactly like the Streamlit select boxes."""
    stem = path.stem
    if report_type == "daily":
        match = re.search(
            r"(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})(?:_\d+)?$", stem
        )
        if match:
            return f"{match.group(1)}  {match.group(2).replace('-', ':')}"
    elif report_type == "trend":
        match = re.fullmatch(
            r"(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})"
            r"(?:_[a-f0-9]{16}_[a-f0-9]{32}_(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})_\d{6})?",
            stem,
        )
        if match:
            label = f"{match.group(1)} → {match.group(2)}"
            if match.group(3):
                label += f" · {match.group(3)} {match.group(4).replace('-', ':')}"
            return label
    elif report_type == "keyword_trend":
        match = re.search(r"(\d{4}-\d{2}-\d{2})$", stem)
        if match:
            return match.group(1)
    elif report_type == "supplement":
        match = re.search(
            r"(\d{4}-\d{2}-\d{2})_(\d{2}-\d{2}-\d{2})(?:_(\d+))?$", stem
        )
        if match:
            return f"{match.group(1)}  {match.group(2).replace('-', ':')}"
    return stem


def _disambiguate_report_labels(rows: list[dict[str, Any]]) -> None:
    """Keep same-source select-box labels unique without exposing noise.

    Daily report filenames keep a microsecond suffix so supplement and normal
    runs never overwrite each other.  The friendly label hides it until two
    reports would otherwise become indistinguishable, exactly as the
    Streamlit browser does.
    """
    counts: dict[tuple[str, str, str], int] = {}
    for row in rows:
        key = (str(row.get("type") or ""), str(row.get("source") or ""), str(row.get("label") or ""))
        counts[key] = counts.get(key, 0) + 1

    used: set[tuple[str, str, str]] = set()
    for index, row in enumerate(rows):
        label = str(row.get("label") or "")
        key = (str(row.get("type") or ""), str(row.get("source") or ""), label)
        if counts.get(key, 0) <= 1:
            used.add(key)
            continue
        micro = re.search(r"_(\d+)$", str(row.get("name") or "").rsplit(".", 1)[0])
        suffix = f".{micro.group(1)}" if micro else " · duplicate"
        candidate = f"{label}{suffix}"
        duplicate_number = 2
        while (key[0], key[1], candidate) in used:
            candidate = f"{label}{suffix} · {duplicate_number}"
            duplicate_number += 1
        rows[index] = {**row, "label": candidate}
        used.add((key[0], key[1], candidate))


def _trend_report_metadata(content: bytes) -> dict[str, Any] | None:
    """Load the optional trend metadata shown by the report directory."""
    try:
        value = json.loads(content)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    return {
        key: value[key]
        for key in ("keyword", "date_from", "date_to", "total_papers")
        if key in value and isinstance(value[key], (str, int, float))
    }


def _daily_report_source(path: Path, root: Path) -> str:
    """Backward-compatible name for the shared daily/supplement resolver."""
    return _report_source(path, root)


def report_file(token: str) -> tuple[Path, str]:
    root = configured_reports_dir(follow_symlinks=False)
    path = _report_path(token, root)
    return path, mimetypes.guess_type(path.name)[0] or "text/html"


def report_detail(token: str) -> dict[str, Any]:
    root = configured_reports_dir(follow_symlinks=False).absolute()
    path = _report_path(token, root)
    parts = path.relative_to(root).parts
    for kind, base in report_archive.HTML_ROOTS:
        if parts[:len(base)] == base:
            break
    else:
        raise ModernWebUIError("报告文件不存在。")

    try:
        with report_archive.directory_fd(None, root.parts[1:]) as fd:
            with report_archive.directory_fd(fd, parts[:-1]) as folder:
                artifact = report_archive.artifact_at(folder, parts)
            if artifact is None:
                raise ModernWebUIError("报告文件不存在。")
            relative = PurePath(*parts[len(base):])
            sidecar = None
            if kind == "trend":
                metadata = (*base[:-1], "markdown", *relative.parts[:-1], f"{relative.stem}_metadata.json")
                sidecar = _report_artifact(root, metadata)
            entry = _report_archive_entry(
                root, fd, artifact, sidecar, relative, kind, True,
                _report_source_labels(), _known_supplement_references(), None,
            )
    except OSError as exc:
        raise ModernWebUIError("报告文件暂时无法读取。") from exc
    return entry.row


def _report_paper_source(path: Path, root: Path) -> str:
    if path.is_relative_to(_resolved_report_root(root) / "trend_research" / "html"):
        return "arxiv"
    return _report_source(path, root)


def report_papers(token: str) -> list[dict[str, Any]]:
    """Expose preview paper actions with the current preference state."""
    path, _ = report_file(token)
    root = configured_reports_dir()
    rows = _report_paper_rows(path, _report_paper_source(path, root), root)
    identified = [row for row in rows if row.get("paper_id")]
    # The first explicit mark can create the preference ledger. Preview card
    # identities and Zotero actions are also available while the ledger is offline.
    try:
        store = open_store() if identified else None
        preferences = store.get_preference_map(identified) if store is not None else {}
    except (OSError, sqlite3.Error, ValueError):
        logger.warning("无法读取报告论文偏好")
        preferences = None
    for row in identified:
        row["preference"] = None if preferences is None else preferences.get(
            (str(row["source"]), str(row["paper_id"])), "none"
        )
    # Keep the report-preview state endpoint compact. Full abstracts and other
    # Zotero metadata are read from the server-side cache only when the user
    # explicitly clicks the Zotero save action.
    public_fields = (
        "source", "paper_id", "canonical_id", "version", "card_index", "card_token", "title", "url", "authors",
        "categories", "preference",
    )
    return [{key: row[key] for key in public_fields if key in row} for row in rows]


_REPORT_ARXIV_ID_RE = re.compile(
    r"(?P<canonical>\d{4}\.\d{4,5}|[a-z][a-z0-9.-]*/\d{7})(?:v(?P<version>[1-9]\d{0,8}))?",
    re.IGNORECASE,
)
_REPORT_DOI_RE = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_REPORT_CARD_TOKEN_RE = re.compile(r"card-[a-f0-9]{64}")


def _report_paper_links(url: str, source: str) -> tuple[str, str, str]:
    """Recover a source paper ID and Zotero identifiers from a title link."""
    parts = urlsplit(url)
    if parts.port not in (None, 443 if parts.scheme == "https" else 80):
        return "", "", ""
    linked_id = unquote(parts.path).strip("/")
    if parts.hostname in {"arxiv.org", "www.arxiv.org", "export.arxiv.org"}:
        page, _, arxiv_id = linked_id.partition("/")
        if page == "pdf":
            arxiv_id = arxiv_id.removesuffix(".pdf")
        if page in {"abs", "pdf"} and _REPORT_ARXIV_ID_RE.fullmatch(arxiv_id):
            paper_id = f"hf:{arxiv_id}" if source == HUGGINGFACE_PAPERS_SOURCE_NAME else arxiv_id
            return paper_id, arxiv_id, ""
    if parts.hostname in {"doi.org", "dx.doi.org"} and _REPORT_DOI_RE.fullmatch(linked_id):
        return parts._replace(query="", fragment="").geturl(), "", linked_id.lower()
    if parts.hostname == "openalex.org" and re.fullmatch(r"W[1-9]\d*", linked_id, re.IGNORECASE):
        return f"openalex:{linked_id.upper()}", "", ""
    return "", "", ""


def _report_manifest_file(path: Path, root: Path) -> tuple[Path, _ReportFileRevision] | None:
    root = _resolved_report_root(root)
    for report_type, parts in report_archive.HTML_ROOTS:
        html_root = root.joinpath(*parts)
        if report_type not in {"daily", "supplement"} or not path.is_relative_to(html_root):
            continue
        manifest_root = html_root.with_name("manifest")
        sibling = manifest_root / path.relative_to(html_root).with_suffix(".json")
        artifact = _report_artifact(root, sibling.relative_to(root).parts)
        if artifact is not None:
            return sibling, artifact.stamp
    return None


def _report_manifest_paper_key(title: str, url: str) -> tuple[str, str]:
    return " ".join(title.split()), safe_http_url(safe_external_http_url(url), prefer_https=True)


def _report_manifest_papers(path: Path, source: str) -> dict[tuple[str, str], dict[str, Any] | None]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(document, dict):
        return {}
    report, papers = document.get("report"), document.get("papers")
    if not isinstance(report, dict) or report.get("source") != source or not isinstance(papers, list):
        return {}

    # The manifest may include papers filtered out of the HTML, in a
    # different order. Join only on metadata printed on both artifacts.
    indexed = {}
    for paper in papers:
        if not isinstance(paper, dict) or paper.get("source") not in (None, source):
            continue
        title, url = paper.get("title"), paper.get("url")
        if not isinstance(title, str) or not title.strip():
            continue
        key = _report_manifest_paper_key(title, url if isinstance(url, str) else "")
        if key not in indexed:
            indexed[key] = paper
        else:
            previous = indexed[key]
            paper_id = paper.get("paper_id")
            if not previous or not paper_id or paper_id != previous.get("paper_id"):
                indexed[key] = None
    return indexed


def _report_paper_rows(path: Path, source: str, root: Path) -> list[dict[str, Any]]:
    """Return cached card rows with server-side metadata for Zotero saves."""

    try:
        html_revision = _report_file_revision(path.stat())
    except OSError:
        return []
    manifest_file = _report_manifest_file(path, root)
    stamp = (html_revision, manifest_file[1] if manifest_file else None)
    cache_key = (path, source)
    with _RUNTIME_CACHE_LOCK:
        cached = _REPORT_PAPERS_CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        return [dict(row) for row in cached[1]]
    try:
        from utils.legacy_history import parse_report_preview_cards

        cards = parse_report_preview_cards(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, AssertionError, ValueError):
        logger.warning("无法读取报告论文卡片")
        return []

    manifest = _report_manifest_papers(manifest_file[0], source) if manifest_file else {}
    card_keys = [_report_manifest_paper_key(card["title"], card["url"]) for card in cards]
    unlinked_keys = Counter(key for key in card_keys if not key[1])
    rows = []
    for card, key in zip(cards, card_keys):
        if (key in manifest and manifest[key] is None) or unlinked_keys[key] > 1:
            continue
        url = safe_external_http_url(card["url"])
        paper_id, arxiv_id, doi = _report_paper_links(url, source)
        recorded_paper = manifest.get(key)
        if recorded_paper:
            recorded_id = recorded_paper.get("paper_id")
            if isinstance(recorded_id, str) and recorded_id.strip():
                paper_id = recorded_id.strip()
            recorded_arxiv = recorded_paper.get("arxiv_id")
            if isinstance(recorded_arxiv, str) and _REPORT_ARXIV_ID_RE.fullmatch(recorded_arxiv):
                arxiv_id = recorded_arxiv
            doi = (
                DailyResearchStore._normalized_doi(recorded_paper.get("doi"))
                or DailyResearchStore._normalized_doi(paper_id)
                or doi
            )
        if len(paper_id) > 500:
            continue
        if not paper_id:
            # Zotero can save a bibliographic entry from this specific card
            # even when the archive has no stable ID for SQLite preferences.
            if url or (not card["url"] and card["authors"] and card["published"]):
                fingerprint = (path, stamp, card["card_index"], card["title"], url)
                card_token = "card-" + hashlib.sha256(repr(fingerprint).encode("utf-8")).hexdigest()
                rows.append({**card, "source": source, "card_token": card_token, "url": url, "arxiv_id": arxiv_id, "doi": doi})
            continue
        arxiv_match = _REPORT_ARXIV_ID_RE.fullmatch(paper_id) if source == "arxiv" else None
        version = arxiv_match.group("version") if arxiv_match else None
        rows.append({
            **card,
            "source": source,
            "paper_id": paper_id,
            "canonical_id": arxiv_match.group("canonical") if arxiv_match else doi or paper_id,
            "version": int(version) if version else card["version"],
            "url": url,
            "arxiv_id": arxiv_id,
            "doi": doi,
        })
    with _RUNTIME_CACHE_LOCK:
        if len(_REPORT_PAPERS_CACHE) >= 64:
            _REPORT_PAPERS_CACHE.clear()
        _REPORT_PAPERS_CACHE[cache_key] = (stamp, rows)
    return [dict(row) for row in rows]


def local_backups() -> list[dict[str, Any]]:
    try:
        return list_local_backups(configured_data_dir())
    except Exception as exc:
        raise ModernWebUIError(f"读取本地备份失败：{exc}") from exc


def import_local_backup(upload: Path, filename: str) -> dict[str, Any]:
    return {"imported": True, "item": import_backup_archive(configured_data_dir(), upload, filename)}


def open_local_backup(filename: str) -> tuple[BinaryIO, int]:
    archive = open_backup_archive(configured_data_dir(), filename)
    try:
        return archive, os.fstat(archive.fileno()).st_size
    except BaseException:
        archive.close()
        raise


def rename_local_backup(filename: str, new_name: str) -> dict[str, Any]:
    return {"renamed": True, "item": rename_backup_archive(configured_data_dir(), filename, new_name)}


def delete_local_backup(filename: str) -> dict[str, Any]:
    delete_backup_archive(configured_data_dir(), filename)
    return {"deleted": True, "name": filename}


def _configured_webdav_client(
    settings: Mapping[str, Any] | None = None,
    env_values: Mapping[str, Any] | None = None,
    *,
    allow_unconfigured: bool = False,
) -> Any | None:
    """Build a WebDAV client from the current persisted panel values.

    ``config.settings`` is intentionally a long-lived worker snapshot.  The
    modern panel must instead use the just-saved JSON/.env values for a manual
    test, sync, or backup; otherwise an operator can save new credentials and
    still send the operation to the old endpoint until the container restarts.
    ``allow_unconfigured`` is used by local backup: an incomplete optional
    WebDAV setup must never prevent a healthy local archive from being made.
    """
    flat = dict(settings or flat_config())
    if not _coerce_bool(flat.get("webdav_enabled"), False):
        if allow_unconfigured:
            return None
        raise ModernWebUIError("请先启用 WebDAV 同步。")

    env = env_values if env_values is not None else read_env()
    url = str(env.get("WEBDAV_URL") or "").strip()
    username = str(env.get("WEBDAV_USERNAME") or "").strip()
    password = str(env.get("WEBDAV_PASSWORD") or "")
    remote_path = str(
        flat.get("webdav_remote_path") or "/arxiv-daily-researcher/"
    ).strip()
    if not url or not username:
        if allow_unconfigured:
            return None
        raise ModernWebUIError("WebDAV URL 或用户名尚未配置完整。")

    proxy_url = ""
    if _coerce_bool(flat.get("proxy_enabled"), False) and _coerce_bool(
        flat.get("proxy_webdav"), True
    ):
        proxy_url = str(flat.get("proxy_url") or "").strip()
    no_proxy = str(flat.get("proxy_no_proxy") or "").strip()
    extra = {"no_proxy": no_proxy} if proxy_url and no_proxy else {}
    try:
        return WebDAVSync(
            url=url,
            username=username,
            password=password,
            remote_path=remote_path,
            proxy_url=proxy_url,
            **extra,
        )
    except (ImportError, OSError, TypeError, ValueError) as exc:
        raise ModernWebUIError(f"创建 WebDAV 客户端失败：{exc}") from exc


_WEBDAV_OPERATION_CONFIG_FIELDS = frozenset(
    {
        "webdav_enabled",
        "webdav_remote_path",
        "webdav_sync_configs",
        "webdav_sync_history",
        "webdav_sync_keywords",
        "webdav_sync_reports",
        "proxy_enabled",
        "proxy_webdav",
        "proxy_url",
        "backup_local_retention_days",
        "backup_local_same_day_max_count",
    }
)
_WEBDAV_OPERATION_ENV_FIELDS = frozenset(
    {"WEBDAV_URL", "WEBDAV_USERNAME", "WEBDAV_PASSWORD"}
)


def _same_endpoint_value(candidate: str, saved: str, *, case_insensitive: bool = True) -> bool:
    left = str(candidate or "").strip().rstrip("/")
    right = str(saved or "").strip().rstrip("/")
    if not left:
        return True
    if not right:
        return False
    if case_insensitive:
        return left.casefold() == right.casefold()
    return left == right


def _webdav_operation_values(
    config_overrides: Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Merge bounded, non-persistent form values for a manual WebDAV action.

    Streamlit's WebDAV controls use the live form values for a test, sync or
    local backup; they do not silently click the global Save button first.
    Keep that contract in the modern panel.  The operator can therefore test
    a new endpoint or scope without altering the worker's persisted settings.
    """

    if config_overrides is not None and not isinstance(config_overrides, Mapping):
        raise ModernWebUIError("WebDAV 配置覆盖必须是对象。")
    if env_overrides is not None and not isinstance(env_overrides, Mapping):
        raise ModernWebUIError("WebDAV 凭据覆盖必须是对象。")

    # ``flat_config`` normally builds a fresh mapping, but keep this helper
    # side-effect free even when a caller or test supplies a cached mapping.
    with settings_snapshot_lock(DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
        settings = dict(flat_config())
        env = {str(key): str(value) for key, value in read_env().items()}
    for key, value in (config_overrides or {}).items():
        if key not in _WEBDAV_OPERATION_CONFIG_FIELDS:
            raise ModernWebUIError("包含不支持的 WebDAV 配置字段。")
        if not isinstance(value, (str, int, float, bool)):
            raise ModernWebUIError("WebDAV 配置值无效。")
        settings[key] = value

    saved_url = env.get("WEBDAV_URL", "")
    saved_user = env.get("WEBDAV_USERNAME", "")
    saved_password = env.get("WEBDAV_PASSWORD", "")
    supplied_password = ""
    for key, value in (env_overrides or {}).items():
        if key not in _WEBDAV_OPERATION_ENV_FIELDS:
            raise ModernWebUIError("包含不支持的 WebDAV 凭据字段。")
        if not isinstance(value, (str, int, float, bool)):
            raise ModernWebUIError("WebDAV 凭据值无效。")
        text = str(value)
        if len(text) > 12_000 or "\x00" in text:
            raise ModernWebUIError("WebDAV 凭据长度无效。")
        if key == "WEBDAV_PASSWORD":
            supplied_password = text
            if not text:
                continue
        env[key] = text
    target_changed = (
        not _same_endpoint_value(env.get("WEBDAV_URL", ""), saved_url, case_insensitive=True)
        or not _same_endpoint_value(env.get("WEBDAV_USERNAME", ""), saved_user, case_insensitive=False)
    )
    if target_changed and not supplied_password and saved_password:
        raise ModernWebUIError("修改 WebDAV 地址或用户名后，请重新填写密码再测试或同步。")
    return settings, env


def create_local_backup(
    config_overrides: Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Create the same local snapshot and optional incremental mirror as Streamlit."""
    settings, env = _webdav_operation_values(config_overrides, env_overrides)
    try:
        webdav_sync = _configured_webdav_client(
            settings, env, allow_unconfigured=True
        )
        result = create_backup(
            configured_data_dir(settings),
            database=configured_db_path(settings),
            retention_days=int(settings.get("backup_local_retention_days", LOCAL_BACKUP_RETENTION_DAYS)),
            same_day_max_count=int(settings.get("backup_local_same_day_max_count", LOCAL_BACKUP_SAME_DAY_MAX_COUNT)),
            webdav_sync=webdav_sync,
        )
        if _coerce_bool(settings.get("webdav_enabled"), False) and webdav_sync is None:
            result["webdav_skipped"] = "credentials_incomplete"
        return result
    except (OSError, ValueError, LocalBackupBusyError) as exc:
        raise ModernWebUIError(f"创建本地备份失败：{exc}") from exc


def export_database_backup() -> tuple[bytes, str]:
    settings = flat_config()
    try:
        return export_backup_zip(
            configured_data_dir(settings), database=configured_db_path(settings)
        )
    except (OSError, ValueError, LocalBackupBusyError) as exc:
        raise ModernWebUIError(f"导出备份失败：{exc}") from exc


def export_database_backup_file() -> tuple[Path, str]:
    """Export through a temporary file so the panel streams instead of buffering."""
    settings = flat_config()
    try:
        return export_backup_zip_to_file(
            configured_data_dir(settings), database=configured_db_path(settings)
        )
    except (OSError, ValueError, LocalBackupBusyError) as exc:
        raise ModernWebUIError(f"导出备份失败：{exc}") from exc


def _restore_database(
    data_dir: Path, database: Path, content: bytes | Path | BinaryIO, filename: str,
) -> dict[str, Any]:
    result = restore_backup_archive(data_dir, content, filename, database=database)
    # Recreate the store wrapper so the next read applies any required schema migration.
    _invalidate_runtime_caches(clear_config=False)
    return result


def restore_local_backup(filename: str) -> dict[str, Any]:
    settings = flat_config()
    data_dir = configured_data_dir(settings)
    with open_backup_archive(data_dir, filename) as archive:
        result = _restore_database(data_dir, configured_db_path(settings), archive, filename)
    result["name"] = filename
    return result


def restore_database_backup(content: bytes | Path, filename: str) -> dict[str, Any]:
    if isinstance(content, Path):
        try:
            content_size = content.stat().st_size
        except OSError as exc:
            raise ModernWebUIError(f"无法读取备份文件：{exc}") from exc
    elif isinstance(content, bytes):
        content_size = len(content)
    else:
        content_size = 0
    if not content_size or content_size > MAX_BACKUP_UPLOAD_BYTES:
        raise ModernWebUIError("备份文件为空或超过 1 GB 限制。")
    safe_name = Path(str(filename or "backup.zip")).name
    if safe_name.lower().split(".")[-1] not in {"zip", "gz", "db", "sqlite", "sqlite3"}:
        raise ModernWebUIError("仅支持 .zip、.gz、.db、.sqlite 或 .sqlite3 备份文件。")
    settings = flat_config()
    try:
        return _restore_database(configured_data_dir(settings), configured_db_path(settings), content, safe_name)
    except DatabaseRestoreBusyError as exc:
        raise ModernWebUIError("有运行中的任务正在使用数据库，请等待任务完成后再恢复备份。") from exc
    except LocalBackupBusyError as exc:
        raise ModernWebUIError(str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise ModernWebUIError(f"导入备份失败：{exc}") from exc


def export_configuration(*, include_env: bool = True) -> tuple[bytes, str]:
    """Export the authenticated caller's permitted configuration files."""
    import io
    import zipfile

    files = [("config.json", DEFAULT_CONFIG_PATH)]
    if include_env:
        files.append((".env", DEFAULT_ENV_PATH))
    buffer = io.BytesIO()
    with settings_snapshot_lock(DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
        present = [(name, path) for name, path in files if path.is_file()]
        if not present:
            raise ModernWebUIError("未找到可导出的配置文件。")
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, path in present:
                archive.write(path, name)
    return buffer.getvalue(), "arxiv_researcher_config.zip"


def webdav_operation(
    operation: str,
    config_overrides: Mapping[str, Any] | None = None,
    env_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    settings, env = _webdav_operation_values(config_overrides, env_overrides)
    client = _configured_webdav_client(settings, env)
    try:
        if operation == "test":
            return {"ok": bool(client.test_connection())}
        if operation in {"upload", "download", "download_legacy"}:
            downloading = operation in {"download", "download_legacy"}
            try:
                result = client.sync_all(
                    direction="download" if downloading else "upload",
                    include_reports=_coerce_bool(settings.get("webdav_sync_reports"), False),
                    include_configs=_coerce_bool(settings.get("webdav_sync_configs"), True),
                    include_history=_coerce_bool(settings.get("webdav_sync_history"), True),
                    include_keywords=_coerce_bool(settings.get("webdav_sync_keywords"), True),
                    **({"legacy_backup": True} if operation == "download_legacy" else {}),
                )
            finally:
                if downloading:
                    _invalidate_runtime_caches()
            return {
                "ok": result.get("ok", result["success"] == result["total"]),
                "result": result,
            }
    except Exception as exc:
        raise ModernWebUIError(f"WebDAV {operation} 失败：{exc}") from exc
    raise ModernWebUIError("不支持的 WebDAV 操作。")


def subscription_status() -> dict[str, Any]:
    """Authenticated WebUI read-only status; excludes all OAuth credentials."""
    return subscription_public_status()


def _validate_subscription_model_choices(workspace: Mapping[str, Any]) -> None:
    roles = [role for role in workspace["roles"].values() if role["auth_mode"] == "subscription"]
    if not roles:
        return
    active = subscription_public_status().get("active") or {}
    client_id = active.get("client_id")
    # Retain settings for a disconnected installation. Once a registration
    # exists, every selected subscription model must belong to its choices.
    if not client_id:
        return
    selected = workspace["subscription_models"].get(client_id, [])
    if any(role["model"] and role["model"] not in selected for role in roles):
        raise ModernWebUIError("所选订阅模型未加入当前账户的常用模型，请重新选择。")


def _subscription_client_id(value: Any) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or len(value) > 256 or value != value.strip() or any(
        ord(char) < 32 for char in value
    ):
        raise ModernWebUIError("订阅账户 ID 无效。")
    return value


def subscription_models(client_id: str | None = None) -> dict[str, Any]:
    """Fetch only visible metadata for the explicitly chosen registration."""
    from utils.subscription_siwc import list_models
    from utils.subscription_state import SubscriptionError

    try:
        selected_id = _subscription_client_id(client_id)
        if selected_id is None:
            selected_id = (subscription_public_status().get("active") or {}).get("client_id")
        models = list_models(selected_id) if selected_id else list_models()
        return {"models": models, "client_id": selected_id or ""}
    except SubscriptionError as exc:
        # Errors from this adapter are scrubbed of OAuth secrets.
        raise ModernWebUIError(str(exc)) from exc


def subscription_select(client_id: str) -> dict[str, Any]:
    """Switch a registered ChatGPT account without sharing any credentials."""
    from utils.subscription_siwc import select_account

    return select_account(client_id)


def subscription_disconnect(client_id: str | None = None) -> dict[str, Any]:
    """Revoke one registration, defaulting to the current account."""
    from utils.subscription_siwc import disconnect
    from utils.subscription_state import SubscriptionError

    try:
        selected_id = _subscription_client_id(client_id)
        confirmed = disconnect(selected_id) if selected_id is not None else disconnect()
    except SubscriptionError as exc:
        raise ModernWebUIError(str(exc)) from exc
    return {"remote_revoked": confirmed, "status": subscription_public_status()}


def _provider_connection_values(
    payload: Mapping[str, Any], env: Mapping[str, str], flat: Mapping[str, Any],
) -> tuple[str, str]:
    """Resolve one provider's key; caller input can never name arbitrary secrets."""
    key_name = provider_secret_key(payload.get("provider_id"))
    supplied_key = payload.get("api_key", "")
    supplied_base = payload.get("base_url", "")
    if not isinstance(supplied_key, str) or not isinstance(supplied_base, str):
        raise ModernWebUIError("供应商地址和密钥必须是文本。")
    supplied_key = supplied_key.strip()
    if len(supplied_key) > 12_000 or any(char in supplied_key for char in ("\x00", "\r", "\n")):
        raise ModernWebUIError("API Key 格式无效。")
    if supplied_key and supplied_base:
        return normalize_provider_base_url(supplied_base), supplied_key
    workspace, migration = _effective_llm_workspace(flat, env)
    provider = next((row for row in workspace["api_providers"] if row["id"] == payload["provider_id"]), None)
    saved_base = provider["base_url"] if provider else ""
    base_url = supplied_base or saved_base
    # Only a saved provider targeting its saved base URL can reuse a stored key.
    # An overridden base URL must never receive a saved secret from another host.
    same_base = bool(
        provider
        and (
            not supplied_base
            or _same_endpoint_value(normalize_provider_base_url(supplied_base), normalize_provider_base_url(saved_base))
        )
    )
    api_key = supplied_key or (env.get(key_name, migration.get(key_name, "")) if same_base else "")
    return normalize_provider_base_url(base_url), api_key.strip()


def llm_provider_models(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Read a provider's model directory without saving or running a model."""
    from utils.llm_model_catalog import fetch_model_catalog
    try:
        with settings_snapshot_lock(DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
            flat = flat_config()
            base_url, api_key = _provider_connection_values(payload, read_env(), flat)
        proxy_url = str(flat.get("proxy_url") or "").strip() if (
            _coerce_bool(flat.get("proxy_enabled")) and _coerce_bool(flat.get("proxy_llm_api"))
        ) else ""
        return fetch_model_catalog(
            base_url, api_key, proxy_url=proxy_url,
            no_proxy=str(flat.get("proxy_no_proxy") or ""),
        )
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(str(exc)) from exc


def connection_test(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Run a one-off external connection test using the submitted secret.

    Nothing from this endpoint is persisted. This mirrors the Streamlit test
    buttons and avoids making a user press Save just to validate a new key.
    """
    with settings_snapshot_lock(DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
        settings = read_env()
        flat = flat_config() if kind in {"cheap_llm", "smart_llm", "zotero"} else {}
    values = dict(payload)
    if isinstance(values.get("api_key"), str):
        values["api_key"] = values["api_key"].strip()
    kind = str(kind)
    zotero_test_key = ""
    llm_test_key = ""
    try:
        if kind in {"cheap_llm", "smart_llm"}:
            role = "CHEAP_LLM" if kind == "cheap_llm" else "SMART_LLM"
            def option(name, default=""):
                return values.get(name) or settings.get(role + "__" + name.upper()) or default
            model = values.get("model", settings.get(role + "__MODEL_NAME") or "")
            if not isinstance(model, str) or not model.strip() or len(model) > 256 or any(
                ord(char) < 32 for char in model
            ):
                raise ModernWebUIError("请先选择要测试的模型。")
            effort = str(option("reasoning_effort", "medium"))
            if str(option("auth_mode", "api_key")) == "subscription":
                from utils.subscription_siwc import SIWCClient
                from utils.llm_protocol import call_llm_with_fallback
                subscription = subscription_public_status()
                active = subscription.get("active") or {}
                account_id = _subscription_client_id(values.get("subscription_account_id"))
                if account_id and active.get("client_id") != account_id:
                    active = next((account for account in subscription.get("accounts", [])
                                   if account.get("client_id") == account_id), {})
                if option("subscription_provider", "openai_siwc") != "openai_siwc" or not (
                    active.get("connected") and active.get("authorized")
                ):
                    ok, message = False, "ChatGPT consent is unavailable or expired. Authorize locally first."
                else:
                    client = SIWCClient(timeout=60, reasoning_effort=effort,
                                        account_id=account_id or active.get("client_id"))
                    try:
                        content, _ = call_llm_with_fallback(
                            client, model, "Connection check.", None,
                            response_format={"type": "json_object"},
                            system_prompt='This is a connection check. Return exactly {"ok":true} as JSON.',
                            reasoning_effort=effort, use_capability_cache=False,
                        )
                        try:
                            result = json.loads(content)
                        except json.JSONDecodeError:
                            result = None
                        ok = isinstance(result, dict) and result.get("ok") is True
                        message = (
                            "ChatGPT subscription inference check completed successfully." if ok
                            else "ChatGPT subscription inference did not return the expected JSON object."
                        )
                    except Exception as exc:
                        ok, message = False, sanitize_task_error_summary(exc, max_chars=600)
                    finally:
                        close = getattr(client, "close", None)
                        if callable(close):
                            close()
            else:
                if values.get("provider_id"):
                    base_url, api_key = _provider_connection_values(values, settings, flat)
                else:
                    saved_base = str(settings.get(role + "__BASE_URL") or "").strip()
                    submitted_base = str(values.get("base_url") or "").strip()
                    submitted_key = str(values.get("api_key") or "").strip()
                    base_url = submitted_base or saved_base
                    if submitted_key:
                        api_key = submitted_key
                    elif _same_endpoint_value(submitted_base, saved_base, case_insensitive=True):
                        api_key = str(settings.get(role + "__API_KEY") or "").strip()
                    else:
                        api_key = ""
                llm_test_key = api_key
                proxy_url = str(flat.get("proxy_url") or "").strip() if (
                    _coerce_bool(flat.get("proxy_enabled")) and _coerce_bool(flat.get("proxy_llm_api"))
                ) else ""
                ok, message = validate_llm_connection(
                    api_key, base_url, model,
                    parameter_mode=str(option("parameter_mode", "auto")),
                    reasoning_effort=effort,
                    temperature=float(values.get("temperature", settings.get(role + "__TEMPERATURE") or 0.3)),
                    proxy_url=proxy_url, no_proxy=str(flat.get("proxy_no_proxy") or ""),
                )
        elif kind == "mineru":
            ok, message = validate_mineru_connection(
                str(values.get("api_key") or settings.get("MINERU_API_KEY") or "").strip()
            )
        elif kind == "openalex":
            ok, message = validate_openalex_connection(
                str(values.get("api_key") or settings.get("OPENALEX_API_KEY") or "").strip()
            )
        elif kind == "semantic_scholar":
            ok, message = validate_semantic_scholar_connection(
                str(values.get("api_key") or settings.get("SEMANTIC_SCHOLAR_API_KEY") or "").strip()
            )
        elif kind == "zotero":
            proxy_url = str(flat.get("proxy_url") or "").strip() if (
                _coerce_bool(flat.get("proxy_enabled")) and _coerce_bool(flat.get("proxy_zotero"))
            ) else ""
            zotero_test_key = str(values.get("api_key") or settings.get("ZOTERO_API_KEY") or "").strip()
            client = ZoteroClient(zotero_test_key, proxy_url=proxy_url)
            try:
                client.libraries(force_refresh=True)
            finally:
                _close_zotero_client(client)
            ok, message = True, "Zotero 连接正常。"
        elif kind == "smtp":
            # A blank form value means the operator left the switch at its
            # documented default.  It must not silently turn TLS off merely
            # because optional environment fields are redacted as empty in
            # the modern settings payload.
            tls_value = values.get("use_tls")
            if tls_value in (None, ""):
                tls_value = settings.get("SMTP_USE_TLS") or "true"
            saved_host = str(settings.get("SMTP_HOST") or "")
            saved_port = str(settings.get("SMTP_PORT") or "587").strip()
            saved_user = str(settings.get("SMTP_USER") or "")
            submitted_host = str(values.get("host") or "")
            submitted_port = str(values.get("port") or "").strip()
            submitted_user = str(values.get("user") or "")
            submitted_password = str(values.get("password") or "")
            saved_password = str(settings.get("SMTP_PASSWORD") or "")
            smtp_target_changed = (
                not _same_endpoint_value(submitted_host, saved_host, case_insensitive=True)
                or (bool(submitted_port) and submitted_port != saved_port)
                or not _same_endpoint_value(submitted_user, saved_user, case_insensitive=False)
            )
            if smtp_target_changed and not submitted_password and saved_password:
                raise ModernWebUIError("修改 SMTP 服务器、端口或账号后测试连接，请重新填写密码。")
            effective_password = submitted_password if submitted_password else ("" if smtp_target_changed else saved_password)
            ok, message = validate_smtp_connection(
                str(submitted_host or saved_host),
                int(submitted_port or saved_port or 587),
                str(submitted_user or saved_user),
                effective_password,
                _coerce_bool(tls_value, True),
            )
        else:
            raise ModernWebUIError("不支持的连接测试。")
    except ZoteroError as exc:
        return {"ok": False, "message": _zotero_safe_message(exc, api_key=zotero_test_key)}
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(f"连接测试参数无效：{exc}") from exc
    # Compatible gateways sometimes echo arbitrary key formats in an error
    # body; generic sk-/Bearer redaction alone cannot protect these keys.
    if llm_test_key:
        message = str(message).replace(llm_test_key, "[REDACTED]")
    return {"ok": bool(ok), "message": sanitize_task_error_summary(message, max_chars=600)}


def _notification_test_proxy() -> dict[str, str] | None:
    """Return the saved notification proxy without exposing it to the browser."""
    config = flat_config()
    if not (
        _coerce_bool(config.get("proxy_enabled"))
        and _coerce_bool(config.get("proxy_notifications"))
    ):
        return None
    proxy_url = str(config.get("proxy_url") or "").strip()
    if not proxy_url:
        return None
    return {"http": proxy_url, "https": proxy_url}


def test_notification(channel: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Send one real test notification using submitted or saved channel values.

    Empty secret inputs intentionally fall back to the saved environment value,
    so operators can test an already configured channel without re-entering a
    credential.  The request is never persisted.
    """
    channel = str(channel or "").strip().lower()
    fields = _NOTIFICATION_TEST_FIELDS.get(channel)
    if fields is None:
        raise ModernWebUIError("不支持的通知渠道。")
    if not isinstance(payload, Mapping):
        raise ModernWebUIError("测试通知参数必须是对象。")

    saved = read_env()
    values: dict[str, str] = {}
    submitted_values: dict[str, str] = {}
    for key in fields:
        submitted = payload.get(key)
        if submitted is not None and not isinstance(submitted, (str, int, float, bool)):
            raise ModernWebUIError("测试通知参数格式无效。")
        submitted_text = "" if submitted in (None, "") else str(submitted)
        if len(submitted_text) > 12_000 or "\x00" in submitted_text:
            raise ModernWebUIError("测试通知参数长度无效。")
        submitted_values[key] = submitted_text
        candidate = submitted_text if submitted_text else str(saved.get(key, "") or "")
        if len(candidate) > 12_000 or "\x00" in candidate:
            raise ModernWebUIError("测试通知参数长度无效。")
        values[key] = candidate
    if channel == "email":
        saved_port = str(saved.get("SMTP_PORT") or "587").strip()
        sub_port = submitted_values.get("SMTP_PORT", "").strip()
        email_target_changed = (
            not _same_endpoint_value(submitted_values.get("SMTP_HOST", ""), saved.get("SMTP_HOST", ""), case_insensitive=True)
            or (bool(sub_port) and sub_port != saved_port)
            or not _same_endpoint_value(submitted_values.get("SMTP_USER", ""), saved.get("SMTP_USER", ""), case_insensitive=False)
        )
        if email_target_changed and not submitted_values.get("SMTP_PASSWORD") and saved.get("SMTP_PASSWORD"):
            raise ModernWebUIError("修改 SMTP 服务器、端口或账号后测试通知，请重新填写密码。")
    elif channel == "dingtalk":
        url_changed = not _same_endpoint_value(
            submitted_values.get("DINGTALK_WEBHOOK_URL", ""),
            saved.get("DINGTALK_WEBHOOK_URL", ""),
            case_insensitive=False,
        )
        if url_changed and not submitted_values.get("DINGTALK_SECRET") and saved.get("DINGTALK_SECRET"):
            raise ModernWebUIError("修改钉钉 Webhook 地址后测试通知，请重新填写签名密钥。")

    try:
        send_test_notification(channel, values, proxies=_notification_test_proxy())
    except (TypeError, ValueError) as exc:
        raise ModernWebUIError(f"测试通知未发送：{sanitize_task_error_summary(str(exc), max_chars=300)}") from exc
    except Exception as exc:
        logger.exception("测试通知发送失败（channel=%s）", channel)
        summary = sanitize_task_error_summary(str(exc), max_chars=300)
        raise ModernWebUIError(f"测试通知未发送：{summary or '请检查渠道配置和网络。'}") from exc
    return {"ok": True, "message": "测试通知已发送。"}


# RotatingFileHandler adds a positive ordinal. TimedRotatingFileHandler
# appends a date with optional time components, depending on its interval.
_LOG_FILENAME = re.compile(
    r"(?P<original>[^/\x00]+\.log)"
    r"(?:\.(?:[1-9][0-9]*|[0-9]{4}-[0-9]{2}-[0-9]{2}(?:_[0-9]{2}(?:-[0-9]{2}){0,2})?))?"
)
_LOG_NUMBER_SUFFIX = re.compile(r"(?:[_.-][0-9]+)+$")
_LOG_GROUP_LABELS = {"system": "系统日志", "run": "运行日志", "other": "其他日志"}
_LOG_KIND_LABELS = {
    "run": {
        "daily": "每日研究",
        "daily_retry": "日报重试",
        "cron": "定时运行",
        "manual": "手动运行",
        "startup": "启动运行",
        "backfill": "过去日报",
        "supplement": "补充报告",
        "history_maintenance": "历史维护",
        "legacy_import": "读取旧历史",
        "history_data_repair": "补全数据",
        "history_omission_scan": "扫描遗漏",
        "history_url_repair": "修复链接",
        "history_html_template_convert": "转换模板",
    },
    "other": {
        "trend": "趋势任务",
        "keyword": "关键词维护",
        "notifications": "通知",
        "webdav": "WebDAV",
        "zotero": "Zotero",
        "update": "检查更新",
        "paper_rescore": "重新评分",
        "uncategorized": "未归类",
    },
}
_LOG_KIND_GROUPS = {kind: category for category, labels in _LOG_KIND_LABELS.items() for kind in labels}
_LOG_KIND_PREFIX = re.compile(
    r"(" + "|".join(sorted(_LOG_KIND_GROUPS, key=len, reverse=True)) + r")(?:[_.-]|$)"
)


def _original_log_name(name: str) -> str | None:
    match = _LOG_FILENAME.fullmatch(name)
    return match["original"] if match else None


def _log_filename_prefix(original: str) -> str:
    """Group dated and numbered files under their shared filename prefix."""
    stem = original.removesuffix(".log")
    return (_LOG_NUMBER_SUFFIX.sub("", stem) or stem).casefold()


def _resolve_log_path(path: Path, resolved_root: Path) -> Path:
    resolved = path.resolve()
    resolved.relative_to(resolved_root)
    return resolved


def _classify_log(name: str) -> tuple[str, str]:
    """Retain the three log groups and match the most specific registered prefix."""
    stem = name.removesuffix(".log").casefold()
    if stem.startswith(("system", "arxiv_researcher")):
        return "system", ""
    match = _LOG_KIND_PREFIX.match(stem)
    kind = match[1] if match else "uncategorized"
    return _LOG_KIND_GROUPS[kind], kind


def _log_snapshot(*, refresh: bool = False) -> _LogDirectorySnapshot:
    """Share overlapping scans and start the freshness window after the scan."""
    global _LOG_LIST_CACHE, _LOG_LIST_SCAN
    root = LOGS_DIR
    with _RUNTIME_CACHE_LOCK:
        cached = _LOG_LIST_CACHE
        if (
            not refresh and cached is not None and cached.root == root
            and time.monotonic() - cached.completed_at < _LOG_LIST_CACHE_TTL_SECONDS
        ):
            return cached
        pending = _LOG_LIST_SCAN
        owns_scan = pending is None or pending[0] != root
        if owns_scan:
            pending = _LOG_LIST_SCAN = (root, Future())
    _, future = pending
    if not owns_scan:
        return future.result()
    try:
        rows = _scan_log_entries(root)
        entries = tuple(rows or ())
        reused = cached is not None and cached.root == root and cached.rows == entries
        snapshot = _LogDirectorySnapshot(
            root, time.monotonic(), cached.rows if reused else entries, cached.version if reused else uuid4().hex,
        )
    except BaseException as exc:
        with _RUNTIME_CACHE_LOCK:
            if _LOG_LIST_SCAN is pending:
                _LOG_LIST_SCAN = None
        future.set_exception(exc)
        raise
    with _RUNTIME_CACHE_LOCK:
        # A write can invalidate the cache while this scan is in progress.
        # Earlier callers share its result, and later callers start a new scan.
        if _LOG_LIST_SCAN is pending:
            _LOG_LIST_SCAN = None
            if rows is not None:
                _LOG_LIST_CACHE = snapshot
    future.set_result(snapshot)
    return snapshot


def _scan_log_entries(root: Path) -> list[dict[str, Any]] | None:
    if not root.is_dir():
        return []
    files: list[tuple[int, Path, int, str]] = []
    try:
        resolved_root = root.resolve()
        for path in root.rglob("*.log*"):
            original_name = _original_log_name(path.name)
            if original_name is None:
                continue
            try:
                metadata = path.lstat()
                if S_ISLNK(metadata.st_mode):
                    resolved = _resolve_log_path(path, resolved_root)
                    if _original_log_name(resolved.name) is None:
                        continue
                    metadata = resolved.stat()
            except (OSError, RuntimeError, ValueError):
                # Rotation can move an entry while it is being listed.
                continue
            if S_ISREG(metadata.st_mode):
                files.append((metadata.st_mtime_ns, path, metadata.st_size, original_name))
    except OSError:
        return None
    files.sort(key=lambda entry: (-entry[0], entry[1].as_posix()))
    rows = []
    for modified_ns, path, size, original_name in files:
        relative = path.relative_to(root).as_posix()
        modified = datetime.fromtimestamp(modified_ns // 1_000_000_000)
        category, kind = _classify_log(original_name)
        rows.append(
            {
                "id": base64.urlsafe_b64encode(relative.encode("utf-8")).decode("ascii").rstrip("="),
                "name": relative,
                "group": _LOG_GROUP_LABELS[category],
                "category": category,
                "kind": kind,
                "prefix": _log_filename_prefix(original_name),
                "modified_at": modified.isoformat(timespec="seconds"),
                "size_bytes": size,
            }
        )
    return rows


def list_logs() -> list[dict[str, Any]]:
    """Retain the legacy 500-row response for existing Python callers."""
    return list(_log_snapshot().rows[:500])


def _log_page(rows: Sequence[dict[str, Any]], offset: int, limit: int | None) -> dict[str, Any]:
    start = max(0, int(offset))
    size = len(rows) if limit is None else min(500, max(1, int(limit)))
    return {"items": list(rows[start:start + size]), "total": len(rows), "offset": start, "limit": size}


def _log_prefixes(rows: Sequence[dict[str, Any]]) -> list[str]:
    return sorted({row["prefix"] for row in rows})


def _register_log_snapshot(snapshot: _LogDirectorySnapshot) -> None:
    """Retain a bounded set of archive orders for browsers that are paging."""
    now = time.monotonic()
    with _RUNTIME_CACHE_LOCK:
        _LOG_PAGE_SNAPSHOTS[snapshot.version] = (now, snapshot)
        _LOG_PAGE_SNAPSHOTS.move_to_end(snapshot.version)
        while _LOG_PAGE_SNAPSHOTS:
            last_access, _ = next(iter(_LOG_PAGE_SNAPSHOTS.values()))
            if len(_LOG_PAGE_SNAPSHOTS) <= _LOG_PAGE_SNAPSHOT_LIMIT and now - last_access < _LOG_PAGE_SNAPSHOT_IDLE_SECONDS:
                break
            _LOG_PAGE_SNAPSHOTS.popitem(last=False)


def _find_log_snapshot(version: str) -> _LogDirectorySnapshot | None:
    now = time.monotonic()
    with _RUNTIME_CACHE_LOCK:
        entry = _LOG_PAGE_SNAPSHOTS.get(version)
        if entry is None or entry[1].root != LOGS_DIR:
            return None
        last_access, snapshot = entry
        if now - last_access >= _LOG_PAGE_SNAPSHOT_IDLE_SECONDS:
            del _LOG_PAGE_SNAPSHOTS[version]
            return None
        _LOG_PAGE_SNAPSHOTS[version] = (now, snapshot)
        _LOG_PAGE_SNAPSHOTS.move_to_end(version)
        return snapshot


def list_logs_page(
    offset: int = 0, limit: int | None = 100, *,
    category: str = "", kind: str = "", prefix: str = "", query: str = "", refresh: bool = False, snapshot: str = "",
) -> dict[str, Any]:
    """Return a newest-first page with optional log kind, prefix or path filters."""
    kind = kind.casefold()
    kind_category = _LOG_KIND_GROUPS.get(kind)
    if (
        (category and category not in _LOG_GROUP_LABELS)
        or (kind and (not kind_category or (category and kind_category != category)))
        or max(len(prefix), len(query)) > 512
    ):
        raise ModernWebUIError("日志筛选参数无效。")
    if snapshot and not re.fullmatch(r"[a-f0-9]{32}", snapshot):
        raise ModernWebUIError("日志分页参数无效。")
    viewed = _find_log_snapshot(snapshot) if snapshot and not refresh else None
    directory = viewed or _log_snapshot(refresh=refresh)
    reset = bool(snapshot and viewed is None)
    rows: Sequence[dict[str, Any]] = directory.rows
    if category:
        rows = [row for row in rows if row["category"] == category]
    prefixes = _log_prefixes(rows) if reset and category else None
    prefix = prefix.casefold()
    needle = query.strip().casefold()
    if kind or prefix or needle:
        rows = [
            row for row in rows
            if (not kind or row["kind"] == kind)
            and (not prefix or row["prefix"] == prefix)
            and (not needle or needle in row["name"].casefold())
        ]
    page = _log_page(rows, 0 if reset else offset, limit)
    if snapshot:
        if reset:
            _register_log_snapshot(directory)
            page["snapshot_reset"] = True
        page["snapshot"] = directory.version
    if prefixes is not None:
        page["prefixes"] = prefixes
    return page


def log_directory(limit: int, *, selected: str = "", refresh: bool = False) -> dict[str, Any]:
    """Provide a bounded first page for each log category and the selected file."""
    snapshot = _log_snapshot(refresh=refresh)
    _register_log_snapshot(snapshot)
    rows = snapshot.rows
    groups: dict[str, list[dict[str, Any]]] = {key: [] for key in _LOG_GROUP_LABELS}
    for row in rows:
        groups[row["category"]].append(row)
    return {
        "groups": {
            key: {
                **_log_page(items, 0, limit),
                "snapshot": snapshot.version,
                "prefixes": _log_prefixes(items),
                "kinds": [{"id": kind, "label": label} for kind, label in _LOG_KIND_LABELS.get(key, {}).items()],
            }
            for key, items in groups.items()
        },
        "selected": next((row for row in rows if row["id"] == selected), None) if selected else None,
        "latest": next((row for row in rows if row["category"] != "system"), None),
    }


def log_file(token: str) -> tuple[str, Path]:
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", token):
        raise ModernWebUIError("日志标识无效。")
    try:
        relative = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        raise ModernWebUIError("日志标识无效。") from None
    relative_path = Path(relative)
    if relative_path.is_absolute() or ".." in relative_path.parts or "\x00" in relative:
        raise ModernWebUIError("日志路径无效。")
    if _original_log_name(relative_path.name) is None:
        raise ModernWebUIError("日志文件不存在。")
    try:
        path = _resolve_log_path(LOGS_DIR / relative_path, LOGS_DIR.resolve())
    except (OSError, RuntimeError, ValueError) as exc:
        raise ModernWebUIError("日志路径无效。") from exc
    if _original_log_name(path.name) is None or not path.is_file():
        raise ModernWebUIError("日志文件不存在。")
    return relative, path


def read_log(token: str, *, max_lines: int = 300) -> dict[str, Any]:
    relative, path = log_file(token)
    max_lines = max(100, min(int(max_lines), 5_000))
    try:
        selected, truncated, skipped = _read_log_tail_lines(path, max_lines=max_lines)
    except OSError as exc:
        raise ModernWebUIError(f"读取日志失败：{exc}") from exc
    if truncated:
        marker = (
            f"… 已隐藏较早的 {skipped} 行 …"
            if skipped is not None
            else f"… 已隐藏较早的内容，仅显示最后 {max_lines} 行 …"
        )
        selected.insert(0, marker)
    return {"name": relative, "content": "\n".join(selected), "truncated": truncated}
