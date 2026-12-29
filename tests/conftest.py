"""Make checkout imports available and isolate pytest from host runtime data."""

import atexit
import os
from pathlib import Path
import shutil
import sys
import tempfile

import pytest


_REPO_ROOT = Path(__file__).resolve().parents[1]
_SOURCE_ROOT = str(_REPO_ROOT / "src")
if _SOURCE_ROOT not in sys.path:
    sys.path.insert(0, _SOURCE_ROOT)

_pythonpath = os.environ.get("PYTHONPATH", "")
if _SOURCE_ROOT not in _pythonpath.split(os.pathsep):
    os.environ["PYTHONPATH"] = (
        _SOURCE_ROOT + os.pathsep + _pythonpath if _pythonpath else _SOURCE_ROOT
    )

# Create one session-scoped sandbox before test modules are imported so module-
# level setup_logger(), session_secret(), and subscription path lookups never
# touch the host's live logs/, data/, or runtime/ directories.
_PYTEST_SANDBOX = Path(tempfile.mkdtemp(prefix="adr-pytest-sandbox-"))
for _subdir in ("logs", "data", "runtime", "runtime/subscriptions"):
    (_PYTEST_SANDBOX / _subdir).mkdir(parents=True, exist_ok=True)
atexit.register(shutil.rmtree, _PYTEST_SANDBOX, True)

os.environ.setdefault("ADR_SUBSCRIPTION_DIR", str(_PYTEST_SANDBOX / "runtime" / "subscriptions"))

import utils.logger as _logger_module  # noqa: E402

_logger_module.LOG_DIR = _PYTEST_SANDBOX / "logs"

try:
    import modern_webui.auth as _webui_auth  # noqa: E402

    _webui_auth._SESSION_KEY_PATH = _PYTEST_SANDBOX / "runtime" / ".webui-session-key"
except Exception:
    pass


def _is_under_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(_REPO_ROOT.resolve())
        return True
    except (OSError, ValueError):
        return False


@pytest.fixture(autouse=True)
def _isolate_host_runtime_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Prevent tests from writing into live host logs, backups, DBs, or WebDAV."""
    sandbox_logs = _PYTEST_SANDBOX / "logs"
    sandbox_logs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(_logger_module, "LOG_DIR", sandbox_logs)

    sandbox_data = tmp_path / "isolated_data"
    sandbox_runtime = tmp_path / "isolated_runtime"
    sandbox_subscriptions = sandbox_runtime / "subscriptions"
    sandbox_subscriptions.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ADR_SUBSCRIPTION_DIR", str(sandbox_subscriptions))

    try:
        import config as _config_module

        _settings = _config_module.settings
        monkeypatch.setattr(_settings, "BACKUP_ENABLED", False, raising=False)
        monkeypatch.setattr(_settings, "WEBDAV_ENABLED", False, raising=False)
        monkeypatch.setattr(_settings, "DATA_DIR", sandbox_data, raising=False)
        monkeypatch.setattr(
            _settings,
            "DAILY_RESEARCH_DB_PATH",
            sandbox_data / "daily_research" / "daily_research.db",
            raising=False,
        )
    except Exception:
        pass

    try:
        import modern_webui.auth as _auth_module

        monkeypatch.setattr(
            _auth_module,
            "_SESSION_KEY_PATH",
            _PYTEST_SANDBOX / "runtime" / ".webui-session-key",
        )
    except Exception:
        pass

    try:
        import modern_webui.mcp_control as _mcp_control

        monkeypatch.setattr(
            _mcp_control,
            "CONTROL_PATH",
            sandbox_runtime / ".mcp-control.sqlite",
        )
    except Exception:
        pass

    try:
        import modern_webui.app as _webapp
        import modern_webui.backend as _backend

        def _isolated_revocations_path() -> Path:
            cfg = _backend.DEFAULT_CONFIG_PATH
            if _is_under_repo(cfg):
                return sandbox_runtime / ".webui-session-revocations.sqlite"
            return cfg.parent / ".webui-session-revocations.sqlite"

        monkeypatch.setattr(_webapp, "_session_revocations_path", _isolated_revocations_path)
    except Exception:
        pass
