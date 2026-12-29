"""Shared configuration helpers for historical maintenance tasks."""

from __future__ import annotations

import re
from datetime import datetime, time as clock_time
from typing import Any, Mapping, Optional


HISTORY_MAINTENANCE_RUN_MODES = frozenset({"idle", "time_window"})
DEFAULT_HISTORY_MAINTENANCE_RUN_MODE = "idle"
DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_START = "00:00"
DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_END = "06:00"
_CLOCK_TIME_RE = re.compile(r"\d{1,2}:\d{2}")

HISTORY_MAINTENANCE_MODE = "history_maintenance"
HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE = 10
HISTORY_MAINTENANCE_STEPS = {
    "legacy_import": "读取旧历史",
    "history_data_repair": "补全历史数据",
    "legacy_supplement": "生成旧历史补充报告",
    "history_omission_scan": "扫描历史遗漏",
    "history_url_repair": "修复历史链接",
    "supplement_report_migration": "迁移已有补充报告",
    "history_html_template_convert": "转换 HTML 报告模板",
}
HISTORY_MAINTENANCE_LIMIT_STEPS = frozenset(
    {"history_data_repair", "legacy_supplement", "history_omission_scan"}
)
_MAX_TASK_PAPER_LIMIT = 2**53 - 1


def normalize_history_maintenance_task(args: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the selected steps and snapshot only parameters they use."""
    values = args.get("steps")
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(step, str) or step not in HISTORY_MAINTENANCE_STEPS for step in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError("请选择有效的历史维护项目。")
    selected = set(values)
    task: dict[str, Any] = {
        "steps": [step for step in HISTORY_MAINTENANCE_STEPS if step in selected],
        "run_mode": normalize_history_maintenance_run_mode(
            args.get("run_mode", DEFAULT_HISTORY_MAINTENANCE_RUN_MODE)
        ),
    }
    if task["run_mode"] == "time_window":
        _, start, end = resolve_history_maintenance_schedule(
            task["run_mode"], args.get("time_window_start"), args.get("time_window_end")
        )
        task.update(time_window_start=start, time_window_end=end)
    if selected & HISTORY_MAINTENANCE_LIMIT_STEPS:
        limit = args.get("max_papers_per_step")
        if type(limit) is not int:
            raise ValueError("历史维护每次处理论文数必须是非负整数（0 表示不限）")
        if limit > _MAX_TASK_PAPER_LIMIT:
            raise ValueError("每步论文上限超出有效范围。")
        task["max_papers_per_step"] = resolve_history_maintenance_paper_limit(limit)
    if "legacy_import" in selected:
        scope = args.get("import_scope")
        if scope not in ("html", "all"):
            raise ValueError("请选择旧历史导入范围。")
        task["import_scope"] = scope
    if "legacy_supplement" in selected and task.get("import_scope") != "all":
        raise ValueError("生成旧历史补充报告需要导入 HTML、JSON 和关键词。")
    if "history_html_template_convert" in selected:
        target = args.get("target_version")
        if target not in ("v1", "v2"):
            raise ValueError("请选择目标 HTML 模板 v1 或 v2。")
        task["target_version"] = target
    if set(args) - task.keys():
        raise ValueError("历史维护任务包含不适用的参数。")
    return task


def normalize_history_maintenance_run_mode(value: object) -> str:
    """Validate one persisted maintenance scheduling mode."""
    if not isinstance(value, str):
        raise ValueError(
            "history_maintenance.run_mode 必须是 idle 或 time_window"
        )
    normalized = value.strip().lower()
    if normalized not in HISTORY_MAINTENANCE_RUN_MODES:
        raise ValueError(
            "history_maintenance.run_mode 必须是 idle 或 time_window"
        )
    return normalized


def normalize_history_maintenance_clock_time(value: object, *, field: str) -> str:
    """Normalize a portable ``HH:MM`` time value used by the scheduler."""
    if not isinstance(value, str) or not _CLOCK_TIME_RE.fullmatch(value.strip()):
        raise ValueError(f"{field} 必须是 HH:MM 格式")
    hour, minute = (int(part) for part in value.strip().split(":"))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"{field} 超出有效时间范围")
    return f"{hour:02d}:{minute:02d}"


def resolve_history_maintenance_schedule(
    run_mode: object = DEFAULT_HISTORY_MAINTENANCE_RUN_MODE,
    time_window_start: object = DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_START,
    time_window_end: object = DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_END,
) -> tuple[str, str, str]:
    """Return the normalized history-maintenance scheduling configuration.

    A window whose endpoints are equal is deliberately rejected instead of
    treating it as either an empty or all-day period.  Cross-midnight windows
    (for example ``22:00`` to ``06:00``) are valid.
    """
    normalized_mode = normalize_history_maintenance_run_mode(run_mode)
    normalized_start = normalize_history_maintenance_clock_time(
        time_window_start, field="history_maintenance.time_window_start"
    )
    normalized_end = normalize_history_maintenance_clock_time(
        time_window_end, field="history_maintenance.time_window_end"
    )
    if normalized_start == normalized_end:
        raise ValueError(
            "history_maintenance.time_window_start 与 "
            "history_maintenance.time_window_end 不能相同"
        )
    return normalized_mode, normalized_start, normalized_end


def history_maintenance_window_is_open(
    now: datetime | clock_time,
    time_window_start: object = DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_START,
    time_window_end: object = DEFAULT_HISTORY_MAINTENANCE_TIME_WINDOW_END,
) -> bool:
    """Whether a local clock instant is inside a configured maintenance window."""
    if not isinstance(now, (datetime, clock_time)):
        raise TypeError("now 必须是 datetime 或 time")
    start = normalize_history_maintenance_clock_time(
        time_window_start, field="history_maintenance.time_window_start"
    )
    end = normalize_history_maintenance_clock_time(
        time_window_end, field="history_maintenance.time_window_end"
    )
    if start == end:
        raise ValueError(
            "history_maintenance.time_window_start 与 "
            "history_maintenance.time_window_end 不能相同"
        )

    current_minutes = now.hour * 60 + now.minute
    start_hour, start_minute = (int(part) for part in start.split(":"))
    end_hour, end_minute = (int(part) for part in end.split(":"))
    start_minutes = start_hour * 60 + start_minute
    end_minutes = end_hour * 60 + end_minute
    if start_minutes < end_minutes:
        return start_minutes <= current_minutes < end_minutes
    return current_minutes >= start_minutes or current_minutes < end_minutes


def resolve_history_maintenance_paper_limit(paper_limit: Optional[int] = None) -> int:
    """Return a validated historical-maintenance cap; zero means unlimited."""
    if paper_limit is None:
        # This helper is also used by config validation in the thin WebUI
        # image.  Keep the settings import lazy so pure schedule helpers do
        # not pull in the full worker configuration (or create an import loop).
        from config import settings

        paper_limit = getattr(
            settings,
            "HISTORY_MAINTENANCE_MAX_PAPERS_PER_RUN",
            getattr(settings, "DAILY_MAX_PAPERS_PER_RUN", 0),
        )
    if (
        isinstance(paper_limit, bool)
        or not isinstance(paper_limit, int)
        or paper_limit < 0
    ):
        raise ValueError("历史维护每次处理论文数必须是非负整数（0 表示不限）")
    return paper_limit
