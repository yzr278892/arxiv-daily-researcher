"""Verify Unix-only fcntl imports and lock helpers degrade cleanly on Windows."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

from modern_webui import auth
from utils import arxiv_cache, arxiv_request, run_lock, webdav_scheduler, webui_trigger


def test_modules_import_without_fcntl():
    script = (
        "import sys; sys.modules['fcntl'] = None; "
        "import modern_webui.auth, utils.arxiv_cache, utils.arxiv_request, "
        "utils.run_lock, utils.webdav_scheduler, utils.webui_trigger; "
        "assert modern_webui.auth.fcntl is None; "
        "assert utils.run_lock.fcntl is None"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    res = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_fcntl_none_fallbacks_operate_without_crashing(monkeypatch, tmp_path):
    for mod in (auth, arxiv_cache, arxiv_request, run_lock, webdav_scheduler, webui_trigger):
        monkeypatch.setattr(mod, "fcntl", None)

    key_path = tmp_path / "runtime" / ".webui-session-key"
    cfg = auth.AuthConfig(True, "admin", "", 60)
    secret1 = auth.session_secret(cfg, key_path)
    secret2 = auth.session_secret(cfg, key_path)
    assert len(secret1) == 64
    assert secret1 == secret2

    assert run_lock.is_lock_held(tmp_path / "sample.lock") is False
    with run_lock.database_restore_activity_gate(data_dir=tmp_path):
        pass

    with webdav_scheduler._scheduler_slot(tmp_path) as checkpoint:
        assert checkpoint is not None

    with webui_trigger.trigger_enqueue_guard(tmp_path, "daily_research") as qdir:
        assert qdir.exists()

    cache = arxiv_cache.ArxivPageCache(tmp_path)
    with cache._connection() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1

    ctrl = arxiv_request.ArxivRequestController(tmp_path)
    with ctrl._slot() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
