"""Move old supplement reports and update their SQLite references."""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Callable

from utils.daily_research_store import DailyResearchStore

logger = logging.getLogger(__name__)
_MIGRATION_PLAN_KEY = "supplement_report_migration_plan"
_REPORT_TIMESTAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}(?:_\d+)?)")
_SUPPLEMENT_HTML_MARKER_RE = re.compile(
    r"<(?:title|h1)\b[^>]*>[^<]*(?:Supplement\s+Report|补充报告)",
    re.IGNORECASE,
)
_SUPPLEMENT_MARKDOWN_MARKER_RE = re.compile(
    r"(?m)^#\s+.*(?:Supplement\s+Report|补充报告)", re.IGNORECASE
)


class SupplementReportMigrationError(ValueError):
    """A conflict or IO failure while relocating an old supplement."""


def read_legacy_supplement(path: Path) -> bool | None:
    """Read only the header used to identify old supplement reports."""
    try:
        with path.open("rb") as stream:
            return legacy_supplement_marked(stream.read(131_072), html=path.suffix.lower() == ".html")
    except OSError:
        return None


def legacy_supplement_marked(header: bytes, *, html: bool) -> bool:
    marker = _SUPPLEMENT_HTML_MARKER_RE if html else _SUPPLEMENT_MARKDOWN_MARKER_RE
    return bool(marker.search(header.decode("utf-8", errors="replace")))


def safe_report_source(value: object, *, fallback: str = "arxiv") -> str:
    """Return a source key safe for the source-specific report directory."""
    source = str(value or "").strip().lower()
    if re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,127}", source):
        return source
    return fallback


def report_source(path: Path, root: Path) -> str:
    """Recover the source key for daily and supplement report artifacts."""
    artifact_roots = (
        root / "daily_research" / "html",
        root / "daily_research" / "markdown",
        root / "other_reports" / "supplement" / "html",
        root / "other_reports" / "supplement" / "markdown",
    )
    for artifact_root in artifact_roots:
        try:
            relative = path.resolve().relative_to(artifact_root.resolve())
        except ValueError:
            continue
        if len(relative.parts) > 1:
            return safe_report_source(relative.parts[0])
        break
    match = re.match(r"(.+?)_Report_", path.stem, re.IGNORECASE)
    return safe_report_source(match.group(1) if match else "arxiv")


def _legacy_supplement_paths(
    root: Path, *, is_marked: Callable[[Path], bool | None], known_references: set[str]
) -> list[Path]:
    """Return supplement artifacts still stored in the legacy daily folder.

    SQLite's ``run_kind`` is authoritative when it is available.  Generated
    HTML/Markdown titles provide a portable fallback for archives created
    before the report-path ledger existed.  A detected HTML report brings its
    matching Markdown sibling along even when Markdown metadata was not saved.
    """
    known = {item.casefold() for item in known_references if item}
    daily_base = root / "daily_research"
    html_root = daily_base / "html"
    markdown_root = daily_base / "markdown"
    selected: set[Path] = set()

    def is_known_or_marked(path: Path) -> bool:
        try:
            relative = path.relative_to(root).as_posix()
        except ValueError:
            return False
        return relative.casefold() in known or bool(is_marked(path))

    if html_root.is_dir():
        for html_path in html_root.rglob("*.html"):
            if not html_path.is_file() or not is_known_or_marked(html_path):
                continue
            selected.add(html_path)
            try:
                markdown_relative = html_path.relative_to(html_root).with_suffix(".md")
            except ValueError:
                continue
            markdown_path = markdown_root / markdown_relative
            if markdown_path.is_file():
                selected.add(markdown_path)

    if markdown_root.is_dir():
        for markdown_path in markdown_root.rglob("*.md"):
            if markdown_path.is_file() and is_known_or_marked(markdown_path):
                selected.add(markdown_path)

    return sorted(selected, key=lambda item: item.as_posix())


def _supplement_filename_timestamp(path: Path) -> str:
    """Keep the old report's batch timestamp when normalising its filename."""
    match = _REPORT_TIMESTAMP_RE.search(path.stem)
    if match:
        return match.group(1)
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime(
            "%Y-%m-%d_%H-%M-%S_%f"
        )
    except OSError:
        return datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")


def _supplement_migration_target(path: Path, root: Path) -> Path:
    """Build the normalised destination for one old supplement artifact."""
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise SupplementReportMigrationError("补充报告路径不在报告目录内。") from exc
    if len(relative.parts) < 3 or relative.parts[0] != "daily_research":
        raise SupplementReportMigrationError("补充报告不在旧日报目录中。")
    report_format = relative.parts[1]
    if report_format not in {"html", "markdown"}:
        raise SupplementReportMigrationError("补充报告格式无效。")
    source = report_source(path, root)
    suffix = ".html" if report_format == "html" else ".md"
    filename = f"Supplement_Report_{_supplement_filename_timestamp(path)}{suffix}"
    return root / "other_reports" / "supplement" / report_format / source / filename


