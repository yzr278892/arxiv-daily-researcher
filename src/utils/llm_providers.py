"""Pure validation, migration and role resolution for saved LLM providers.

This module performs no filesystem, environment, account or network reads.
Workspace documents hold provider metadata only; callers supply secrets in
an explicit environment mapping and persist migration updates separately.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit


MAX_API_PROVIDERS = 32
MAX_SUBSCRIPTION_ACCOUNTS = 32
MAX_MODELS_PER_PROVIDER = 100
MAX_PROVIDER_BASE_URL_LENGTH = 2048
DEFAULT_LLM_BASE_URL = "https://api.openai.com/v1"
DEFAULT_LLM_MODEL = "gpt-4o"
_PROVIDER_ID = re.compile(r"[a-z][a-z0-9_]{0,47}\Z")
_PROVIDER_SECRET = re.compile(r"LLM_PROVIDER_([A-Z][A-Z0-9_]{0,47})__API_KEY\Z")
_ROLES = ("cheap", "smart")


def _has_control(value: str) -> bool:
    return any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)


def provider_secret_key(provider_id: str) -> str:
    if not isinstance(provider_id, str) or not _PROVIDER_ID.fullmatch(provider_id):
        raise ValueError("供应商 ID 必须以小写字母开头，且仅含小写字母、数字或下划线，最多 48 个字符。")
    return f"LLM_PROVIDER_{provider_id.upper()}__API_KEY"


def is_provider_secret_key(key: object) -> bool:
    return isinstance(key, str) and _PROVIDER_SECRET.fullmatch(key) is not None


def _text(value: object, *, label: str, limit: int, empty: bool = False) -> str:
    if not isinstance(value, str) or _has_control(value) or len(value) > limit:
        raise ValueError(f"{label}必须是不含控制字符且不超过 {limit} 个字符的字符串。")
    if not value.strip() and not (empty and value == ""):
        raise ValueError(f"{label}不能为空。")
    return value


def normalize_provider_base_url(value: object) -> str:
    value = _text(value, label="供应商 Base URL", limit=MAX_PROVIDER_BASE_URL_LENGTH).strip()
    if any(char.isspace() for char in value) or any(char in value for char in "\\?#"):
        raise ValueError("供应商 Base URL 必须是无空白、查询参数或片段的 HTTP(S) 地址。")
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (
            parsed.scheme.lower() in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and (port is None or 1 <= port <= 65535)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("供应商 Base URL 必须是有效的 HTTP(S) 地址，且不能包含用户信息。")
    return value


def _models(raw: object) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError("供应商常用模型必须是列表。")
    result = []
    seen = set()
    for value in raw:
        model = _text(value, label="模型 ID", limit=256)
        if model not in seen:
            result.append(model)
            seen.add(model)
        if len(result) > MAX_MODELS_PER_PROVIDER:
            raise ValueError("每个供应商或订阅账户最多保存 100 个常用模型。")
    return result


def _object(raw: object, *, label: str, fields: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"{label}必须是对象。")
    if set(raw) - fields:
        raise ValueError(f"{label}包含不支持的字段；密钥必须通过独立的密钥设置保存。")
    return raw


def normalize_llm_workspace(raw: object) -> dict[str, Any] | None:
    """Return a fresh canonical document, preserving exact model aliases."""
    if raw is None:
        return None
    raw = _object(raw, label="LLM 工作区", fields={"version", "api_providers", "subscription_models", "roles"})
    version = raw.get("version", 1)
    if type(version) is not int or version != 1:
        raise ValueError("LLM 工作区 version 必须为 1。")
    raw_providers = raw.get("api_providers", [])
    if not isinstance(raw_providers, list) or len(raw_providers) > MAX_API_PROVIDERS:
        raise ValueError("API 供应商必须是列表，且最多保存 32 个。")
    providers = []
    by_id = {}
    for row in raw_providers:
        row = _object(row, label="API 供应商", fields={"id", "name", "base_url", "models"})
        provider_id = row.get("id")
        provider_secret_key(provider_id)
        if provider_id in by_id:
            raise ValueError("API 供应商 ID 不能重复。")
        provider = {
            "id": provider_id,
            "name": _text(row.get("name"), label="供应商名称", limit=80).strip(),
            "base_url": normalize_provider_base_url(row.get("base_url")),
            "models": _models(row.get("models", [])),
        }
        providers.append(provider)
        by_id[provider_id] = provider

    raw_subscriptions = raw.get("subscription_models", {})
    if not isinstance(raw_subscriptions, dict) or len(raw_subscriptions) > MAX_SUBSCRIPTION_ACCOUNTS:
        raise ValueError("订阅常用模型必须按账户 client_id 保存为对象，且最多保存 32 个账户。")
    subscriptions = {}
    for client_id, models in raw_subscriptions.items():
        client_id = _text(client_id, label="订阅 client_id", limit=256)
        if client_id != client_id.strip():
            raise ValueError("订阅 client_id 不能包含首尾空白。")
        subscriptions[client_id] = _models(models)

    raw_roles = _object(raw.get("roles", {}), label="LLM 角色", fields=set(_ROLES))
    roles = {}
    for role_name in _ROLES:
        role = _object(raw_roles.get(role_name, {}), label="LLM 角色绑定", fields={"auth_mode", "provider_id", "model"})
        mode = role.get("auth_mode", "api_key")
        if not isinstance(mode, str) or mode not in {"api_key", "subscription"}:
            raise ValueError("LLM 角色 auth_mode 必须是 api_key 或 subscription。")
        provider_id = role.get("provider_id", "")
        if not isinstance(provider_id, str):
            raise ValueError("LLM 角色 provider_id 必须是字符串。")
        model = _text(role.get("model", ""), label="角色模型 ID", limit=256, empty=True)
        if mode == "subscription":
            if provider_id:
                raise ValueError("订阅角色不能绑定 API 供应商。")
        elif provider_id:
            provider_secret_key(provider_id)
            if provider_id not in by_id:
                raise ValueError("角色所选的 API 供应商已不存在，请重新选择。")
            if model and model not in by_id[provider_id]["models"]:
                raise ValueError("角色模型不在所选 API 供应商的常用模型列表中。")
        elif model:
            raise ValueError("选择 API 模型前必须先选择供应商。")
        roles[role_name] = {"auth_mode": mode, "provider_id": provider_id, "model": model}
    return {"version": 1, "api_providers": providers, "subscription_models": subscriptions, "roles": roles}


def _env_text(env: Mapping[str, str], key: str, default: str = "") -> str:
    value = env.get(key, default)
    if not isinstance(value, str) or _has_control(value):
        raise ValueError("LLM 环境配置必须是不含控制字符的字符串。")
    return value


def _legacy_role(env: Mapping[str, str], role: str) -> dict[str, str]:
    prefix = f"{role.upper()}_LLM__"
    mode = _env_text(env, prefix + "AUTH_MODE", "api_key")
    if mode not in {"api_key", "subscription"}:
        raise ValueError("LLM 角色 auth_mode 必须是 api_key 或 subscription。")
    return {
        "auth_mode": mode, "provider_id": "",
        "model_name": _env_text(env, prefix + "MODEL_NAME", DEFAULT_LLM_MODEL),
        "base_url": _env_text(env, prefix + "BASE_URL", DEFAULT_LLM_BASE_URL),
        "api_key": _env_text(env, prefix + "API_KEY", "sk-dummy"),
    }


def migrate_legacy_workspace(
    env: Mapping[str, str], *, subscription_client_id: str = ""
) -> tuple[dict[str, Any], dict[str, str]]:
    """Calculate a legacy migration without persisting or inventing secrets."""
    subscription_client_id = _text(subscription_client_id, label="订阅 client_id", limit=256, empty=True)
    if subscription_client_id != subscription_client_id.strip():
        raise ValueError("订阅 client_id 不能包含首尾空白。")
    workspace = {"version": 1, "api_providers": [], "subscription_models": {}, "roles": {}}
    secrets: dict[str, str] = {}
    shared: dict[tuple, dict[str, Any]] = {}
    for role_name in _ROLES:
        legacy = _legacy_role(env, role_name)
        prefix = f"{role_name.upper()}_LLM__"
        binding = {"auth_mode": legacy["auth_mode"], "provider_id": "", "model": ""}
        workspace["roles"][role_name] = binding
        model = _text(legacy["model_name"], label="角色模型 ID", limit=256, empty=True)
        if legacy["auth_mode"] == "subscription":
            binding["model"] = model
            if subscription_client_id and model:
                models = workspace["subscription_models"].setdefault(subscription_client_id, [])
                if model not in models:
                    models.append(model)
            continue
        key = _env_text(env, prefix + "API_KEY")
        explicit_model = _env_text(env, prefix + "MODEL_NAME")
        if (not key.strip() or key.strip() == "sk-dummy") and not explicit_model.strip():
            continue
        base = normalize_provider_base_url(legacy["base_url"])
        parsed = urlsplit(base)
        identity = (parsed.scheme.lower(), parsed.hostname.lower(), parsed.port, parsed.path.rstrip("/"), key)
        provider = shared.get(identity)
        if provider is None:
            provider_id = f"legacy_{role_name}"
            provider = {"id": provider_id, "name": f"Legacy {role_name}", "base_url": base, "models": []}
            shared[identity] = provider
            workspace["api_providers"].append(provider)
            # An explicit empty key also suppresses stale process values.
            secrets[provider_secret_key(provider_id)] = key
        if model and model not in provider["models"]:
            provider["models"].append(model)
        binding.update(provider_id=provider["id"], model=model)
    return normalize_llm_workspace(workspace), secrets


def resolve_workspace_roles(
    workspace: object, env: Mapping[str, str]
) -> dict[str, dict[str, str]]:
    """Resolve private runtime role bindings; an incomplete workspace stays empty."""
    normalized = normalize_llm_workspace(workspace)
    if normalized is None:
        return {role: _legacy_role(env, role) for role in _ROLES}
    providers = {provider["id"]: provider for provider in normalized["api_providers"]}
    result = {}
    for role_name, role in normalized["roles"].items():
        provider = providers.get(role["provider_id"])
        result[role_name] = {
            "auth_mode": role["auth_mode"], "provider_id": role["provider_id"],
            "model_name": role["model"], "base_url": provider["base_url"] if provider else "",
            "api_key": _env_text(env, provider_secret_key(provider["id"]))
                if provider and role["model"] else "",
        }
    return result
