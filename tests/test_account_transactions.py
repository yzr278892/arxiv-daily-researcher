"""Account mutations and settings saves share one serialized file transaction.

Every account, password, configuration file and request here is synthetic.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from modern_webui import app as webapp, auth, backend
from utils import config_io


PASSWORD = "fixture-original-password"
NEW_PASSWORD = "fixture-pending-password"


@pytest.fixture(scope="module")
def original_hash():
    return auth.hash_password(PASSWORD)


@pytest.fixture
def account_files(tmp_path, monkeypatch, original_hash):
    config_path, env_path = tmp_path / "config.json", tmp_path / ".env"
    config_path.write_text('{"daily_research":{"max_papers_per_run":5}}\n')
    for module in (config_io, backend, webapp):
        for name, value in (("DEFAULT_CONFIG_PATH", config_path), ("DEFAULT_ENV_PATH", env_path)):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(config_io, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_io, "ENV_EXAMPLE_PATH", tmp_path / "absent-template")
    monkeypatch.setattr(config_io, "DEFAULT_ENV_BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(config_io, "ensure_runtime_config_path", lambda *args: config_path)
    monkeypatch.setattr(backend, "ensure_runtime_config_path", lambda: config_path)
    monkeypatch.setattr(backend, "persistence_info", lambda *args: {})
    monkeypatch.setattr(backend.updater, "_get_local_version", lambda: "fixture")
    monkeypatch.setattr(webapp, "read_env", lambda: config_io.read_env(env_path))
    owner = auth.Account("fixture_owner", original_hash, True)
    delegate = auth.Account("fixture_delegate", original_hash, role="advanced")

    def set_accounts(accounts):
        values = {
            "WEBUI_AUTH_ENABLED": "true",
            "WEBUI_GUEST_REGISTRATION_ENABLED": "true",
            "CHEAP_LLM__MODEL_NAME": "fixture-old-model",
        }
        if accounts:
            selected_owner = next(item for item in accounts if item.is_owner)
            values.update({
                "WEBUI_ADMIN_USERNAME": selected_owner.username,
                "WEBUI_ADMIN_PASSWORD_HASH": selected_owner.password_hash,
                "WEBUI_ACCOUNTS": auth.serialize_accounts(accounts),
            })
        config_io.write_env(values, env_path)

    set_accounts((owner, delegate))
    backend._invalidate_runtime_caches()
    yield SimpleNamespace(
        env_path=env_path, owner=owner, delegate=delegate, set_accounts=set_accounts,
        config=lambda: auth.read_auth_config(config_io.read_env(env_path)),
    )
    backend._invalidate_runtime_caches()


def sign_in(client, username="fixture_owner", password=PASSWORD):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text


def delete_delegate(client):
    response = client.post("/api/accounts/delete", json={"username": "fixture_delegate", "confirmed": True})
    assert response.status_code == 200, response.text


def request_during_hash(monkeypatch, client, path, payload, concurrent_action):
    """Let another request finish after the first request passed its guards."""
    pending_password = payload.get("new_password", payload.get("password"))
    reached_hash, resume_hash = Event(), Event()
    original = webapp.hash_password

    def delayed_hash(password):
        if password == pending_password:
            reached_hash.set()
            assert resume_hash.wait(10), "concurrent request did not finish"
        return original(password)

    monkeypatch.setattr(webapp, "hash_password", delayed_hash)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(client.post, path, json=payload)
        try:
            assert reached_hash.wait(10), "pending request did not reach password hashing"
            concurrent_action()
        finally:
            resume_hash.set()
        return pending.result(timeout=10)


@pytest.mark.parametrize("operation", ["password", "delete"])
def test_settings_save_does_not_revert_account_change(account_files, monkeypatch, operation):
    settings_at_write, resume_settings, account_turn = Event(), Event(), Event()
    original_settings_write = backend.write_env
    original_account_write = webapp.write_env
    original_thread_lock = config_io._SETTINGS_WRITE_LOCK

    class ObservedLock:
        def __enter__(self):
            if settings_at_write.is_set():
                account_turn.set()
            original_thread_lock.acquire()

        def __exit__(self, *_args):
            original_thread_lock.release()

    def pause_settings_write(values):
        settings_at_write.set()
        assert resume_settings.wait(10), "account request did not reach its transaction"
        original_settings_write(values)

    def observe_account_write(values):
        original_account_write(values)
        # The old implementation reaches this write without attempting the
        # shared lock; finish that write before resuming the settings writer.
        account_turn.set()

    monkeypatch.setattr(config_io, "_SETTINGS_WRITE_LOCK", ObservedLock())
    monkeypatch.setattr(backend, "write_env", pause_settings_write)
    monkeypatch.setattr(webapp, "write_env", observe_account_write)
    with TestClient(webapp.app) as client, ThreadPoolExecutor(max_workers=2) as pool:
        sign_in(client)
        settings_save = pool.submit(backend.save_settings, {"daily_max_papers_per_run": 4}, {
            "CHEAP_LLM__MODEL_NAME": "fixture-new-model",
        })
        try:
            assert settings_at_write.wait(10)
            path, payload = (
                ("/api/accounts/change-password", {
                    "current_password": PASSWORD, "new_password": NEW_PASSWORD,
                    "password_confirmation": NEW_PASSWORD,
                }) if operation == "password" else ("/api/accounts/delete", {
                    "username": "fixture_delegate", "confirmed": True,
                })
            )
            account_change = pool.submit(client.post, path, json=payload)
            assert account_turn.wait(10)
        finally:
            resume_settings.set()
        settings_save.result(timeout=10)
        response = account_change.result(timeout=10)
        assert response.status_code == 200, response.text
        current = account_files.config()
        if operation == "password":
            assert auth.verify_password_hash(current.password_hash, NEW_PASSWORD)
            assert client.get("/api/accounts").status_code == 401
        else:
            assert auth.find_account(current, "fixture_delegate") is None
    assert config_io.read_env(account_files.env_path)["CHEAP_LLM__MODEL_NAME"] == "fixture-new-model"
    assert backend.flat_config()["daily_max_papers_per_run"] == 4


def test_pending_add_preserves_a_concurrent_deletion(account_files, monkeypatch):
    with TestClient(webapp.app) as pending, TestClient(webapp.app) as owner:
        sign_in(pending)
        sign_in(owner)
        response = request_during_hash(monkeypatch, pending, "/api/accounts/add", {
            "role": "user",
            "username": "fixture_added", "password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }, lambda: delete_delegate(owner))
        assert response.status_code == 200, response.text
    assert {item.username for item in account_files.config().accounts} == {"fixture_owner", "fixture_added"}


@pytest.mark.parametrize("operation, expected", [("change-password", 401), ("reset", 400)])
def test_pending_password_request_cannot_restore_a_deleted_account(account_files, monkeypatch, operation, expected):
    with TestClient(webapp.app) as pending, TestClient(webapp.app) as owner:
        sign_in(pending, "fixture_delegate" if operation == "change-password" else "fixture_owner")
        sign_in(owner)
        response = request_during_hash(monkeypatch, pending, "/api/accounts/" + operation, {
            "username": "fixture_delegate", "current_password": PASSWORD,
            "new_password": NEW_PASSWORD, "password_confirmation": NEW_PASSWORD,
        }, lambda: delete_delegate(owner))
        assert response.status_code == expected, response.text
    assert auth.find_account(account_files.config(), "fixture_delegate") is None


def test_pending_owner_request_rechecks_the_current_session(account_files, monkeypatch):
    changed_password = "fixture-concurrent-owner-password"
    with TestClient(webapp.app) as pending, TestClient(webapp.app) as owner:
        sign_in(pending)
        sign_in(owner)

        def change_owner_password():
            response = owner.post("/api/accounts/change-password", json={
                "current_password": PASSWORD, "new_password": changed_password,
                "password_confirmation": changed_password,
            })
            assert response.status_code == 200, response.text

        response = request_during_hash(monkeypatch, pending, "/api/accounts/add", {
            "role": "user",
            "username": "fixture_added", "password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }, change_owner_password)
        assert response.status_code == 401, response.text
    current = account_files.config()
    assert auth.verify_password_hash(current.password_hash, changed_password)
    assert auth.find_account(current, "fixture_added") is None


@pytest.mark.parametrize("conflict, expected", [("duplicate", 409), ("limit", 400)])
def test_pending_add_rechecks_username_and_account_limit(account_files, monkeypatch, original_hash, conflict, expected):
    if conflict == "limit":
        account_files.set_accounts((account_files.owner, *(
            auth.Account(f"fixture_member_{index}", original_hash) for index in range(18)
        )))
    concurrent_name = "fixture_added" if conflict == "duplicate" else "fixture_other_added"
    concurrent_password = "fixture-concurrent-new-password"
    with TestClient(webapp.app) as pending, TestClient(webapp.app) as owner:
        sign_in(pending)
        sign_in(owner)

        def add_another_account():
            response = owner.post("/api/accounts/add", json={
                "role": "user",
                "username": concurrent_name, "password": concurrent_password,
                "password_confirmation": concurrent_password,
            })
            assert response.status_code == 200, response.text

        response = request_during_hash(monkeypatch, pending, "/api/accounts/add", {
            "role": "user",
            "username": "fixture_added", "password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }, add_another_account)
        assert response.status_code == expected, response.text
    current = account_files.config()
    assert auth.verify_password_hash(auth.find_account(current, concurrent_name).password_hash, concurrent_password)
    if conflict == "limit":
        assert len(current.accounts) == 20
        assert auth.find_account(current, "fixture_added") is None


def test_setup_and_settings_preserve_dotenv_credentials(account_files, monkeypatch):
    from config import Settings

    monkeypatch.setenv("ADR_FIXTURE_ENV", "fixture-expanded")
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("WEBDAV_PASSWORD", raising=False)
    account_files.set_accounts(())
    env_path = account_files.env_path
    smtp = "fixture-$ADR_FIXTURE_ENV # smtp"
    webdav = "fixture-$" + "{ADR_FIXTURE_ENV} # webdav"
    untouched = f"# User credential notes\nSMTP_PASSWORD='{smtp}' # keep this comment\nWEBDAV_PASSWORD='{webdav}'\n"
    with env_path.open("a", encoding="utf-8") as file:
        file.write(untouched)

    new_smtp = ' fixture "$' + "{ADR_FIXTURE_ENV}" + '" # smtp\\'
    with TestClient(webapp.app, client=("127.0.0.1", 50000)) as client:
        setup = client.post("/api/auth/setup", json={
            "username": "fixture_owner", "password": PASSWORD,
            "password_confirmation": PASSWORD,
        })
        assert setup.status_code == 200, setup.text
        assert untouched in env_path.read_text()
        original = Settings(_env_file=env_path)
        assert (original.SMTP_PASSWORD, original.WEBDAV_PASSWORD) == (smtp, webdav)

        sign_in(client)
        saved = client.put("/api/settings", json={"env": {"SMTP_PASSWORD": new_smtp}})
        assert saved.status_code == 200, saved.text

    assert f"WEBDAV_PASSWORD='{webdav}'\n" in env_path.read_text()
    assert config_io.read_env(env_path)["SMTP_PASSWORD"] == new_smtp
    next_task = Settings(_env_file=env_path)
    assert (next_task.SMTP_PASSWORD, next_task.WEBDAV_PASSWORD) == (new_smtp, webdav)


def test_concurrent_setup_preserves_the_first_initialized_owner(account_files, monkeypatch):
    account_files.set_accounts(())
    with TestClient(webapp.app, client=("127.0.0.1", 50000)) as pending, TestClient(webapp.app, client=("127.0.0.1", 50001)) as winner:

        def initialize_first():
            response = winner.post("/api/auth/setup", json={
                "username": "fixture_first_owner", "password": PASSWORD,
                "password_confirmation": PASSWORD,
            })
            assert response.status_code == 200, response.text

        response = request_during_hash(monkeypatch, pending, "/api/auth/setup", {
            "username": "fixture_late_owner", "password": NEW_PASSWORD,
            "password_confirmation": NEW_PASSWORD,
        }, initialize_first)
        assert response.status_code == 409, response.text
    assert account_files.config().username == "fixture_first_owner"


def test_pending_setup_skip_cannot_disable_an_initialized_owner(account_files, monkeypatch):
    account_files.set_accounts(())
    read_initial, resume_skip = Event(), Event()
    first_read_lock = Lock()
    first_read = True
    original_config = webapp._auth_config

    def pause_first_config():
        nonlocal first_read
        result = original_config()
        with first_read_lock:
            pause = first_read
            first_read = False
        if pause:
            read_initial.set()
            assert resume_skip.wait(10), "owner setup did not finish"
        return result

    monkeypatch.setattr(webapp, "_auth_config", pause_first_config)
    with TestClient(webapp.app, client=("127.0.0.1", 50000)) as pending, TestClient(webapp.app, client=("127.0.0.1", 50001)) as winner, ThreadPoolExecutor(max_workers=1) as pool:
        skip = pool.submit(pending.post, "/api/auth/setup", json={"action": "skip"})
        try:
            assert read_initial.wait(10)
            response = winner.post("/api/auth/setup", json={
                "username": "fixture_first_owner", "password": PASSWORD,
                "password_confirmation": PASSWORD,
            })
            assert response.status_code == 200, response.text
        finally:
            resume_skip.set()
        response = skip.result(timeout=10)
        assert response.status_code == 409, response.text
    current = account_files.config()
    assert current.enabled and current.username == "fixture_first_owner"
