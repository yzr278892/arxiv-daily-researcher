"""Authentication core for the standalone management WebUI.

The account registry is stored in the portable environment configuration, so
accounts remain valid across ordinary image upgrades and CLI configuration.
"""

from __future__ import annotations

import base64
import binascii
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows native fallback
    fcntl = None
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional


_HASH_SCHEME = "pbkdf2_sha256"
_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$")
_ACCOUNTS_ENV_KEY = "WEBUI_ACCOUNTS"
_MAX_MANAGED_ACCOUNTS = 20
_ACCOUNT_ROLES = frozenset({"owner", "advanced", "user", "guest"})
_AUTHORIZATION_VERSION = re.compile(r"[0-9a-f]{32}")
_SESSION_KEY_PATH = Path(__file__).resolve().parents[2] / "runtime" / ".webui-session-key"
_PBKDF2_ITERATIONS = 600_000
_ATTEMPT_WINDOW_SECONDS = 15 * 60
_MAX_ATTEMPT_ENTRIES = 10_000
_attempt_lock = threading.Lock()
_attempt_state: OrderedDict[str, tuple[int, float, float]] = OrderedDict()
_dummy_hash_lock = threading.Lock()
_dummy_password_hash: str | None = None


@dataclass(frozen=True)
class Account:
    username: str
    password_hash: str
    is_owner: bool = False
    role: str = "guest"
    authorization_version: str = ""


@dataclass(frozen=True)
class AuthConfig:
    enabled: bool
    username: str
    password_hash: str
    session_timeout_minutes: int
    accounts: tuple[Account, ...] = ()


def account_role(account: Account) -> str:
    """Return the effective role, keeping the legacy owner flag authoritative."""
    if (
        not isinstance(account.is_owner, bool)
        or not isinstance(account.role, str)
        or account.role not in _ACCOUNT_ROLES
    ):
        raise ValueError("账户角色无效。")
    if account.is_owner:
        # Positional Account(username, password_hash, True) remains valid.
        if account.role not in {"guest", "owner"}:
            raise ValueError("管理员账户角色无效。")
        return "owner"
    if account.role == "owner":
        raise ValueError("不能将普通账户声明为管理员。")
    return account.role


def account_capabilities(account: Account | None) -> dict[str, bool]:
    """Expose one capability contract for request guards and the WebUI."""
    role = account_role(account) if account is not None else "guest"
    return {
        "configure": role != "guest",
        "manage_env": role in {"owner", "advanced"},
        "manage_roles": role == "owner",
        "manage_accounts": role in {"owner", "advanced"},
        "create_accounts": role != "guest",
        "download_config": role != "guest",
    }


def _as_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _bounded_int(value: object, default: int, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return parsed if minimum <= parsed <= maximum else default


def _urlsafe_b64decode(value: str) -> Optional[bytes]:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (TypeError, ValueError, binascii.Error):
        return None


def _password_hash_components(password_hash: object) -> Optional[tuple[int, bytes, bytes]]:
    """Parse and cheaply validate the persisted PBKDF2 record structure.

    Loading the account registry is on the request path for every protected
    WebUI endpoint.  It must validate stored records without deriving a test
    password hash: PBKDF2 is intentionally expensive and using it merely to
    inspect an already persisted record added roughly half a second to each
    request on the deployment host.
    """
    try:
        scheme, raw_iterations, encoded_salt, encoded_digest = str(password_hash).split(":", 3)
        iterations = int(raw_iterations)
        if scheme != _HASH_SCHEME or not 100_000 <= iterations <= 1_000_000:
            return None
        salt = base64.urlsafe_b64decode(encoded_salt.encode("ascii"))
        expected_digest = base64.urlsafe_b64decode(encoded_digest.encode("ascii"))
        if len(salt) < 16 or len(expected_digest) != 32:
            return None
    except (AttributeError, ValueError, UnicodeEncodeError, binascii.Error):
        return None
    return iterations, salt, expected_digest


def verify_password_hash(password_hash: str, password: str) -> Optional[bool]:
    """Verify a PBKDF2 record stored by the account manager."""
    components = _password_hash_components(password_hash)
    if components is None:
        return None
    iterations, salt, expected_digest = components
    actual_digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual_digest, expected_digest)


