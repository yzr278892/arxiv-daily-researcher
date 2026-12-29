"""Bounded, read-only model discovery for OpenAI-compatible providers."""
from __future__ import annotations

import json
import unicodedata
from typing import Any

import httpx

from utils.llm_providers import normalize_provider_base_url
from utils.llm_proxy import httpx_proxy_kwargs


MAX_CATALOG_MODELS = 5_000
MAX_CATALOG_BYTES = 2 * 1024 * 1024


class ModelCatalogError(ValueError):
    """A safe catalog failure that contains no upstream body or credentials."""


def _model_text(value: Any, *, limit: int = 256) -> bool:
    return (
        isinstance(value, str) and bool(value.strip()) and len(value) <= limit
        and not any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)
    )


def parse_model_catalog(body: Any) -> dict[str, Any]:
    # Some compatible gateways expose a plain list or call it ``models``.
    # Keep their exact identifiers: a display name is never an API alias.
    rows = body if isinstance(body, list) else (
        body.get("data", body.get("models")) if isinstance(body, dict) else None
    )
    if not isinstance(rows, list):
        raise ModelCatalogError("模型目录格式无效，可手动添加模型。")
    models = {}
    truncated = False
    for row in rows:
        if isinstance(row, str):
            model_id, name = row, row
        elif isinstance(row, dict):
            model_id = row.get("id")
            name = row.get("display_name") or model_id
        else:
            continue
        if not _model_text(model_id):
            continue
        if model_id in models:
            continue
        if len(models) >= MAX_CATALOG_MODELS:
            truncated = True
            break
        models[model_id] = {
            "id": model_id,
            "display_name": name if _model_text(name, limit=512) else model_id,
        }
    if rows and not models:
        raise ModelCatalogError("模型目录中没有有效的模型 ID，可手动添加模型。")
    return {
        "models": sorted(models.values(), key=lambda row: (row["id"].casefold(), row["id"])),
        "truncated": truncated,
    }


def fetch_model_catalog(
    base_url: str, api_key: str, *, proxy_url: str = "", no_proxy: str = "",
) -> dict[str, Any]:
    """Read GET /models once; this never sends an inference request.

    Reference: https://developers.openai.com/api/reference/resources/models/methods/list
    Redirects are not followed with credentials, and failure bodies are not
    reflected into logs or the browser. A failed refresh cannot change the
    caller's saved model selections.
    """
    base = normalize_provider_base_url(base_url)
    if not isinstance(api_key, str) or len(api_key) > 12_000 or any(
        char in api_key for char in ("\r", "\n", "\x00")
    ):
        raise ModelCatalogError("API Key 格式无效。")
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    try:
        with httpx.Client(
            timeout=httpx.Timeout(25, connect=10), follow_redirects=False,
            **httpx_proxy_kwargs(base, proxy_url=proxy_url, no_proxy=no_proxy),
        ) as client:
            with client.stream("GET", base.rstrip("/") + "/models", headers=headers) as response:
                status = response.status_code
                if status != 200:
                    if status in {401, 403}:
                        raise ModelCatalogError("获取模型失败：请检查该供应商的密钥和访问权限。")
                    if status in {404, 405, 501}:
                        raise ModelCatalogError("该服务未提供模型目录，可手动添加模型。")
                    if status == 429:
                        raise ModelCatalogError("获取模型遇到限流，请稍后重试。")
                    if 300 <= status < 400:
                        raise ModelCatalogError("模型目录发生重定向，请填写服务商的最终 API 地址。")
                    raise ModelCatalogError(f"获取模型失败（HTTP {status}），请稍后重试。")
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_CATALOG_BYTES:
                        raise ModelCatalogError("模型目录响应过大，可手动添加模型。")
                    chunks.append(chunk)
        body = json.loads(b"".join(chunks))
    except ModelCatalogError:
        raise
    except httpx.TimeoutException as exc:
        raise ModelCatalogError("获取模型超时，请检查服务地址或稍后重试。") from exc
    except (httpx.HTTPError, ValueError, RecursionError) as exc:
        raise ModelCatalogError("无法读取模型目录，请检查服务地址、代理和网络。") from exc
    return parse_model_catalog(body)
