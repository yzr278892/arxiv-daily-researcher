"""HTTP-level regression tests for the standalone modern WebUI.

These tests intentionally keep all account state in memory.  They verify the
presentation layer's authentication boundary without reading or changing a
developer's real ``.env`` file.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from starlette.testclient import TestClient

from modern_webui import app as modern_app
from modern_webui import auth as modern_auth
from utils.daily_research_store import DailyResearchStore
from utils.config_io import read_env
from utils.llm_health import make_llm_health_recorder, record_llm_health


class AuthenticationCacheTests(unittest.TestCase):
    def test_account_change_during_cache_read_is_visible_on_the_next_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_path = Path(directory) / ".env"
            old_hash = modern_auth.hash_password("before-change")
            new_hash = modern_auth.hash_password("after-change")
            old_values = (
                "WEBUI_AUTH_ENABLED=true\nWEBUI_ADMIN_USERNAME=owner\n"
                f"WEBUI_ADMIN_PASSWORD_HASH={old_hash}\n"
            )
            new_values = old_values.replace(old_hash, new_hash)
            env_path.write_text(old_values, encoding="utf-8")
            reader = partial(read_env, env_path)
            original_cached_env = modern_app._cached_env

            def change_password_after_read():
                values = original_cached_env()
                # An atomic replacement gives the next revision a distinct
                # inode even on filesystems with coarse modification times.
                updated = env_path.with_suffix(".next")
                updated.write_text(new_values, encoding="utf-8")
                updated.replace(env_path)
                return values

            with (
                patch.object(modern_app, "DEFAULT_ENV_PATH", env_path),
                patch.object(modern_app, "read_env", reader),
                patch.object(modern_app, "_ORIGINAL_READ_ENV", reader),
                patch.object(modern_app, "_ENV_CACHE_VALUES", None),
                patch.object(modern_app, "_AUTH_CACHE_ENV", None),
                patch.object(modern_app, "_AUTH_CACHE_CONFIG", None),
            ):
                with patch.object(modern_app, "_cached_env", side_effect=change_password_after_read):
                    self.assertEqual(modern_app._auth_config().password_hash, old_hash)
                current = modern_app._auth_config()
                self.assertEqual(current.password_hash, new_hash)
                self.assertIs(modern_app._auth_config(), current)


class ModernWebUIAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env: dict[str, str] = {"WEBUI_AUTH_ENABLED": "true"}
        self.client = TestClient(modern_app.app, client=("127.0.0.1", 50000))
        self.read_env = patch.object(
            modern_app, "read_env", side_effect=lambda: dict(self.env)
        )
        self.write_env = patch.object(
            modern_app,
            "write_env",
            side_effect=lambda values: self.env.update(
                {str(key): str(value) for key, value in values.items()}
            ),
        )
        self.read_env.start()
        self.write_env.start()
        self.addCleanup(self.read_env.stop)
        self.addCleanup(self.write_env.stop)
        self.addCleanup(self.client.close)

    def test_health_is_public_and_protected_settings_require_a_session(self) -> None:
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.text, "ok")

        settings = self.client.get("/api/settings")
        self.assertEqual(settings.status_code, 503)
        self.assertIn("尚未初始化", settings.json()["detail"])

        version = self.client.get("/api/version")
        self.assertEqual(version.status_code, 503)

    def test_daily_bootstrap_returns_settings_and_status_only_after_authentication(self) -> None:
        header = {"X-ADR-Bootstrap": "daily"}
        config = {"config": {"daily_max_papers_per_run": 5}, "env": {}, "secrets": {}}
        with (
            patch.object(modern_app.backend, "public_settings", return_value=config) as settings,
            patch.object(modern_app.backend, "run_status", return_value={"is_active": False}) as run_status,
        ):
            initial = self.client.get("/api/auth/status", headers=header)
            self.assertEqual(initial.status_code, 200)
            self.assertFalse(initial.json()["authenticated"])
            self.assertNotIn("settings", initial.json())
            settings.assert_not_called()
            run_status.assert_not_called()

            self.env["WEBUI_AUTH_ENABLED"] = "false"
            regular = self.client.get("/api/auth/status").json()
            self.assertTrue(regular["authenticated"])
            self.assertNotIn("settings", regular)
            settings.assert_not_called()
            run_status.assert_not_called()

            overview = self.client.get("/api/auth/status", headers={"X-ADR-Bootstrap": "settings"})
            self.assertEqual(overview.json()["settings"]["config"], config["config"])
            run_status.assert_not_called()

            daily = self.client.get("/api/auth/status", headers=header)
            self.assertEqual(daily.headers["cache-control"], "private, no-store")
            self.assertEqual(daily.json()["settings"]["config"], config["config"])
            self.assertEqual(daily.json()["daily_status"], {"is_active": False})
            run_status.assert_called_once_with("daily")

            run_status.side_effect = OSError("synthetic status read failure")
            incomplete = self.client.get("/api/auth/status", headers=header)
            self.assertEqual(incomplete.status_code, 200)
            self.assertIn("settings", incomplete.json())
            self.assertNotIn("daily_status", incomplete.json())

    def test_guest_bootstrap_only_returns_read_only_settings(self) -> None:
        self.env["WEBUI_GUEST_REGISTRATION_ENABLED"] = "true"
        self.assertEqual(
            self.client.post("/api/auth/setup", json={
                "username": "owner-fixture", "password": "synthetic-pass",
                "password_confirmation": "synthetic-pass",
            }).status_code,
            200,
        )
        self.assertEqual(
            self.client.post("/api/auth/register", json={"username": "guest-fixture"}).status_code, 200
        )
        with (
            patch.object(modern_app.backend, "public_settings") as settings,
            patch.object(modern_app.backend, "run_status") as run_status,
        ):
            response = self.client.get("/api/auth/status", headers={"X-ADR-Bootstrap": "daily"})

        self.assertEqual(response.status_code, 200)
        status = response.json()
        self.assertFalse(status["capabilities"]["configure"])
        self.assertEqual(status["settings"]["config"], {})
        self.assertEqual(status["settings"]["secrets"], {})
        self.assertNotIn("daily_status", status)
        settings.assert_not_called()
        run_status.assert_not_called()

    def test_paper_detail_preserves_public_search_read_permissions(self) -> None:
        endpoint = "/api/papers/fixture-entity?source=prl&paper_id=fixture-paper"
        with patch.object(modern_app.backend, "paper_detail") as get_detail:
            self.env["WEBUI_GUEST_REGISTRATION_ENABLED"] = "true"
            self.assertEqual(self.client.post("/api/auth/setup", json={
                "username": "detail-owner", "password": "synthetic-pass",
                "password_confirmation": "synthetic-pass",
            }).status_code, 200)
            self.client.cookies.clear()
            self.assertEqual(self.client.get(endpoint).status_code, 401)
            get_detail.assert_not_called()
            self.assertEqual(self.client.post(
                "/api/auth/register", json={"username": "detail-guest"}
            ).status_code, 200)

            get_detail.return_value = {"entity_id": "fixture-entity", "variants": []}
            self.assertEqual(self.client.get(endpoint).json(), get_detail.return_value)
            get_detail.assert_called_once_with("fixture-entity", "prl", "fixture-paper")
            get_detail.return_value = None
            self.assertEqual(self.client.get(endpoint).status_code, 404)

    def test_diagnostics_queries_only_the_requested_sections(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        store = MagicMock()
        runs = [{"run_kind": "daily", "status": "completed"}]
        llm = [{"model": "sample/model", "connection_status": "unattributed"}]
        store.get_recent_operational_runs.return_value = runs
        store.get_llm_health_by_model.return_value = [{"model": "sample/model"}]
        store.get_source_health_for_days.return_value = {}
        with (
            patch.object(modern_app.backend, "open_store", return_value=store) as open_store,
            patch.object(modern_app.backend, "flat_config", return_value={}) as config,
        ):
            invalid = self.client.get("/api/diagnostics?section=invalid")
            self.assertEqual(invalid.status_code, 400)
            open_store.assert_not_called()

            recent = self.client.get("/api/diagnostics?days=all&section=runs")
            self.assertEqual(recent.status_code, 200)
            self.assertEqual(recent.json(), {"available": True, "runs": runs})
            store.get_recent_operational_runs.assert_called_once_with(limit=None, days=None)
            store.get_llm_health_by_model.assert_not_called()
            store.get_source_health_for_days.assert_not_called()
            config.assert_not_called()

            health = self.client.get("/api/diagnostics?days=14&section=llm&section=sources")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json(), {"available": True, "llm": llm, "sources": []})
            store.get_recent_operational_runs.assert_called_once()
            store.get_llm_health_by_model.assert_called_once_with(14)
            store.get_source_health_for_days.assert_called_once_with(14)

            legacy = self.client.get("/api/diagnostics")
            self.assertEqual(legacy.status_code, 200)
            self.assertEqual(legacy.json(), {"available": True, "runs": runs, "llm": llm, "sources": []})

            store.get_operational_run_page.return_value = {"items": runs, "offset": 10, "limit": 10, "total": 11}
            paged = self.client.get("/api/diagnostics?days=30&section=runs&run_limit=10&run_offset=10")
            self.assertEqual(paged.status_code, 200)
            self.assertEqual(paged.json(), {
                "available": True, "runs": runs, "runs_pagination": {"offset": 10, "limit": 10, "total": 11},
            })
            store.get_operational_run_page.assert_called_once_with(days=30, limit=10, offset=10)
            for query in ("run_limit=100", "run_limit=invalid", "run_offset=-1"):
                self.assertEqual(self.client.get(f"/api/diagnostics?section=runs&{query}").status_code, 400)
            store.get_operational_run_page.assert_called_once()

    def test_diagnostics_llm_matches_only_the_current_model_role_and_connection(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            store = DailyResearchStore(Path(directory) / "daily.db")
            recorder = make_llm_health_recorder(store)
            recorder("cheap", "shared/model", False, RuntimeError("legacy failure"))
            api_model = SimpleNamespace(auth_mode="api_key", provider_id="fixture_active")
            for role, model, provider, endpoint, success in (
                ("cheap", "shared/model", "fixture_active", "https://FIXTURE.example.test:443/v1/", True),
                ("cheap", "shared/model", "fixture_active", "https://fixture.example.test/old/v1", False),
                ("cheap", "previous/model", "fixture_active", "https://fixture.example.test/v1", False),
                ("cheap", "shared/model", "fixture_removed", "https://fixture.example.test/v1", False),
                ("smart", "shared/model", "fixture_active", "https://fixture.example.test/v1", False),
            ):
                api_model.provider_id = provider
                record_llm_health(recorder, role, model, success, model_config=api_model, client=SimpleNamespace(base_url=endpoint))
            subscription_model = SimpleNamespace(auth_mode="subscription", subscription_provider="openai_siwc")
            for registration in ("fixture-active-registration", "fixture-old-registration"):
                record_llm_health(
                    recorder, "smart", "shared/model", registration == "fixture-active-registration",
                    model_config=subscription_model, client=SimpleNamespace(subscription_account_id=registration),
                )
            config = {"llm_workspace": {
                "api_providers": [{
                    "id": "fixture_active", "name": "Sample provider",
                    "base_url": "https://fixture.example.test/v1", "models": ["shared/model", "previous/model"],
                }],
                "roles": {
                    "cheap": {"auth_mode": "api_key", "provider_id": "fixture_active", "model": "shared/model"},
                    "smart": {"auth_mode": "subscription", "model": "shared/model"},
                },
            }}
            with (
                patch.object(modern_app.backend, "open_store", return_value=store),
                patch.object(modern_app.backend, "flat_config", return_value=config),
                patch.object(modern_app.backend, "subscription_public_status", return_value={
                    "active": {"client_id": "fixture-active-registration"},
                }) as subscription_status,
                patch.object(modern_app.backend, "read_env") as read_private_env,
            ):
                response = self.client.get("/api/diagnostics?section=llm&days=7")
            subscription_status.assert_called_once_with()
            read_private_env.assert_not_called()
        self.assertEqual(response.status_code, 200)
        rows = response.json()["llm"]
        current = [row for row in rows if row["connection_status"] == "current"]
        self.assertEqual({(row["role"], row["auth_mode"], row["model"]) for row in current}, {
            ("cheap", "api_key", "shared/model"), ("smart", "subscription", "shared/model"),
        })
        self.assertEqual({row.get("provider_name") for row in current}, {"Sample provider", None})
        self.assertTrue(all(row["last_status"] == "succeeded" and row["events_in_window"] == 1 for row in current))
        historical = [row for row in rows if row["connection_status"] == "historical"]
        self.assertEqual(len(historical), 5)
        self.assertTrue(all(row["last_status"] == "failed" for row in historical))
        self.assertEqual(
            [row["provider_name"] for row in historical if row["auth_mode"] == "api_key"].count("Sample provider"),
            3,
        )
        self.assertIn("fixture_removed", [row.get("provider_name") for row in historical])
        unattributed, = [row for row in rows if row["connection_status"] == "unattributed"]
        self.assertEqual(unattributed["last_error"], "legacy failure")
        self.assertNotIn("provider_name", unattributed)
        self.assertNotIn("https://", response.text)
        self.assertNotIn("-registration", response.text)

    def test_diagnostics_llm_resolves_current_legacy_api_settings(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            store = DailyResearchStore(Path(directory) / "daily.db")
            recorder = make_llm_health_recorder(store)
            record_llm_health(
                recorder, "cheap", " legacy/model", True,
                model_config=SimpleNamespace(auth_mode="api_key", base_url="https://fixture.example.test/v1"),
            )
            with (
                patch.object(modern_app.backend, "open_store", return_value=store),
                patch.object(modern_app.backend, "flat_config", return_value={}),
                patch.object(modern_app.backend, "read_env", return_value={"CHEAP_LLM__MODEL_NAME": "legacy/model"}),
                patch.dict(os.environ, {
                    "CHEAP_LLM__AUTH_MODE": "api_key", "CHEAP_LLM__PROVIDER_ID": "",
                    "CHEAP_LLM__MODEL_NAME": " legacy/model", "CHEAP_LLM__BASE_URL": "https://fixture.example.test/v1/",
                }),
            ):
                response = self.client.get("/api/diagnostics?section=llm&days=7")
        self.assertEqual(response.status_code, 200)
        row, = response.json()["llm"]
        self.assertEqual(row["model"], " legacy/model")
        self.assertEqual(row["provider_id"], "")
        self.assertEqual(row["connection_status"], "current")

    def test_version_endpoint_returns_read_only_status_after_authentication(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        expected = {
            "current_version": "4.6",
            "latest_version": "4.7",
            "update_available": True,
            "release_url": "https://github.com/yzr278892/arxiv-daily-researcher/releases/tag/v4.7",
            "checked": True,
        }
        with patch.object(modern_app.backend, "version_status", return_value=expected) as check:
            response = self.client.get("/api/version")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        check.assert_called_once_with()

    def test_sidebar_version_and_semantic_translation_controls_are_localized(self) -> None:
        shell = self.client.get("/").text
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        catalogue = self.client.get("/api/i18n").json()["items"]

        brand = shell.split('<button id="brand-toggle"', 1)[1].split('</button>', 1)[0]
        self.assertIn('aria-describedby="current-version"', brand)
        self.assertRegex(brand, r'<span class="brand-sub">\s*Researcher\s*<span id="current-version" class="brand-version"')
        self.assertIn('id="file-status" hidden', shell)
        self.assertIn('id="version-update"', shell)
        self.assertNotIn('.env 与 config.json 已加载', script)
        self.assertIn('api("/api/version", { method: "GET" })', script)
        self.assertIn('state.settings?.current_version || state.versionStatus?.current_version', script)
        self.assertIn('`Update available: ${latest}`', script)
        self.assertIn('.brand-version {', stylesheet)
        self.assertIn('key: "TRANSLATE_SEMANTIC_SCHOLAR_TLDR"', script)
        self.assertIn('id="semantic-dependent" ${semanticEnabled ? "" : "hidden"}', script)
        self.assertEqual(catalogue["semantic_scholar_translate_label"]["en"],
                         "Translate TL;DRs into Chinese")

    def test_helped_switches_follow_the_existing_toggle_layout(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text

        self.assertIn('<span>${escapeHtml(label)}${hint}</span><input type="checkbox"', script)
        self.assertNotIn('toggle-field-with-help', script)
        self.assertNotIn('toggle-field-with-help', stylesheet)
        self.assertIn('.toggle-field { position: relative; display: flex;', stylesheet)
        self.assertIn('justify-content: flex-start; gap: 12px;', stylesheet)
        self.assertNotIn('#semantic-dependent > .toggle-field { justify-content: space-between;', stylesheet)

    def test_shared_translation_catalogue_is_available_before_sign_in(self) -> None:
        response = self.client.get("/api/i18n")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["items"]["nav_reports"], {
            "zh": "报告",
            "en": "Reports",
        })

    def test_english_catalogues_have_independent_cacheable_responses(self) -> None:
        shell = self.client.get("/").text
        match = re.search(r'/assets/app-en\.js\?v=([^" ]+)', shell)
        self.assertIsNotNone(match)
        english = self.client.get(match.group(0))
        self.assertEqual(english.status_code, 200)
        self.assertIn("immutable", english.headers["cache-control"])
        self.assertIn("export const MODERN_EN_TRANSLATIONS", english.text)
        self.assertNotIn("const MODERN_EN_TRANSLATIONS =", self.client.get("/assets/app.js").text)

        shared = self.client.get("/api/i18n")
        conditional = self.client.get("/api/i18n", headers={"If-None-Match": shared.headers["etag"]})
        self.assertEqual(conditional.status_code, 304)
        self.assertEqual(conditional.content, b"")
        self.assertEqual(conditional.headers["etag"], shared.headers["etag"])

    def test_large_frontend_assets_use_http_compression(self) -> None:
        """Remote/LAN clients should not fetch the full plain JS payload."""
        response = self.client.get("/assets/app.js", headers={"Accept-Encoding": "gzip"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("content-encoding"), "gzip")
        # httpx transparently decodes the body for TestClient callers.
        self.assertIn("const NAVIGATION", response.text)

    def test_interrupted_backup_export_removes_its_temporary_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "export.zip"
            archive.write_bytes(b"PK\x03\x04" + b"test" * 128)
            response = modern_app._TemporaryBackupFileResponse(
                archive, media_type="application/zip", filename="export.zip"
            )
            scope = {
                "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                "method": "GET", "scheme": "http", "path": "/api/backups/export",
                "raw_path": b"/api/backups/export", "query_string": b"",
                "root_path": "", "headers": [],
            }

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def interrupted_send(message):
                if message["type"] == "http.response.body":
                    raise ConnectionError("client disconnected")

            with self.assertRaises(ConnectionError):
                asyncio.run(response(scope, receive, interrupted_send))
            self.assertFalse(archive.exists())

    def test_brand_icon_is_present_in_shell_and_served_assets(self) -> None:
        shell = self.client.get("/")
        self.assertEqual(shell.status_code, 200)
        self.assertIn('<title>arXiv Daily Researcher</title>', shell.text)
        self.assertIn('rel="icon" type="image/svg+xml" href="/assets/icon.svg?v=', shell.text)
        self.assertIn('rel="icon" type="image/png" sizes="32x32"', shell.text)
        self.assertEqual(shell.text.count('class="brand-mark'), 2)

        svg = self.client.get("/assets/icon.svg")
        self.assertEqual(svg.status_code, 200)
        self.assertIn("arXiv Daily Researcher", svg.text)
        self.assertEqual(self.client.get("/assets/favicon-32.png").status_code, 200)

    def test_downweighted_keyword_editor_is_limited_to_penalty_strategy(self) -> None:
        script = self.client.get("/assets/app.js").text
        self.assertIn(
            'const penaltiesEnabled = configValue("score_strategy", "core_relevance_v2") === "weighted_keyword_with_penalties_v1";',
            script,
        )
        self.assertIn('const negativeEditor = penaltiesEnabled ? negativeKeywordEditor() : null;', script)
        self.assertIn('if (negativeEditor) bindWeightedEntryEditor(root, negativeEditor);', script)

    def test_reading_the_account_registry_does_not_derive_a_test_password(self) -> None:
        """Authenticated requests must not run PBKDF2 just to parse .env."""
        owner = modern_auth.Account(
            "owner_user", modern_auth.hash_password("secret6"), is_owner=True
        )
        values = {
            "WEBUI_AUTH_ENABLED": "true",
            "WEBUI_ACCOUNTS": modern_auth.serialize_accounts((owner,)),
        }
        with patch.object(
            modern_auth,
            "verify_password_hash",
            side_effect=AssertionError("registry parsing must be structural only"),
        ):
            config = modern_auth.read_auth_config(values)

        self.assertTrue(config.enabled)
        self.assertEqual(config.accounts, (owner,))

    def test_report_preview_drops_the_loading_placeholder_style(self) -> None:
        """Loaded previews must not retain the loading state's dashed frame."""
        response = self.client.get("/assets/app.js")

        self.assertEqual(response.status_code, 200)
        self.assertGreaterEqual(
            response.text.count('preview.className = "report-preview-host";'), 2
        )

    def test_toasts_stack_instead_of_overwriting_each_other(self) -> None:
        """A burst of polling errors must not hide the latest confirmation."""
        shell = self.client.get("/")
        self.assertIn(
            '<div id="toast" class="toast-stack" role="status" aria-live="polite"></div>',
            shell.text,
        )

        script = self.client.get("/assets/app.js").text
        start = script.index("function toast(")
        end = script.index("function isAbortError", start)
        toast_function = script[start:end]
        self.assertIn('const node = document.createElement("div");', toast_function)
        self.assertIn(
            "while (stack.children.length > 3) stack.firstElementChild?.remove();",
            toast_function,
        )
        self.assertIn("window.setTimeout(() => node.remove(), 4200);", toast_function)

        stylesheet = self.client.get("/assets/app.css").text
        self.assertIn(".toast-stack { position: fixed;", stylesheet)

    def test_dirty_indicator_skips_unchanged_updates(self) -> None:
        """Every keystroke must not rescan the document for save hints."""
        script = self.client.get("/assets/app.js").text
        start = script.index("function updateConfigurationDirtyIndicator")
        end = script.index("function markConfigurationDirty", start)
        indicator = script[start:end]

        self.assertIn(
            "if (dirtyIndicatorState === dirty && dirtyIndicatorLanguage === state.language",
            indicator,
        )
        self.assertIn("dirtyIndicatorCardCount === state.dirtyCardIds.size) return;", indicator)
        self.assertIn("dirtyIndicatorLanguage = state.language;", indicator)
        self.assertIn("dirtyIndicatorCardCount = state.dirtyCardIds.size;", indicator)

    def test_translation_cache_stays_bounded(self) -> None:
        """Changing task details must not grow the session cache forever."""
        script = self.client.get("/assets/app.js").text

        self.assertIn(
            "if (state.localizedTextCache.size >= 2000) state.localizedTextCache.clear();",
            script,
        )

    def test_plain_text_skips_the_translation_fragment_scan(self) -> None:
        """Timestamps and identifiers must not scan the whole fragment table."""
        script = self.client.get("/assets/app.js").text
        start = script.index("function translateEmbeddedText")
        end = script.index("function localizedString", start)
        translate = script[start:end]

        self.assertIn('if (!/[\\u4e00-\\u9fff]/.test(text)) return "";', translate)
        self.assertLess(
            translate.index('if (!/[\\u4e00-\\u9fff]/.test(text)) return "";'),
            translate.index("rebuildTranslationLookup()"),
        )

    def test_custom_selects_use_one_delegated_option_handler(self) -> None:
        """Rebuilding a dropdown must not rebind a handler per option row."""
        script = self.client.get("/assets/app.js").text
        start = script.index("function refreshPrettySelect")
        end = script.index("function decorateSelect", start)
        refresh = script[start:end]

        self.assertNotIn('$$("button", optionsHost).forEach', refresh)
        self.assertIn('optionsHost.addEventListener("click"', script)
        self.assertIn('button[data-pretty-index]', script)
        self.assertIn("function releasePrettySelectObservers", script)
        self.assertIn('releasePrettySelectObservers($("#page-root"));', script)

    def test_sandbox_can_load_the_versioned_report_math_assets(self) -> None:
        vendor = "/assets/vendor/katex/0.19.1/"
        with self.subTest(asset="font"):
            font = self.client.get(vendor + "fonts/KaTeX_Main-Regular.woff2", headers={"Origin": "null"})
            self.assertEqual(font.status_code, 200)
            self.assertEqual(font.headers["access-control-allow-origin"], "*")
            self.assertIn("immutable", font.headers["cache-control"])
            self.assertEqual(font.content[:4], b"wOF2")
            cached = self.client.get(
                vendor + "fonts/KaTeX_Main-Regular.woff2",
                headers={"Origin": "null", "If-None-Match": font.headers["etag"]},
            )
            self.assertEqual(cached.status_code, 304)
            self.assertEqual(cached.headers["access-control-allow-origin"], "*")
        with self.subTest(asset="application script"):
            script = self.client.get("/assets/app.js", headers={"Origin": "null"})
            self.assertNotIn("access-control-allow-origin", script.headers)

    def test_log_and_favorite_apis_accept_pagination(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with patch.object(
            modern_app.backend, "list_logs_page", return_value={"items": [], "total": 0}
        ) as logs, patch.object(
            modern_app.backend, "preferences_summary", return_value={"available": True, "liked": []}
        ) as favorites:
            self.assertEqual(self.client.get("/api/logs?offset=200&limit=100").status_code, 200)
            self.assertEqual(self.client.get("/api/logs?limit=all&refresh=1").status_code, 200)
            self.assertEqual(self.client.get("/api/favorites?offset=50&limit=25").status_code, 200)
            self.assertEqual(self.client.get("/api/logs?offset=invalid").status_code, 400)
            self.assertEqual(self.client.get("/api/favorites?offset=invalid").status_code, 400)

        self.assertEqual(logs.call_args_list, [
            unittest.mock.call(200, 100, category="", kind="", prefix="", query="", refresh=False),
            unittest.mock.call(0, None, category="", kind="", prefix="", query="", refresh=True),
        ])
        favorites.assert_called_once_with(liked_offset=50, liked_limit=25)

    def test_log_directory_pages_and_searches_the_complete_archive(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "logs"
            archive = root / "archive"
            archive.mkdir(parents=True)
            names = ["system.log", "system.log.2", "misc.log"] + [f"archive/daily_{index:03}.log.2" for index in range(510)]
            for name in names:
                file = root / name
                file.write_text(f"Synthetic head for {name}\n" + "INFO synthetic line\n" * 350 + "Synthetic tail\n")
                os.utime(file, (1_750_000_000, 1_750_000_000))
            with patch.object(modern_app.backend, "LOGS_DIR", root):
                response = self.client.get("/api/logs?grouped=1&limit=2")
                self.assertEqual(response.status_code, 200)
                groups = response.json()["groups"]
                self.assertEqual(set(groups), {"system", "run", "other"})
                self.assertEqual(groups["run"]["total"], 510)
                self.assertEqual([row["name"] for row in groups["run"]["items"]], names[3:5])
                self.assertEqual(self.client.get("/api/logs?grouped=1&limit=all").status_code, 400)
                self.assertEqual(self.client.get("/api/logs?category=unknown").status_code, 400)
                response = self.client.get("/api/logs", params={"category": "run", "offset": 508, "limit": 2})
                end = response.json()
                self.assertEqual(end["total"], 510)
                self.assertEqual([row["name"] for row in end["items"]], names[-2:])

                matches = self.client.get("/api/logs", params={"category": "run", "q": " ARCHIVE/DAILY_509 "}).json()
                self.assertEqual(matches["items"], end["items"][-1:])
                self.assertEqual(self.client.get("/api/logs?category=system&q=daily").json()["total"], 0)
                token = matches["items"][0]["id"]
                selected = self.client.get("/api/logs", params={"grouped": 1, "limit": 2, "selected": token}).json()
                self.assertEqual(selected["selected"], matches["items"][0])
                self.assertNotIn(selected["selected"], selected["groups"]["run"]["items"])
                self.assertEqual(self.client.get(f"/api/logs/{token}?view=full").text, (root / names[-1]).read_text())

                version = groups["run"]["snapshot"]
                os.utime(root / names[-1], (1_750_000_001, 1_750_000_001))
                refreshed = self.client.get("/api/logs?grouped=1&limit=2&refresh=1").json()["groups"]["run"]
                self.assertNotEqual(refreshed["snapshot"], version)
                self.assertEqual(refreshed["items"][0]["name"], names[-1])
                visited = [row["name"] for row in groups["run"]["items"]]
                for offset in range(2, 510, 200):
                    response = self.client.get("/api/logs", params={
                        "category": "run", "offset": offset, "limit": 200, "snapshot": version,
                    })
                    self.assertEqual(response.status_code, 200)
                    page = response.json()
                    self.assertEqual(page["snapshot"], version)
                    visited.extend(row["name"] for row in page["items"])
                self.assertEqual(visited, names[3:])
                self.assertEqual(self.client.get("/api/logs?snapshot=invalid").status_code, 400)

    def test_log_kinds_stay_available_and_filter_current_and_archived_files(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "archive").mkdir()
            names = [
                "archive/NOTIFICATIONS_20261201.log.2", "notifications_20261208.log",
                "webdav_20261208.log", "custom-notifications.log", "daily_20261208_180001.log",
                "daily_retry_20261208.log", "system.log", "system.log.2026-12-07",
            ]
            with patch.object(modern_app.backend, "LOGS_DIR", root):
                empty = self.client.get("/api/logs?grouped=1&limit=1").json()["groups"]
                for index, name in enumerate(names):
                    path = root / name
                    path.touch()
                    os.utime(path, (1_750_000_000 + index,) * 2)
                groups = self.client.get("/api/logs?grouped=1&limit=1&refresh=1").json()["groups"]
                for category in groups:
                    self.assertEqual(groups[category]["kinds"], empty[category]["kinds"])
                self.assertEqual(groups["system"]["kinds"], [])
                self.assertIn({"id": "backfill", "label": "过去日报"}, groups["run"]["kinds"])
                self.assertIn({"id": "zotero", "label": "Zotero"}, groups["other"]["kinds"])
                self.assertEqual(groups["other"]["prefixes"], ["custom-notifications", "notifications", "webdav"])
                self.assertEqual(groups["run"]["prefixes"], ["daily", "daily_retry"])
                self.assertEqual(groups["system"]["prefixes"], ["system"])
                self.assertEqual(groups["other"]["items"][0]["name"], names[3])
                response = self.client.get("/api/logs", params={
                    "category": "other", "kind": "NOTIFICATIONS", "offset": 1,
                    "limit": 1, "snapshot": groups["other"]["snapshot"],
                })
                self.assertEqual(response.status_code, 200)
                page = response.json()
                self.assertEqual(page["total"], 2)
                self.assertEqual([row["name"] for row in page["items"]], [names[0]])
                page = self.client.get("/api/logs?category=run&kind=daily_retry").json()
                self.assertEqual([row["name"] for row in page["items"]], [names[5]])
                page = self.client.get("/api/logs?category=run&kind=manual").json()
                self.assertEqual(page["items"], [])
                page = self.client.get("/api/logs?category=other&kind=uncategorized").json()
                self.assertEqual([row["name"] for row in page["items"]], [names[3]])
                self.assertEqual(self.client.get("/api/logs?category=system&kind=daily").status_code, 400)
                page = self.client.get("/api/logs?category=run&prefix=daily").json()
                self.assertEqual([row["name"] for row in page["items"]], [names[4]])
                refreshed = self.client.get("/api/logs", params={
                    "category": "other", "kind": "notifications", "offset": 1, "snapshot": "0" * 32,
                }).json()
                self.assertTrue(refreshed["snapshot_reset"])
                self.assertEqual(refreshed["offset"], 0)
                self.assertEqual(refreshed["items"][0]["name"], names[1])
                self.assertEqual(refreshed["prefixes"], groups["other"]["prefixes"])
                self.assertEqual(
                    self.client.get("/api/logs", params={"prefix": "n" * 513}).status_code, 400,
                )

    def test_full_log_stream_preserves_lines_and_legacy_preview(self) -> None:
        def url(name: str) -> str:
            token = base64.urlsafe_b64encode(name.encode()).decode().rstrip("=")
            return f"/api/logs/{token}"

        sample = "旧日志首行\r\n" + "INFO 合成日志内容。\r\n" * 4_000 + "最后一行"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "logs"
            root.mkdir()
            (root / "fixture.log").write_bytes(sample.encode())
            (root.parent / "outside.log").write_text("outside", encoding="utf-8")
            with patch.object(modern_app.backend, "LOGS_DIR", root):
                self.assertNotEqual(self.client.get(url("fixture.log") + "?view=full").status_code, 200)
                self.env["WEBUI_AUTH_ENABLED"] = "false"
                response = self.client.get(url("fixture.log") + "?view=full")
                self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
                self.assertEqual(response.headers["cache-control"], "private, no-store")
                self.assertEqual(response.content, sample.encode())
                tail = self.client.get(url("fixture.log")).json()
                self.assertTrue(tail["truncated"])
                self.assertNotIn("旧日志首行", tail["content"])
                self.assertTrue(tail["content"].endswith("最后一行"))
                self.assertEqual(self.client.get(url("../outside.log") + "?view=full").status_code, 400)

    def test_log_chunks_seek_large_files_and_keep_the_open_revision_during_append(self) -> None:
        url = "/api/logs/" + base64.urlsafe_b64encode(b"fixture.log").decode().rstrip("=")
        middle = 850_000
        total = 1_700_003
        common = b"INFO synthetic row\n"
        first = "INFO first α\r\n"
        center = "WARN middle 中文\r"
        last = "ERROR last"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.log"
            with path.open("wb") as file:
                file.write(first.encode())
                file.write(common * (middle - 1))
                file.write(center.encode())
                file.write(common * (total - middle - 2))
                file.write(last.encode())

            def get(**params):
                return self.client.get(url, params={"view": "chunk", **params})

            with patch.object(modern_app.backend, "LOGS_DIR", path.parent):
                self.assertNotEqual(get().status_code, 200)
                self.env["WEBUI_AUTH_ENABLED"] = "false"
                opened = get()
                self.assertEqual(opened.status_code, 200)
                self.assertEqual(opened.headers["cache-control"], "private, no-store")
                data = opened.json()
                version = data["version"]
                self.assertEqual(data["total"], total)
                self.assertEqual(data["rows"][-1], [total - 1, last])
                self.assertLessEqual(len(data["rows"]), data["row_limit"])
                self.assertLess(len(opened.content), 10_000)
                self.assertEqual(get(version=version, lines=f"{middle},{total - 1},0").json()["rows"], [
                    [0, first], [middle, center], [total - 1, last],
                ])
                last_block = (data["size"] - 1) // data["block_size"]
                old_suffix = get(version=version, block=last_block)
                self.assertEqual(old_suffix.headers["content-type"], "application/octet-stream")
                self.assertLessEqual(len(old_suffix.content), data["block_size"])

                with path.open("ab") as file:
                    file.write(b" continued\r\nINFO appended\n")
                self.assertEqual(get(version=version, block=last_block).content, old_suffix.content)
                self.assertEqual(get(version=version, lines=str(total - 1)).json()["rows"], [[total - 1, last]])
                fresh = get().json()
                self.assertNotEqual(fresh["version"], version)
                self.assertEqual(fresh["total"], total + 1)
                self.assertEqual(fresh["rows"][-2:], [[total - 1, last + " continued\r\n"], [total, "INFO appended\n"]])

                # An in-place rewrite followed by growth must fail the byte check.
                with path.open("r+b") as file:
                    file.write(b"WARN")
                self.assertEqual(get(version=version, block=0).status_code, 409)
                self.assertEqual(get(version=fresh["version"], lines=str(total)).status_code, 409)
                path.rename(path.with_suffix(".log.1"))
                path.write_text("INFO replacement\n", encoding="utf-8")
                self.assertEqual(get(version=fresh["version"], block=0).status_code, 409)
                self.assertEqual(get().json()["rows"], [[0, "INFO replacement\n"]])

    def test_log_chunks_preserve_utf8_and_traceback_context_across_byte_blocks(self) -> None:
        block_size = modern_app.log_content.BLOCK_SIZE
        first = "\ufeffTraceback (most recent call last):\r\n".encode()
        to_boundary = b" " + b"x" * (block_size - len(first) - 2) + b"\r\n"
        next_boundary = b" " + b"y" * (block_size - 5) + b"\n"
        unicode_row = "雪雪: synthetic continuation\r\n".encode()
        oversized = b" " + b"z" * (2 * block_size) + b"\r"
        suffix = b"ERROR:\r\n  \xff invalid UTF-8\r"
        raw = first + to_boundary + next_boundary + unicode_row + oversized + suffix
        self.assertEqual(raw[block_size - 1:block_size + 1], b"\r\n")
        self.assertEqual(raw[2 * block_size - 2:2 * block_size + 1], "雪".encode())
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.log").write_bytes(raw)
            url = "/api/logs/" + base64.urlsafe_b64encode(b"fixture.log").decode().rstrip("=")
            with patch.object(modern_app.backend, "LOGS_DIR", root):
                def get(**params):
                    return self.client.get(url, params={"view": "chunk", **params})

                data = get().json()
                version = data["version"]
                self.assertEqual(data["total"], 7)
                self.assertEqual(get(version=version, lines="0").json()["rows"], [[0, first.decode("utf-8-sig")]])
                self.assertEqual(get(version=version, lines="1,2").json()["rows"], [[1, to_boundary.decode()]])
                self.assertEqual(get(version=version, lines="2,3").json()["rows"], [[2, next_boundary.decode()]])
                self.assertEqual(get(version=version, lines="3,4,6").json()["rows"], [
                    [3, unicode_row.decode()],
                    [4, None, len(first + to_boundary + next_boundary + unicode_row), len(raw) - len(suffix)],
                    [6, "  \ufffd invalid UTF-8\r"],
                ])
                self.assertEqual(get(version=version, before=3).json(), {"traceback": True})
                self.assertEqual(get(version=version, before=4).json(), {"traceback": False})
                self.assertEqual(get(version=version, before=6).json(), {"traceback": False})
                pieces = [get(version=version, block=index).content for index in range((len(raw) - 1) // block_size + 1)]
                self.assertEqual(b"".join(pieces), raw)
                for malformed in ({"lines": "0"}, {"version": "invalid"}, {"version": version, "lines": "7"},
                                  {"version": version, "block": "-1"}, {"version": version, "before": 7},
                                  {"version": version, "block": "0", "before": "0"}):
                    with self.subTest(params=malformed):
                        self.assertEqual(get(**malformed).status_code, 400)

    def test_rotated_logs_keep_their_categories_and_stay_inside_the_log_root(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        fixture = "INFO Synthetic archived record"
        rotations = {
            "system.log": "system",
            "system.log.2026-11-13": "system",
            "run/daily_trial.log.2": "run",
            "run/manual_trial.log.2026-11-13_12-30-45": "run",
            "batch.log.2026-11-13_12": "other",
            "batch.log.2026-11-13_12-30": "other",
        }
        ignored = ["system.log.0", "system.log.bak", "system.log.2026-11-13.gz", "archive.txt.1"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "logs"
            (root / "run").mkdir(parents=True)
            for name in [*rotations, *ignored]:
                (root / name).write_text(fixture, encoding="utf-8")
            (root / "directory.log.1").mkdir()
            (root / "daily_inside.log.1").symlink_to(root / "run/daily_trial.log.2")
            outside = root.parent / "outside.log.1"
            outside.write_text(fixture, encoding="utf-8")
            (root / "outside.log.1").symlink_to(outside)
            (root / "unsupported.log.1").symlink_to(root / "archive.txt.1")

            with patch.object(modern_app.backend, "LOGS_DIR", root):
                archive = self.client.get("/api/logs?limit=all&refresh=1").json()
                rows = {row["name"]: row for row in archive["items"]}
                self.assertEqual({name: row["category"] for name, row in rows.items()}, {
                    **rotations, "daily_inside.log.1": "run",
                })
                for row in rows.values():
                    with self.subTest(name=row["name"]):
                        url = f"/api/logs/{row['id']}"
                        response = self.client.get(url + "?view=full")
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.text, fixture)
                        self.assertEqual(self.client.get(url).json()["content"], fixture)
                for name in [*ignored, "directory.log.1", "outside.log.1", "unsupported.log.1", str(outside), "../outside.log.1"]:
                    with self.subTest(name=name):
                        token = base64.urlsafe_b64encode(name.encode()).decode().rstrip("=")
                        self.assertEqual(self.client.get(f"/api/logs/{token}?view=full").status_code, 400)

    def test_report_directory_api_validates_pagination_parameters(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with patch.object(
            modern_app.backend, "report_directory_page", return_value={"daily": []}
        ) as page:
            response = self.client.get("/api/reports?non_arxiv=1&group_limit=25")
            self.assertEqual(self.client.get("/api/reports?paged=1").status_code, 200)
            invalid = self.client.get("/api/reports?group_limit=invalid")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"daily": []})
        self.assertEqual(page.call_count, 2)
        page.assert_any_call(True, group_limit=25, group="", offset=0, cursor="", limit=100, refresh=False)
        page.assert_any_call(False, group_limit=None, group="", offset=0, cursor="", limit=100, refresh=False)
        self.assertEqual(invalid.status_code, 400)

    def test_report_preview_reuses_recently_downloaded_bodies(self) -> None:
        """Previous/next navigation must not re-download an unchanged report."""
        script = self.client.get("/assets/app.js").text

        self.assertIn("const REPORT_HTML_CACHE = new Map();", script)
        self.assertIn("const REPORT_HTML_CACHE_LIMIT = 2;", script)
        start = script.index("async function fetchReportHtml")
        end = script.index("function reportDirectoryMarkup", start)
        loader = script[start:end]
        self.assertIn("REPORT_HTML_CACHE.get(reportId)", loader)
        self.assertIn("const html = buildReportMathHtml(rawHtml);", loader)
        self.assertIn("REPORT_HTML_CACHE.set(reportId, { html, fetchedAt: Date.now() });", loader)
        self.assertIn("const signal = signals.length ? AbortSignal.any(signals) : undefined;", loader)
        self.assertLess(loader.index("signal?.throwIfAborted()"), loader.index("REPORT_HTML_CACHE.set(reportId, { html, fetchedAt"))
        self.assertIn("const htmlRequest = fetchReportHtml(report.id, signal);", script)
        # A page change or an explicit refresh must not serve a cached body.
        self.assertIn("function clearReportHtmlCache()", script)
        render_page = script[script.index("async function renderPage"):script.index("function showApp", script.index("async function renderPage"))]
        self.assertIn("clearReportHtmlCache();", render_page)
        self.assertIn('releasePrettySelectObservers($("#page-root"));', render_page)
        self.assertIn("if (forceRefresh) clearReportHtmlCache();", script)

    def test_task_status_pages_share_disclosure_preserving_refresh(self) -> None:
        """Each task panel uses the same refresh path as the browser smoke test."""
        script = self.client.get("/assets/app.js").text

        for name in ("Daily", "Trend", "History"):
            with self.subTest(panel=name):
                start = script.index(f"function update{name}Status")
                end = script.index(f"async function refresh{name}Status", start)
                self.assertIn("replaceTaskStatus(", script[start:end])

    def test_running_trend_task_keeps_refreshing_its_panel(self) -> None:
        """The trend page must not freeze while its own job is still running."""
        script = self.client.get("/assets/app.js").text
        start = script.index("async function refreshTrendStatus")
        end = script.index("function reportTypeLabel", start)
        refresh = script[start:end]

        self.assertIn('scheduleRefresh("trend", () => refreshTrendStatus(), 5000);', refresh)
        self.assertIn('scheduleRefresh("trend", () => refreshTrendStatus(), 15000);', refresh)
        self.assertIn("state.pageData.trendTaskActive = Boolean(status.is_active);", refresh)
        self.assertIn('statusCard(status, { kind: "trend" })', script)

    def test_search_results_ignore_out_of_order_responses(self) -> None:
        """A slow page response must not overwrite a newer search result."""
        script = self.client.get("/assets/app.js").text
        start = script.index("async function loadSearchResults")
        end = script.index("function weightedEntries", start)
        loader = script[start:end]

        self.assertIn('const requestVersion = beginLocalRequest("search-results");', loader)
        self.assertIn(
            '!isCurrentLocalRequest("search-results", requestVersion)', loader
        )

    def test_locale_formatters_are_built_once_and_reused(self) -> None:
        """Large tables must not construct an Intl formatter for every cell."""
        script = self.client.get("/assets/app.js").text

        self.assertIn("const LOCALE_FORMATTERS = new Map();", script)
        self.assertIn("function localeFormatters()", script)
        self.assertIn("return localeFormatters().dateTime.format(date);", script)
        self.assertIn("localeFormatters().number.format(number)", script)
        self.assertIn("const percent = localeFormatters().percent;", script)
        self.assertIn("localeFormatters().monthShort.format(weekStart)", script)
        # Every formatter is constructed inside the shared locale bundle.
        bundle_start = script.index("function localeFormatters()")
        bundle_end = script.index("function formatTime", bundle_start)
        bundle = script[bundle_start:bundle_end]
        self.assertEqual(bundle.count("new Intl."), 4)
        self.assertEqual(script.count("new Intl."), 4)

    def test_chunked_json_upload_cannot_bypass_the_body_budget(self) -> None:
        """A streamed body must hit the same limit as a declared Content-Length."""
        self.env["WEBUI_AUTH_ENABLED"] = "false"

        def oversized_body():
            yield b'{"value": "'
            yield b"x" * (modern_app._MAX_JSON_BYTES + 1)
            yield b'"}'

        response = self.client.post("/api/webdav", content=oversized_body())

        self.assertEqual(response.status_code, 413)
        self.assertIn("请求内容过大", response.json()["detail"])

    def test_obsolete_webdav_restore_request_does_not_restore_the_latest_backup(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with patch.object(modern_app.backend, "webdav_operation") as operation:
            for field in ("snapshot_id", "snapshot_revision"):
                with self.subTest(field=field):
                    response = self.client.post("/api/webdav", json={"operation": "download", field: "a" * 64})
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("刷新页面", response.json()["detail"])
            operation.assert_not_called()

    def test_backup_restore_aborts_an_oversized_streamed_upload(self) -> None:
        """Restores must be refused before the whole body is buffered."""
        self.env["WEBUI_AUTH_ENABLED"] = "false"

        def oversized_body():
            yield b"PK\x03\x04"
            yield b"x" * 256

        with tempfile.TemporaryDirectory() as directory, patch.object(
            modern_app.backend, "configured_data_dir", return_value=Path(directory)
        ), patch.object(modern_app, "_MAX_RESTORE_BYTES", 64):
            response = self.client.post(
                "/api/backups/restore",
                content=oversized_body(),
                headers={"x-file-name": "backup.zip"},
            )

        self.assertEqual(response.status_code, 413)
        self.assertIn("请求内容过大", response.json()["detail"])

    def test_backup_restore_stages_upload_on_disk_and_cleans_it(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        observed = []

        def restore(content, filename):
            observed.append((isinstance(content, Path), content.read_bytes(), filename, content.exists()))
            return {"restored": True}

        with tempfile.TemporaryDirectory() as directory, patch.object(
            modern_app.backend, "configured_data_dir", return_value=Path(directory)
        ), patch.object(
            modern_app.backend, "restore_database_backup", side_effect=restore
        ):
            response = self.client.post(
                "/api/backups/restore",
                content=iter([b"first", b"second"]),
                headers={"x-file-name": "backup.db"},
            )
            leftovers = list((Path(directory) / "backups").glob(".restore-upload.*"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(observed, [(True, b"firstsecond", "backup.db", True)])
        self.assertEqual(leftovers, [])

    def test_backup_restore_cleans_staged_upload_after_backend_error(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory, patch.object(
            modern_app.backend, "configured_data_dir", return_value=Path(directory)
        ), patch.object(
            modern_app.backend, "restore_database_backup", side_effect=ValueError("bad backup")
        ):
            response = self.client.post(
                "/api/backups/restore",
                content=b"invalid",
                headers={"x-file-name": "backup.db"},
            )
            leftovers = list((Path(directory) / "backups").glob(".restore-upload.*"))

        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(leftovers, [])

    def test_backup_restore_rejects_an_oversized_declared_length(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with patch.object(modern_app, "_MAX_RESTORE_BYTES", 8):
            response = self.client.post(
                "/api/backups/restore",
                content=b"PK\x03\x04payload",
                headers={"x-file-name": "backup.zip"},
            )

        self.assertEqual(response.status_code, 413)

    def test_status_polling_survives_failures_and_resumes_on_visibility(self) -> None:
        """Losing one status read must not silently freeze a running task panel."""
        script = self.client.get("/assets/app.js").text

        daily_start = script.index("async function refreshDailyStatus")
        daily_end = script.index("async function renderDaily", daily_start)
        daily = script[daily_start:daily_end]
        # A failed read keeps polling on a slower cadence while work is active.
        self.assertIn('scheduleRefresh("daily", refreshDailyStatus, 15000);', daily)
        self.assertIn("if (document.hidden)", script[script.index("function scheduleRefresh("):script.index("function setLocation(")])

        history_start = script.index("async function refreshHistoryStatus")
        history_end = script.index("async function renderHistory", history_start)
        history = script[history_start:history_end]
        self.assertIn('scheduleRefresh("history", refreshHistoryStatus, 15000);', history)

        # The switch re-reads the live status instead of a render-time snapshot.
        self.assertIn("else void refreshDailyStatus();", script)
        self.assertIn("else void refreshHistoryStatus();", script)

        # Both task panels offer the manual refresh control again.
        self.assertIn('statusCard(status, { kind: "daily"', script)
        self.assertIn('"history", allowStop: false', script)
        self.assertNotIn('{ kind: "daily", refresh: false }', script)
        self.assertNotIn('{ kind: "history", refresh: false, allowStop: false }', script)

        # Hidden tabs pause polling and resume with one refresh.
        self.assertIn("function handleVisibilityChange()", script)
        self.assertIn('document.addEventListener("visibilitychange", handleVisibilityChange);', script)

    def test_direct_report_html_is_browser_sandboxed(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.html"
            path.write_text("<script>window.parent.location='/'</script>", encoding="utf-8")
            with patch.object(
                modern_app.backend, "report_file", return_value=(path, "text/html")
            ):
                response = self.client.get("/api/reports/legacy/file")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-security-policy"], "sandbox")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["cache-control"], "private, no-store")

    def test_standalone_report_preserves_the_document_and_requires_a_report_reader(self) -> None:
        self.env["WEBUI_GUEST_REGISTRATION_ENABLED"] = "true"
        self.assertEqual(self.client.post("/api/auth/setup", json={
            "username": "report-owner", "password": "synthetic-pass",
            "password_confirmation": "synthetic-pass",
        }).status_code, 200)
        self.client.cookies.clear()
        body = (
            '<body><h1>示例报告</h1><p>$E = mc^2$</p>'
            '<a href="https://example.org/paper" target="_blank" rel="noopener noreferrer">'
            'Example paper</a></body>'
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "sample.html"
            archived = (
                '<!doctype html><html lang="zh-CN"><!-- <head> --><head>'
                '<title>示例报告</title><style>h1 { color: #132435 }</style>'
                '<link rel="stylesheet" href="https://example.org/katex.min.css">'
                f'</head>{body}</html>'
            )
            path.write_text(archived, encoding="utf-8")
            token = modern_app.backend._report_token(path, root)
            endpoint = f"/reports/{token}"
            with (
                patch.object(modern_app.backend, "configured_reports_dir", return_value=root) as report_root,
                patch.object(modern_app, "_StandaloneReportMarkup", wraps=modern_app._StandaloneReportMarkup) as parse,
            ):
                self.assertEqual(self.client.get(endpoint).status_code, 401)
                report_root.assert_not_called()
                self.assertEqual(self.client.post(
                    "/api/auth/register", json={"username": "report-guest"}
                ).status_code, 200)
                response = self.client.get(endpoint)
                self.assertNotEqual(
                    self.client.get(endpoint).headers["content-security-policy"],
                    response.headers["content-security-policy"],
                )
                parse.assert_called_once()
                before = path.stat()
                path.write_text(archived.replace("示例报告", "更新报告"), encoding="utf-8")
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
                updated = self.client.get(endpoint)
                self.assertEqual(updated.status_code, 200)
                self.assertIn("<h1>更新报告</h1>", updated.text)
                self.assertEqual(parse.call_count, 2)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        policy = response.headers["content-security-policy"]
        self.assertIn("sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox;", policy)
        self.assertNotIn("allow-same-origin", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("base-uri 'none'; form-action 'none'; frame-ancestors 'none'", policy)
        match = re.search(r"script-src 'nonce-([a-zA-Z0-9_-]+)';", policy)
        self.assertIsNotNone(match)
        self.assertEqual(response.text.count(f'nonce="{match.group(1)}"'), 3)
        self.assertTrue(response.text.startswith('<!doctype html><html lang="zh-CN"><!-- <head> --><head><link'))
        self.assertIn("/assets/vendor/katex/0.19.1/katex.min.css", response.text)
        self.assertIn("/assets/report-preview-math.js", response.text)
        self.assertNotIn("https://example.org/katex.min.css", response.text)
        self.assertIn('<title>示例报告</title><style>h1 { color: #132435 }</style>', response.text)
        self.assertTrue(response.text.endswith(f"{body}</html>"))

    def test_report_navigation_follows_each_report_batch_not_calendar_dates(self) -> None:
        script = self.client.get("/assets/app.js").text
        start = script.index("function findAdjacentDailyReport")
        end = script.index("function reportInfoHtml", start)
        navigation = script[start:end]

        self.assertIn("item.id === report.id", navigation)
        self.assertIn('relation === "previous" ? 1 : -1', navigation)
        self.assertNotIn("new Set(sameSource.map((item) => item.date))", navigation)
        self.assertIn('aria-label="上一份报告"', script)
        self.assertIn('aria-label="下一份报告"', script)
        self.assertIn('id="report-immersive-toggle"', script)
        self.assertIn('id="report-open-window"', script)

    def test_report_browser_groups_keywords_and_supplements_under_other_reports(self) -> None:
        script = self.client.get("/assets/app.js").text
        start = script.index("function reportDirectoryMarkup")
        end = script.index("function updateReportPickerSelection", start)
        directory = script[start:end]
        preview_start = script.index("async function loadReportPreview")
        preview_end = script.index("async function renderFavorites", preview_start)
        preview = script[preview_start:preview_end]

        self.assertIn('reports.other', directory)
        self.assertIn('localeText("其他报告", "Other Reports")', directory)
        self.assertNotIn("reports.keyword_trend", directory)
        self.assertIn('supplement: localeText("补充报告", "Supplement Report")', script)
        self.assertIn('["daily", "supplement"].includes(report.type)', preview)
        self.assertIn('item.type === "supplement"', preview)

    def test_favorite_papers_use_server_paging(self) -> None:
        response = self.client.get("/assets/app.js")

        self.assertEqual(response.status_code, 200)
        self.assertIn("/api/favorites?offset=${offset}&limit=${limit}", response.text)
        self.assertNotIn('pagedTable("favorite-papers"', response.text)

    def test_favorites_page_uses_sidebar_save_and_has_batch_collect_action(self) -> None:
        script = self.client.get("/assets/app.js").text

        self.assertIn("function favoritesSettingsCard", script)
        self.assertIn("auto_favorite_qualified_papers", script)
        self.assertIn('id="favorite-collect-qualified"', script)
        self.assertIn('"/api/favorites/collect"', script)
        self.assertNotIn('id="favorite-settings-save"', script)
        self.assertNotIn("function saveFavoriteSettings", script)

    def test_favorite_collection_endpoint_requires_a_session_and_forwards_result(self) -> None:
        self.assertEqual(self.client.post("/api/favorites/collect", json={}).status_code, 503)
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "favorite_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        expected = {"ok": True, "scanned": 4, "qualified": 2, "added": 1, "preserved": 1}
        with patch.object(modern_app.backend, "collect_qualified_favorites", return_value=expected) as collect:
            response = self.client.post("/api/favorites/collect", json={})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        collect.assert_called_once_with()

    def test_notification_test_endpoint_uses_the_selected_channel(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "notification_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        with patch.object(
            modern_app.backend,
            "test_notification",
            return_value={"ok": True, "message": "测试通知已发送。"},
        ) as send:
            response = self.client.post(
                "/api/notifications/telegram/test", json={"TELEGRAM_CHAT_ID": "draft-chat"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["ok"], True)
        send.assert_called_once_with("telegram", {"TELEGRAM_CHAT_ID": "draft-chat"})

    def test_usage_summary_has_horizontal_headers_and_one_value_row(self) -> None:
        response = self.client.get("/assets/app.js")
        start = response.text.index("function usageSummaryTable")
        end = response.text.index("function refreshAnalyticsContent", start)
        summary = response.text[start:end]

        self.assertIn('class="usage-summary-grid"', summary)
        self.assertIn('class="usage-kpi-card is-${item.tone}"', summary)
        self.assertIn('class="usage-kpi-value"', summary)

    def test_usage_range_refresh_keeps_the_rendered_statistics_in_place(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        start = script.index("async function refreshAnalyticsContent")
        end = script.index("async function renderAnalytics", start)
        refresh = script[start:end]

        self.assertIn(
            'const hasRenderedContent = Boolean($(".analytics-statistics-card", host));',
            refresh,
        )
        self.assertIn('host.classList.add("is-refreshing");', refresh)
        self.assertIn('host.setAttribute("aria-busy", "true");', refresh)
        self.assertIn("button.disabled = false", refresh)
        self.assertIn("if (hasRenderedContent) {", refresh)
        self.assertIn('host.classList.add("refresh-region");', refresh)
        self.assertIn(".refresh-region.is-refreshing > *", stylesheet)
        self.assertIn(".refresh-region.is-refreshing::after", stylesheet)

    def test_historical_token_import_endpoint_requires_a_session_and_forwards_result(self) -> None:
        self.assertEqual(
            self.client.post("/api/analytics/import-history", json={}).status_code, 503
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "usage_import_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        expected = {
            "ok": True,
            "reports": 4,
            "imported": 2,
            "updated": 0,
            "unchanged": 1,
            "already_recorded": 1,
            "conflicted": 0,
            "unreadable": 0,
        }
        with patch.object(
            modern_app.backend, "import_historical_report_token_usage", return_value=expected
        ) as import_usage:
            response = self.client.post("/api/analytics/import-history", json={})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        import_usage.assert_called_once_with()

    def test_analytics_history_import_uses_a_local_refresh(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        start = script.index("function analyticsMarkup")
        end = script.index("async function renderAnalytics", start)
        analytics = script[start:end]

        self.assertIn('id="analytics-import-history"', analytics)
        self.assertIn('"/api/analytics/import-history"', analytics)
        self.assertIn("await refreshAnalyticsContent(root, token);", analytics)
        self.assertIn("#analytics-import-history", analytics)
        self.assertIn("Import Historical Report Token Usage", analytics)
        self.assertIn(".analytics-history-import", stylesheet)

    def test_analytics_renders_cache_input_as_a_separate_metric(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        start = script.index("function analyticsSeriesRows")
        end = script.index("function analyticsMarkup", start)
        analytics = script[start:end]

        self.assertIn("cached_prompt", analytics)
        self.assertIn("缓存输入 Token", analytics)
        self.assertIn("Non-cached input tokens", analytics)
        self.assertIn('class="trend-bar ${key}"', analytics)
        self.assertIn(".trend-bar.cached_prompt", stylesheet)

    def test_analytics_trend_labels_use_unscaled_html_layout(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        start = script.index("function tokenTrendChart")
        end = script.index("function analyticsRangeControl", start)
        chart = script[start:end]

        self.assertIn('class="trend-legend"', chart)
        self.assertIn('class="trend-y-labels"', chart)
        self.assertIn('class="trend-labels"', chart)
        self.assertIn('preserveAspectRatio="none"', chart)
        self.assertNotIn("<text ", chart)
        self.assertIn("container-type: inline-size", stylesheet)

    def test_proxy_exclusions_use_chip_editor_and_save_a_compatible_value(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text
        start = script.index("function normalizeProxyNoProxyEntries")
        end = script.index("function renderProxySettings", start)
        editor = script[start:end]
        save_start = script.index("function normalizeForSave")
        save_end = script.index("async function saveAll", save_start)
        normalize_for_save = script[save_start:save_end]

        self.assertIn("function proxyNoProxyEditor", editor)
        self.assertIn("weighted-entry-box", editor)
        self.assertIn("proxy_no_proxy_entries", editor)
        self.assertIn("data-proxy-no-proxy-add", editor)
        self.assertNotIn("不使用代理的地址（每行一项）", script)
        self.assertIn('config.proxy_no_proxy = normalizeProxyNoProxyEntries(', normalize_for_save)

    def test_dynamic_forms_reapply_localization_and_cover_input_hints(self) -> None:
        script = self.client.get("/assets/app.js").text
        english_catalogue = self.client.get("/assets/app-en.js").text
        expected_translations = {
            "自定义 OpenAlex 期刊来源": "Custom OpenAlex journal sources",
            "例如 Alice Smith": "e.g. Alice Smith",
            "描述你的研究问题、方法与关注方向": "Describe your research question, methods, and focus areas",
            "标题、摘要、TL;DR 或关键词": "Title, abstract, TL;DR, or keyword",
            "已配置；留空则保持不变": "Configured; leave blank to keep unchanged",
            "正在读取偏好词库…": "Loading preference data…",
        }
        for chinese, english in expected_translations.items():
            self.assertIn(f'"{chinese}": "{english}"', english_catalogue)

        weighted_start = script.index("function replaceWeightedEntryEditor")
        weighted_end = script.index("function bindWeightedEntryEditor", weighted_start)
        self.assertIn("applyLocale", script[weighted_start:weighted_end])

        search_start = script.index("async function loadSearchResults")
        search_end = script.index("function weightedEntries", search_start)
        self.assertGreaterEqual(script[search_start:search_end].count("applyLocale(target)"), 3)

        scoring_start = script.index("async function renderScoring")
        scoring_end = script.index("function strategyDescription", scoring_start)
        self.assertIn("applyLocale(host);", script[scoring_start:scoring_end])

        preview_start = script.index("async function loadReportPreview")
        preview_end = script.index("async function renderFavorites", preview_start)
        self.assertIn("applyLocale(preview);", script[preview_start:preview_end])

    def test_dynamic_worker_states_and_api_errors_have_english_fallbacks(self) -> None:
        """Runtime transitions must not revert an English UI to Chinese."""
        script = self.client.get("/assets/app.js").text

        english_catalogue = self.client.get("/assets/app-en.js").text
        self.assertIn("export const DYNAMIC_EN_TRANSLATIONS", english_catalogue)
        expected_translations = {
            "等待工作进程的请求已过期": "The request waiting for the worker has expired",
            "正在运行，等待进度写入": "Running; waiting for a progress update",
            "工作进程正在接手任务": "The worker is claiming the task",
            "等待后端空闲": "Waiting for the worker to become idle",
            "请查看问题摘要后重试": "Review the issue summary, then retry",
            "Docker 部署请保留请求并检查或重启研究容器。": "On Docker, keep the request and check or restart the research container.",
            "测试通知未发送：": "Test notification was not sent: ",
        }
        for chinese, english in expected_translations.items():
            self.assertIn(f'"{chinese}": "{english}"', english_catalogue)

        localized_start = script.index("function localizedString")
        localized_end = script.index("function localizedError", localized_start)
        localized = script[localized_start:localized_end]
        self.assertIn("state.dynamicTranslations[text]", localized)

    def test_extracted_keywords_use_a_paged_table_with_group_spacing(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text

        self.assertIn('pagedTable("reference-extracted-keywords"', script)
        self.assertNotIn("native-scroll-list", script)
        self.assertIn(".reference-extraction-fields { display: grid; gap: 24px;", stylesheet)

    def test_task_status_regions_share_deliberate_spacing(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text

        self.assertEqual(script.count('class="task-status-region"'), 4)
        self.assertIn(".task-status-region { margin-top: 28px; }", stylesheet)

    def test_history_maintenance_form_does_not_use_global_settings_fields(self) -> None:
        script = self.client.get("/assets/app.js").text
        start = script.index("function historyTaskForm")
        end = script.index("function historyUrlRepairSummary", start)
        form = script[start:end]
        for key in ("max_papers_per_step", "run_mode", "time_window_start", "time_window_end"):
            self.assertIn(f'name="{key}"', form)
        self.assertIn('id="history-create-task" class="primary-button" type="submit"', form)
        self.assertNotIn("data-field", form)
        self.assertIn("history_maintenance_max_papers_per_run", form)
        results_start = script.index("function historyResultsMarkup")
        results_end = script.index("function historyTaskProgressText", results_start)
        results = script[results_start:results_end]
        self.assertIn("historyTemplateConvertSummary(data.last_template_convert)", results)
        self.assertIn("historyUrlRepairSummary(data.last_url_repair)", results)
        self.assertIn("html_report_template_v2", script)
        self.assertIn("使用新版 HTML 报告模板 v2", script)
        self.assertIn("adr-report-theme", script)
        self.assertNotIn("<span>→</span>", script)
        self.assertNotIn("后一天 →", script)
        document = self.client.get("/").text
        self.assertNotIn("<span>→</span>", document)

    def test_history_maintenance_queues_one_task_with_its_own_parameters(self) -> None:
        endpoint = "/api/tasks/history_maintenance"
        self.assertEqual(self.client.post(endpoint, json={"args": {}}).status_code, 503)
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        defaults = {"history_maintenance_run_mode": "idle", "history_maintenance_max_papers_per_run": 9}
        args = {
            "steps": ["history_html_template_convert", "history_data_repair"],
            "run_mode": "time_window",
            "time_window_start": "23:30",
            "time_window_end": "02:30",
            "max_papers_per_step": 5,
            "target_version": "v1",
        }
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(modern_app.backend, "DEFAULT_DATA_DIR", Path(directory)),
            patch.object(modern_app.backend, "configured_data_dir", return_value=Path(directory)),
            patch.object(modern_app.backend, "flat_config", return_value=defaults),
            patch.object(modern_app.backend, "open_store", return_value=None),
            patch.object(modern_app.backend, "_HISTORY_STATUS_CACHE", None),
        ):
            invalid = self.client.post(endpoint, json={"args": {**args, "steps": []}})
            self.assertEqual(invalid.status_code, 400)
            response = self.client.post(endpoint, json={"args": args})
            self.assertEqual(response.status_code, 200, response.text)
            request_id = response.json()["request_id"]
            queue_files = list((Path(directory) / "run" / "webui_triggers").glob("*.json"))
            self.assertEqual(len(queue_files), 1)
            queued = json.loads(queue_files[0].read_text(encoding="utf-8"))

            status = self.client.get("/api/history")
            self.assertEqual(status.status_code, 200, status.text)

        expected_order = ["history_data_repair", "history_html_template_convert"]
        expected_args = {**args, "steps": expected_order}
        self.assertEqual(queued["request_id"], request_id)
        self.assertEqual(queued["args"], expected_args)
        self.assertEqual(status.json()["schedule"]["run_mode"], "idle")
        (task,) = status.json()["tasks"]
        self.assertEqual(task["request_id"], request_id)
        self.assertEqual(task["state"], "queued")
        self.assertEqual(task["args"], expected_args)
        self.assertIn("23:30–02:30", task["progress"])
        self.assertEqual(
            [(step["key"], step["state"]) for step in task["steps"]],
            [(key, "pending") for key in expected_order],
        )

    def test_supplement_report_migration_requires_a_session_and_forwards_result(self) -> None:
        self.assertEqual(
            self.client.post("/api/history/supplement-reports/migrate", json={}).status_code,
            503,
        )
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "migration_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        expected = {
            "ok": True,
            "html_moved": 2,
            "markdown_moved": 2,
            "database_runs": 1,
            "database_deliveries": 4,
        }
        with patch.object(
            modern_app.backend, "migrate_supplement_reports", return_value=expected
        ) as migrate:
            response = self.client.post("/api/history/supplement-reports/migrate", json={})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), expected)
        migrate.assert_called_once_with()

    def test_legacy_migration_api_reorganizes_v42_supplement_reports_end_to_end(self) -> None:
        """Exercise the authenticated compatibility endpoint against a v4.2 archive copy.

        v4.2 wrote supplements beside daily reports with the usual
        ``<SOURCE>_Report_<timestamp>`` filenames.  This fixture uses its
        actual HTML and Markdown title markers, the source-directory layout,
        a normal daily report that must remain untouched, and SQLite paths
        from the worker container.  It keeps the entire archive in a temporary
        directory so the test cannot modify an operator's data.
        """
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "v42_migration_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            reports_dir = data_dir / "reports"
            stamp = "2026-08-30_23-10-08_123456"
            old_html = (
                reports_dir
                / "daily_research"
                / "html"
                / "arxiv"
                / f"ARXIV_Report_{stamp}.html"
            )
            old_markdown = (
                reports_dir
                / "daily_research"
                / "markdown"
                / "arxiv"
                / f"ARXIV_Report_{stamp}.md"
            )
            normal_daily = (
                reports_dir
                / "daily_research"
                / "html"
                / "arxiv"
                / "ARXIV_Report_2026-08-30_08-00-00_000000.html"
            )
            flat_stamp = "2026-08-31_00-01-02_654321"
            flat_html = (
                reports_dir
                / "daily_research"
                / "html"
                / f"PRL_Report_{flat_stamp}.html"
            )
            flat_markdown = (
                reports_dir
                / "daily_research"
                / "markdown"
                / f"PRL_Report_{flat_stamp}.md"
            )
            old_html.parent.mkdir(parents=True)
            old_markdown.parent.mkdir(parents=True)
            flat_html.parent.mkdir(parents=True, exist_ok=True)
            flat_markdown.parent.mkdir(parents=True, exist_ok=True)
            old_html.write_text(
                """<!DOCTYPE html><html lang=\"zh-CN\"><head>
                <title>arXiv Report 2026-08-30 Supplement Report</title>
                </head><body><h1>arXiv 补充报告 (Supplement Report)</h1>
                <div class=\"card pass\"><div class=\"card-title\"><a href=\"https://arxiv.org/abs/2608.12345v2\">1. v4.2 supplement paper</a></div>
                <span class=\"badge pass\">Pass</span>
                <div class=\"field\"><span class=\"field-label\">Authors:</span> Alice</div>
                <div class=\"field\"><span class=\"field-label\">Version:</span> v2</div></div>
                </body></html>""",
                encoding="utf-8",
            )
            old_markdown.write_text(
                "# 📊 arXiv 研究报告 (2026-08-30) · 补充报告\n\n"
                f"> 生成时间: {stamp}\n",
                encoding="utf-8",
            )
            normal_daily.write_text(
                "<title>arXiv Report 2026-08-30</title>"
                "<h1>arXiv Research Report</h1>",
                encoding="utf-8",
            )
            flat_html.write_text(
                "<title>PRL Report 2026-08-31 Supplement Report</title>"
                "<h1>PRL 补充报告 (Supplement Report)</h1>",
                encoding="utf-8",
            )
            flat_markdown.write_text(
                "# 📊 PRL 研究报告 (2026-08-31) · 补充报告\n",
                encoding="utf-8",
            )

            store = DailyResearchStore(
                data_dir / "daily_research" / "daily_research.db"
            )
            run_id = store.start_run(1, run_kind="supplement")
            old_html_reference = f"/app/data/reports/daily_research/html/arxiv/ARXIV_Report_{stamp}.html"
            old_markdown_reference = f"/app/data/reports/daily_research/markdown/arxiv/ARXIV_Report_{stamp}.md"
            store.complete_run(
                run_id,
                {
                    "arxiv_html": old_html_reference,
                    "arxiv": old_markdown_reference,
                },
            )
            with store._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO paper_deliveries(
                        run_id, source, paper_id, canonical_id, version,
                        report_path, delivered_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        "arxiv",
                        "2608.12345v2",
                        "2608.12345",
                        2,
                        old_html_reference,
                        "2026-08-30T23:10:08",
                    ),
                )

            with patch.object(
                modern_app.backend, "flat_config", return_value={}
            ), patch.object(
                modern_app.backend, "configured_reports_dir", return_value=reports_dir
            ), patch.object(
                modern_app.backend, "configured_data_dir", return_value=data_dir
            ), patch.object(modern_app.backend, "open_store", return_value=store):
                response = self.client.post(
                    "/api/history/supplement-reports/migrate", json={}
                )
                repeated = self.client.post(
                    "/api/history/supplement-reports/migrate", json={}
                )
                report_groups = modern_app.backend.list_reports(show_non_arxiv=True)
                supplement = next(
                    row
                    for row in report_groups["other"]
                    if row["type"] == "supplement" and row["source"] == "arxiv"
                )
                report_papers = modern_app.backend.report_papers(supplement["id"])

            new_html = (
                reports_dir
                / "other_reports"
                / "supplement"
                / "html"
                / "arxiv"
                / f"Supplement_Report_{stamp}.html"
            )
            new_markdown = (
                reports_dir
                / "other_reports"
                / "supplement"
                / "markdown"
                / "arxiv"
                / f"Supplement_Report_{stamp}.md"
            )
            self.assertEqual(
                response.json(),
                {
                    "ok": True,
                    "html_moved": 2,
                    "markdown_moved": 2,
                    "database_runs": 1,
                    "database_deliveries": 1,
                },
            )
            self.assertEqual(
                repeated.json(),
                {
                    "ok": True,
                    "html_moved": 0,
                    "markdown_moved": 0,
                    "database_runs": 0,
                    "database_deliveries": 0,
                },
            )
            self.assertFalse(old_html.exists())
            self.assertFalse(old_markdown.exists())
            self.assertTrue(new_html.is_file())
            self.assertTrue(new_markdown.is_file())
            self.assertFalse(flat_html.exists())
            self.assertFalse(flat_markdown.exists())
            self.assertTrue(
                (
                    reports_dir
                    / "other_reports"
                    / "supplement"
                    / "html"
                    / "prl"
                    / f"Supplement_Report_{flat_stamp}.html"
                ).is_file()
            )
            self.assertTrue(
                (
                    reports_dir
                    / "other_reports"
                    / "supplement"
                    / "markdown"
                    / "prl"
                    / f"Supplement_Report_{flat_stamp}.md"
                ).is_file()
            )
            self.assertTrue(normal_daily.is_file())
            self.assertEqual([row["name"] for row in report_groups["daily"]], [normal_daily.name])
            self.assertEqual(
                {
                    (row["type"], row["source"])
                    for row in report_groups["other"]
                },
                {("supplement", "arxiv"), ("supplement", "prl")},
            )
            self.assertEqual(supplement["name"], new_html.name)
            self.assertEqual(report_papers[0]["paper_id"], "2608.12345v2")

            with store._connect() as conn:
                saved_paths = json.loads(
                    conn.execute(
                        "SELECT report_paths_json FROM daily_runs WHERE run_id = ?",
                        (run_id,),
                    ).fetchone()["report_paths_json"]
                )
                delivery_path = conn.execute(
                    "SELECT report_path FROM paper_deliveries WHERE run_id = ?",
                    (run_id,),
                ).fetchone()["report_path"]
            self.assertEqual(
                saved_paths["arxiv_html"],
                f"/app/data/reports/other_reports/supplement/html/arxiv/Supplement_Report_{stamp}.html",
            )
            self.assertEqual(
                saved_paths["arxiv"],
                f"/app/data/reports/other_reports/supplement/markdown/arxiv/Supplement_Report_{stamp}.md",
            )
            self.assertEqual(delivery_path, saved_paths["arxiv_html"])

    def test_native_selects_share_the_source_chevron_treatment(self) -> None:
        stylesheet = self.client.get("/assets/app.css").text

        self.assertIn("select:not([multiple]) {", stylesheet)
        self.assertIn("-webkit-appearance: none;", stylesheet)
        self.assertIn("background-image: var(--select-chevron);", stylesheet)
        self.assertIn("background-image: var(--select-chevron-active);", stylesheet)

    def test_language_switch_rerenders_dynamic_locale_text(self) -> None:
        script = self.client.get("/assets/app.js").text
        start = script.index("async function toggleLanguage")
        end = script.index("function escapeHtml", start)
        language_toggle = script[start:end]

        self.assertIn("await renderPage({ preserveScroll: true });", language_toggle)
        self.assertIn('localeText("每页", "Rows per page")', script)

    def test_configuration_forms_keep_explicit_vertical_spacing(self) -> None:
        script = self.client.get("/assets/app.js").text
        stylesheet = self.client.get("/assets/app.css").text

        self.assertIn('class="proxy-settings-stack"', script)
        self.assertIn('class="history-run-options"', script)
        self.assertIn('class="action-row backup-toolbar"', script)
        self.assertRegex(stylesheet, r"\.history-run-options\s*\{[^}]*\bgap:\s*\d+px")
        self.assertIn("#proxy-dependent, #webdav-dependent { margin-top: 28px; }", stylesheet)
        self.assertIn("#backup-list { margin-top: 16px; }", stylesheet)

    def test_stale_trigger_cleanup_uses_the_authenticated_api_boundary(self) -> None:
        self.assertEqual(self.client.post("/api/triggers/stale", json={}).status_code, 503)
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "trigger_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        with patch.object(modern_app.backend, "clear_stale_triggers", return_value={"removed": 2}):
            response = self.client.post("/api/triggers/stale", json={})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"removed": 2})

    def test_stop_endpoint_forwards_the_status_card_task_scope(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "stop_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        with patch.object(modern_app.backend, "stop_active_tasks", return_value=[42]) as stop:
            response = self.client.post("/api/tasks/stop", json={"kind": "trend"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "pids": [42]})
        stop.assert_called_once_with("trend")

    def test_setup_login_and_settings_use_the_same_authenticated_session(self) -> None:
        setup = self.client.post(
            "/api/auth/setup",
            json={
                "username": "admin_user",
                "password": "secret6",
                "password_confirmation": "secret6",
            },
        )
        self.assertEqual(setup.status_code, 200)
        self.assertTrue(self.env["WEBUI_ADMIN_PASSWORD_HASH"].startswith("pbkdf2_sha256:"))

        with patch.object(
            modern_app.backend,
            "public_settings",
            return_value={"config": {}, "env": {}, "secrets": {}, "builtin_sources": []},
        ):
            settings = self.client.get("/api/settings")
        self.assertEqual(settings.status_code, 200)
        self.assertEqual(settings.json()["config"], {})

        self.assertEqual(self.client.post("/api/auth/logout").status_code, 204)
        login = self.client.post(
            "/api/auth/login", json={"username": "admin_user", "password": "secret6"}
        )
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["username"], "admin_user")

    def test_remote_setup_requires_a_configured_token(self) -> None:
        payload = {
            "username": "remote_admin", "password": "secret6",
            "password_confirmation": "secret6",
        }
        remote = TestClient(modern_app.app, client=("203.0.113.10", 50000))
        self.addCleanup(remote.close)
        self.assertEqual(remote.post("/api/auth/setup", json=payload).status_code, 403)
        token = "fixture-setup-token-" + "x" * 24
        self.env["WEBUI_SETUP_TOKEN"] = token
        self.assertEqual(remote.post("/api/auth/setup", json={**payload, "setup_token": "wrong-" + token}).status_code, 403)
        response = remote.post("/api/auth/setup", json={**payload, "setup_token": token})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(token, response.text)

    def test_forwarded_loopback_setup_still_requires_the_token(self) -> None:
        self.env["WEBUI_SETUP_TOKEN"] = "fixture-forwarded-token-" + "y" * 24
        response = self.client.post(
            "/api/auth/setup",
            json={"action": "skip"},
            headers={"X-Forwarded-For": "203.0.113.20"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.env["WEBUI_AUTH_ENABLED"], "true")

    def test_public_guest_registration_is_disabled_by_default(self) -> None:
        setup = self.client.post(
            "/api/auth/setup",
            json={"username": "registration_admin", "password": "secret6", "password_confirmation": "secret6"},
        )
        self.assertEqual(setup.status_code, 200)
        accounts_before = self.env["WEBUI_ACCOUNTS"]
        self.assertFalse(self.client.get("/api/auth/status").json()["guest_registration"])
        response = self.client.post("/api/auth/register", json={"username": "anonymous_visitor"})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.env["WEBUI_ACCOUNTS"], accounts_before)
        self.assertNotIn("anonymous_visitor", self.env["WEBUI_ACCOUNTS"])

        self.env["WEBUI_GUEST_REGISTRATION_ENABLED"] = "true"
        self.assertTrue(self.client.get("/api/auth/status").json()["guest_registration"])
        response = self.client.post("/api/auth/register", json={"username": "explicit_visitor"})
        self.assertEqual(response.status_code, 200)
        accounts = modern_app.read_auth_config(self.env)
        self.assertIsNotNone(modern_app.find_account(accounts, "explicit_visitor"))

    def test_database_unavailable_returns_503_instead_of_empty_data(self) -> None:
        self.env["WEBUI_AUTH_ENABLED"] = "false"
        with patch.object(
            modern_app.backend, "open_store",
            side_effect=modern_app.backend.DatabaseUnavailableError("SQLite 历史库不可用"),
        ):
            for path in ("/api/papers", "/api/learned-preferences"):
                with self.subTest(path=path):
                    response = self.client.get(path)
                    self.assertEqual(response.status_code, 503)
                    self.assertIn("不可用", response.json()["detail"])

    def test_skip_auth_allows_a_trusted_intranet_installation(self) -> None:
        self.env.update(
            {
                "WEBUI_ADMIN_USERNAME": "!stale-owner",
                "WEBUI_ADMIN_PASSWORD_HASH": "stale_hash",
                "WEBUI_ACCOUNTS": "stale_registry",
            }
        )
        response = self.client.post("/api/auth/setup", json={"action": "skip"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.env["WEBUI_AUTH_ENABLED"], "false")
        self.assertEqual(self.env["WEBUI_ADMIN_USERNAME"], "")
        self.assertEqual(self.env["WEBUI_ADMIN_PASSWORD_HASH"], "")
        self.assertEqual(self.env["WEBUI_ACCOUNTS"], "")

        with patch.object(
            modern_app.backend,
            "public_settings",
            return_value={"config": {}, "env": {}, "secrets": {}, "builtin_sources": []},
        ):
            settings = self.client.get("/api/settings")
        self.assertEqual(settings.status_code, 200)

    def test_trend_template_routes_require_the_same_session(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "template_admin",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        with patch.object(
            modern_app.backend,
            "list_trend_prompt_templates",
            return_value=[{"name": "模板", "text": "内容"}],
        ):
            listed = self.client.get("/api/trend/templates")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["items"][0]["name"], "模板")

        with patch.object(
            modern_app.backend,
            "save_trend_prompt_template",
            return_value=[{"name": "模板", "text": "内容"}],
        ) as save:
            saved = self.client.put(
                "/api/trend/templates", json={"name": "模板", "text": "内容"}
            )
        self.assertEqual(saved.status_code, 200)
        save.assert_called_once_with("模板", "内容")

        with patch.object(
            modern_app.backend,
            "delete_trend_prompt_template",
            return_value=[],
        ) as delete:
            deleted = self.client.post("/api/trend/templates/delete", json={"name": "模板"})
        self.assertEqual(deleted.status_code, 200)
        delete.assert_called_once_with("模板")

    def test_account_removal_requires_confirmation_and_password_change_logs_out(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/auth/setup",
                json={
                    "username": "owner_user",
                    "password": "secret6",
                    "password_confirmation": "secret6",
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/accounts/add",
                json={
                    "username": "other_user",
                    "password": "secret7",
                    "password_confirmation": "secret7",
                },
            ).status_code,
            200,
        )

        missing_confirmation = self.client.post(
            "/api/accounts/delete", json={"username": "other_user"}
        )
        self.assertEqual(missing_confirmation.status_code, 400)
        self.assertIn("确认", missing_confirmation.json()["detail"])
        self.assertEqual(
            self.client.post(
                "/api/accounts/delete",
                json={"username": "other_user", "confirmed": True},
            ).status_code,
            200,
        )

        changed = self.client.post(
            "/api/accounts/change-password",
            json={
                "current_password": "secret6",
                "new_password": "newsecret6",
                "password_confirmation": "newsecret6",
            },
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get("/api/settings").status_code, 401)



    def test_csrf_protection_and_default_security_headers(self) -> None:
        index_resp = self.client.get("/")
        self.assertEqual(index_resp.status_code, 200)
        self.assertEqual(index_resp.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(index_resp.headers.get("x-frame-options"), "DENY")
        self.assertEqual(index_resp.headers.get("referrer-policy"), "no-referrer")

        # Cross-origin Origin header must be rejected on state-changing routes
        bad_origin = self.client.post(
            "/api/auth/logout",
            headers={"Origin": "https://evil.example.test"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        # Cross-origin Referer without Origin must be rejected
        bad_referer = self.client.post(
            "/api/auth/logout",
            headers={"Referer": "https://evil.example.test/page"},
        )
        self.assertEqual(bad_referer.status_code, 403)

        # Sec-Fetch-Site: cross-site must be rejected even without Origin
        bad_fetch = self.client.post(
            "/api/auth/logout",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(bad_fetch.status_code, 403)

        # Same-origin Origin is allowed
        same_origin = self.client.post(
            "/api/auth/logout",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(same_origin.status_code, 204)

if __name__ == "__main__":  # pragma: no cover
    unittest.main()
