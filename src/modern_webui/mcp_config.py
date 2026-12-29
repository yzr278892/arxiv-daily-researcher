"""Allowlisted WebUI configuration for MCP clients."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import Any, Callable
from uuid import UUID

from jsonschema import Draft202012Validator

from utils.config_io import (
    ConfigMigrationError,
    flatten_config_dict,
    legacy_config_path,
    read_config_json,
    validate_config_document,
)
from utils.source_registry import builtin_extra_source_definitions
from utils.webdav_sync import validate_cron_schedule

from . import backend
from .arxiv_categories import ARXIV_CATEGORIES
from .mcp_common import (
    DEFAULT_PAGE_CHARS,
    MAX_RESULT_BYTES,
    TEXT_PAGE_PROPERTIES,
    McpError,
    page_position,
    result_json,
    result_size,
    spec as _spec,
    text_page,
)

_CATEGORIES = {
    "keywords": ("configuration", "关键词"),
    "data_sources": ("configuration", "数据源"),
    "scoring": ("configuration", "评分"),
    "zotero": ("configuration", "Zotero"),
    "api": ("configuration", "API"),
    "notifications": ("configuration", "通知"),
    "advanced": ("configuration", "高级设置"),
    "daily_research": ("run", "每日研究"),
    "trend_tasks": ("run", "趋势任务"),
    "keyword_tracker": ("run", "关键词趋势追踪"),
    "favorites": ("content", "收藏"),
    "backup_sync": ("system", "备份与同步"),
    "history_tasks": ("system", "历史维护"),
}
_CONFIG_ROLES = frozenset({"owner", "advanced", "user"})
_BOOL = {"type": "boolean"}
_CLOCK = {"type": "string", "pattern": r"^([01][0-9]|2[0-3]):[0-5][0-9]$"}
_TEXT = {"type": "string", "maxLength": 12000, "pattern": r"^[^\x00]*$"}
_SOURCE_CODES = {
    "type": "array", "maxItems": 102, "uniqueItems": True,
    "items": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{1,63}$"},
}
_DOMAIN_CODES = {
    "type": "array", "maxItems": len(ARXIV_CATEGORIES), "uniqueItems": True,
    "items": {"type": "string", "enum": list(ARXIV_CATEGORIES)},
}
_SOURCE_PATHS = frozenset({
    "data_sources.enabled", "data_sources.extra_sources.enabled", "data_sources.extra_sources.prl_selected",
})
_STRATEGY_PREFIX = "scoring_settings.strategy."
_MISSING = object()
_SAFE_MODEL = re.compile(r"[A-Za-z0-9_.:@/+\-]{1,256}\Z")
_RECEIPT_LIFETIME = 7 * 24 * 60 * 60


def _number(minimum: int | float, maximum: int | float | None = None, *, integer: bool = False) -> dict:
    schema = {"type": "integer" if integer else "number", "minimum": minimum}
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


def _int(minimum: int, maximum: int | None = None) -> dict:
    return _number(minimum, maximum, integer=True)


def _enum(*values: str) -> dict:
    return {"type": "string", "enum": list(values)}


def _entries(key: str, value: str, maximum: int | None = None) -> dict:
    return {
        "type": "array", "maxItems": 100, "items": {
            "type": "object", "additionalProperties": False, "required": [key, value],
            "properties": {
                key: {"type": "string", "maxLength": 500, "pattern": r"^(?=[^\x00]*\S)[^\x00]+$"},
                value: _number(0, maximum),
            },
        },
    }


@dataclass(frozen=True)
class _Field:
    category: str
    flat_key: str
    description: str
    schema: dict
    effect: str = "next_run"
    read: Callable[[dict], Any] | None = None


def _field(
    category: str,
    flat_key: str,
    description: str,
    schema: dict,
    *,
    effect: str = "next_run",
    read: Callable[[dict], Any] | None = None,
) -> _Field:
    return _Field(category, flat_key, description, schema, effect, read)


def _safe_label(value: Any) -> str:
    if isinstance(value, str) and _SAFE_MODEL.fullmatch(value) and "://" not in value:
        return value
    return ""


def _role_bindings(flat: dict) -> dict:
    workspace = flat.get("llm_workspace") or {}
    return {
        role: {
            "auth_mode": values["auth_mode"],
            "provider_id": values["provider_id"],
            "model": _safe_label(values["model"]),
        }
        for role, values in workspace.get("roles", {}).items()
    }


def _provider_metadata(flat: dict) -> list:
    workspace = flat.get("llm_workspace") or {}
    return [
        {"id": provider["id"], "models": [model for value in provider["models"] if (model := _safe_label(value))]}
        for provider in workspace.get("api_providers", [])
    ]


_FIELDS = {
    "keywords.research_context": _field("keywords", "research_context", "研究背景", _TEXT),
    "keywords.primary_keywords.entries": _field("keywords", "primary_keyword_entries", "主关键词及权重", _entries("keyword", "weight", 1)),
    "keywords.negative_keywords.entries": _field("keywords", "negative_keyword_entries", "不关注关键词及扣分权重", _entries("keyword", "weight", 1)),
    "keywords.enable_reference_extraction": _field("keywords", "enable_reference_extraction", "启用参考文献关键词提取", _BOOL),
    "keywords.reference_keywords_config.max_keywords": _field("keywords", "max_reference_keywords", "参考文献最多关键词数量", _int(1, 50)),
    "keywords.reference_keywords_config.similarity_threshold": _field("keywords", "similarity_threshold", "参考文献关键词相似度阈值", _number(0, 1)),
    "data_sources.enabled": _field("data_sources", "enabled_sources", "启用的数据源代码", _SOURCE_CODES),
    "data_sources.extra_sources.enabled": _field("data_sources", "extra_sources_enabled", "启动额外数据源", _BOOL),
    "data_sources.extra_sources.prl_selected": _field("data_sources", "extra_source_prl_selected", "选择内置 PRL 来源", _BOOL),
    "data_sources.reports_by_source": _field("data_sources", "reports_by_source", "按数据源分类整理报告", _BOOL),
    "target_domains.domains": _field("data_sources", "domains", "arXiv 分类", _DOMAIN_CODES),
    "data_sources.arxiv.fetch_timeout_seconds": _field("data_sources", "arxiv_fetch_timeout_seconds", "arXiv 请求超时（秒）", _int(30, 1800)),
    "data_sources.arxiv.announcement_lookback_grace_days": _field("data_sources", "arxiv_announcement_lookback_grace_days", "arXiv 公告回看宽限（天）", _int(0, 30)),
    "data_sources.huggingface_papers.availability_lag_days": _field("data_sources", "huggingface_papers_availability_lag_days", "Hugging Face 可用性滞后（天）", _int(0, 30)),
    "data_sources.huggingface_papers.lookback_grace_days": _field("data_sources", "huggingface_papers_lookback_grace_days", "Hugging Face 回看宽限（天）", _int(0, 30)),
    "data_sources.huggingface_papers.request_timeout_seconds": _field("data_sources", "huggingface_papers_request_timeout_seconds", "Hugging Face 请求超时（秒）", _int(5, 600)),
    "data_sources.huggingface_papers.request_interval_seconds": _field("data_sources", "huggingface_papers_request_interval_seconds", "Hugging Face 请求间隔（秒）", _number(0, 60)),
    "scoring_settings.strategy.id": _field("scoring", "score_strategy", "评分策略", _enum(
        "core_relevance_v2", "legacy_weighted_keyword_v1", "weighted_keyword_with_penalties_v1", "learned_preference_v1",
    )),
    "scoring_settings.strategy.core_relevance_threshold": _field("scoring", "core_relevance_threshold", "核心相关性门槛", _number(0, 100)),
    "scoring_settings.strategy.core_keyword_min_score": _field("scoring", "core_keyword_min_score", "核心词强匹配门槛", _number(0, 100)),
    "scoring_settings.strategy.reference_ranking_weight": _field("scoring", "reference_ranking_weight", "参考词排序系数", _number(0, 5)),
    "scoring_settings.strategy.learned_weight_dampening": _field("scoring", "learned_weight_dampening", "学习权重衰减系数", _number(0, 1)),
    "scoring_settings.strategy.learned_term_weight_cap": _field("scoring", "learned_term_weight_cap", "学习单项限幅", _number(0.1, 10)),
    "scoring_settings.keyword_relevance_score.max_score_per_keyword": _field("scoring", "max_score_per_keyword", "每个关键词最高得分", _int(1, 100)),
    "scoring_settings.passing_score_formula.base_score": _field("scoring", "passing_score_base", "基础分", _number(0, 100)),
    "scoring_settings.passing_score_formula.weight_coefficient": _field("scoring", "passing_score_weight_coefficient", "权重系数", _number(0, 20)),
    "scoring_settings.author_bonus.enabled": _field("scoring", "enable_author_bonus", "启用作者加分", _BOOL),
    "scoring_settings.author_bonus.entries": _field("scoring", "author_bonus_entries", "作者及加分", _entries("author", "points", 20)),
    "zotero_keywords.enabled": _field("zotero", "zotero_keywords_enabled", "启用 Zotero 关键词提取", _BOOL),
    "zotero_keywords.auto_sync_enabled": _field("zotero", "zotero_auto_sync_enabled", "每周自动同步", _BOOL, effect="scheduler_dependent"),
    "zotero_keywords.max_papers_per_sync": _field("zotero", "zotero_max_papers_per_sync", "每次最多读取论文数量", _int(1, 2000)),
    "zotero_keywords.max_terms_per_item": _field("zotero", "zotero_max_terms_per_item", "每篇文献关键词上限", _int(1, 50)),
    "llm_workspace.roles": _field("api", "", "当前供应商角色与模型", {"type": "object"}, read=_role_bindings),
    "llm_workspace.api_providers": _field("api", "", "供应商标识与常用模型", {"type": "array"}, read=_provider_metadata),
    "notifications.enabled": _field("notifications", "notifications_enabled", "启用通知", _BOOL),
    "notifications.on_success": _field("notifications", "notify_on_success", "任务成功通知", _BOOL),
    "notifications.on_failure": _field("notifications", "notify_on_failure", "任务失败通知", _BOOL),
    "notifications.attach_reports": _field("notifications", "notify_attach_reports", "附加报告文件", _BOOL),
    "notifications.top_n": _field("notifications", "notification_top_n", "通知中展示论文数量", _int(1, 50)),
    "pdf_parser.mode": _field("advanced", "pdf_parser_mode", "PDF 解析器模式", _enum("pymupdf", "mineru")),
    "pdf_parser.mineru_model_version": _field("advanced", "mineru_model_version", "MinerU 模型版本", _enum("pipeline", "vlm")),
    "pdf_parser.download_max_bytes": _field("advanced", "pdf_download_max_bytes", "PDF 下载大小上限（字节）", _int(1048576, 1024**3)),
    "concurrency.enabled": _field("advanced", "concurrency_enabled", "启用并发处理", _BOOL),
    "concurrency.workers": _field("advanced", "concurrency_workers", "工作线程数", _int(1, 10)),
    "llm_request_pool.enabled": _field("advanced", "llm_request_pool_enabled", "启用 LLM 请求池", _BOOL),
    "llm_request_pool.requests_per_minute": _field("advanced", "llm_requests_per_minute", "每分钟 LLM 请求数", _int(1, 600)),
    "llm_request_pool.log_slow_wait_seconds": _field("advanced", "llm_request_pool_log_slow_wait_seconds", "慢等待日志阈值（秒）", _number(0, 120)),
    "token_tracking.enabled": _field("advanced", "token_tracking_enabled", "Token 用量追踪", _BOOL),
    "auto_update.enabled": _field("advanced", "auto_update_enabled", "检查新版本并通知", _BOOL),
    "keyword_tracker.enabled": _field("keyword_tracker", "keyword_tracker_enabled", "启用关键词追踪", _BOOL),
    "keyword_tracker.normalization.enabled": _field("keyword_tracker", "keyword_normalization_enabled", "AI 归一化", _BOOL),
    "keyword_tracker.normalization.batch_size": _field("keyword_tracker", "keyword_normalization_batch_size", "归一化批次大小", _int(5, 100)),
    "keyword_tracker.normalization.llm_role": _field("keyword_tracker", "keyword_normalization_llm_role", "归一化使用的 LLM", _enum("cheap", "smart")),
    "keyword_tracker.trend_view.default_days": _field("keyword_tracker", "keyword_trend_default_days", "关键词趋势默认天数", _int(1, 3650)),
    "keyword_tracker.charts.bar_chart.top_n": _field("keyword_tracker", "keyword_chart_top_n", "柱状图 Top-N", _int(5, 50)),
    "keyword_tracker.charts.trend_chart.top_n": _field("keyword_tracker", "keyword_trend_top_n", "趋势图 Top-N", _int(3, 20)),
    "keyword_tracker.report.enabled": _field("keyword_tracker", "keyword_report_enabled", "启用关键词趋势报告", _BOOL),
    "keyword_tracker.report.frequency": _field("keyword_tracker", "keyword_report_frequency", "关键词趋势报告频率", _enum("daily", "weekly", "monthly", "always")),
    "retry.max_attempts": _field("advanced", "retry_max_attempts", "最大重试次数", _int(1, 10)),
    "retry.min_wait": _field("advanced", "retry_min_wait", "最短重试等待（秒）", _int(1, 60)),
    "retry.max_wait": _field("advanced", "retry_max_wait", "最长重试等待（秒）", _int(5, 300)),
    "run_lock.max_age_hours": _field("advanced", "run_lock_max_age_hours", "运行锁超龄告警阈值（小时）", _int(1, 168)),
    "logging.rotation_type": _field("advanced", "log_rotation_type", "日志轮转方式", _enum("time", "size")),
    "logging.keep_days": _field("advanced", "log_keep_days", "日志保留天数", _int(1, 365)),
    "proxy.enabled": _field("advanced", "", "网络代理启用状态", _BOOL, read=lambda flat: flat["proxy_enabled"]),
    "report_preview.preload_enabled": _field("advanced", "report_preload_enabled", "启用报告预加载", _BOOL, effect="next_report_list"),
    "report_preview.preload_count": _field("advanced", "report_preload_count", "每组预加载份数", _int(1, 500), effect="next_report_list"),
    "daily_research.enable_deep_analysis": _field("daily_research", "daily_enable_deep_analysis", "启用每日深度分析", _BOOL),
    "daily_research.max_papers_per_run": _field("daily_research", "daily_max_papers_per_run", "本次最多处理论文数（0 不限）", _int(0, 100000)),
    "daily_research.run_time": _field("daily_research", "daily_run_time", "每日运行时间", _CLOCK, effect="scheduler_dependent"),
    "report_settings.enable_html_report": _field("daily_research", "enable_html_report", "生成 HTML 报告", _BOOL),
    "report_settings.enable_markdown_report": _field("daily_research", "enable_markdown_report", "生成 Markdown 报告", _BOOL),
    "report_settings.html_report_template_v2": _field("daily_research", "html_report_template_v2", "使用新版 HTML 报告模板 v2", _BOOL),
    "scoring_settings.include_all_in_report": _field("daily_research", "include_all_in_report", "报告包含全部论文", _BOOL),
    "trend_research.default_date_range_days": _field("trend_tasks", "trend_default_date_range_days", "默认日期范围（天）", _int(30, 3650)),
    "trend_research.max_results": _field("trend_tasks", "trend_max_results", "趋势最多结果数", _int(10, 5000)),
    "trend_research.sort_order": _field("trend_tasks", "trend_sort_order", "趋势报告排序", _enum("ascending", "descending")),
    "trend_research.report_position": _field("trend_tasks", "trend_report_position", "综合分析在趋势报告的位置", _enum("beginning", "end")),
    "trend_research.generate_tldr": _field("trend_tasks", "trend_generate_tldr", "为每篇趋势论文生成 TL;DR", _BOOL),
    "trend_research.tldr_batch_size": _field("trend_tasks", "trend_tldr_batch_size", "TL;DR 批大小", _int(1, 50)),
    "trend_research.output_formats": _field("trend_tasks", "trend_output_formats", "趋势报告输出格式", {
        "type": "array", "minItems": 1, "maxItems": 2, "uniqueItems": True, "items": _enum("markdown", "html"),
    }),
    "trend_research.analysis_prompt": _field("trend_tasks", "trend_analysis_prompt", "趋势任务综合分析提示词", _TEXT),
    "favorites.auto_favorite_qualified_papers": _field("favorites", "auto_favorite_qualified_papers", "自动收藏及格论文", _BOOL),
    "backup.enabled": _field("backup_sync", "backup_enabled", "启用自动备份", _BOOL),
    "backup.local_retention_days": _field("backup_sync", "backup_local_retention_days", "本地保存天数（0 永久保存）", _int(0, 2**31 - 1)),
    "backup.same_day_max_count": _field("backup_sync", "backup_local_same_day_max_count", "当天最多数量（0 不限）", _int(0, 2**31 - 1)),
    "webdav.enabled": _field("backup_sync", "", "WebDAV 同步启用状态", _BOOL, read=lambda flat: flat["webdav_enabled"]),
    "webdav.sync_mode": _field("backup_sync", "", "WebDAV 同步时机", _enum("manual", "scheduled", "after_report"), read=lambda flat: flat["webdav_sync_mode"]),
    "webdav.sync_configs": _field("backup_sync", "", "WebDAV 同步配置文件", _BOOL, read=lambda flat: flat["webdav_sync_configs"]),
    "webdav.sync_history": _field("backup_sync", "", "WebDAV 同步历史数据", _BOOL, read=lambda flat: flat["webdav_sync_history"]),
    "webdav.sync_keywords": _field("backup_sync", "", "WebDAV 同步关键词数据", _BOOL, read=lambda flat: flat["webdav_sync_keywords"]),
    "webdav.sync_reports": _field("backup_sync", "", "WebDAV 同步报告文件", _BOOL, read=lambda flat: flat["webdav_sync_reports"]),
    "history_maintenance.max_papers_per_run": _field("history_tasks", "history_maintenance_max_papers_per_run", "历史维护每次处理论文数（0 不限）", _int(0, 2**53 - 1)),
    "history_maintenance.run_mode": _field("history_tasks", "history_maintenance_run_mode", "历史维护运行时机", _enum("idle", "time_window"), effect="scheduler_dependent"),
    "history_maintenance.time_window_start": _field("history_tasks", "history_maintenance_time_window_start", "历史维护允许时段起始时间", _CLOCK, effect="scheduler_dependent"),
    "history_maintenance.time_window_end": _field("history_tasks", "history_maintenance_time_window_end", "历史维护允许时段结束时间", _CLOCK, effect="scheduler_dependent"),
}
for _en, _zh in [("high", "高"), ("medium", "中"), ("low", "低")]:
    _prefix = f"keywords.reference_keywords_config.weight_distribution.{_en}_importance"
    _FIELDS[f"{_prefix}.weight"] = _field("keywords", f"ref_weight_{_en}", f"{_zh}重要度权重", _number(0, 5))
    _FIELDS[f"{_prefix}.count"] = _field("keywords", f"ref_count_{_en}", f"{_zh}重要度数量", _int(0, 20))

for _name, _zh in [("manual", "手填"), ("reference", "参考文献"), ("zotero", "Zotero")]:
    _FIELDS[f"scoring_settings.keyword_library_sources.{_name}"] = _field("scoring", f"use_{_name}_keyword_library", f"使用{_zh}词库", _BOOL)

for _channel, _flat_channel, _label in [
    ("email", "email", "邮件"), ("wechat_work", "wechat", "企业微信"),
    ("dingtalk", "dingtalk", "钉钉"), ("telegram", "telegram", "Telegram"),
    ("slack", "slack", "Slack"), ("generic_webhook", "generic_webhook", "通用 Webhook"),
]:
    _FIELDS[f"notifications.channels.{_channel}.enabled"] = _field(
        "notifications", f"notify_{_flat_channel}_enabled", f"启用{_label}通知", _BOOL,
    )

_FIELD_PATH = {"type": "string", "enum": list(_FIELDS)}
_READ_ARGS = {
    "category": _enum(*_CATEGORIES),
    "paths": {"type": "array", "items": _FIELD_PATH, "uniqueItems": True, "minItems": 1, "maxItems": len(_FIELDS)},
}
_EDIT_ARGS = {
    "expected_revision": {"type": "string", "minLength": 1, "maxLength": 128},
    "changes": {
        "type": "array", "minItems": 1, "maxItems": len(_FIELDS),
        "items": {
            "type": "object", "properties": {"path": _FIELD_PATH, "value": {}},
            "required": ["path", "value"], "additionalProperties": False,
        },
    },
}
TOOLS = [
    _spec("get_config_schema", "查看 WebUI 配置字段", "按 WebUI 页面发现可用配置字段、约束、写入权限和生效时机。", "config:read", _READ_ARGS),
    _spec("get_config", "读取 WebUI 配置", "读取指定页面或字段的有效值和配置版本。", "config:read",
          {**_READ_ARGS, **TEXT_PAGE_PROPERTIES}),
    _spec("preview_config_changes", "预览配置修改", "校验待保存字段及配置版本，返回规范化后的差异和生效时机。", "config:write",
          {**_EDIT_ARGS, **TEXT_PAGE_PROPERTIES}, _EDIT_ARGS),
    _spec(
        "apply_config_changes", "保存配置修改", "按配置版本原子保存指定字段。同一令牌可用相同请求编号和内容重试并获取原回执。",
        "config:write", {**_EDIT_ARGS, "request_id": {"type": "string", "format": "uuid"}},
        (*_EDIT_ARGS, "request_id"), write=True,
    ),
]
_TOOL_VALIDATORS = {item["name"]: Draft202012Validator(item["input_schema"]) for item in TOOLS}
_FIELD_VALIDATORS = {path: Draft202012Validator(field.schema) for path, field in _FIELDS.items()}
_SOURCE_BUILTINS = {value["code"]: value for value in builtin_extra_source_definitions()}
_COUPLED_ENTRIES = {
    "keywords.primary_keywords.entries": "keywords.primary_keywords.keywords",
    "keywords.negative_keywords.entries": "keywords.negative_keywords.keywords",
    "scoring_settings.author_bonus.entries": "scoring_settings.author_bonus.expert_authors",
}


def _config_file() -> tuple[Path, tuple]:
    current = backend.DEFAULT_CONFIG_PATH
    for path in (current, legacy_config_path()):
        try:
            observed = path.stat()
        except FileNotFoundError:
            continue
        if not S_ISREG(observed.st_mode):
            raise McpError("CONFIG_UNAVAILABLE", "当前配置文件无法读取。")
        return path, (path == current, *backend._report_file_revision(observed))
    return current, ("missing",)


def _revision(stamp: tuple) -> str:
    return "cfg-" + hashlib.sha256(repr(stamp).encode()).hexdigest()


def config_revision() -> str:
    """Return the shared WebUI/MCP revision without reading or migrating files."""
    try:
        return _revision(_config_file()[1])
    except OSError:
        raise McpError("CONFIG_UNAVAILABLE", "当前配置版本无法读取。", True) from None


def _snapshot() -> tuple[str, dict, dict]:
    try:
        for _ in range(3):
            path, stamp = _config_file()
            document = read_config_json(path)
            if (path, stamp) == _config_file():
                return _revision(stamp), document, flatten_config_dict(document)
    except (AttributeError, ConfigMigrationError, OSError, ValueError, TypeError):
        raise McpError("CONFIG_UNAVAILABLE", "当前配置无法读取，请在 WebUI 检查设置。", True) from None
    raise McpError("CONFIG_UNAVAILABLE", "配置正在变动，请重试。", True)


def _value(field: _Field, flat: dict) -> Any:
    return field.read(flat) if field.read is not None else flat[field.flat_key]


def _selected_paths(args: dict) -> list[str]:
    category = args.get("category")
    paths = args.get("paths")
    if not paths:
        return [path for path, field in _FIELDS.items() if not category or field.category == category]
    # Older clients can still pair an explicit keyword tracker path with its former category.
    accepted = {category, "keyword_tracker"} if category == "advanced" else {category}
    if category and any(_FIELDS[path].category not in accepted for path in paths):
        raise McpError("INVALID_ARGUMENT", "请选择所属页面中的配置字段。")
    return paths


def _catalog(args: dict, flat: dict) -> dict:
    fields = []
    for path in _selected_paths(args):
        field = _FIELDS[path]
        schema = field.schema
        rules = []
        if path == "data_sources.enabled":
            available = {"arxiv", "prl", *_SOURCE_BUILTINS, *(row["code"] for row in flat["extra_source_definitions"])}
            schema = {**schema, "items": _enum(*sorted(available))}
            rules.append("列表表示完整启用范围。额外来源受总开关与已有自定义来源约束。")
        if path == "daily_research.run_time":
            rules.append("容器内的 Worker 定时任务在重启后读取新时间。宿主机调度时间由其调度器控制。")
        fields.append({
            "path": path, "category": field.category, "description": field.description,
            "editable": field.read is None, "value_schema": schema, "effect": field.effect, "rules": rules,
        })
    selected_categories = {field["category"] for field in fields}
    categories = [
        {"id": key, "navigation": nav, "label": name}
        for key, (nav, name) in _CATEGORIES.items() if key in selected_categories
    ]
    return {"categories": categories, "fields": fields}


def _require_access(actor: dict, scope: str) -> None:
    if actor.get("role") not in _CONFIG_ROLES or scope not in actor.get("scopes", ()):
        raise McpError("FORBIDDEN", "当前令牌没有配置操作权限。")


def _approve_changes(changes: list) -> dict:
    approved = {}
    for item in changes:
        path, value = item["path"], item["value"]
        field = _FIELDS[path]
        if field.read is not None:
            raise McpError("FORBIDDEN", "请在 WebUI 管理此字段。", path=path)
        if path in approved:
            raise McpError("INVALID_ARGUMENT", "每个配置字段只能出现一次。", path=path)
        if not _FIELD_VALIDATORS[path].is_valid(value):
            raise McpError("INVALID_ARGUMENT", "字段值超出该字段允许的类型或范围。", path=path)
        # JSON Schema's integer type also accepts 1.0. The settings builder
        # expects actual integers for run limits, and JS clients may send 1.0.
        if field.schema.get("type") == "integer":
            value = int(value)
        try:
            json.dumps(value, allow_nan=False)
        except (ValueError, TypeError):
            raise McpError("INVALID_ARGUMENT", "配置值必须使用有限的 JSON 数值。", path=path) from None
        approved[path] = value
    return approved


def _get_path(doc: dict, path: str) -> Any:
    value = doc
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            return _MISSING
        value = value[key]
    return value


def _copy_path(dest: dict, source: dict, path: str) -> None:
    *parents, key = path.split(".")
    value = _get_path(source, path)
    if value is _MISSING:
        for parent in parents:
            dest = dest.get(parent, {})
        dest.pop(key, None)
        return
    for parent in parents:
        dest = dest.setdefault(parent, {})
    dest[key] = deepcopy(value)


def _normalized_source_updates(flat: dict, approved: dict, incoming: dict) -> None:
    old_defs = {row["code"]: row for row in flat["extra_source_definitions"]}
    extra_enabled = approved.get("data_sources.extra_sources.enabled", flat["extra_sources_enabled"])
    requested = approved.get("data_sources.enabled")
    if requested is None:
        incoming["enabled_sources"] = flat["enabled_sources"]
        incoming["extra_source_prl_selected"] = approved.get(
            "data_sources.extra_sources.prl_selected", flat["extra_source_prl_selected"]
        )
    else:
        available = {"arxiv", "prl", *_SOURCE_BUILTINS, *old_defs}
        if set(requested) - available:
            raise McpError("INVALID_ARGUMENT", "请选择本实例提供的数据源代码。", path="data_sources.enabled")
        incoming["enabled_sources"] = requested
        # Treat arXiv-only selection as removal of the extra group unless
        # explicitly configured as temporarily disabled in the same batch.
        if "data_sources.extra_sources.enabled" not in approved:
            extra_enabled = bool(set(requested) - {"arxiv"})
        selected_prl = "prl" in requested if extra_enabled else flat["extra_source_prl_selected"]
        incoming["extra_source_prl_selected"] = approved.get("data_sources.extra_sources.prl_selected", selected_prl)
        if extra_enabled:
            # A custom source definition can only be edited in the WebUI.
            selected_codes = set(requested)
            definitions = [
                row for code, row in old_defs.items()
                if code in selected_codes or code not in _SOURCE_BUILTINS or row != _SOURCE_BUILTINS[code]
            ]
            definitions.extend(_SOURCE_BUILTINS[code] for code in requested if code in _SOURCE_BUILTINS and code not in old_defs)
            incoming["extra_source_definitions"] = definitions
    incoming["extra_sources_enabled"] = extra_enabled
    incoming.setdefault("extra_source_definitions", list(old_defs.values()))


def _prepare_changes(doc: dict, flat: dict, approved: dict) -> tuple[dict, list]:
    incoming = {_FIELDS[path].flat_key: value for path, value in approved.items()}
    updates_sources = bool(approved.keys() & _SOURCE_PATHS)
    if updates_sources:
        _normalized_source_updates(flat, approved, incoming)
    # An absent strategy means legacy scoring. Preserve that default unless
    # the request changes a strategy setting.
    strategy_updates = [path for path, value in approved.items() if path.startswith(_STRATEGY_PREFIX) and flat[_FIELDS[path].flat_key] != value]
    if strategy_updates:
        incoming["score_strategy_explicit"] = True

    candidate = deepcopy(doc)
    try:
        canonical = backend._prepare_config_update(flat, incoming, persisted=doc)
        normalized = flatten_config_dict(canonical)
        for path in approved.keys() - _SOURCE_PATHS:
            if _value(_FIELDS[path], flat) == _value(_FIELDS[path], normalized):
                continue
            _copy_path(candidate, canonical, path)
            if path in _COUPLED_ENTRIES:
                _copy_path(candidate, canonical, _COUPLED_ENTRIES[path])
        if strategy_updates and not flat["score_strategy_explicit"]:
            _copy_path(candidate, canonical, "scoring_settings.strategy.id")

        if updates_sources:
            source_state_changed = any(_value(_FIELDS[path], flat) != _value(_FIELDS[path], normalized) for path in _SOURCE_PATHS)
            if source_state_changed or flat["extra_source_definitions"] != normalized["extra_source_definitions"]:
                for path in (
                    "data_sources.enabled", "data_sources.journals", "data_sources.extra_sources.enabled",
                    "data_sources.extra_sources.definitions", "data_sources.extra_sources.prl_selected",
                ):
                    _copy_path(candidate, canonical, path)
        # Preserve the old history limit when a legacy file lets it inherit
        # the daily cap and the caller changes only the daily cap.
        daily_limit = "daily_research.max_papers_per_run"
        history_limit = "history_maintenance.max_papers_per_run"
        if daily_limit in approved and history_limit not in approved and _get_path(doc, history_limit) is _MISSING:
            if normalized["daily_max_papers_per_run"] != flat["daily_max_papers_per_run"]:
                _copy_path(candidate, canonical, history_limit)

        validate_config_document(candidate)
        if candidate.get("webdav", {}).get("sync_mode") == "scheduled":
            schedule = candidate["webdav"]["cron_schedule"]
            candidate["webdav"]["cron_schedule"] = validate_cron_schedule(schedule)
        after = flatten_config_dict(candidate)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise McpError("INVALID_ARGUMENT", "这组修改未通过 WebUI 配置校验。") from None

    if updates_sources:
        if not after["enabled_sources"]:
            raise McpError("INVALID_ARGUMENT", "至少保留一个启用的数据源。", path="data_sources.enabled")
        for path in _SOURCE_PATHS & approved.keys():
            desired = approved[path]
            actual = _value(_FIELDS[path], after)
            equal = set(desired) == set(actual) if path == "data_sources.enabled" else desired == actual
            if not equal:
                raise McpError("INVALID_ARGUMENT", "额外数据源总开关、PRL 选择或已有自定义来源与本次启用范围冲突。", path=path)
    if ("retry.min_wait" in approved or "retry.max_wait" in approved) and after["retry_min_wait"] > after["retry_max_wait"]:
        raise McpError("INVALID_ARGUMENT", "最短重试等待时间应小于或等于最长等待时间。", path="retry.min_wait")
    if (strategy_updates or "scoring_settings.keyword_relevance_score.max_score_per_keyword" in approved) and (
        after["score_strategy"] == "core_relevance_v2"
        and max(after["core_relevance_threshold"], after["core_keyword_min_score"]) > after["max_score_per_keyword"]
    ):
        raise McpError("INVALID_ARGUMENT", "核心相关性门槛和强匹配门槛不得高于每个关键词最高得分。")
    if ("target_domains.domains" in approved or updates_sources) and "arxiv" in after["enabled_sources"] and not after["domains"]:
        raise McpError("INVALID_ARGUMENT", "启用 arXiv 时至少选择一个分类。", path="target_domains.domains")

    affected = dict.fromkeys((*approved, *(path for path in _FIELDS if updates_sources and path in _SOURCE_PATHS)))
    diff = [
        {"path": path, "before": _value(_FIELDS[path], flat), "after": _value(_FIELDS[path], after),
         "effect": _FIELDS[path].effect}
        for path in affected if _value(_FIELDS[path], flat) != _value(_FIELDS[path], after)
    ]
    return candidate, diff


def _check_revision(expected: str, current: str) -> None:
    if expected != current:
        raise McpError(
            "REVISION_CONFLICT", "配置已更新，请重新读取并核对后再保存。", True, current_revision=current,
        )


def _digest(document: Any) -> str:
    data = json.dumps(document, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def _receipts_path() -> Path:
    return backend.DEFAULT_CONFIG_PATH.parent / ".mcp-config-receipts.sqlite3"


@contextmanager
def _receipts():
    path = _receipts_path()
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL
    try:
        os.close(os.open(path, flags, 0o600))
    except FileExistsError:
        if not S_ISREG(path.lstat().st_mode):
            raise OSError("MCP config receipts path must be a regular file")
    connection = sqlite3.connect(path, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS config_receipts (
                    token_id TEXT NOT NULL, request_id TEXT NOT NULL,
                    request_digest TEXT NOT NULL, base_digest TEXT NOT NULL,
                    target_digest TEXT NOT NULL, response TEXT NOT NULL,
                    status TEXT NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY (token_id, request_id)
                )
            """)
        yield connection
    finally:
        connection.close()


