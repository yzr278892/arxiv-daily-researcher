"""Negotiate generation parameters with the actual model endpoint.

No model-name allowlist is used.  The first request tries the configured
preference, and only an explicit "unsupported parameter" response triggers a
downgrade.  A model that rejects both ``temperature`` and ``reasoning_effort``
still receives a normal request without either parameter, so parameter
compatibility can never break a research run.

Negotiation results are cached per ``(base_url, model, endpoint)`` for the
worker process.  Configuration errors (an unknown mode or effort) still fail
early because those are operator mistakes, not provider capabilities.
"""

from __future__ import annotations

import logging
import re
import threading
from typing import Any, Callable, Dict, List, Optional

from utils.secret_redaction import redact_credentials

logger = logging.getLogger(__name__)

PARAMETER_MODES = ("auto", "reasoning", "temperature")
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

_TEMPERATURE = "temperature"
_REASONING = "reasoning"
_ENDPOINTS = {"chat_completions", "responses"}

# Only an explicit capability error should trigger a downgrade.  Authentication,
# context-length, rate-limit and schema errors must keep their normal path.
_UNSUPPORTED_HINTS = re.compile(
    r"unsupported|not\s+support|does\s+not\s+support|unknown|unrecognized|"
    r"unexpected|invalid",
    re.IGNORECASE,
)
_PARAMETER_MARKERS = {
    _TEMPERATURE: re.compile(r"\btemperature\b", re.IGNORECASE),
    _REASONING: re.compile(r"\breasoning(?:_effort|\.effort)?\b", re.IGNORECASE),
}

_CAPABILITY_LOCK = threading.Lock()
_UNSUPPORTED_CACHE: Dict[tuple, set] = {}


def _validate_configuration(parameter_mode: str, reasoning_effort: str) -> None:
    if parameter_mode not in PARAMETER_MODES:
        raise ValueError(f"Invalid parameter mode: {parameter_mode}")
    if reasoning_effort not in REASONING_EFFORTS:
        raise ValueError(f"Invalid reasoning effort: {reasoning_effort}")


def _cache_key(base_url: str, model_name: str, endpoint: str) -> tuple:
    return (
        str(base_url or "").rstrip("/"),
        str(model_name or "").strip(),
        endpoint,
    )


def _unsupported_parameters(base_url: str, model_name: str, endpoint: str) -> set:
    with _CAPABILITY_LOCK:
        return set(_UNSUPPORTED_CACHE.get(_cache_key(base_url, model_name, endpoint), set()))


def mark_parameter_unsupported(
    base_url: str, model_name: str, endpoint: str, parameter: str
) -> None:
    """Remember one rejected parameter for this provider/model/endpoint."""
    with _CAPABILITY_LOCK:
        _UNSUPPORTED_CACHE.setdefault(
            _cache_key(base_url, model_name, endpoint), set()
        ).add(parameter)


def clear_parameter_cache() -> None:
    """Reset negotiation state (tests and explicit provider reconfiguration)."""
    with _CAPABILITY_LOCK:
        _UNSUPPORTED_CACHE.clear()


def _parameter_payload(endpoint: str, parameter: str, temperature: Optional[float], reasoning_effort: str) -> Dict[str, Any]:
    if parameter == _TEMPERATURE:
        return {"temperature": temperature} if temperature is not None else {}
    if endpoint == "responses":
        return {"reasoning": {"effort": reasoning_effort}}
    return {"reasoning_effort": reasoning_effort}


def generation_parameter_candidates(
    model_name: str,
    temperature: Optional[float],
    *,
    endpoint: str = "chat_completions",
    parameter_mode: str = "auto",
    reasoning_effort: str = "medium",
    base_url: str = "",
) -> List[Dict[str, Any]]:
    """Return ordered parameter payloads to try for one request.

    ``auto`` starts with temperature because it is the most widely accepted
    parameter; a rejection falls back to reasoning effort and finally to no
    generation parameter at all.  Explicit modes put their preference first but
    still use the same fail-safe downgrade chain.
    """
    if endpoint not in _ENDPOINTS:
        raise ValueError(f"Unsupported endpoint: {endpoint}")
    _validate_configuration(parameter_mode, reasoning_effort)

    if parameter_mode == "reasoning":
        order = [_REASONING, _TEMPERATURE]
    else:
        order = [_TEMPERATURE, _REASONING]

    rejected = _unsupported_parameters(base_url, model_name, endpoint)
    candidates: List[Dict[str, Any]] = []
    for parameter in order:
        if parameter in rejected:
            continue
        payload = _parameter_payload(endpoint, parameter, temperature, reasoning_effort)
        if payload and payload not in candidates:
            candidates.append(payload)
    if {} not in candidates:
        candidates.append({})
    return candidates