def _read_accounts(raw_value: object) -> tuple[Account, ...]:
    if not isinstance(raw_value, str) or not raw_value.strip():
        return ()
    encoded = raw_value.strip()
    if len(encoded) > 32_768:
        return ()
    decoded = _urlsafe_b64decode(encoded)
    if decoded is None:
        return ()
    try:
        payload = json.loads(decoded.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError):
        return ()
    if (
        not isinstance(payload, dict)
        or type(payload.get("v")) is not int
        or payload["v"] not in {1, 2}
    ):
        return ()
    raw_accounts = payload.get("accounts")
    if not isinstance(raw_accounts, list) or not 1 <= len(raw_accounts) <= _MAX_MANAGED_ACCOUNTS:
        return ()

    accounts: list[Account] = []
    usernames: set[str] = set()
    owner_seen = False
    for item in raw_accounts:
        if not isinstance(item, dict):
            return ()
        username = item.get("u")
        password_hash = item.get("p")
        is_owner = item.get("o", False)
        authorization_version = item.get("a", "")
        if (
            not isinstance(username, str)
            or not isinstance(password_hash, str)
            or not isinstance(is_owner, bool)
            or not _valid_authorization_version(authorization_version)
        ):
            return ()
        # Existing non-owner accounts were never explicitly granted a role.
        # Preserve their credentials while migrating them to read-only access.
        role = ("owner" if is_owner else "guest") if payload["v"] == 1 else item.get("r")
        if (
            not _USERNAME_PATTERN.fullmatch(username)
            or username in usernames
            or not isinstance(role, str)
            or role not in _ACCOUNT_ROLES
            or (role == "owner") != is_owner
            or (is_owner and owner_seen)
            or (
                (password_hash != "" or role != "guest")
                and _password_hash_components(password_hash) is None
            )
        ):
            return ()
        owner_seen = owner_seen or is_owner
        accounts.append(Account(
            username, password_hash, is_owner=is_owner, role="guest" if is_owner else role,
            authorization_version=authorization_version,
        ))
        usernames.add(username)
    if not owner_seen:
        return ()
    return tuple(accounts)


def read_auth_config(env_values: Mapping[str, object]) -> AuthConfig:
    accounts = _read_accounts(env_values.get(_ACCOUNTS_ENV_KEY))
    if accounts:
        owner = next((account for account in accounts if account.is_owner), accounts[0])
        username, password_hash = owner.username, owner.password_hash
    else:
        username = str(env_values.get("WEBUI_ADMIN_USERNAME", "")).strip()
        password_hash = str(env_values.get("WEBUI_ADMIN_PASSWORD_HASH", "")).strip()
        # Keep the legacy single-account fallback behavior unchanged: an old
        # malformed value remains a configured account whose login check
        # fails safely, rather than unexpectedly exposing first-run setup.
        if _USERNAME_PATTERN.fullmatch(username) and password_hash:
            accounts = (Account(username, password_hash, is_owner=True),)
    return AuthConfig(
        enabled=_as_bool(env_values.get("WEBUI_AUTH_ENABLED"), True),
        username=username,
        password_hash=password_hash,
        session_timeout_minutes=_bounded_int(
            env_values.get("WEBUI_SESSION_TIMEOUT_MINUTES"),
            10_080,
            minimum=5,
            maximum=10_080,
        ),
        accounts=accounts,
    )


def _configured(config: AuthConfig) -> bool:
    return bool(config.accounts)


def validate_username(username: object) -> str | None:
    """Return a localized-safe validation message for a managed username."""
    if not _USERNAME_PATTERN.fullmatch(str(username or "").strip()):
        return "用户名须为 3–64 位字母、数字、`.`、`_` 或 `-`，且以字母或数字开头。"
    return None


def validate_password(password: object) -> str | None:
    """Apply the documented six-character minimum password policy."""
    if len(str(password or "")) < 6:
        return "密码至少需要 6 个字符。"
    return None


def hash_password(password: str) -> str:
    """Create a versioned PBKDF2 record for the account manager."""
    if message := validate_password(password):
        raise ValueError(message)
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS
    )
    return ":".join(
        (
            _HASH_SCHEME,
            str(_PBKDF2_ITERATIONS),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(digest).decode("ascii"),
        )
    )


