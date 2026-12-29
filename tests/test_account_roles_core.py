"""Role and session-key regressions using only synthetic, isolated state."""

import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

from modern_webui import auth


@pytest.fixture(scope="module")
def password_hash():
    return auth.hash_password("fixture-role-password")


def encoded_registry(accounts, version=2):
    payload = json.dumps({"v": version, "accounts": accounts}).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def read_accounts(value):
    return auth.read_auth_config({"WEBUI_ACCOUNTS": value}).accounts


def owner_record(password_hash, *, version=2):
    record = {"u": "fixture_owner", "p": password_hash, "o": True}
    if version == 2:
        record["r"] = "owner"
    return record


def test_v1_registry_migrates_nonowners_to_guests(password_hash):
    value = encoded_registry([
        owner_record(password_hash, version=1),
        {"u": "fixture_member", "p": password_hash, "o": False},
    ], version=1)

    accounts = read_accounts(value)

    assert accounts == (
        auth.Account("fixture_owner", password_hash, True),
        auth.Account("fixture_member", password_hash),
    )
    assert [auth.account_role(account) for account in accounts] == ["owner", "guest"]
    assert read_accounts(auth.serialize_accounts(accounts)) == accounts


def test_legacy_single_account_stays_owner(password_hash):
    config = auth.read_auth_config({
        "WEBUI_ADMIN_USERNAME": "fixture_owner",
        "WEBUI_ADMIN_PASSWORD_HASH": password_hash,
    })
    assert auth.account_role(config.accounts[0]) == "owner"
    assert config.accounts[0].password_hash == password_hash


def test_registry_round_trip_preserves_roles_and_passwordless_guest(password_hash):
    accounts = (
        auth.Account("fixture_owner", password_hash, True),
        auth.Account("fixture_advanced", password_hash, role="advanced"),
        auth.Account("fixture_user", password_hash, role="user"),
        auth.Account("fixture_guest", ""),
    )

    serialized = auth.serialize_accounts(accounts)
    payload = json.loads(base64.urlsafe_b64decode(serialized + "=" * (-len(serialized) % 4)))

    assert payload["v"] == 2
    assert [item["r"] for item in payload["accounts"]] == ["owner", "advanced", "user", "guest"]
    assert read_accounts(serialized) == accounts


@pytest.mark.parametrize("role", ["admin", "OWNER", "", None, ["guest"]])
def test_serialization_rejects_unknown_roles(password_hash, role):
    with pytest.raises(ValueError):
        auth.serialize_accounts((
            auth.Account("fixture_owner", password_hash, True),
            auth.Account("fixture_member", password_hash, role=role),
        ))


@pytest.mark.parametrize("is_owner, role", [(False, "owner"), (True, "user"), (1, "guest")])
def test_serialization_rejects_inconsistent_owner_claims(password_hash, is_owner, role):
    with pytest.raises(ValueError):
        auth.serialize_accounts((auth.Account("fixture_owner", password_hash, is_owner, role),))


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("owner_count", [0, 2])
def test_reader_rejects_missing_or_multiple_owners(password_hash, version, owner_count):
    records = []
    for index in range(2):
        is_owner = index < owner_count
        record = {"u": f"fixture_member_{index}", "p": password_hash, "o": is_owner}
        if version == 2:
            record["r"] = "owner" if is_owner else "guest"
        records.append(record)
    assert read_accounts(encoded_registry(records, version=version)) == ()


@pytest.mark.parametrize("owner_count", [0, 2])
def test_serialization_requires_exactly_one_owner(password_hash, owner_count):
    with pytest.raises(ValueError):
        auth.serialize_accounts(tuple(
            auth.Account(f"fixture_member_{index}", password_hash, index < owner_count)
            for index in range(2)
        ))


@pytest.mark.parametrize("role", ["owner", "advanced", "user"])
def test_non_guest_accounts_cannot_have_an_empty_password(password_hash, role):
    owner = auth.Account("fixture_owner", password_hash, True)
    account = auth.Account("fixture_member", "", role == "owner", "guest" if role == "owner" else role)
    accounts = (account,) if role == "owner" else (owner, account)
    with pytest.raises(ValueError):
        auth.serialize_accounts(accounts)

    record = {"u": "fixture_member", "p": "", "o": role == "owner", "r": role}
    records = [record] if role == "owner" else [owner_record(password_hash), record]
    assert read_accounts(encoded_registry(records)) == ()


@pytest.mark.parametrize("role", ["guest", "user", "advanced"])
def test_malformed_nonempty_password_records_are_rejected(password_hash, role):
    with pytest.raises(ValueError):
        auth.serialize_accounts((
            auth.Account("fixture_owner", password_hash, True),
            auth.Account("fixture_member", "not-a-password-record", role=role),
        ))
    assert read_accounts(encoded_registry([
        owner_record(password_hash),
        {"u": "fixture_member", "p": "not-a-password-record", "o": False, "r": role},
    ])) == ()


@pytest.mark.parametrize("record", [
    {"o": False, "r": "owner"},
    {"o": False, "r": "admin"},
    {"o": False, "r": None},
    {"o": False, "r": ["guest"]},
    {"o": "false", "r": "guest"},
    {"o": True, "r": "guest"},
    {"o": False},
])
def test_reader_rejects_invalid_role_and_owner_fields(password_hash, record):
    assert read_accounts(encoded_registry([
        owner_record(password_hash),
        {"u": "fixture_member", "p": password_hash, **record},
    ])) == ()


