"""Persistent revocation of individual signed WebUI sessions."""

from collections.abc import Callable
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import time

from starlette.middleware.sessions import SessionMiddleware
from starlette.types import Receive, Scope, Send


SESSION_MAX_AGE = 7 * 24 * 60 * 60
_SESSION_ID = re.compile(r"[a-f0-9]{32}")


def valid_id(session_id: object) -> bool:
    return isinstance(session_id, str) and _SESSION_ID.fullmatch(session_id) is not None


def is_revoked(path: Path, session_id: object) -> bool:
    if not valid_id(session_id):
        return True
    try:
        path.stat()
    except FileNotFoundError:
        return False
    except OSError:
        return True

    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as db:
            return db.execute("SELECT 1 FROM revoked_sessions WHERE id = ?", (session_id,)).fetchone() is not None
    except sqlite3.Error:
        return True


def revoke(path: Path, session_id: object) -> None:
    if not valid_id(session_id):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    os.close(fd)
    now = time.time()
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS revoked_sessions (id TEXT PRIMARY KEY, expires_at REAL NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS revoked_sessions_expiry ON revoked_sessions(expires_at)")
        db.execute("DELETE FROM revoked_sessions WHERE expires_at < ?", (now,))
        db.execute("INSERT OR REPLACE INTO revoked_sessions VALUES (?, ?)", (session_id, now + SESSION_MAX_AGE))


class RevocableSessionMiddleware(SessionMiddleware):
    def __init__(self, app, *, revocations_path: Callable[[], Path], **kwargs):
        super().__init__(app, **kwargs)
        self.revocations_path = revocations_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        cookie_prefix = self.session_cookie.encode("ascii") + b"="

        async def discard_revoked_cookie(message):
            if message["type"] == "http.response.start":
                session_id = scope["session"].get("session_id")
                headers = message["headers"]
                if session_id and any(
                    key == b"set-cookie" and value.startswith(cookie_prefix) for key, value in headers
                ) and is_revoked(self.revocations_path(), session_id):
                    message["headers"] = [
                        (key, value) for key, value in headers
                        if key != b"set-cookie" or not value.startswith(cookie_prefix)
                    ]
            await send(message)

        await super().__call__(scope, receive, discard_revoked_cookie)
