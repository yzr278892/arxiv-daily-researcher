"""Exercise local backup routes with generated ledgers and a temporary data directory."""

import asyncio
import errno
import gzip
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from starlette.requests import ClientDisconnect
from starlette.testclient import TestClient

from modern_webui import app, auth
from utils import backup, run_lock
from utils.daily_research_store import DailyResearchStore


@pytest.fixture
def panel(tmp_path, monkeypatch):
    data = tmp_path / "data"
    database = data / "custom-ledger.db"
    DailyResearchStore(database).set_app_state("seed", "active")
    env = {"WEBUI_AUTH_ENABLED": "false"}
    monkeypatch.setattr(app, "read_env", env.copy)
    monkeypatch.setattr(app.backend, "flat_config", dict)
    monkeypatch.setattr(app.backend, "configured_data_dir", lambda _settings=None: data)
    monkeypatch.setattr(app.backend, "configured_db_path", lambda _settings=None: database)
    monkeypatch.setattr(app.backend, "DEFAULT_CONFIG_PATH", tmp_path / "runtime" / "config.json")
    monkeypatch.setattr(run_lock, "WORKER_RESTART_ACTIVITY_GATE", tmp_path / "restart.gate")
    with TestClient(app.app, client=("127.0.0.1", 50000)) as client:
        yield client, data, database, env


def _sample_database(directory: Path, seed: str) -> bytes:
    database = directory / "sample.sqlite"
    store = DailyResearchStore(database)
    store.set_app_state("seed", seed)
    snapshot = directory / "snapshot.sqlite"
    backup._create_consistent_snapshot(database, snapshot)
    return snapshot.read_bytes()


def _import(client, name, archive):
    return client.post("/api/backups/import", content=archive, headers={"X-File-Name": quote(name, safe="")})


def _row(name):
    return "/api/backups/" + quote(name, safe="")


def test_import_download_rename_restore_and_delete_the_selected_archive(panel, tmp_path, monkeypatch):
    client, data, database, _ = panel
    source = _sample_database(tmp_path / "fixtures", "selected")
    original_name = "研究 % 归档.db.gz"
    archive = gzip.compress(source)
    response = _import(client, original_name, archive)
    assert response.status_code == 200, response.text
    assert response.json()["item"]["name"] == original_name
    assert response.json()["item"]["size_bytes"] == len(archive)

    newer = "later.zip"
    other_archive, _ = backup.export_backup_zip(data, database=database)
    assert _import(client, newer, other_archive).status_code == 200
    assert DailyResearchStore(database).get_app_state("seed") == "active"
    assert {item["name"] for item in client.get("/api/backups").json()["items"]} == {original_name, newer}

    # Local row actions must never touch the generated snapshot mirror.
    mirror_state = backup.backups_directory(data) / "webdav_upload_state.json"
    mirror_state.write_text('{"remote_name":"daily_research_20260101_120000.db.gz"}', encoding="utf-8")
    original_mirror_state = mirror_state.read_bytes()

    def unexpected_webdav(*_args, **_kwargs):
        pytest.fail("local archive action accessed WebDAV")

    monkeypatch.setattr(app.backend, "_configured_webdav_client", unexpected_webdav)
    assert client.patch(_row(original_name), json={"name": "changed.zip"}).status_code == 400
    response = client.patch(_row(original_name), json={"name": "重命名"})
    assert response.status_code == 200, response.text
    renamed = "重命名.db.gz"
    assert response.json()["item"]["name"] == renamed
    assert client.get(_row(original_name) + "/export").status_code == 404
    response = client.get(_row(renamed) + "/export")
    assert response.content == archive
    assert response.headers["content-type"] == "application/gzip"
    assert response.headers["content-disposition"] == "attachment; filename*=utf-8''" + quote(renamed, safe="")
    assert client.head(_row(renamed) + "/export").headers["content-length"] == str(len(archive))

    with run_lock.database_restore_activity_gate(data_dir=data):
        assert client.post(_row(renamed) + "/restore").status_code == 409
    assert DailyResearchStore(database).get_app_state("seed") == "active"
    restored = client.post(_row(renamed) + "/restore")
    assert restored.status_code == 200, restored.text
    assert restored.json()["name"] == renamed
    assert DailyResearchStore(database).get_app_state("seed") == "selected"
    rollback = Path(restored.json()["archived_previous"])
    assert DailyResearchStore(rollback).get_app_state("seed") == "active"
    assert rollback.name in {item["name"] for item in client.get("/api/backups").json()["items"]}

    assert client.delete(_row(newer)).json() == {"deleted": True, "name": newer}
    assert client.get(_row(newer) + "/export").status_code == 404
    assert client.get(_row(renamed) + "/export").content == archive
    assert mirror_state.read_bytes() == original_mirror_state


