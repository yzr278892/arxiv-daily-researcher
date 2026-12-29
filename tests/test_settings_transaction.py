"""Real HTTP settings saves against isolated files, including write failures."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from threading import Event
from unittest.mock import patch

from starlette.testclient import TestClient
import pytest

from modern_webui import app as webapp, backend
from utils import config_io
from utils.llm_providers import provider_secret_key


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    config_path, env_path = tmp_path / "config.json", tmp_path / ".env"
    config_path.write_text('{"daily_research": {"max_papers_per_run": 5}}\n')
    env_path.write_text("WEBUI_AUTH_ENABLED=false\nCHEAP_LLM__MODEL_NAME=old-model\n")
    for module in (config_io, backend, webapp):
        for name, value in (("DEFAULT_CONFIG_PATH", config_path), ("DEFAULT_ENV_PATH", env_path)):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(config_io, "ensure_runtime_config_path", lambda: config_path)
    monkeypatch.setattr(backend, "ensure_runtime_config_path", lambda: config_path)
    monkeypatch.setattr(backend, "persistence_info", lambda *args: {})
    backend._invalidate_runtime_caches()
    yield config_path, env_path
    backend._invalidate_runtime_caches()


@pytest.mark.parametrize("extras", [
    {"env": {"UNKNOWN_SETTING": "x"}},
    {"env": {"CHEAP_LLM__MODEL_NAME": "invalid\nSETTING=1"}},
    {"clear_env": "CHEAP_LLM__API_KEY"},
    {"clear_env": [{}]},
])
def test_invalid_request_never_saves_part_of_settings(isolated_settings, extras):
    paths = isolated_settings
    before = [p.read_bytes() for p in paths]
    with TestClient(webapp.app) as client:
        response = client.put("/api/settings", json={"config": {"daily_max_papers_per_run": 4}, **extras})
    assert response.status_code == 400
    assert [p.read_bytes() for p in paths] == before


@pytest.mark.parametrize("failed_writer", ["write_env", "write_config_json"])
def test_write_failure_restores_both_files(isolated_settings, failed_writer):
    paths = isolated_settings
    before = [p.read_bytes() for p in paths]
    original = getattr(backend, failed_writer)

    def fail_after_write(value):
        original(value)
        raise OSError("synthetic write failure")

    with patch.object(backend, failed_writer, side_effect=fail_after_write), TestClient(webapp.app) as client:
        response = client.put("/api/settings", json={
            "config": {"daily_max_papers_per_run": 4},
            "env": {"CHEAP_LLM__MODEL_NAME": "new-model"},
        })
    assert response.status_code == 400
    assert [p.read_bytes() for p in paths] == before


def test_concurrent_partial_saves_keep_both_changes(isolated_settings):
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(backend.save_settings, {"daily_max_papers_per_run": 4}, {})
        second = pool.submit(backend.save_settings, {}, {"CHEAP_LLM__MODEL_NAME": "new-model"})
        first.result()
        second.result()
    assert backend.flat_config()["daily_max_papers_per_run"] == 4
    assert config_io.read_env()["CHEAP_LLM__MODEL_NAME"] == "new-model"


def test_worker_reads_the_complete_settings_generation(tmp_path, monkeypatch):
    from config import load_runtime_settings

    config_path = tmp_path / "runtime" / "config.json"
    env_path = tmp_path / ".env"
    config_path.parent.mkdir()
    secret_field = provider_secret_key("fixture")
    old_url, new_url = "https://before.invalid/v1", "https://after.invalid/v1"

    def document(url):
        role = {"auth_mode": "api_key", "provider_id": "fixture", "model": "fixture-model"}
        providers = [{"id": "fixture", "name": "Fixture", "base_url": url, "models": ["fixture-model"]}]
        return {"llm_workspace": {"version": 1, "api_providers": providers, "roles": {"cheap": role, "smart": role}}}

    config_path.write_text(json.dumps(document(old_url)))
    env_path.write_text(f"{secret_field}=fixture-old\n")
    monkeypatch.setattr(backend, "DEFAULT_ENV_PATH", env_path)
    halfway = Event()
    finish_save = Event()
    reading = Event()

    def write_env_first(values):
        config_io.write_env(values, env_path)
        halfway.set()
        assert finish_save.wait(5)

    def save():
        with config_io.settings_write_lock(config_path, env_path=env_path):
            backend._persist_settings_locked(
                document(new_url), {secret_field: "fixture-new"}, config_path=config_path,
            )

    def read():
        reading.set()
        return load_runtime_settings(tmp_path).CHEAP_LLM

    monkeypatch.setattr(backend, "write_env", write_env_first)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writer = pool.submit(save)
        assert halfway.wait(5)
        reader = pool.submit(read)
        try:
            assert reading.wait(5)
            with pytest.raises(TimeoutError):
                reader.result(timeout=0.1)
        finally:
            finish_save.set()
        writer.result(timeout=5)
        role = reader.result(timeout=5)
    assert (role.base_url, role.api_key) == (new_url, "fixture-new")
    assert not config_io._settings_journal(config_path).exists()


def test_worker_recovers_both_files_after_a_writer_exits_mid_save(tmp_path):
    from config import load_runtime_settings

    config_path = tmp_path / "runtime" / "config.json"
    env_path = tmp_path / ".env"
    config_path.parent.mkdir()
    config_content = b'{"daily_research": {"max_papers_per_run": 5}}\r\n'
    env_content = b"CHEAP_LLM__MODEL_NAME=fixture-original\r\n"
    config_path.write_bytes(config_content)
    env_path.write_bytes(env_content)
    source = """
import os
from pathlib import Path
import sys
from utils.config_io import rollback_settings_on_error, settings_write_lock

config_path, env_path = map(Path, sys.argv[1:])
with settings_write_lock(config_path, env_path=env_path):
    with rollback_settings_on_error(config_path, env_path):
        env_path.write_bytes(b"\\xc3")
        config_path.write_text("{}")
        os._exit(43)
"""
    result = subprocess.run([sys.executable, "-c", source, str(config_path), str(env_path)], timeout=10)
    assert result.returncode == 43
    journal = config_io._settings_journal(config_path)
    assert journal.stat().st_mode & 0o777 == 0o600
    assert load_runtime_settings(tmp_path).CHEAP_LLM.model_name == "fixture-original"
    assert config_path.read_bytes() == config_content
    assert env_path.read_bytes() == env_content
    assert not journal.exists()