def _reconcile_receipts(connection: sqlite3.Connection, revision: str, current_digest: str) -> None:
    rows = connection.execute(
        "SELECT token_id, request_id, response, base_digest, target_digest FROM config_receipts WHERE status = 'pending'"
    ).fetchall()
    with connection:
        for row in rows:
            if row["target_digest"] == current_digest:
                response = json.loads(row["response"])
                response["revision"] = revision
                connection.execute(
                    "UPDATE config_receipts SET status = 'completed', response = ? WHERE token_id = ? AND request_id = ?",
                    (json.dumps(response), row["token_id"], row["request_id"]),
                )
            elif row["base_digest"] != current_digest:
                connection.execute(
                    "UPDATE config_receipts SET status = 'superseded' WHERE token_id = ? AND request_id = ?",
                    (row["token_id"], row["request_id"]),
                )


def reconcile_config_receipts() -> None:
    """Finish interrupted MCP saves before another WebUI save. Caller holds the settings lock."""
    if not _receipts_path().exists():
        return
    try:
        revision, raw, _ = _snapshot()
        with _receipts() as connection:
            _reconcile_receipts(connection, revision, _digest(raw))
    except (McpError, OSError, sqlite3.Error, ValueError):
        # Existing WebUI saves remain available if an optional receipt is lost.
        backend.logger.warning("无法对账 MCP 配置回执")


