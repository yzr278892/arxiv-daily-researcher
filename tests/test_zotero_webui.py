"""Zotero configuration and active WebUI route contract."""

from __future__ import annotations

import unittest
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from modern_webui import app as modern_app
from modern_webui import backend
from utils.config_io import build_config_dict, flatten_config_dict, validate_config_document


class ZoteroConfigurationTests(unittest.TestCase):
    def test_config_round_trip_preserves_scope_and_rejects_unsafe_keys(self):
        config = build_config_dict(
            zotero_library_kind="group",
            zotero_library_id="12345",
            zotero_collection_keys=["AB12CD34", "ab12cd34", "EF56GH78"],
            proxy_zotero=True,
        )
        flat = flatten_config_dict(config)
        self.assertEqual(flat["zotero_library_kind"], "group")
        self.assertEqual(flat["zotero_library_id"], "12345")
        self.assertEqual(flat["zotero_collection_keys"], ["AB12CD34", "EF56GH78"])
        self.assertTrue(flat["proxy_zotero"])
        self.assertEqual(validate_config_document(config), config)
        with self.assertRaises(ValueError):
            build_config_dict(zotero_library_id="../../outside")
        for invalid_id in (0, False, " "):
            with self.subTest(invalid_id=invalid_id), self.assertRaises(ValueError):
                build_config_dict(zotero_library_id=invalid_id)
        with self.assertRaises(ValueError):
            build_config_dict(zotero_collection_keys=["AB12CD34"])
        with self.assertRaises(ValueError):
            build_config_dict(zotero_collection_keys="")
        with self.assertRaises(ValueError):
            validate_config_document({"zotero": {"library_kind": "user", "library_id": "123", "collection_keys": ["../BAD"]}})

    def test_public_settings_only_exposes_key_presence(self):
        with patch.object(backend, "flat_config", return_value={}), patch.object(
            backend, "read_env", return_value={"ZOTERO_API_KEY": "private-secret"}
        ), patch.object(backend, "persistence_info", return_value={"exists": False}), patch.object(
            backend.updater, "_get_local_version", return_value="4.7"
        ):
            result = backend.public_settings()
        self.assertTrue(result["secrets"]["ZOTERO_API_KEY"])
        self.assertNotIn("private-secret", str(result))


class ZoteroWebUITests(unittest.TestCase):
    def test_manual_refresh_reaches_metadata_client_and_connection_test_bypasses_cache(self):
        zotero = MagicMock()
        zotero.libraries.return_value = [{"kind": "user", "id": "123", "name": "My Library"}]
        zotero.collections.return_value = [{"key": "FOLDER01", "name": "Reading"}]
        with TestClient(modern_app.app) as client, patch.object(
            modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}
        ), patch.object(backend, "read_env", return_value={}), patch.object(
            backend, "flat_config", return_value={}
        ), patch.object(backend, "_zotero_client", return_value=(zotero, "digest")), patch.object(
            backend, "ZoteroClient", return_value=zotero
        ):
            self.assertEqual(client.get("/api/zotero/libraries").status_code, 200)
            zotero.libraries.assert_called_with(force_refresh=False)
            self.assertEqual(client.get("/api/zotero/libraries?refresh=true").status_code, 200)
            zotero.libraries.assert_called_with(force_refresh=True)
            self.assertEqual(client.get("/api/zotero/collections?kind=user&library_id=123").status_code, 200)
            zotero.collections.assert_called_with("user", "123", force_refresh=False)
            self.assertEqual(client.get("/api/zotero/collections?kind=user&library_id=123&refresh=true").status_code, 200)
            zotero.collections.assert_called_with("user", "123", force_refresh=True)
            self.assertTrue(backend.connection_test("zotero", {"api_key": "synthetic-only"})["ok"])
            zotero.libraries.assert_called_with(force_refresh=True)

    def test_retired_preference_endpoints_are_absent_and_current_routes_remain(self):
        registered = {
            (route.path, method)
            for route in modern_app.app.routes
            for method in getattr(route, "methods", set())
        }
        for route in (
            ("/api/zotero/status", "GET"),
            ("/api/zotero/preview", "POST"),
            ("/api/zotero/confirm", "POST"),
            ("/api/zotero/clear", "POST"),
        ):
            self.assertNotIn(route, registered)
        self.assertIn(("/api/zotero/sync/status", "GET"), registered)
        self.assertIn(("/api/zotero/keyword-library", "GET"), registered)
        self.assertIn(("/api/zotero/save-report-paper", "POST"), registered)

        with TestClient(modern_app.app) as client:
            with patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}):
                self.assertEqual(client.get("/api/zotero/status").status_code, 404)
                self.assertIn(client.post("/api/zotero/preview").status_code, {404, 405})
                self.assertIn(client.post("/api/zotero/confirm", json={"token": "x"}).status_code, {404, 405})
                self.assertIn(client.post("/api/zotero/clear").status_code, {404, 405})

        with TestClient(modern_app.app) as client:
            with patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}), patch.object(
                backend, "zotero_collections", return_value={"items": [], "selected": []}
            ), patch.object(
                backend, "zotero_libraries", return_value={"items": [{"kind": "user", "id": "123", "name": "My Library"}]}
            ), patch.object(backend, "zotero_sync_task_status", return_value={"state": "idle"}):
                self.assertEqual(client.get("/api/zotero/libraries").json()["items"][0]["id"], "123")
                self.assertEqual(client.get("/api/zotero/collections").json(), {"items": [], "selected": []})
                self.assertEqual(client.get("/api/zotero/collections?kind=group&library_id=7").status_code, 200)
                self.assertEqual(client.get("/api/zotero/sync/status").json(), {"state": "idle"})


if __name__ == "__main__":
    unittest.main()