def _rollback_report_moves(moved: list[tuple[Path, Path]]) -> bool:
    """Best-effort rollback used only before SQLite references are updated."""
    complete = True
    for old_path, new_path in reversed(moved):
        try:
            if new_path.is_file() and not old_path.exists():
                os.replace(new_path, old_path)
        except OSError:
            complete = False
            logger.exception("无法回滚补充报告迁移")
    return complete


def _new_migration_plan(
    root: Path, store: DailyResearchStore | None, is_marked: Callable[[Path], bool | None]
) -> dict[str, str]:
    known_references: set[str] = set()
    if store is not None:
        try:
            known_references = {
                DailyResearchStore.normalize_report_reference(value)
                for value in store.supplement_report_paths()
            }
        except (OSError, ValueError):
            logger.warning("无法读取补充报告 SQLite 路径；将使用报告标题识别旧文件")

    sources = _legacy_supplement_paths(root, known_references=known_references, is_marked=is_marked)
    path_map = {
        source.relative_to(root).as_posix(): _supplement_migration_target(source, root).relative_to(root).as_posix()
        for source in sources
    }
    if len(path_map) != len(set(path_map.values())):
        raise SupplementReportMigrationError("补充报告迁移目标重复，请先检查旧报告文件。")
    if any(os.path.lexists(root / target) for target in path_map.values()):
        raise SupplementReportMigrationError("补充报告迁移目标已存在，未移动任何文件。")
    return path_map


def migrate_supplement_reports(
    root: Path,
    store: DailyResearchStore | None,
    *,
    is_marked: Callable[[Path], bool | None] = read_legacy_supplement,
) -> dict[str, int | bool]:
    """Move archived supplements while the caller owns its activity gates."""
    root = root.resolve()
    saved_plan = store.get_app_state(_MIGRATION_PLAN_KEY) if store is not None else None
    if saved_plan:
        try:
            path_map = json.loads(saved_plan)
        except ValueError as exc:
            raise SupplementReportMigrationError("无法读取上次补充报告迁移计划。") from exc
        if not isinstance(path_map, dict) or any(not isinstance(item, str) for item in path_map.values()):
            raise SupplementReportMigrationError("无法读取上次补充报告迁移计划。")
    else:
        path_map = _new_migration_plan(root, store, is_marked)

    plan = [(root / old, root / new) for old, new in path_map.items()]
    remaining = []
    for source, target in plan:
        if not all(path.resolve().is_relative_to(root) for path in (source, target)):
            raise SupplementReportMigrationError("补充报告路径不在报告目录内。")
        if source.is_file() and not os.path.lexists(target):
            remaining.append((source, target))
        elif not (saved_plan and not os.path.lexists(source) and target.is_file()):
            raise SupplementReportMigrationError("旧补充报告与迁移目标冲突，请检查报告目录。")

    # A restart can leave some files at the destination but SQLite still using
    # their original paths. Persist the plan before the first filesystem write,
    # then clear it in the same transaction that updates the report references.
    if store is not None and plan and not saved_plan:
        store.set_app_state(_MIGRATION_PLAN_KEY, json.dumps(path_map, ensure_ascii=False))
    moved: list[tuple[Path, Path]] = []
    committing = False
    try:
        for source, target in remaining:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
            moved.append((source, target))
        committing = True
        database_updates = (
            store.relocate_report_paths(path_map, clear_app_state_key=_MIGRATION_PLAN_KEY)
            if store is not None and (plan or saved_plan)
            else {"runs": 0, "deliveries": 0}
        )
    except KeyboardInterrupt:
        # Once SQLite may have committed, leave file placement in sync with
        # the saved journal (or its atomic removal).
        if not committing:
            _rollback_report_moves(moved)
        raise
    except (OSError, ValueError, sqlite3.Error) as exc:
        if _rollback_report_moves(moved):
            raise SupplementReportMigrationError("补充报告迁移失败，已回滚文件。") from exc
        raise SupplementReportMigrationError(
            "补充报告迁移失败，部分文件未能自动回滚，请查看系统日志。"
        ) from exc

    return {
        "ok": True,
        "html_moved": sum(source.suffix.lower() == ".html" for source, _target in plan),
        "markdown_moved": sum(source.suffix.lower() == ".md" for source, _target in plan),
        "database_runs": int(database_updates["runs"]),
        "database_deliveries": int(database_updates["deliveries"]),
    }