def _apply(args: dict, actor: dict) -> dict:
    try:
        request_id = str(UUID(args["request_id"]))
    except (TypeError, ValueError):
        raise McpError("INVALID_ARGUMENT", "request_id 必须是 UUID。") from None
    try:
        with backend.settings_write_lock(backend.DEFAULT_CONFIG_PATH):
            recheck = actor.get("recheck")
            if recheck is not None:
                actor = recheck()
            _require_access(actor, "config:write")
            approved = _approve_changes(args["changes"])
            request_digest = _digest([args["expected_revision"], approved])
            revision, raw, flat = _snapshot()
            base_digest = _digest(raw)
            token_id = str(actor["token_id"])
            with _receipts() as connection:
                with connection:
                    connection.execute("DELETE FROM config_receipts WHERE updated_at < ?", (time.time() - _RECEIPT_LIFETIME,))
                _reconcile_receipts(connection, revision, base_digest)
                receipt = connection.execute(
                    "SELECT * FROM config_receipts WHERE token_id = ? AND request_id = ?", (token_id, request_id),
                ).fetchone()
                if receipt is not None:
                    if receipt["request_digest"] != request_digest:
                        raise McpError("IDEMPOTENCY_KEY_REUSED", "该请求编号已用于另一组配置修改。")
                    if receipt["status"] == "completed":
                        return json.loads(receipt["response"])
                    if receipt["status"] == "superseded":
                        raise McpError(
                            "REVISION_CONFLICT", "该保存请求已被后续配置修改覆盖，请重新读取配置。", True,
                            current_revision=revision,
                        )
                _check_revision(args["expected_revision"], revision)
                candidate, diff = _prepare_changes(raw, flat, approved)
                response = {
                    "request_id": request_id, "revision": revision, "status": "saved" if diff else "unchanged",
                    "changed": [{"path": change["path"], "effect": change["effect"]} for change in diff],
                }
                with connection:
                    connection.execute(
                        "INSERT OR REPLACE INTO config_receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (token_id, request_id, request_digest, base_digest, _digest(candidate) if diff else base_digest,
                         json.dumps(response), "pending" if diff else "completed", time.time()),
                    )
                if diff:
                    _check_revision(revision, config_revision())
                    backend._persist_settings_locked(candidate, config_path=backend.DEFAULT_CONFIG_PATH)
                    response["revision"] = config_revision()
                    with connection:
                        connection.execute(
                            "UPDATE config_receipts SET status = 'completed', response = ? WHERE token_id = ? AND request_id = ?",
                            (json.dumps(response), token_id, request_id),
                        )
                return response
    except (backend.ModernWebUIError, OSError, sqlite3.Error):
        raise McpError("CONFIG_SAVE_FAILED", "无法完成配置保存，请用相同请求编号重试。", True) from None


