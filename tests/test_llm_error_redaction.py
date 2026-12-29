"""Synthetic provider failures keep diagnostics without disclosing credentials."""

import json
import logging
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, quote_plus

import httpx
import openai
import pytest

from utils import secret_redaction
from utils.llm_health import safe_llm_error_summary
from utils.llm_parameters import _safe_detail, clear_parameter_cache
from utils.llm_protocol import LLMResponseError, _safe_llm_failure_detail, call_llm_with_fallback
from utils.secret_redaction import redact_credentials


@pytest.fixture(autouse=True)
def clear_negotiation_state():
    clear_parameter_cache()
    yield
    clear_parameter_cache()


@pytest.mark.parametrize("detail,secrets", [
    ("Authorization: Bearer synthetic-bearer+/==; HTTP 401", ("synthetic-bearer",)),
    ("authorization=basic c3ludGhldGljLXVzZXI6cGFzcw==; HTTP 401", ("c3ludGhldGljLXVzZXI6cGFzcw",)),
    ("Bearer synthetic-standalone.token+/= denied", ("synthetic-standalone",)),
    ("{'Authorization': 'Bearer synthetic-header', 'X-Api-Key': 'synthetic-api-key'}",
     ("synthetic-header", "synthetic-api-key")),
    ('{"api_key": "synthetic, quoted key", "refresh_token": "synthetic-refresh", '
     '"id_token": "synthetic-id", "client_secret": "synthetic-client"}',
     ("synthetic, quoted key", "synthetic-refresh", "synthetic-id", "synthetic-client")),
    ('Incorrect API key provided: "synthetic supplied key"; param=temperature', ("synthetic supplied key",)),
    ('token="synthetic unterminated value', ("synthetic unterminated value",)),
    ("https://synthetic-user:synthetic-pass@example.test/v1?token=synthetic-query&model=chosen",
     ("synthetic-user", "synthetic-pass", "synthetic-query")),
    ("socks5h://synthetic-user:synthetic-pass@proxy.example.test:1080", ("synthetic-user", "synthetic-pass")),
    ("https://example.test/v1?access%5Ftoken=synthetic%2Fencoded%3Bvalue&request_id=req_visible",
     ("synthetic%2Fencoded%3Bvalue",)),
    ("https://example.test/callback?code=synthetic-code&state=synthetic-state#access_token=synthetic-fragment",
     ("synthetic-code", "synthetic-state", "synthetic-fragment")),
    ("Invalid credentials: sk-synthetic-private rk-synthetic-project pk-synthetic-publish",
     ("synthetic-private", "synthetic-project", "synthetic-publish")),
    ("Token rejected: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzeW50aGV0aWMifQ.c3ludGhldGlj",
     ("eyJhbGciOiJIUzI1NiJ9", "c3ludGhldGlj")),
])
def test_redaction_covers_common_credential_encodings(detail, secrets):
    result = redact_credentials(detail)
    assert "***" in result
    assert all(secret not in result for secret in secrets)


def test_redaction_preserves_non_secret_diagnostics():
    detail = "HTTP 422\n code=unsupported_parameter; param=temperature; request_id=req_visible"
    assert redact_credentials(detail) == (
        "HTTP 422 code=unsupported_parameter; param=temperature; request_id=req_visible"
    )
    assert redact_credentials("https://example.test/v1?model=chosen&request_id=req_visible") == (
        "https://example.test/v1?model=chosen&request_id=req_visible"
    )


def test_known_secrets_cover_unlabelled_echoes_and_url_escaped_values():
    secret = "synthetic opaque credential/+="
    value = f"Rejected {secret}; encoded {quote(secret, safe='')}; form {quote_plus(secret, safe='')}; HTTP 401"
    assert redact_credentials(value, secrets=(secret,)) == "Rejected ***; encoded ***; form ***; HTTP 401"


@pytest.mark.parametrize("summarize,limit", [
    (_safe_detail, 240), (_safe_llm_failure_detail, 600), (safe_llm_error_summary, 360),
])
def test_public_summary_redacts_before_truncating(summarize, limit):
    error = RuntimeError(
        "HTTP 400 temperature unsupported; Authorization: Bearer "
        + "synthetic-bearer" * 100 + "; retry available"
    )
    summary = summarize(error)
    assert "synthetic-bearer" not in summary
    assert "HTTP 400 temperature unsupported" in summary
    assert "retry available" in summary
    assert len(summary) <= limit


