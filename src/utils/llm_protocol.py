"""Lightweight LLM wire contract shared by worker inference and WebUI probes.

No worker settings, parsers, queues or model credentials are imported here.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from utils import llm_endpoint_capabilities as capabilities
from utils.llm_endpoint_capabilities import is_unsupported_endpoint_error
from utils.llm_parameters import call_with_adaptive_parameters
from utils.secret_redaction import redact_credentials

logger = logging.getLogger(__name__)

class LLMEndpointCapabilityError(RuntimeError):
    """The provider exposes no usable endpoint for the request."""

class LLMResponseError(RuntimeError):
    """Raised when an LLM provider returned no usable response text."""


class LLMEndpointUnsupportedError(LLMResponseError, LLMEndpointCapabilityError):
    """Raised when a compatible gateway exposes neither usable request route."""


def _safe_llm_failure_detail(exc: Optional[BaseException]) -> str:
    """Return useful nested provider diagnostics without exposing credentials.

    Compatible OpenAI clients often wrap a socket/DNS failure in a terse
    ``APIConnectionError('Connection error.')``.  The useful reason sits on
    its chained exception, which used to be discarded when we raised the
    generic empty-response error.  Retain that context for retry records and
    the WebUI, but redact credentials before it leaves the exception chain.
    """
    details = []
    seen = set()
    current = exc
    while current is not None and id(current) not in seen and len(details) < 4:
        seen.add(id(current))
        detail = str(current).strip()
        if detail and detail not in details:
            details.append(detail)
        current = current.__cause__ or current.__context__

    return redact_credentials(" -> ".join(details), limit=600)


def _text_from_parts(value: Any) -> Optional[str]:
    """Extract text from SDK strings, content arrays, or typed objects."""
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        candidate = value.get("text")
        return candidate.strip() if isinstance(candidate, str) and candidate.strip() else None
    if not isinstance(value, (list, tuple)):
        return None

    parts = []
    for part in value:
        if isinstance(part, dict):
            candidate = part.get("text")
        else:
            candidate = getattr(part, "text", None)
        if isinstance(candidate, str) and candidate.strip():
            parts.append(candidate.strip())
    return "\n".join(parts).strip() or None

def extract_chat_text(response: Any) -> Optional[str]:
    """Extract final text from a chat-completions response."""
    choices = response.get("choices") if isinstance(response, dict) else getattr(response, "choices", None)
    if not isinstance(choices, (list, tuple)) or not choices:
        return None
    message = choices[0].get("message") if isinstance(choices[0], dict) else getattr(choices[0], "message", None)
    if message is None and isinstance(choices[0], dict):
        message = choices[0].get("message")
    if isinstance(message, dict):
        content = message.get("content")
        reasoning = message.get("reasoning_content")
    else:
        content = getattr(message, "content", None)
        reasoning = getattr(message, "reasoning_content", None)

    text = _text_from_parts(content)
    if text:
        return text
    # A few reasoning-model gateways expose the only generated text under
    # reasoning_content.  It is still validated by the caller (JSON/schema
    # parsing), so it cannot silently become a successful fake result.
    return _text_from_parts(reasoning)

def extract_responses_text(response: Any) -> Optional[str]:
    """Extract text from the OpenAI Responses API and compatible gateways."""
    output_text = response.get("output_text") if isinstance(response, dict) else getattr(response, "output_text", None)
    text = _text_from_parts(output_text)
    if text:
        return text

    output = response.get("output") if isinstance(response, dict) else getattr(response, "output", None)
    if not isinstance(output, (list, tuple)):
        return None
    parts = []
    for item in output:
        content = item.get("content") if isinstance(item, dict) else getattr(item, "content", None)
        item_text = _text_from_parts(content)
        if item_text:
            parts.append(item_text)
    return "\n".join(parts).strip() or None


def response_usage(response):
    return response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)

def call_llm_with_fallback(
    client: Any,
    model: str,
    prompt: str,
    temperature: Optional[float],
    response_format: Optional[Dict[str, str]] = None,
    system_prompt: Optional[str] = None,
    *,
    base_url: str = "",
    parameter_mode: str = "auto",
    reasoning_effort: str = "medium",
    call_chat_completion=None,
    call_responses=None,
    use_capability_cache: bool = True,
) -> tuple[str, Any]:
    """Call the provider's supported endpoint without blind route fallback.

    Chat Completions remains the portable first choice.  A Responses call
    is attempted only after a *successful but empty* chat response or an
    explicitly unsupported Chat route, and a 404/405/501 is cached by
    base URL.  That turns an OpenAI-SDK attribute check into actual
    endpoint detection: gateways such as qnaigc that expose no Responses
    API stop receiving the same failing fallback for every paper/retry.
    """
    last_error: Optional[BaseException] = None
    chat_returned_empty = False
    messages = []
    if isinstance(system_prompt, str) and system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt.strip()})
    messages.append({"role": "user", "content": prompt})
    chat_extra = {
        "model": model,
        "messages": messages,
    }
    if response_format is not None:
        chat_extra["response_format"] = response_format
    generation_options = {"parameter_mode": parameter_mode, "reasoning_effort": reasoning_effort}
    if call_chat_completion is None:
        call_chat_completion = lambda client, **kwargs: (
            client.generate_chat(**kwargs) if getattr(client, "subscription_provider", None)
            else client.chat.completions.create(**kwargs)
        )
    if call_responses is None:
        call_responses = lambda client, **kwargs: (
            client.generate_responses(**kwargs) if getattr(client, "subscription_provider", None)
            else client.responses.create(**kwargs)
        )
    # WebUI probes use the same negotiation but always make a fresh request.
    def endpoint_is_known_unsupported(url, endpoint):
        return use_capability_cache and capabilities.endpoint_is_known_unsupported(url, endpoint)

    def record_endpoint_capability(*args, **kwargs):
        if use_capability_cache:
            capabilities.record_endpoint_capability(*args, **kwargs)

    # Subscription adapters use a dedicated, restricted Responses endpoint
    # even though they present a chat-shaped interface to legacy agents.
    # The endpoint has no temperature capability, so automatic mode falls
    # through to reasoning effort instead of sending an unsupported field.
    # Never consult or mutate generic provider endpoint-capability caches.
    if getattr(client, "subscription_provider", None):
        subscription_kwargs = dict(chat_extra)
        # The subscription Responses route supports reasoning effort but
        # never accepts temperature, regardless of the selected mode.
        subscription_kwargs["reasoning_effort"] = generation_options["reasoning_effort"]
        response = call_chat_completion(client, **subscription_kwargs)
        text = extract_chat_text(response)
        if not text:
            raise LLMResponseError("Subscription provider returned empty content.")
        return text, response_usage(response)

    base_url = base_url or str(getattr(client, "base_url", "") or "")
    chat_is_unavailable = endpoint_is_known_unsupported(base_url, "chat_completions")

    if not chat_is_unavailable:
        try:
            response = call_with_adaptive_parameters(
                lambda **kwargs: call_chat_completion(client, **kwargs),
                model_name=model,
                base_url=base_url,
                endpoint="chat_completions",
                parameter_mode=generation_options["parameter_mode"],
                temperature=temperature,
                reasoning_effort=generation_options["reasoning_effort"],
                extra=chat_extra,
                log=logger,
            )
            text = extract_chat_text(response)
            if text:
                record_endpoint_capability(base_url, "chat_completions", "supported")
                return text, response_usage(response)
            # A 2xx response with no usable text can legitimately be a
            # Responses-only gateway, so it is the one safe fallback case.
            last_error = LLMResponseError("chat.completions 返回空正文")
            chat_returned_empty = True
        except Exception as exc:
            if is_unsupported_endpoint_error(exc):
                record_endpoint_capability(
                    base_url, "chat_completions", "unsupported", reason=exc
                )
                chat_is_unavailable = True
                last_error = exc
            else:
                # Authentication, schema, rate-limit and network failures
                # belong to the original route. Trying another endpoint
                # would duplicate work or mask the real diagnosis.
                detail = _safe_llm_failure_detail(exc)
                message = "Chat Completions 调用失败"
                if detail:
                    message += f"（{detail}）"
                raise LLMResponseError(message) from exc

    responses = getattr(client, "responses", None)
    responses_is_unavailable = endpoint_is_known_unsupported(base_url, "responses")
    if (
        not responses_is_unavailable
        and responses is not None
        and callable(getattr(responses, "create", None))
    ):
        # ``instructions`` is the native Responses API system-instruction
        # field. Keep ``input`` as a portable string: some compatible
        # gateways accept Responses but do not accept Chat's message-item
        # shape here.
        response_extra = {"model": model, "input": prompt}
        if isinstance(system_prompt, str) and system_prompt.strip():
            response_extra["instructions"] = system_prompt.strip()
        if response_format is not None:
            # Responses API names the equivalent of chat.com's
            # ``response_format`` as ``text.format``.
            response_extra["text"] = {"format": response_format}
        try:
            response = call_with_adaptive_parameters(
                lambda **kwargs: call_responses(client, **kwargs),
                model_name=model,
                base_url=base_url,
                endpoint="responses",
                parameter_mode=generation_options["parameter_mode"],
                temperature=temperature,
                reasoning_effort=generation_options["reasoning_effort"],
                extra=response_extra,
                log=logger,
            )
            text = extract_responses_text(response)
            if text:
                record_endpoint_capability(base_url, "responses", "supported")
                return text, response_usage(response)
            last_error = LLMResponseError("Responses API 返回空正文")
        except TypeError as exc:
            # Some compatible gateways accept the endpoint but reject
            # optional OpenAI parameters. Retry once with only the
            # portable model/input shape; a real empty response remains a
            # failure for the outer retry policy.
            last_error = exc
            minimal_response_kwargs = {"model": model, "input": prompt}
            if isinstance(system_prompt, str) and system_prompt.strip():
                # A Responses-compatible gateway that rejects
                # ``instructions`` still receives the original task
                # semantics through the universally accepted text input.
                minimal_response_kwargs["input"] = (
                    f"{system_prompt.strip()}\n\n{prompt}"
                )
            had_optional_fields = (
                "instructions" in response_extra
                or "text" in response_extra
                or temperature is not None
                or generation_options["parameter_mode"] in {"auto", "reasoning"}
            )
            if had_optional_fields:
                try:
                    response = call_responses(client, **minimal_response_kwargs)
                    text = extract_responses_text(response)
                    if text:
                        record_endpoint_capability(base_url, "responses", "supported")
                        return text, response_usage(response)
                    last_error = LLMResponseError("Responses API 返回空正文")
                except Exception as retry_exc:
                    if is_unsupported_endpoint_error(retry_exc):
                        record_endpoint_capability(
                            base_url, "responses", "unsupported", reason=retry_exc
                        )
                    last_error = retry_exc
        except Exception as exc:
            if is_unsupported_endpoint_error(exc):
                record_endpoint_capability(
                    base_url, "responses", "unsupported", reason=exc
                )
            last_error = exc

    # A provider that has already rejected Responses and has just returned
    # no usable Chat text has no viable route for this request. Mark it
    # fatal so tenacity does not spend several exponential-backoff cycles
    # reissuing the same Chat request without any possible fallback.
    if chat_returned_empty and endpoint_is_known_unsupported(base_url, "responses"):
        detail = _safe_llm_failure_detail(last_error)
        message = "Chat Completions 未返回可用正文，且 Responses API 已确认不受此服务支持"
        if detail:
            message += f"（{detail}）"
        raise LLMEndpointUnsupportedError(message) from last_error

    if chat_is_unavailable and (
        responses_is_unavailable
        or endpoint_is_known_unsupported(base_url, "responses")
    ):
        detail = _safe_llm_failure_detail(last_error)
        message = "LLM 服务未提供可用的 Chat Completions 或 Responses 端点"
        if detail:
            message += f"（最后错误：{detail}）"
        raise LLMEndpointUnsupportedError(message) from last_error

    detail = _safe_llm_failure_detail(last_error)
    message = "LLM 未返回可用正文"
    if detail:
        message += f"（最后错误：{detail}）"
    raise LLMResponseError(message) from last_error