def _config_response(data: dict, revision: str, name: str, args: dict, actor: dict,
                     position: tuple[int, dict] | None) -> dict:
    try:
        if position is None and "max_chars" not in args and result_size(data) <= MAX_RESULT_BYTES:
            return data
        document = result_json(data)
        document.encode("utf-8")
    except UnicodeEncodeError:
        # Some legacy JSON files contain escaped surrogate code points.
        document = json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    if position is None:
        position = page_position(args, actor, name, revision)
    return text_page(
        {"revision": revision, "content_type": "application/json", "paged": True},
        document, int(args.get("max_chars", DEFAULT_PAGE_CHARS)), position, name,
    )


def call(name: str, args: dict, actor: dict) -> dict:
    read = name in {"get_config_schema", "get_config"}
    _require_access(actor, "config:read" if read else "config:write")
    validator = _TOOL_VALIDATORS.get(name)
    if validator is None or not validator.is_valid(args):
        raise McpError("INVALID_ARGUMENT", "配置工具参数无效，请查看字段结构。")
    if name == "apply_config_changes":
        return _apply(args, actor)

    revision, doc, flat = _snapshot()
    if name == "get_config_schema":
        return _catalog(args, flat)
    position = page_position(args, actor, name, revision) if "cursor" in args else None
    if name == "get_config":
        data = {
            "revision": revision,
            "settings": [{"path": path, "value": _value(_FIELDS[path], flat)} for path in _selected_paths(args)],
        }
        return _config_response(data, revision, name, args, actor, position)
    approved = _approve_changes(args["changes"])
    _check_revision(args["expected_revision"], revision)
    _, diff = _prepare_changes(doc, flat, approved)
    warnings = []
    if any(change["path"] == "daily_research.run_time" for change in diff):
        warnings.append("容器内的 Worker 定时任务在重启后读取新时间。宿主机调度时间由其调度器控制。")
    data = {"base_revision": revision, "diff": diff, "warnings": warnings}
    return _config_response(data, revision, name, args, actor, position)
