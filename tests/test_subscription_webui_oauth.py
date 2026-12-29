"""Owner-authenticated ChatGPT OAuth WebUI and callback tests.

No external calls or real OAuth credentials are used.
"""
import sys
import asyncio
import re
import tempfile
import time
import unittest
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from modern_webui import app as webui
from utils import subscription_siwc as siwc
from utils import subscription_state


class LocalWebUIAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.env = {"WEBUI_AUTH_ENABLED": "true"}
        self.client = TestClient(webui.app, client=("127.0.0.1", 50000))
        self.reader = patch.object(webui, "read_env", side_effect=lambda: dict(self.env))
        self.writer = patch.object(
            webui, "write_env", side_effect=lambda values: self.env.update(
                {str(k): str(v) for k, v in values.items()}
            )
        )
        self.reader.start()
        self.writer.start()
        self.addCleanup(self.reader.stop)
        self.addCleanup(self.writer.stop)
        self.addCleanup(self.client.close)
        with webui._SIWC_AUTH_ATTEMPTS_LOCK:
            webui._SIWC_AUTH_ATTEMPTS.clear()
        self.addCleanup(webui._SIWC_AUTH_ATTEMPTS.clear)

    def _setup_owner(self):
        res = self.client.post(
            "/api/auth/setup",
            json={
                "username": "subscription_owner",
                "password": "secret6",
                "password_confirmation": "secret6",
            },
        )
        self.assertEqual(res.status_code, 200, res.text)

    def test_subscription_routes_require_owner_and_authentication(self):
        for route, method in (
            ("/api/subscriptions/status", "get"),
            ("/api/subscriptions/models", "get"),
            ("/api/subscriptions/select", "post"),
            ("/api/subscriptions/disconnect", "post"),
            ("/api/subscriptions/authorize/start", "post"),
            ("/api/subscriptions/authorize/complete", "post"),
        ):
            with self.subTest(route=route):
                response = self.client.post(route, json={}) if method == "post" else self.client.get(route)
                self.assertNotEqual(response.status_code, 200)
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        response = self.client.post("/api/subscriptions/authorize/start", json={})
        self.assertEqual(response.status_code, 403)

    def test_owner_guard_is_opt_in_for_subscription_billing_only(self):
        fake_request = object()
        with patch.object(webui, "_cached_env", return_value={}), patch.object(
            webui, "_require_subscription_owner"
        ) as require:
            webui._require_subscriber_owner_if_needed(fake_request)
            require.assert_not_called()
            webui._require_subscriber_owner_if_needed(
                fake_request, {"CHEAP_LLM__AUTH_MODE": "subscription"}
            )
            require.assert_called_once_with(fake_request)
        with patch.object(webui, "_cached_env", return_value={
            "SMART_LLM__AUTH_MODE": "subscription",
        }), patch.object(webui, "_require_subscription_owner") as require:
            webui._require_subscriber_owner_if_needed(fake_request, {
                "SMART_LLM__AUTH_MODE": "api_key",
            })
            require.assert_called_once_with(fake_request)

    def test_llm_connection_check_reuses_subscription_owner_guard(self):
        self._setup_owner()
        with patch.object(webui.backend, "connection_test", return_value={
            "ok": True, "message": "mock"
        }) as connection, patch.object(
            webui, "_require_subscriber_owner_if_needed"
        ) as guard:
            response = self.client.post(
                "/api/connections/cheap_llm",
                json={"auth_mode": "subscription", "model": "gpt-6.1-sol"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            guard.call_args.args[1],
            {"CHEAP_LLM__AUTH_MODE": "subscription"},
        )
        connection.assert_called_once()
        with patch.object(webui, "_cached_env", return_value={
            "CHEAP_LLM__AUTH_MODE": "subscription",
        }), patch.object(
            webui, "_require_subscription_owner",
            side_effect=Exception("non-owner subscription access denied"),
        ):
            with self.assertRaisesRegex(Exception, "non-owner"):
                webui._require_subscriber_owner_if_needed(object(), {
                    "CHEAP_LLM__AUTH_MODE": "api_key"
                })

    def test_delegated_admin_cannot_spend_or_manage_owner_subscription(self):
        self._setup_owner()
        added = self.client.post("/api/accounts/add", json={
            "username": "guest_admin",
            "password": "secret7",
            "password_confirmation": "secret7",
        })
        self.assertEqual(added.status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 204)
        signed_in = self.client.post("/api/auth/login", json={
            "username": "guest_admin", "password": "secret7"
        })
        self.assertEqual(signed_in.status_code, 200)
        self.env["CHEAP_LLM__AUTH_MODE"] = "subscription"
        with patch.object(webui.backend, "connection_test") as connection, patch.object(
            webui.backend, "enqueue_task"
        ) as task, patch.object(
            webui.backend, "save_settings"
        ) as save:
            self.assertEqual(
                self.client.post(
                    "/api/connections/cheap_llm",
                    json={"auth_mode": "subscription", "model": "gpt-6.1-sol"},
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post("/api/daily/run", json={}).status_code,
                403,
            )
            self.assertEqual(
                self.client.put(
                    "/api/settings", json={
                        "config": {}, "env": {"CHEAP_LLM__AUTH_MODE": "api_key"}
                    },
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.get("/api/subscriptions/status").status_code,
                403,
            )
            connection.assert_not_called()
            task.assert_not_called()
            save.assert_not_called()

    def test_owner_can_start_oauth_from_non_loopback_origin(self):
        self._setup_owner()
        attempt = siwc.AuthorizationAttempt(
            client_id="dynamic_agent_client",
            callback="http://127.0.0.1:8501/auth/callback",
            state="remote-panel-state",
            nonce="nonce",
            verifier="hidden-verifier",
            issued_at=time.time(),
        )
        with patch.object(
            siwc, "begin_authorization", return_value=(attempt, "https://auth.openai.com/authorize")
        ) as begin:
            response = self.client.post(
                "/api/subscriptions/authorize/start",
                json={},
                headers={"host": "panel.example.test", "x-forwarded-for": "192.0.2.10"},
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("127.0.0.1", begin.call_args.args[0])

    def test_start_and_callback_use_one_time_server_state(self):
        self._setup_owner()
        attempt = siwc.AuthorizationAttempt(
            client_id="dynamic_agent_client",
            callback="http://127.0.0.1:8501/auth/callback",
            state="unpredictable-state",
            nonce="nonce",
            verifier="hidden-verifier",
            issued_at=time.time(),
        )
        url = "https://auth.openai.com/api/accounts/authorize?state=unpredictable-state"
        with patch.object(
            siwc, "begin_authorization", return_value=(attempt, url)
        ) as begin, patch.object(
            siwc, "finish_authorization", return_value={"accounts": []}
        ) as finish:
            response = self.client.post(
                "/api/subscriptions/authorize/start", json={"new_account": True}
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["authorization_url"], url)
            self.assertEqual(response.json()["expires_in"], 300)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(begin.call_args.kwargs, {"new_account": True})
            self.assertIn("127.0.0.1", begin.call_args.args[0])
            bad = self.client.get(
                "/auth/callback?state=wrong&code=bad", follow_redirects=False
            )
            self.assertEqual(bad.status_code, 400)
            callback = self.client.get(
                "/auth/callback?state=unpredictable-state&code=one-time-code&client_id=oaiapp_new",
                follow_redirects=False,
            )
            self.assertEqual(callback.status_code, 303)
            self.assertNotIn("one-time-code", callback.headers["location"])
            self.assertIn("no-referrer", callback.headers.get("referrer-policy", ""))
            self.assertEqual(finish.call_count, 1)
            self.assertEqual(finish.call_args.args[0]["code"], "one-time-code")
            again = self.client.get(
                "/auth/callback?state=unpredictable-state&code=one-time-code",
                follow_redirects=False,
            )
            self.assertEqual(again.status_code, 400)
            self.assertEqual(finish.call_count, 1)

    def test_callback_returns_only_safe_failure_details(self):
        self._setup_owner()
        for state, error, expected in (
            (
                "safe-oauth-error",
                siwc.SubscriptionError("OpenAI authorization denied (HTTP 400, code=invalid_grant)."),
                "invalid_grant",
            ),
            ("unexpected-oauth-error", ValueError("secret-token-value"), "Unexpected ValueError"),
        ):
            with self.subTest(state=state):
                attempt = siwc.AuthorizationAttempt(
                    client_id="dynamic_agent_client",
                    callback="http://testserver/auth/callback",
                    state=state,
                    nonce="nonce",
                    verifier="hidden-verifier",
                    issued_at=time.time(),
                )
                with patch.object(siwc, "begin_authorization", return_value=(attempt, "https://auth.openai.com/authorize")):
                    self.assertEqual(self.client.post("/api/subscriptions/authorize/start", json={}).status_code, 200)
                with patch.object(siwc, "finish_authorization", side_effect=error):
                    response = self.client.get(
                        f"/auth/callback?state={state}&code=private-code&client_id=oaiapp_new",
                        follow_redirects=False,
                    )
                self.assertEqual(response.status_code, 400)
                self.assertIn(expected, response.text)
                self.assertNotIn("private-code", response.text)
                self.assertNotIn("secret-token-value", response.text)
                self.assertNotIn("hidden-verifier", response.text)

    def test_callback_redacts_code_from_server_visible_query_string(self):
        inspected = {}

        async def app(scope, receive, send):
            inspected["server_visible_query"] = scope["query_string"]
            inspected["server_private_query"] = scope["state"]["siwc_query_string"]

        scope = {
            "type": "http", "path": "/auth/callback", "query_string": b"code=sensitive-once&state=random",
        }
        middleware = webui._RedactSIWCCallbackQuery(app)
        asyncio.run(middleware(scope, None, None))
        self.assertEqual(inspected["server_visible_query"], b"")
        self.assertEqual(inspected["server_private_query"], b"code=sensitive-once&state=random")

    def test_callback_without_begin_does_not_accept_tokens(self):
        response = self.client.get(
            "/auth/callback?state=unknown&code=not-an-oauth-session",
            follow_redirects=False,
            headers={"host": "panel.example.test", "x-forwarded-for": "192.0.2.10"},
        )
        self.assertEqual(response.status_code, 400)

    def _start_remote_attempt(self, state="remote-manual-state"):
        attempt = siwc.AuthorizationAttempt(
            client_id="dynamic_agent_client", callback="http://127.0.0.1:8501/auth/callback",
            state=state, nonce="nonce", verifier="private-verifier", issued_at=time.time(),
        )
        with patch.object(siwc, "begin_authorization", return_value=(attempt, "https://auth.openai.com/authorize")) as begin:
            response = self.client.post("/api/subscriptions/authorize/start", json={}, headers={"host": "panel.example.test:8501"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["callback_mode"], "manual")
        self.assertEqual(begin.call_args.args[0], attempt.callback)
        return attempt, attempt.callback + "?" + urlencode({
            "state": state, "code": "private-once-code", "client_id": "oaiapp_synthetic",
        })

    def test_remote_owner_can_relay_loopback_url_once_without_echoing_secrets(self):
        self._setup_owner()
        attempt, callback = self._start_remote_attempt()
        with patch.object(siwc, "finish_authorization", return_value={}) as finish:
            response = self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"ok": True})
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(finish.call_args.args[1], attempt)
            self.assertEqual(finish.call_args.args[0]["code"], "private-once-code")
            repeated = self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback})
            self.assertEqual(repeated.status_code, 400)
            finish.assert_called_once()
        self.assertNotIn("private-", response.text + repeated.text)

    def test_callback_returns_to_the_original_panel_origin(self):
        self._setup_owner()
        _attempt, callback = self._start_remote_attempt()
        with patch.object(siwc, "finish_authorization", return_value={}):
            response = self.client.get("/auth/callback?" + callback.split("?", 1)[1], follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "http://panel.example.test:8501/?subscription=connected#configuration/api")

    def test_automatic_and_manual_failures_redact_echoed_oauth_credentials(self):
        self._setup_owner()
        for manual in (False, True):
            with self.subTest(manual=manual):
                attempt, callback = self._start_remote_attempt(state=f"synthetic-state-{manual}")
                failure = siwc.SubscriptionError(
                    "HTTP 400 invalid_request; rejected private-once-code / "
                    f"{attempt.verifier} / {attempt.state}; "
                    'Authorization: Bearer synthetic-echo-token; {"refresh_token": "synthetic-refresh"}'
                )
                with patch.object(siwc, "finish_authorization", side_effect=failure):
                    response = self.client.post(
                        "/api/subscriptions/authorize/complete", json={"callback_url": callback},
                    ) if manual else self.client.get(
                        "/auth/callback?" + callback.split("?", 1)[1], follow_redirects=False,
                    )
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertIn("HTTP 400 invalid_request", response.text)
                self.assertIn("***", response.text)
                for secret in ("private-once-code", attempt.verifier, attempt.state, "synthetic-echo-token", "synthetic-refresh"):
                    self.assertNotIn(secret, response.text)

    def test_rejected_new_account_code_retries_with_its_issued_client_id(self):
        self._setup_owner()
        original = {"client_id": "oaiapp_first", "subject": "fixture-original", "refresh_token": "fixture-refresh"}
        success = {
            "id_token": "fixture-id", "access_token": "fixture-access", "refresh_token": "fixture-second-refresh",
            "expires_in": 3600, "scope": "openid offline_access chatgpt.tokens.use.direct",
        }
        responses = (
            SimpleNamespace(status_code=400, json=lambda: {"error": "invalid_grant"}),
            SimpleNamespace(status_code=200, json=lambda: success),
        )
        for manual in (True, False):
            with self.subTest(manual=manual), tempfile.TemporaryDirectory() as directory, patch.dict(
                "os.environ", {"ADR_SUBSCRIPTION_DIR": directory},
            ), patch.object(siwc, "_proxy_settings", return_value={}), patch.object(
                siwc.requests, "post", side_effect=responses,
            ) as exchange, patch.object(
                siwc, "_validate_id_token", return_value={"sub": "fixture-second"},
            ) as verify, TestClient(webui.app, base_url="http://127.0.0.1:8501") as loopback:
                subscription_state.write_accounts({
                    "schema": 1, "active": "oaiapp_first", "accounts": {"oaiapp_first": original},
                })
                host = "panel.example.test" if manual else "127.0.0.1:8501"
                started = self.client.post(
                    "/api/subscriptions/authorize/start", headers={"host": host},
                    json={"new_account": True, "language": "zh"},
                )
                self.assertEqual(started.status_code, 200, started.text)
                self.assertEqual(started.json()["callback_mode"], "manual" if manual else "loopback")
                first = parse_qs(urlsplit(started.json()["authorization_url"]).query)
                self.assertEqual(first["client_id"], ["dynamic_agent_client"])

                def complete(params, code, issued_id=None):
                    query = {"state": params["state"][0], "code": code}
                    if issued_id:
                        query["client_id"] = issued_id
                    callback = params["redirect_uri"][0] + "?" + urlencode(query)
                    if manual:
                        callback = callback.replace("127.0.0.1:80/", "127.0.0.1/", 1)
                        return self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback})
                    return loopback.get(callback, follow_redirects=False)

                failed = complete(first, "fixture-old-code", "oaiapp_second")
                self.assertEqual(failed.status_code, 400)
                self.assertIn("一次性授权码", failed.text)
                self.assertNotIn("fixture-old-code", failed.text)
                if manual:
                    self.assertTrue(failed.json()["attempt_finished"])
                    retry_url = failed.json()["retry_authorization_url"]
                else:
                    retry_link = re.search(r'href="([^"]+)"', failed.text)
                    self.assertIsNotNone(retry_link)
                    retry_url = unescape(retry_link[1])
                mid_state = subscription_state.read_accounts()
                self.assertEqual(mid_state["active"], "oaiapp_first")
                self.assertEqual(mid_state["accounts"], {"oaiapp_first": original})
                retry = parse_qs(urlsplit(retry_url).query)
                self.assertEqual(retry["client_id"], ["oaiapp_second"])
                self.assertEqual(retry["redirect_uri"], first["redirect_uri"])
                self.assertEqual(retry["ext_agent_host_id"], first["ext_agent_host_id"])
                for field in ("state", "nonce", "code_challenge"):
                    self.assertNotEqual(retry[field], first[field])
                self.assertNotIn("login_hint", retry)
                self.assertEqual(complete(first, "fixture-old-code", "oaiapp_second").status_code, 400)
                completed = complete(retry, "fixture-fresh-code")
                self.assertEqual(completed.status_code, 200 if manual else 303, completed.text)
                verify.assert_called_once_with("fixture-id", client_id="oaiapp_second", nonce=retry["nonce"][0])
                submitted = [call.kwargs["data"] for call in exchange.call_args_list]
                self.assertEqual([body["code"] for body in submitted], ["fixture-old-code", "fixture-fresh-code"])
                self.assertEqual([body["client_id"] for body in submitted], ["oaiapp_second"] * 2)
                self.assertEqual([body["redirect_uri"] for body in submitted], first["redirect_uri"] * 2)
                self.assertNotEqual(submitted[0]["code_verifier"], submitted[1]["code_verifier"])
                final_state = subscription_state.read_accounts()
                self.assertEqual(final_state["active"], "oaiapp_second")
                self.assertEqual(final_state["accounts"]["oaiapp_first"], original)

    def test_manual_completion_is_bound_to_the_initiating_browser_session(self):
        self._setup_owner()
        _attempt, callback = self._start_remote_attempt()
        with TestClient(webui.app) as other, patch.object(siwc, "finish_authorization", return_value={}) as finish:
            self.assertEqual(other.post("/api/auth/login", json={"username": "subscription_owner", "password": "secret6"}).status_code, 200)
            response = other.post("/api/subscriptions/authorize/complete", json={"callback_url": callback})
            self.assertEqual(response.status_code, 403)
            finish.assert_not_called()
            self.assertEqual(self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback}).status_code, 200)

    def test_manual_completion_rejects_modified_redirects_and_duplicate_parameters(self):
        self._setup_owner()
        _attempt, callback = self._start_remote_attempt()
        invalid = [
            callback.replace("127.0.0.1", "panel.example.test"),
            callback.replace(":8501/", ":8502/"),
            callback.replace("/auth/callback?", "/auth/callback/other?"),
            callback.replace("http://", "https://"),
            callback.replace("http://", "http://user:password@"),
            callback + "#fragment", callback + "&state=duplicate", callback + "&code=duplicate",
            "not a URL", "x" * 20001,
        ]
        with patch.object(siwc, "finish_authorization", return_value={}) as finish:
            for url in invalid:
                with self.subTest(url=url[:60]):
                    response = self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": url})
                    self.assertIn(response.status_code, (400, 413))
                    self.assertNotIn("private-once-code", response.text)
            finish.assert_not_called()
            self.assertEqual(self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback}).status_code, 200)

    def test_expired_manual_callback_never_exchanges_a_code(self):
        self._setup_owner()
        attempt, callback = self._start_remote_attempt()
        with patch.object(webui.time, "time", return_value=attempt.issued_at + 301), patch.object(siwc, "finish_authorization") as finish:
            response = self.client.post("/api/subscriptions/authorize/complete", json={"callback_url": callback})
        self.assertEqual(response.status_code, 400)
        finish.assert_not_called()

    def test_password_change_revokes_pending_automatic_callback(self):
        self._setup_owner()
        _attempt, callback = self._start_remote_attempt()
        response = self.client.post("/api/accounts/change-password", json={
            "current_password": "secret6", "new_password": "secret-new",
            "password_confirmation": "secret-new",
        })
        self.assertEqual(response.status_code, 200)
        with patch.object(siwc, "finish_authorization") as finish:
            response = self.client.get("/auth/callback?" + callback.split("?", 1)[1], follow_redirects=False)
        self.assertEqual(response.status_code, 403)
        finish.assert_not_called()


    def test_advanced_user_can_start_and_complete_siwc_oauth_callback(self):
        self._setup_owner()
        added = self.client.post("/api/accounts/add", json={
            "username": "adv_operator",
            "role": "advanced",
            "password": "secret7",
            "password_confirmation": "secret7",
        })
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(self.client.post("/api/auth/logout").status_code, 204)
        signed_in = self.client.post("/api/auth/login", json={
            "username": "adv_operator", "password": "secret7",
        })
        self.assertEqual(signed_in.status_code, 200, signed_in.text)

        from utils import subscription_siwc

        fake_attempt = subscription_siwc.AuthorizationAttempt(
            state="adv-state-token",
            verifier="adv-verifier-token",
            nonce="adv-nonce-token",
            callback="http://127.0.0.1:8501/auth/callback",
            client_id="cid-adv",
            issued_at=time.time(),
        )
        with patch.object(
            subscription_siwc,
            "begin_authorization",
            return_value=(fake_attempt, "https://auth.openai.com/authorize?state=adv-state-token"),
        ), patch.object(
            subscription_siwc,
            "finish_authorization",
            return_value={"ok": True},
        ) as finish:
            started = self.client.post("/api/subscriptions/authorize/start", json={})
            self.assertEqual(started.status_code, 200, started.text)
            completed = self.client.post(
                "/api/subscriptions/authorize/complete",
                json={"callback_url": "http://127.0.0.1:8501/auth/callback?code=abc&state=adv-state-token"},
            )
            self.assertEqual(completed.status_code, 200, completed.text)
            finish.assert_called_once()

        # Also verify direct loopback callback works for advanced role
        fake_attempt2 = subscription_siwc.AuthorizationAttempt(
            state="adv-state-loopback",
            verifier="adv-verifier-2",
            nonce="adv-nonce-2",
            callback="http://127.0.0.1:8501/auth/callback",
            client_id="cid-adv",
            issued_at=time.time(),
        )
        with patch.object(
            subscription_siwc,
            "begin_authorization",
            return_value=(fake_attempt2, "https://auth.openai.com/authorize?state=adv-state-loopback"),
        ), patch.object(
            subscription_siwc,
            "finish_authorization",
            return_value={"ok": True},
        ) as finish2:
            self.assertEqual(
                self.client.post("/api/subscriptions/authorize/start", json={}).status_code,
                200,
            )
            cb = self.client.get(
                "/auth/callback?code=xyz&state=adv-state-loopback",
                follow_redirects=False,
            )
            self.assertEqual(cb.status_code, 303, cb.text)
            finish2.assert_called_once()


if __name__ == "__main__":
    unittest.main()
