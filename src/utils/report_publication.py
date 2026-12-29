"""Publish staged daily reports only after their delivery is committed."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from typing import Mapping

REPORT_STAGING_DIRECTORY = ".pending-report-deliveries"
_RUN_ID = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{6}")


class ReportPublication:
    def __init__(self, archive: Path, run_id: str):
        if not _RUN_ID.fullmatch(run_id):
            raise ValueError("Invalid report delivery run ID")
        self.archive = Path(archive)
        self.directory = self.archive / REPORT_STAGING_DIRECTORY / run_id

    def stage_path(self, destination: Path) -> Path:
        relative = Path(destination).relative_to(self.archive)
        if not relative.parts or relative.parts[0] == REPORT_STAGING_DIRECTORY or ".." in relative.parts:
            raise ValueError("Invalid report delivery path")
        # The suffix keeps an unpublished report out of legacy file scanners.
        return self.directory / relative.with_name(relative.name + ".pending")

    def staged_paths(self, paths: Mapping[str, Path]) -> dict[str, Path]:
        if not self.directory.is_dir():
            return dict(paths)
        return {key: self.stage_path(path) for key, path in paths.items()}

    def publish(self, paths: Mapping[str, Path]) -> None:
        if not self.directory.is_dir():
            return
        for destination in paths.values():
            source = self.stage_path(destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.replace(source, destination)
            except FileNotFoundError:
                # A prior attempt (or the backup process) may have already
                # moved this artifact before it was able to remove the marker.
                if not destination.is_file():
                    raise
        self.discard()

    def discard(self) -> None:
        try:
            shutil.rmtree(self.directory)
        except FileNotFoundError:
            pass


def make_committed_reports_available(
    archive: Path | None, run_id: str, paths: Mapping[str, str]
) -> bool:
    """Recover a committed run if needed and confirm that all files are ready."""
    destinations = {key: Path(value) for key, value in paths.items()}
    if archive is not None and _RUN_ID.fullmatch(run_id):
        ReportPublication(archive, run_id).publish(destinations)
    return all(destination.is_file() for destination in destinations.values())


def recover_report_publications(archive: Path, database: Path, *, discard_failed: bool = False) -> None:
    """Retry completed publications using the authoritative SQLite run ledger."""
    staging = archive / REPORT_STAGING_DIRECTORY
    if not staging.is_dir() or not database.is_file():
        return
    failures = 0
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        for directory in staging.iterdir():
            if not _RUN_ID.fullmatch(directory.name) or not directory.is_dir():
                continue
            row = conn.execute(
                "SELECT status, report_paths_json FROM daily_runs WHERE run_id=?", (directory.name,)
            ).fetchone()
            if row is None:
                continue
            publication = ReportPublication(archive, directory.name)
            try:
                if row[0] == "completed":
                    paths = json.loads(row[1] or "{}")
                    if not isinstance(paths, dict):
                        raise ValueError("Invalid report delivery paths")
                    publication.publish({key: Path(value) for key, value in paths.items()})
                elif discard_failed and row[0] in {"failed", "interrupted"}:
                    publication.discard()
            except (OSError, TypeError, ValueError):
                failures += 1
    if failures:
        raise OSError(f"{failures} report deliveries remain staged")
