"""Exercise subscription errors through the real SDK without network access."""
import json
from unittest.mock import patch

import httpx
import openai
import pytest

from utils import subscription_siwc as siwc
from utils.subscription_state import SubscriptionError, SubscriptionLimitError, SubscriptionTransientError


@pytest.mark.parametrize("event_name", ["error", None, "response.failed"])
@pytest.mark.parametrize("code,error_class", [
    ("subscription_sharing_usage_limit_exceeded", SubscriptionLimitError),
    ("subscription_sharing_usage_unavailable", SubscriptionTransientError),
])
def test_subscription_stream_error_uses_provider_code(event_name, code, error_class):
    payload = {"type": "error", "code": code, "message": "synthetic failure",
               "param": None, "sequence_number": 1}
    if event_name == "response.failed":
        payload = {"type": event_name, "response": {"error": {"code": code}},
                   "sequence_number": 1}
    wire = (f"event: {event_name}\n" if event_name else "") + "data: " + json.dumps(payload) + "\n\n"
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=wire.encode(),
    ))
    adapter = siwc.SIWCClient()
    adapter._account_id = "oaiapp_synthetic_stream_test"
    try:
        with openai.OpenAI(api_key="synthetic-token", max_retries=0,
                           http_client=httpx.Client(transport=transport)) as sdk:
            with patch.object(siwc, "get_access_token", return_value="synthetic-token"), \
                    patch("openai.OpenAI", return_value=sdk):
                with pytest.raises(error_class):
                    adapter.generate_chat(model="gpt6luna", messages=[{"role": "user", "content": "test"}])
                assert (adapter._account_id in siwc._QUOTA_BLOCKED) == (error_class is SubscriptionLimitError)
    finally:
        with siwc._QUOTA_LOCK:
            siwc._QUOTA_BLOCKED.discard(adapter._account_id)


@pytest.mark.parametrize("status,code,error_class", [
    (500, "server_error", SubscriptionTransientError),
    (502, "gateway_failure", SubscriptionTransientError),
    (429, "rate_limit_exceeded", SubscriptionTransientError),
    (429, None, SubscriptionTransientError),
    (429, "subscription_sharing_usage_limit_exceeded", SubscriptionLimitError),
    (403, "subscription_sharing_user_not_eligible", SubscriptionError),
    (401, "invalid_token", SubscriptionError),
    (400, "invalid_request", SubscriptionError),
])
def test_http_classification_preserves_transient_status(status, code, error_class):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json={
        "error": {"code": code, "message": "synthetic error, never display body"},
    }))
    adapter = siwc.SIWCClient()
    adapter._account_id = "oaiapp_synthetic_http_test"
    try:
        with openai.OpenAI(api_key="synthetic-token", max_retries=0,
                           http_client=httpx.Client(transport=transport)) as sdk:
            with patch.object(siwc, "get_access_token", return_value="synthetic-token"), \
                    patch("openai.OpenAI", return_value=sdk):
                with pytest.raises(error_class) as caught:
                    adapter.generate_chat(model="gpt6luna", messages=[{"role": "user", "content": "test"}])
                assert type(caught.value) is error_class
                assert "never display body" not in str(caught.value)
                assert (adapter._account_id in siwc._QUOTA_BLOCKED) == (error_class is SubscriptionLimitError)
    finally:
        with siwc._QUOTA_LOCK:
            siwc._QUOTA_BLOCKED.discard(adapter._account_id)