@pytest.mark.parametrize("summarize", [_safe_llm_failure_detail, safe_llm_error_summary])
def test_chained_failures_are_redacted_and_cycles_remain_bounded(summarize):
    outer = RuntimeError("Connection error.")
    inner = RuntimeError(
        "DNS resolution failed via socks5h://synthetic-user:synthetic-pass@proxy.example.test:1080; "
        '{"Authorization": "Bearer synthetic-nested-token"}'
    )
    outer.__cause__ = inner
    inner.__context__ = outer
    summary = summarize(outer)
    assert "Connection error. -> DNS resolution failed" in summary
    assert "proxy.example.test:1080" in summary
    assert "synthetic-" not in summary


def test_health_summary_preserves_empty_and_minimum_limit_contracts():
    assert safe_llm_error_summary(None) is None
    assert safe_llm_error_summary("   ") is None
    assert len(safe_llm_error_summary("visible diagnostic " * 20, limit=1)) == 40


def test_parameter_downgrade_does_not_leak_sdk_error_payloads(caplog):
    requests = []

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if "temperature" in payload:
            message = "temperature unsupported; Authorization: Bearer synthetic-temperature-secret"
            parameter = "temperature"
        elif "reasoning_effort" in payload:
            message = 'reasoning_effort unsupported; {"api_key": "synthetic-reasoning-secret"}'
            parameter = "reasoning_effort"
        else:
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})
        return httpx.Response(400, json={"error": {
            "code": "unsupported_parameter", "param": parameter, "message": message,
        }})

    with openai.OpenAI(
        api_key="synthetic-request-key", base_url="https://redaction.example.test/v1", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    ) as client, caplog.at_level(logging.WARNING, logger="utils.llm_protocol"):
        text, _ = call_llm_with_fallback(
            client, "synthetic-model", "Synthetic check.", 0.3, use_capability_cache=False,
        )

    assert text == "OK" and len(requests) == 3
    assert "temperature" in requests[0] and "reasoning_effort" in requests[1]
    assert "temperature" not in requests[2] and "reasoning_effort" not in requests[2]
    assert "synthetic-temperature-secret" not in caplog.text
    assert "synthetic-reasoning-secret" not in caplog.text
    assert "temperature" in caplog.text and "reasoning" in caplog.text and "400" in caplog.text


def test_protocol_fallback_and_health_summary_redact_chained_sdk_failures():
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if request.url.path.endswith("chat/completions"):
            return httpx.Response(404, json={"error": {"message": "unknown endpoint /chat/completions"}})
        return httpx.Response(503, json={"error": {"message": (
            "Upstream unavailable; Authorization: Bearer synthetic-response-secret; "
            "https://synthetic-user:synthetic-pass@example.test/v1?token=synthetic-query-secret"
        )}})

    with openai.OpenAI(
        api_key="synthetic-request-key", base_url="https://redaction.example.test/v1", max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
    ) as client, pytest.raises(LLMResponseError) as raised:
        call_llm_with_fallback(client, "synthetic-model", "Synthetic check.", 0.3, use_capability_cache=False)

    assert requests == ["/v1/chat/completions", "/v1/responses"]
    assert raised.value.__cause__ is not None
    for summary in (str(raised.value), safe_llm_error_summary(raised.value)):
        assert "503" in summary and "Upstream unavailable" in summary
        assert "synthetic-" not in summary


def test_redactor_import_does_not_require_worker_configuration_or_sdk(tmp_path):
    # Match the slim WebUI image, which supplies an empty utils package init.
    package = tmp_path / "utils"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "secret_redaction.py").write_bytes(Path(secret_redaction.__file__).read_bytes())
    code = (
        "import sys\n"
        f"sys.path.insert(0, {str(tmp_path)!r})\n"
        "from utils.secret_redaction import redact_credentials\n"
        "assert redact_credentials('token=synthetic-only') == 'token=***'\n"
        "assert not {'config', 'openai', 'pydantic'}.intersection(sys.modules)\n"
    )
    subprocess.run([sys.executable, "-I", "-c", code], check=True, capture_output=True, text=True)
