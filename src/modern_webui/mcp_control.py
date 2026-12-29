"""Local MCP credentials, lifecycle and audit state for the management panel."""

from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time

from .auth import Account, account_capabilities, account_role, account_session_marker, find_account
from .mcp_common import McpError

CONTROL_PATH = Path(__file__).resolve().parents[2] / "runtime" / ".mcp-control.sqlite"
_TOKEN_PATTERN = re.compile(r"adr_mcp_([a-f0-9]{24})\.([A-Za-z0-9_-]{43})")
_TOKEN_ID_PATTERN = re.compile(r"[a-f0-9]{24}")
_MAX_TOKENS = 32
# Keep the non-null column compatible with older WebUI builds during rollback.
_PERMANENT_EXPIRY = 253_402_300_799  # 9999-12-31 23:59:59 UTC
_TOKEN_DEPENDENCIES = {
    "config:write": ("config:read",),
    "papers:preference": ("papers:read",),
    "data:write": ("papers:read", "papers:preference"),
    "papers:rescore": ("papers:read",),
    "tasks:run": ("tasks:read",),
}
_SCOPE_TEXT = {
    "config:read": ("读取配置", "按 WebUI 分类查看可用的设置。", "Read settings", "Read settings by WebUI category."),
    "config:write": ("修改配置", "预览并保存获准的设置。", "Change settings", "Preview and save permitted settings."),
    "reports:read": ("读取报告", "检索归档并读取报告内容。", "Read reports", "Search and read archived reports."),
    "papers:read": ("读取论文", "检索论文、分析和报告交付记录。", "Read papers", "Read papers, analyses and delivery records."),
    "stats:read": ("读取统计", "提取研究运行和模型用量。", "Read statistics", "Query research runs and model usage."),
    "papers:preference": ("修改收藏", "更新指定论文的收藏或阅读偏好。", "Change favorites", "Update the favorite or reading preference for a selected paper."),
    "data:write": ("修改论文数据", "更正获准的论文题录或更新收藏。", "Edit paper data", "Correct supported paper metadata or update favorites."),
    "papers:rescore": ("重新评分", "为指定论文排队重评并查看结果。", "Rescore papers", "Queue rescoring for a selected paper and check the result."),
    "tasks:read": ("查看任务", "查询 Worker 队列和任务执行结果。", "Read tasks", "Check the Worker queue and task results."),
    "tasks:run": ("运行任务", "启动 WebUI 支持的后台任务，并可续跑、重试或停止相应任务。", "Run tasks", "Start Worker tasks from WebUI workflows, or resume, retry, or stop eligible tasks."),
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY CHECK (id = 1), enabled INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tokens (
    id TEXT PRIMARY KEY, digest TEXT NOT NULL, username TEXT NOT NULL, marker TEXT NOT NULL,
    label TEXT NOT NULL, scopes TEXT NOT NULL, created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL, last_used_at INTEGER
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, token_id TEXT NOT NULL,
    tool TEXT NOT NULL, outcome TEXT NOT NULL
);
"""
_log = logging.getLogger(__name__)


def account_scopes(account: Account) -> frozenset[str]:
    if not account_capabilities(account)["configure"]:
        return frozenset()
    if account_role(account) in {"owner", "advanced"}:
        return frozenset(_SCOPE_TEXT)
    return frozenset(_SCOPE_TEXT.keys() - {"data:write"})


def _with_dependencies(scopes: list[str]) -> frozenset[str]:
    return frozenset(scopes).union(
        requirement for scope in scopes for requirement in _TOKEN_DEPENDENCIES.get(scope, ())
    )


def scope_catalog(language: str, scopes: frozenset[str]) -> list[dict]:
    offset = 2 if language == "en" else 0
    return [
        {"id": key, "label": labels[offset], "description": labels[offset + 1],
         "requires": list(_TOKEN_DEPENDENCIES.get(key, ()))}
        for key, labels in _SCOPE_TEXT.items() if key in scopes
    ]


def _timestamp(value: int | None) -> str | None:
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


@contextmanager
def _connect(*, initialize: bool = False, readonly: bool = False):
    path = CONTROL_PATH
    if initialize:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
    if path.is_symlink():
        raise OSError("MCP control storage must be a regular file")
    mode = "ro" if readonly else "rw"
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True, timeout=2)) as connection:
        connection.row_factory = sqlite3.Row
        if initialize:
            connection.executescript(_SCHEMA)
        with connection:
            yield connection


def _enabled(connection) -> bool:
    settings = connection.execute("SELECT enabled FROM settings WHERE id = 1").fetchone()
    return bool(settings and settings["enabled"])


def status(account: Account, scopes: frozenset[str]) -> tuple[bool, list[dict]]:
    if not CONTROL_PATH.exists():
        return False, []
    with _connect(readonly=True) as connection:
        enabled = _enabled(connection)
        rows = connection.execute(
            """SELECT id, label, scopes, created_at, expires_at, last_used_at FROM tokens
               WHERE username = ? AND marker = ? ORDER BY created_at DESC, id""",
            (account.username, account_session_marker(account)),
        ).fetchall()
    return enabled, [
        {"id": row["id"], "label": row["label"], "scopes": sorted(_with_dependencies(json.loads(row["scopes"])) & scopes),
         "created_at": _timestamp(row["created_at"]),
         "expires_at": None if row["expires_at"] == _PERMANENT_EXPIRY else _timestamp(row["expires_at"]),
         "last_used_at": _timestamp(row["last_used_at"])}
        for row in rows
    ]


def set_enabled(enabled: bool) -> None:
    if not enabled and not CONTROL_PATH.exists():
        return
    with _connect(initialize=True) as connection:
        connection.execute(
            """INSERT INTO settings(id, enabled) VALUES(1, ?)
               ON CONFLICT(id) DO UPDATE SET enabled=excluded.enabled""",
            (int(enabled),),
        )


def issue(account: Account, payload: dict) -> dict:
    label = payload.get("label")
    scopes = payload.get("scopes")
    days = payload.get("expires_in_days", 30)
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 80 or not label.isprintable():
        raise McpError("INVALID_LABEL", "请输入 1 至 80 个可打印字符作为令牌名称。")
    if not isinstance(scopes, list) or not scopes or len(scopes) > len(_SCOPE_TEXT) or any(
        not isinstance(scope, str) or scope not in _SCOPE_TEXT for scope in scopes
    ):
        raise McpError("INVALID_SCOPE", "请选择至少一项有效的 MCP 权限。")
    if days is not None and (type(days) is not int or not 1 <= days <= 365):
        raise McpError("INVALID_EXPIRY", "请选择永久有效，或填写 1 至 365 天的有效期。")
    allowed = _with_dependencies(scopes)
    if not allowed <= account_scopes(account):
        raise McpError("FORBIDDEN_SCOPE", "当前账户无权授予所选 MCP 权限。")
    token_id = secrets.token_hex(12)
    token = f"adr_mcp_{token_id}.{secrets.token_urlsafe(32)}"
    marker = account_session_marker(account)
    now = int(time.time())
    expires_at = _PERMANENT_EXPIRY if days is None else now + days * 86400
    with _connect(initialize=True) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "DELETE FROM tokens WHERE (expires_at <> ? AND expires_at <= ?) OR (username = ? AND marker <> ?)",
            (_PERMANENT_EXPIRY, now, account.username, marker),
        )
        if connection.execute("SELECT count(*) FROM tokens WHERE username = ?", (account.username,)).fetchone()[0] >= _MAX_TOKENS:
            raise McpError("TOKEN_LIMIT", "有效令牌已达到 32 个，请撤销一个后再签发。")
        connection.execute(
            """INSERT INTO tokens(id,digest,username,marker,label,scopes,created_at,expires_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (token_id, hashlib.sha256(token.encode("ascii")).hexdigest(), account.username, marker,
             label.strip(), json.dumps(sorted(allowed)), now, expires_at),
        )
    return {"id": token_id, "token": token}


def revoke(account: Account, token_id: str) -> None:
    if not _TOKEN_ID_PATTERN.fullmatch(token_id):
        raise McpError("INVALID_TOKEN_ID", "令牌编号无效。")
    if CONTROL_PATH.exists():
        with _connect() as connection:
            connection.execute(
                "DELETE FROM tokens WHERE id = ? AND username = ? AND marker = ?",
                (token_id, account.username, account_session_marker(account)),
            )


def authorize(header: str, load_auth) -> dict:
    if not CONTROL_PATH.exists():
        raise McpError("MCP_DISABLED", "MCP 服务已关闭。")
    scheme, _, token = header.partition(" ")
    match = _TOKEN_PATTERN.fullmatch(token) if scheme.lower() == "bearer" else None
    with _connect(readonly=True) as connection:
        if not _enabled(connection):
            raise McpError("MCP_DISABLED", "MCP 服务已关闭。")
        if match is None:
            raise McpError("INVALID_TOKEN", "请提供有效的 MCP 令牌。")
        row = connection.execute("SELECT * FROM tokens WHERE id = ?", (match[1],)).fetchone()
    digest = hashlib.sha256(token.encode("ascii")).hexdigest()
    expected = row["digest"] if row else "0" * 64
    if not hmac.compare_digest(digest, expected) or row is None:
        raise McpError("INVALID_TOKEN", "请提供有效的 MCP 令牌。")
    if row["expires_at"] != _PERMANENT_EXPIRY and row["expires_at"] <= time.time():
        raise McpError("INVALID_TOKEN", "请提供有效的 MCP 令牌。")
    config = load_auth()
    account = find_account(config, row["username"]) if config.enabled else None
    if account is None or not account_capabilities(account)["configure"] or not hmac.compare_digest(
        row["marker"], account_session_marker(account)
    ):
        raise McpError("INVALID_TOKEN", "账户授权已失效。请在 WebUI 签发新令牌。")
    return {
        "username": account.username, "role": account_role(account), "token_id": row["id"],
        "scopes": _with_dependencies(json.loads(row["scopes"])) & account_scopes(account),
        "last_used_at": row["last_used_at"],
    }


def record_use(actor: dict, tool: str, outcome: str, *, write: bool) -> None:
    now = int(time.time())
    stale = (actor["last_used_at"] or 0) < now - 60
    if not write and not stale:
        return
    try:
        with _connect() as connection:
            if stale:
                connection.execute(
                    """UPDATE tokens SET last_used_at = ? WHERE id = ?
                       AND (last_used_at IS NULL OR last_used_at < ?)""",
                    (now, actor["token_id"], now - 60),
                )
            if write:
                connection.execute(
                    "INSERT INTO audit(at,token_id,tool,outcome) VALUES(?, ?, ?, ?)",
                    (now, actor["token_id"], tool, outcome),
                )
                connection.execute("DELETE FROM audit WHERE id <= (SELECT max(id)-1000 FROM audit)")
    except (sqlite3.Error, OSError) as exc:
        _log.warning("MCP audit storage unavailable (%s)", type(exc).__name__)
