"""Freeze a task's model identity and expose only safe cache fingerprints."""
from __future__ import annotations

from dataclasses import MISSING, dataclass, field
import hashlib
import json
from typing import Any

from utils.llm_endpoint_capabilities import normalize_base_url


@dataclass(frozen=True)
class ModelConfiguration:
    api_key: str = field(repr=False)
    base_url: str = field(repr=False)
    model_name: str
    temperature: float = 0.3
    parameter_mode: str = "auto"
    reasoning_effort: str = "medium"
    auth_mode: str = "api_key"
    subscription_provider: str = "openai_siwc"
    subscription_account_id: str | None = field(default=None, repr=False)
    provider_id: str = ""


def freeze_model_config(model: Any, *, account_id: str | None = None) -> ModelConfiguration:
    if isinstance(model, ModelConfiguration):
        return model
    values = {name: getattr(model, name, "" if spec.default is MISSING else spec.default)
              for name, spec in ModelConfiguration.__dataclass_fields__.items()}
    if values["auth_mode"] == "subscription":
        if account_id is None:
            from utils.subscription_state import selected_account
            account_id = selected_account()["client_id"]
        values["subscription_account_id"] = account_id
    return ModelConfiguration(**values)


def freeze_task_models(cheap: Any, smart: Any) -> dict[str, ModelConfiguration]:
    account_id = None
    if any(getattr(model, "auth_mode", "api_key") == "subscription" for model in (cheap, smart)):
        from utils.subscription_state import selected_account
        account_id = selected_account()["client_id"]
    return {"cheap": freeze_model_config(cheap, account_id=account_id),
            "smart": freeze_model_config(smart, account_id=account_id)}


def model_cache_identity(model: Any, temperature: float | None = None) -> dict[str, Any]:
    """Hash provider/account identities; never include keys, URLs or tokens."""
    from utils.llm_parameters import effective_model_parameters

    frozen = freeze_model_config(model)
    subscription = frozen.auth_mode == "subscription"
    result = effective_model_parameters(
        frozen.model_name, None if subscription else temperature,
        parameter_mode="reasoning" if subscription else frozen.parameter_mode,
        reasoning_effort=frozen.reasoning_effort,
    )
    result["auth_mode"] = frozen.auth_mode
    identity = frozen.subscription_account_id if subscription else normalize_base_url(frozen.base_url)
    if not subscription and frozen.provider_id:
        # Preserve the legacy digest when no saved provider is selected.
        # Stable IDs distinguish independent profiles at the same endpoint;
        # display-name edits and secret rotation do not invalidate caches.
        identity = [frozen.provider_id, identity]
    digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
    if subscription:
        result["subscription_provider"] = frozen.subscription_provider
        result["subscription_registration_fingerprint"] = digest
    else:
        result["provider_fingerprint"] = digest
    return result
