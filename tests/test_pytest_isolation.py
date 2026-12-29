"""Verify pytest global fixtures isolate host runtime, backup, log, and auth state."""

from pathlib import Path

from config import settings
from modern_webui import app as webapp, auth, mcp_control
from utils import logger as logger_module


REPO_ROOT = Path(__file__).resolve().parents[1]


def _is_under_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(REPO_ROOT.resolve())
        return True
    except (OSError, ValueError):
        return False


def test_pytest_isolates_host_paths_and_backup_flags():
    assert settings.BACKUP_ENABLED is False
    assert settings.WEBDAV_ENABLED is False
    assert not _is_under_repo(Path(logger_module.LOG_DIR))
    assert not _is_under_repo(Path(settings.DATA_DIR))
    assert not _is_under_repo(Path(settings.DAILY_RESEARCH_DB_PATH))
    assert not _is_under_repo(Path(auth._SESSION_KEY_PATH))
    assert not _is_under_repo(Path(webapp._session_revocations_path()))
    assert not _is_under_repo(Path(mcp_control.CONTROL_PATH))