def _error_status(exc: BaseException) -> int:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else 0


def _error_text(exc: BaseException) -> str:
    parts = [str(exc)]
    for attribute in ("body", "code", "param"):
        value = getattr(exc, attribute, None)
        if value:
            parts.append(str(value))
    return " ".join(parts)


def unsupported_parameter(
    exc: BaseException, *, preferred: Optional[str] = None
) -> Optional[str]:
    """Return ``temperature``/``reasoning`` only for a capability rejection.

    ``preferred`` is the parameter that was actually sent.  Some gateways
    mention both fields in one message (for example, temperature is rejected
    because reasoning is active); preferring the sent field avoids an extra
    request with the wrong parameter.
    """
    if _error_status(exc) not in {400, 404, 422}:
        return None
    text = _error_text(exc)
    if not _UNSUPPORTED_HINTS.search(text):
        return None
    if (
        preferred in _PARAMETER_MARKERS
        and _PARAMETER_MARKERS[preferred].search(text)
    ):
        return preferred
    if _PARAMETER_MARKERS[_TEMPERATURE].search(text):
        return _TEMPERATURE
    if _PARAMETER_MARKERS[_REASONING].search(text):
        return _REASONING
    return None


def _safe_detail(exc: BaseException) -> str:
    return redact_credentials(exc, limit=240)


def call_with_adaptive_parameters(
    call: Callable[..., Any],
    *,
    model_name: str,
    base_url: str,
    endpoint: str,
    parameter_mode: str,
    temperature: Optional[float],
    reasoning_effort: str,
    extra: Dict[str, Any],
    log: Optional[logging.Logger] = None,
) -> Any:
    """Invoke ``call`` and downgrade only when a parameter is rejected.

    A provider error unrelated to generation parameters is re-raised unchanged;
    this function never hides authentication, quota, timeout, or schema errors.
    """
    active_logger = log or logger
    candidates = generation_parameter_candidates(
        model_name,
        temperature,
        endpoint=endpoint,
        parameter_mode=parameter_mode,
        reasoning_effort=reasoning_effort,
        base_url=base_url,
    )

    last_error: Optional[BaseException] = None
    for payload in candidates:
        try:
            return call(**extra, **payload)
        except Exception as exc:
            sent_parameter = (
                _TEMPERATURE
                if "temperature" in payload
                else _REASONING
                if "reasoning_effort" in payload or "reasoning" in payload
                else None
            )
            parameter = unsupported_parameter(exc, preferred=sent_parameter)
            if parameter is None:
                raise
            mark_parameter_unsupported(base_url, model_name, endpoint, parameter)
            last_error = exc
            active_logger.warning(
                "LLM 模型 %s 不接受 %s 参数，已自动降级重试（不影响本次调用）：%s",
                model_name,
                "temperature" if parameter == _TEMPERATURE else "reasoning effort",
                _safe_detail(exc),
            )

    if last_error is not None:
        raise last_error
    return call(**extra)


def effective_model_parameters(
    model_name: str,
    temperature: Optional[float],
    *,
    parameter_mode: str = "auto",
    reasoning_effort: str = "medium",
) -> Dict[str, Any]:
    """Return the non-secret configuration snapshot used by run fingerprints.

    Include both preference and fallback parameters: either may affect the
    actual request after provider negotiation. A frozen subscription config
    supplies reasoning mode and no temperature because that route ignores it.
    """
    _validate_configuration(parameter_mode, reasoning_effort)
    snapshot: Dict[str, Any] = {"model_name": model_name, "parameter_mode": parameter_mode,
                                "reasoning_effort": reasoning_effort}
    if temperature is not None:
        snapshot["temperature"] = temperature
    return snapshot
