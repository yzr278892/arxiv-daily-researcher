"""Tool definitions and request helpers shared by arXiv Daily Researcher MCP."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from functools import lru_cache
from typing import Any

from .auth import session_secret

_CURSOR_LIFETIME = 900
MAX_RESULT_BYTES = 128 * 1024
DEFAULT_PAGE_CHARS = 8_000
MAX_PAGE_CHARS = 16_000
TEXT_PAGE_PROPERTIES = {
    "max_chars": {"type": "integer", "minimum": 1, "maximum": MAX_PAGE_CHARS, "default": DEFAULT_PAGE_CHARS},
    "cursor": {"type": "string", "minLength": 1, "maxLength": 4096},
}


class McpError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, **details: Any):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.details = details


def result_json(payload: Any) -> str:
    return json.dumps(payload, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def result_size(data: dict) -> int:
    return len(result_json({"ok": True, "data": data}).encode("utf-8"))


def spec(name, title, description, scope, properties=None, required=(), *, write=False, group="config",
         open_world=False):
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return {
        "name": name, "title": title, "description": description, "scope": scope,
        "group": group, "write": write, "open_world": open_world, "input_schema": schema,
    }


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _from_b64(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)


@lru_cache(maxsize=1)
def _cursor_key() -> bytes:
    # Use a separate key derivation from the WebUI session cookie.
    return hmac.digest(session_secret(None).encode(), b"adr-mcp-cursor:v1", "sha256")


def encode_cursor(payload: dict, purpose: str) -> str:
    body = _b64(json.dumps(
        [purpose, int(time.time()) + _CURSOR_LIFETIME, payload],
        ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    ).encode())
    signature = _b64(hmac.new(_cursor_key(), body.encode("ascii"), hashlib.sha256).digest())
    return body + "." + signature


def decode_cursor(token: str, purpose: str) -> dict:
    try:
        if len(token) > 4096:
            raise ValueError
        body, signature = token.split(".", 1)
        expected = hmac.digest(_cursor_key(), body.encode("ascii"), "sha256")
        if not hmac.compare_digest(_from_b64(signature), expected):
            raise ValueError
        actual_purpose, expires, payload = json.loads(_from_b64(body))
        if actual_purpose != purpose or not isinstance(payload, dict) or expires < time.time():
            raise ValueError
    except (ValueError, TypeError, binascii.Error, UnicodeError):
        raise McpError("STALE_CURSOR", "游标失效，请从第一页重新查询。") from None
    return payload


def stale_page_cursor() -> McpError:
    return McpError("STALE_CURSOR", "内容、请求参数或令牌已变动，请从第一页重新读取。", True)


def page_position(args: dict, actor: dict, purpose: str, revision: str) -> tuple[int, dict]:
    arguments = {key: value for key, value in args.items() if key != "cursor"}
    signature = hashlib.sha256(json.dumps(arguments, ensure_ascii=True, sort_keys=True).encode()).hexdigest()
    context = {"actor": actor["token_id"], "query": signature, "revision": revision}
    if "cursor" not in args:
        return 0, context
    cursor = decode_cursor(args["cursor"], purpose)
    offset = cursor.get("offset")
    if type(offset) is not int or offset < 0 or any(cursor.get(key) != value for key, value in context.items()):
        raise stale_page_cursor()
    return offset, context


def text_page(data: dict, text: str, max_chars: int, position: tuple[int, dict], purpose: str) -> dict:
    offset, context = position
    end = offset + max_chars
    # The fixed-size envelope plus up to six serialized bytes per character
    # fits within the gateway limit for MAX_PAGE_CHARS.
    cursor = encode_cursor({**context, "offset": end}, purpose) if end < len(text) else None
    return {**data, "text": text[offset:end], "offset": offset, "total_chars": len(text), "next_cursor": cursor}