def test_reader_does_not_truncate_an_oversized_registry(password_hash):
    records = [owner_record(password_hash)] + [
        {"u": f"fixture_guest_{index}", "p": "", "o": False, "r": "guest"}
        for index in range(20)
    ]
    assert read_accounts(encoded_registry(records)) == ()


@pytest.mark.parametrize("role, expected", [
    ("owner", (True, True, True, True, True, True)),
    ("advanced", (True, True, False, True, True, True)),
    ("user", (True, False, False, False, True, True)),
    ("guest", (False, False, False, False, False, False)),
    (None, (False, False, False, False, False, False)),
])
def test_role_capabilities(password_hash, role, expected):
    account = None if role is None else auth.Account(
        "fixture_member", password_hash, role == "owner", "guest" if role == "owner" else role,
    )
    assert auth.account_capabilities(account) == dict(zip((
        "configure", "manage_env", "manage_roles", "manage_accounts", "create_accounts", "download_config",
    ), expected))


def test_session_markers_change_with_identity_password_and_downgrade(password_hash):
    user = auth.Account("fixture_user", password_hash, role="user")
    guest = auth.Account(user.username, password_hash, role="guest")
    renamed = auth.Account("fixture_other", password_hash, role="user")
    new_password = auth.Account(user.username, auth.hash_password("fixture-new-password"), role="user")
    advanced = auth.Account(user.username, password_hash, role="advanced")

    assert len({auth.account_session_marker(item) for item in (user, guest, renamed, new_password, advanced)}) == 5
    assert auth.account_session_marker(user) == auth.account_session_marker(user)


def test_passwordless_guests_do_not_share_session_markers():
    assert auth.account_session_marker(auth.Account("fixture_guest_a", "")) != auth.account_session_marker(
        auth.Account("fixture_guest_b", "")
    )


def test_session_key_is_persistent_private_and_independent_of_accounts(tmp_path, password_hash):
    key_path = tmp_path / "runtime" / ".webui-session-key"
    empty = auth.read_auth_config({})
    configured = auth.read_auth_config({
        "WEBUI_ADMIN_USERNAME": "fixture_owner",
        "WEBUI_ADMIN_PASSWORD_HASH": password_hash,
    })

    first = auth.session_secret(empty, key_path)

    assert len(bytes.fromhex(first)) == 32
    assert first == auth.session_secret(configured, key_path)
    assert first == key_path.read_text().strip()
    assert first not in auth.serialize_accounts(configured.accounts)
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
    assert first != auth.session_secret(configured, tmp_path / "another" / ".webui-session-key")


def test_session_key_repairs_permissions_without_rotation(tmp_path):
    key_path = tmp_path / ".webui-session-key"
    config = auth.read_auth_config({})
    first = auth.session_secret(config, key_path)
    key_path.chmod(0o644)

    assert auth.session_secret(config, key_path) == first
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_concurrent_processes_initialize_one_persistent_session_key(tmp_path):
    key_path = tmp_path / "runtime" / ".webui-session-key"
    script = (
        "import sys; from modern_webui.auth import read_auth_config, session_secret; "
        "print(session_secret(read_auth_config({}), sys.argv[1]))"
    )

    def read_in_new_process(_index):
        result = subprocess.run(
            [sys.executable, "-c", script, str(key_path)],
            cwd=tmp_path, capture_output=True, text=True, check=True, timeout=20,
        )
        return result.stdout.strip()

    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(read_in_new_process, range(8)))

    assert len(set(values)) == 1
    assert values[0] == auth.session_secret(auth.read_auth_config({}), key_path)
    assert stat.S_IMODE(key_path.stat().st_mode) == 0o600


def test_session_key_refuses_symlink_without_touching_target(tmp_path):
    target = tmp_path / "fixture-target"
    target.write_text("synthetic-content")
    target.chmod(0o644)
    key_path = tmp_path / ".webui-session-key"
    key_path.symlink_to(target)

    with pytest.raises(OSError):
        auth.session_secret(auth.read_auth_config({}), key_path)

    assert target.read_text() == "synthetic-content"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_session_key_refuses_a_symlinked_parent_directory(tmp_path):
    target = tmp_path / "fixture-directory"
    target.mkdir()
    runtime = tmp_path / "runtime"
    runtime.symlink_to(target, target_is_directory=True)

    with pytest.raises(OSError):
        auth.session_secret(auth.read_auth_config({}), runtime / ".webui-session-key")

    assert list(target.iterdir()) == []


def test_invalid_session_key_is_not_silently_replaced(tmp_path):
    key_path = tmp_path / ".webui-session-key"
    key_path.write_text("fixture-invalid-secret")

    with pytest.raises(ValueError):
        auth.session_secret(auth.read_auth_config({}), key_path)

    assert key_path.read_text() == "fixture-invalid-secret"


def test_importing_auth_does_not_initialize_runtime(tmp_path):
    source_root = tmp_path / "src"
    package = source_root / "modern_webui"
    package.mkdir(parents=True)
    shutil.copyfile(Path(auth.__file__), package / "auth.py")
    environment = {**os.environ, "PYTHONPATH": str(source_root)}

    subprocess.run(
        [sys.executable, "-c", "from modern_webui import auth"],
        cwd=tmp_path, env=environment, capture_output=True, check=True, timeout=20,
    )

    assert not (tmp_path / "runtime").exists()
