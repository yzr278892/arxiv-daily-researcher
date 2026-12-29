"""Regression coverage for passive, privacy-safe LLM health observability."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.analysis_agent import AnalysisAgent  # noqa: E402
from agents.trend_agent import _llm_call_with_retry  # noqa: E402
from config import settings  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.llm_health import (  # noqa: E402
    make_database_llm_health_recorder,
    make_llm_health_recorder,
    record_llm_health,
    safe_llm_error_summary,
)
from utils.subscription_siwc import SIWCClient  # noqa: E402


class LLMHealthTests(unittest.TestCase):
    def test_summary_tracks_final_outcomes_and_redacts_credentials(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            recorder = make_llm_health_recorder(store)
            recorder("cheap", "fast-model", True, None)
            recorder("cheap", "fast-model", False, RuntimeError("DNS lookup failed"))
            recorder(
                "cheap",
                "fast-model",
                False,
                RuntimeError(
                    "gateway refused api_key=sk-super-secret "
                    "Authorization: Bearer private-token "
                    "https://alice:password@example.test/v1?token=query-secret"
                ),
            )
            recorder("smart", "deep-model", True, None)

            summaries = store.get_llm_health(window=20)

        cheap = summaries["cheap"]
        self.assertEqual(cheap["last_status"], "failed")
        self.assertEqual(cheap["consecutive_failures"], 2)
        self.assertEqual(cheap["events_in_window"], 3)
        self.assertAlmostEqual(cheap["success_rate"], 1 / 3)
        self.assertIsNotNone(cheap["last_success_at"])
        rendered = str(cheap["last_error"])
        self.assertNotIn("super-secret", rendered)
        self.assertNotIn("private-token", rendered)
        self.assertNotIn("query-secret", rendered)
        self.assertNotIn("alice:password", rendered)
        self.assertEqual(summaries["smart"]["last_status"], "succeeded")

    def test_redaction_keeps_useful_network_context(self):
        error = RuntimeError("relay error: token=sk-not-for-display")
        error.__cause__ = ConnectionError("[Errno -3] Temporary failure in name resolution")
        detail = safe_llm_error_summary(error)
        self.assertIsNotNone(detail)
        self.assertIn("name resolution", detail)
        self.assertNotIn("not-for-display", detail)

    def test_connections_keep_provider_endpoint_and_role_outcomes_separate(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "daily.db"
            recorder = make_database_llm_health_recorder(path)
            self.assertFalse(path.exists())
            config = SimpleNamespace(
                auth_mode="api_key", provider_id="fixture_a", api_key="sk-test-fixture-key",
                base_url="https://configured.example.test/v1",
            )
            client = SimpleNamespace(base_url="https://fixture.example.test/v1")
            record_llm_health(recorder, "cheap", "shared/model", True, model_config=config, client=client)
            # Credential rotation and URL spelling changes preserve the connection identity.
            config.api_key = "sk-rotated-fixture-key"
            client.base_url = "https://user:fixture-password@FIXTURE.example.test:443/v1/?token=fixture-token"
            record_llm_health(recorder, "cheap", "shared/model", True, model_config=config, client=client)
            client.base_url = "https://fixture.example.test/old/v1"
            record_llm_health(
                recorder, "cheap", "shared/model", False, RuntimeError("old gateway unreachable"),
                model_config=config, client=client,
            )
            client.base_url = "https://fixture.example.test/v1"
            record_llm_health(recorder, "smart", "shared/model", False, model_config=config, client=client)
            config.provider_id = "fixture_b"
            record_llm_health(recorder, "cheap", "shared/model", False, model_config=config, client=client)

            store = DailyResearchStore(path)
            rows = store.get_llm_health_by_model(None)
            with store._connect() as conn:
                events = [dict(row) for row in conn.execute("SELECT * FROM llm_health_events")]

        self.assertEqual(len(rows), 4)
        self.assertEqual({row["model"] for row in rows}, {"shared/model"})
        self.assertEqual(len({row["connection_fingerprint"] for row in rows}), 3)
        current = next(row for row in rows if row["last_status"] == "succeeded")
        self.assertEqual(current["provider_id"], "fixture_a")
        self.assertEqual(current["roles"], ["cheap"])
        self.assertEqual(current["events_in_window"], 2)
        self.assertEqual(current["success_rate"], 1)
        self.assertIsNone(current["last_error"])
        stale = next(row for row in rows if row["last_error"])
        self.assertEqual(stale["last_error"], "old gateway unreachable")
        self.assertEqual(stale["provider_id"], current["provider_id"])
        self.assertNotEqual(stale["connection_fingerprint"], current["connection_fingerprint"])
        for secret in ("fixture-password", "fixture-token", "fixture-key", "https://"):
            self.assertNotIn(secret, str(events))

    def test_subscription_registrations_use_the_active_client_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = DailyResearchStore(Path(temp_dir) / "daily.db")
            recorder = make_llm_health_recorder(store)
            config = SimpleNamespace(
                auth_mode="subscription", subscription_provider="openai_siwc",
                base_url="https://unused.example.test/v1", subscription_account_id="different-binding",
            )
            for account in ("fixture-registration-a", "fixture-registration-a", "fixture-registration-b"):
                record_llm_health(
                    recorder, "smart", "shared/model", True,
                    model_config=config, client=SIWCClient(account_id=account),
                )
            rows = store.get_llm_health_by_model(None)

        self.assertEqual({row["provider_id"] for row in rows}, {"openai_siwc"})
        self.assertEqual({row["auth_mode"] for row in rows}, {"subscription"})
        self.assertEqual(sorted(row["events_in_window"] for row in rows), [1, 2])
        self.assertEqual(len({row["connection_fingerprint"] for row in rows}), 2)
        self.assertNotIn("fixture-registration", str(rows))
        self.assertNotIn("different-binding", str(rows))

    def test_analysis_agent_records_one_final_success_or_failure(self):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent.cheap_client = object()
        events = []
        agent._health_recorder = lambda *args: events.append(args)

        with patch.object(settings, "LLM_RETRY_MAX_ATTEMPTS", 1), patch.object(
            settings, "TOKEN_TRACKING_ENABLED", False
        ), patch.object(
            agent,
            "_call_llm_with_fallback",
            return_value=("{\"ok\": true}", None),
        ):
            self.assertEqual(agent._call_cheap_llm("prompt"), '{"ok": true}')

        with patch.object(settings, "LLM_RETRY_MAX_ATTEMPTS", 1), patch.object(
            settings, "TOKEN_TRACKING_ENABLED", False
        ), patch.object(
            agent,
            "_call_llm_with_fallback",
            side_effect=RuntimeError("final provider failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "final provider failure"):
                agent._call_cheap_llm("prompt")

        self.assertEqual([(event[0], event[2]) for event in events], [("cheap", True), ("cheap", False)])
        self.assertIn("final provider failure", str(events[-1][3]))

    def test_trend_wrapper_records_only_after_retry_boundary(self):
        events = []
        with patch("agents.trend_agent._llm_call_once", return_value="done"):
            self.assertEqual(
                _llm_call_with_retry(
                    object(), "model", 0.2, "prompt", role="smart", health_recorder=lambda *args: events.append(args)
                ),
                "done",
            )
        with patch(
            "agents.trend_agent._llm_call_once", side_effect=RuntimeError("final timeout")
        ):
            with self.assertRaisesRegex(RuntimeError, "final timeout"):
                _llm_call_with_retry(
                    object(), "model", 0.2, "prompt", role="smart", health_recorder=lambda *args: events.append(args)
                )
        self.assertEqual([(event[0], event[2]) for event in events], [("smart", True), ("smart", False)])


if __name__ == "__main__":
    unittest.main()