def serialize_accounts(accounts: tuple[Account, ...] | list[Account]) -> str:
    """Encode a validated account registry into one dotenv-safe value."""
    values = tuple(accounts)
    if not values or len(values) > _MAX_MANAGED_ACCOUNTS:
        raise ValueError("账户列表无效。")
    roles = [account_role(account) for account in values]
    owners = [role for role in roles if role == "owner"]
    if len(owners) != 1:
        raise ValueError("账户列表必须包含一个管理员账户。")
    seen: set[str] = set()
    for account, role in zip(values, roles):
        if (
            not isinstance(account.username, str)
            or not _USERNAME_PATTERN.fullmatch(account.username)
            or account.username in seen
            or not isinstance(account.password_hash, str)
            or not _valid_authorization_version(account.authorization_version)
            or (
                (account.password_hash != "" or role != "guest")
                and _password_hash_components(account.password_hash) is None
            )
        ):
            raise ValueError("账户列表无效。")
        seen.add(account.username)
    payload = {
        "v": 2,
        "accounts": [
            {"u": account.username, "p": account.password_hash,
             "o": account.is_owner, "r": role, "a": account.authorization_version}
            for account, role in zip(values, roles)
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


def account_is_owner(config: AuthConfig, username: object) -> bool:
    """Whether the authenticated account is the sole administrator."""
    account = find_account(config, username)
    return bool(account and account.is_owner)


def find_account(config: AuthConfig, username: object) -> Optional[Account]:
    candidate = str(username or "").strip()
    for account in config.accounts:
        if hmac.compare_digest(account.username, candidate):
            return account
    return None


def account_session_marker(account: Account) -> str:
    """Revoke a session after its account identity, password or role changes."""
    fields = [account.username, account.password_hash, account_role(account)]
    # Keep markers for existing accounts until their next role change.
    if account.authorization_version:
        fields.append(account.authorization_version)
    material = json.dumps(
        fields,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(
        f"adr-modern-account:v2:{material}".encode("utf-8")
    ).hexdigest()


def _valid_authorization_version(value: object) -> bool:
    return isinstance(value, str) and (not value or _AUTHORIZATION_VERSION.fullmatch(value) is not None)


def session_secret(config: AuthConfig, path: str | os.PathLike[str] | None = None) -> str:
    """Load a private persistent signer that never enters exported settings.

    Lock the key file itself so concurrently starting workers use one value.
    Initialization happens only on this call, never while importing this module.
    ``config`` remains accepted for callers using the previous public signature.
    """
    del config
    key_path = Path(path) if path is not None else _SESSION_KEY_PATH
    key_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if fcntl is None or not hasattr(os, "O_DIRECTORY"):
        if key_path.is_symlink():
            raise ValueError("WebUI 会话密钥必须为独立的普通文件。")
        if key_path.exists():
            if not key_path.is_file():
                raise ValueError("WebUI 会话密钥必须为独立的普通文件。")
            contents = key_path.read_bytes()
            if contents:
                if re.fullmatch(rb"[0-9a-f]{64}\r?\n?", contents) is None:
                    raise ValueError("WebUI 会话密钥文件无效。")
                return contents.decode("ascii").strip()
        value = secrets.token_hex(32)
        tmp_path = key_path.with_name(f".{key_path.name}.{secrets.token_hex(8)}.tmp")
        tmp_path.write_bytes((value + "\n").encode("ascii"))
        os.replace(tmp_path, key_path)
        return value
    directory_fd = os.open(
        key_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
    )
    try:
        key_fd = os.open(
            key_path.name,
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory_fd,
        )
        try:
            fcntl.flock(key_fd, fcntl.LOCK_EX)
            metadata = os.fstat(key_fd)
            current = os.stat(key_path.name, dir_fd=directory_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_nlink != 1
                or (metadata.st_dev, metadata.st_ino) != (current.st_dev, current.st_ino)
            ):
                raise ValueError("WebUI 会话密钥必须为独立的普通文件。")
            os.fchmod(key_fd, 0o600)
            if metadata.st_size == 0:
                value = secrets.token_hex(32)
                contents = (value + "\n").encode("ascii")
                while contents:
                    written = os.write(key_fd, contents)
                    if written == 0:
                        raise OSError("无法写入 WebUI 会话密钥。")
                    contents = contents[written:]
                os.fsync(key_fd)
                os.fsync(directory_fd)
                return value
            contents = os.read(key_fd, 66)
            if re.fullmatch(rb"[0-9a-f]{64}\n?", contents) is None:
                raise ValueError("WebUI 会话密钥文件无效。")
            return contents.decode("ascii").rstrip("\n")
        finally:
            os.close(key_fd)
    finally:
        os.close(directory_fd)


def _retry_delay_seconds(failures: int) -> int:
    if failures < 5:
        return 0
    return min(60, 2 ** min(6, failures - 5))


def verify_unknown_password(password: str) -> None:
    """Spend comparable PBKDF2 work when a login username does not exist."""
    global _dummy_password_hash
    with _dummy_hash_lock:
        if _dummy_password_hash is None:
            _dummy_password_hash = hash_password(secrets.token_hex(16))
        dummy_hash = _dummy_password_hash
    verify_password_hash(dummy_hash, password)


def _prune_attempt_state(now: float) -> None:
    while _attempt_state:
        oldest_key, oldest_val = next(iter(_attempt_state.items()))
        if now - oldest_val[1] > _ATTEMPT_WINDOW_SECONDS:
            _attempt_state.pop(oldest_key, None)
        else:
            break
    while len(_attempt_state) >= _MAX_ATTEMPT_ENTRIES:
        _attempt_state.popitem(last=False)


def _remaining_retry_seconds(username: str) -> int:
    now = time.time()
    with _attempt_lock:
        state = _attempt_state.get(username)
        if state is None:
            return 0
        _failures, last_failure, retry_after = state
        if now - last_failure > _ATTEMPT_WINDOW_SECONDS:
            _attempt_state.pop(username, None)
            return 0
        return max(0, math.ceil(retry_after - now)) if retry_after > now else 0


def _record_failed_attempt(username: str) -> None:
    now = time.time()
    with _attempt_lock:
        existing = _attempt_state.get(username)
        if existing is None:
            _prune_attempt_state(now)
            failures, last_failure = 0, 0.0
        else:
            failures, last_failure, _retry_after = existing
            if now - last_failure > _ATTEMPT_WINDOW_SECONDS:
                failures = 0
        failures += 1
        delay = _retry_delay_seconds(failures)
        _attempt_state[username] = (failures, now, now + delay if delay else 0.0)
        _attempt_state.move_to_end(username)


def _clear_attempts(username: str) -> None:
    with _attempt_lock:
        _attempt_state.pop(username, None)