def test_invalid_files_and_names_are_rejected_and_no_archive_is_overwritten(panel, tmp_path, monkeypatch):
    client, data, database, _ = panel
    archive = _sample_database(tmp_path / "fixtures", "stored")
    assert _import(client, "invalid.zip", b"not a database").status_code == 400
    for invalid in ("../escape.db", "folder\\escape.db", "CON.db", ".hidden.db", "line\nbreak.db", "other.txt"):
        assert _import(client, invalid, archive).status_code == 400, invalid
    assert _import(client, "first.sqlite3", archive).status_code == 200
    different = _sample_database(tmp_path / "another-fixture", "conflict")
    assert _import(client, "first.sqlite3", different).status_code == 409
    assert _import(client, "second.sqlite3", archive).status_code == 200

    directory = backup.backups_directory(data)
    (directory / "link.db").symlink_to(database)
    for method, suffix in (("GET", "/export"), ("POST", "/restore"), ("DELETE", "")):
        assert client.request(method, _row("link.db") + suffix).status_code == 404
    assert (directory / "link.db").is_symlink()
    assert {item["name"] for item in client.get("/api/backups").json()["items"]} == {"first.sqlite3", "second.sqlite3"}

    with backup._backup_directory_lock(directory) as acquired:
        assert acquired
        assert client.delete(_row("first.sqlite3")).status_code == 409

    def unsupported_hard_link(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "fixture filesystem has no hard links")

    monkeypatch.setattr(backup.os, "link", unsupported_hard_link)
    assert client.patch(_row("first.sqlite3"), json={"name": "second"}).status_code == 409
    assert client.patch(_row("first.sqlite3"), json={"name": "../second"}).status_code == 400
    assert client.patch(_row("first.sqlite3"), json={"name": "custom"}).status_code == 200
    assert client.get(_row("custom.sqlite3") + "/export").content == archive
    assert client.get(_row("second.sqlite3") + "/export").content == archive
    assert not list(directory.glob(".restore-upload.*"))
    assert not list(directory.glob(".import.*"))


def test_import_enforces_declared_streamed_and_expanded_limits(panel, tmp_path, monkeypatch):
    client, data, _database, _env = panel
    archive = gzip.compress(_sample_database(tmp_path / "fixtures", "stored"))
    with monkeypatch.context() as small_upload:
        small_upload.setattr(app, "_MAX_RESTORE_BYTES", 8)
        for content in (archive, iter([archive[:4], archive[4:]])):
            assert _import(client, "oversized.db.gz", content).status_code == 413
    monkeypatch.setattr(backup, "_MAX_RESTORED_DATABASE_BYTES", 8)
    assert _import(client, "expanded.db.gz", archive).status_code == 400
    assert client.get("/api/backups").json()["items"] == []
    assert list(backup.backups_directory(data).iterdir()) == []


def test_archive_routes_use_the_create_backup_permission(panel, tmp_path):
    client, data, _database, env = panel
    password = "fixture-password"
    password_hash = auth.hash_password(password)
    env.update(WEBUI_AUTH_ENABLED="true", WEBUI_ACCOUNTS=auth.serialize_accounts((
        auth.Account("backup-owner", password_hash, is_owner=True),
        auth.Account("backup-user", password_hash, role="user"),
        auth.Account("backup-guest", "", role="guest"),
    )))
    raw = _sample_database(tmp_path / "fixtures", "stored")

    def verify_denied(status):
        assert _import(client, "sample.db", raw).status_code == status
        for method, suffix in (("GET", "/export"), ("POST", "/restore"), ("PATCH", ""), ("DELETE", "")):
            assert client.request(method, _row("sample.db") + suffix, json={"name": "new"}).status_code == status
        assert not backup.backups_directory(data).exists()

    verify_denied(401)
    assert client.post("/api/auth/login", json={"username": "backup-guest"}).status_code == 200
    verify_denied(403)
    assert client.post("/api/auth/login", json={"username": "backup-user", "password": password}).status_code == 200
    assert _import(client, "sample.db", raw).status_code == 200
    assert client.get(_row("sample.db") + "/export").content == raw


def test_open_download_survives_delete_and_closes_after_disconnect(panel, tmp_path):
    client, data, _database, _env = panel
    archive = gzip.compress(_sample_database(tmp_path / "fixtures", "stored"))
    assert _import(client, "snapshot.db.gz", archive).status_code == 200
    opened = backup.open_backup_archive(data, "snapshot.db.gz")
    response = app._BackupArchiveResponse(opened, headers={}, media_type="application/gzip")

    async def receive():
        pytest.fail("ASGI 2.4 streaming should not use receive")

    async def send(message):
        if message["type"] == "http.response.start":
            backup.delete_backup_archive(data, "snapshot.db.gz")
        if message["type"] == "http.response.body":
            assert message["body"] == archive
            raise ConnectionError("fixture disconnect")

    with pytest.raises(ClientDisconnect):
        asyncio.run(response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send))
    assert opened.closed
    assert client.get(_row("snapshot.db.gz") + "/export").status_code == 404


def test_generate_after_a_local_delete_keeps_prior_webdav_archive(panel, monkeypatch):
    client, data, database, _ = panel
    remote_files = {}

    def upload(remote_path, local_path):
        if remote_path in remote_files:
            return False
        remote_files[remote_path] = Path(local_path).read_bytes()
        return True

    mirror = SimpleNamespace(
        _remote=lambda path: path,
        _ensure_remote_dir=lambda _path: True,
        backup_mirror_target=lambda: "fixture-target",
        publish_backup_archive=upload,
        client=SimpleNamespace(list=lambda _path: list(remote_files)),
    )

    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 1, 1, 12, 0, 0, tzinfo=tz)

    monkeypatch.setattr(backup, "datetime", FixedTime)
    first = backup.create_backup(data, database=database, webdav_sync=mirror)
    assert first["uploaded"]
    first_remote_bytes = remote_files[first["remote_path"]]
    assert client.delete(_row(first["name"])).status_code == 200
    DailyResearchStore(database).set_app_state("seed", "changed")
    second = backup.create_backup(data, database=database, webdav_sync=mirror)
    assert second["uploaded"]
    assert second["name"] == first["name"]
    assert second["remote_path"] != first["remote_path"]
    assert remote_files[first["remote_path"]] == first_remote_bytes
    assert gzip.decompress(remote_files[second["remote_path"]]) != gzip.decompress(first_remote_bytes)
