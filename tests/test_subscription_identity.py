"""Signed local identity fixtures; no real authorization credentials."""
import time
from types import SimpleNamespace
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
import pytest

from utils import subscription_siwc as siwc
from utils.subscription_state import SubscriptionError
from utils import subscription_state as state


@pytest.mark.parametrize("aud,azp,accepted", [
    ("oaiapp_synthetic", None, True),
    ("oaiapp_synthetic", "oaiapp_synthetic", True),
    ("oaiapp_synthetic", "other-client", False),
    (["oaiapp_synthetic", "other-resource"], None, False),
    (["oaiapp_synthetic", "other-resource"], "other-client", False),
    (["oaiapp_synthetic", "other-resource"], "oaiapp_synthetic", True),
])
def test_id_token_binds_authorized_party_to_registration(aud, azp, accepted):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claims = {"iss": siwc.ISSUER, "sub": "synthetic-subject", "aud": aud,
              "exp": int(time.time()) + 600, "iat": int(time.time()), "nonce": "synthetic-nonce"}
    if azp is not None:
        claims["azp"] = azp
    token = jwt.encode(claims, key, algorithm="RS256")
    with patch.object(jwt.PyJWKClient, "get_signing_key_from_jwt", return_value=SimpleNamespace(key=key.public_key())):
        if accepted:
            assert siwc._validate_id_token(token, client_id="oaiapp_synthetic", nonce="synthetic-nonce")["sub"] == "synthetic-subject"
        else:
            with pytest.raises(SubscriptionError, match="authorized-party"):
                siwc._validate_id_token(token, client_id="oaiapp_synthetic", nonce="synthetic-nonce")


@pytest.mark.parametrize("expires_in,usable", [(90, True), (-1, False)])
def test_temporary_early_refresh_failure_keeps_live_token(tmp_path, monkeypatch, expires_in, usable):
    monkeypatch.setenv("ADR_SUBSCRIPTION_DIR", str(tmp_path))
    record = {"client_id": "oaiapp_synthetic", "subject": "synthetic-subject",
              "access_token": "synthetic-access", "refresh_token": "synthetic-refresh",
              "expires_at": time.time() + expires_in, "scopes": ["chatgpt.tokens.use.direct"]}
    state.write_accounts({"schema": 1, "active": record["client_id"], "accounts": {record["client_id"]: record}})
    with patch.object(siwc, "_post_form", side_effect=state.SubscriptionTransientError("Synthetic OAuth outage")) as exchange:
        for _ in range(2):
            if usable:
                assert siwc.get_access_token() == "synthetic-access"
            else:
                with pytest.raises(state.SubscriptionTransientError):
                    siwc.get_access_token()
        assert exchange.call_count == 1
    assert state.read_accounts()["accounts"][record["client_id"]]["refresh_token"] == "synthetic-refresh"
