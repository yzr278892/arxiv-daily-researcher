"""MCP transport and credential lifecycle with synthetic users and tool data."""

from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from jsonschema import Draft202012Validator
import pytest
from starlette.testclient import TestClient

from modern_webui import app as webui, mcp_common, mcp_config, mcp_control, mcp_gateway
from modern_webui.auth import Account, hash_password, serialize_accounts
from modern_webui.mcp_common import decode_cursor, encode_cursor, MAX_RESULT_BYTES, McpError, spec
from modes import history_maintenance
from utils.config_io import build_config_dict, write_config_json
from utils import webui_trigger
from utils.daily_research_store import DailyResearchStore
from utils.history_maintenance import HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
from utils.run_lock import database_restore_activity_gate


PASSWORD = "fixture-password"


@pytest.fixture(scope="module")
def accounts():
    password_hash = hash_password(PASSWORD)
    return (
        Account("fixture_owner", password_hash, is_owner=True),
        Account("fixture_advanced", password_hash, role="advanced"),
        Account("fixture_user", password_hash, role="user"),
        Account("fixture_guest", "", role="guest"),
    )


@pytest.fixture
def mcp_environment(monkeypatch, tmp_path, accounts):
    environment = {"WEBUI_AUTH_ENABLED": "true", "WEBUI_ACCOUNTS": serialize_accounts(accounts)}
    monkeypatch.setattr(webui, "read_env", lambda: environment.copy())
    monkeypatch.setattr(webui.backend, "DEFAULT_CONFIG_PATH", tmp_path / "runtime" / "config.json")
    monkeypatch.setattr(mcp_config, "legacy_config_path", lambda: tmp_path / "legacy-config.json")
    monkeypatch.setattr(mcp_control, "CONTROL_PATH", tmp_path / "runtime" / ".mcp-control.sqlite")
    return environment


@pytest.fixture
def panel(monkeypatch, mcp_environment):
    calls = []

    def fixture_call(name, arguments, actor):
        if name == "change_fixture":
            actor = actor["recheck"]()
        calls.append(name)
        return {"title": arguments.get("title", "Synthetic report"), "role": actor["role"]}

    definitions = [
        spec("read_fixture", "Read fixture", "Read synthetic metadata.", "reports:read"),
        spec("change_fixture", "Change fixture", "Change synthetic metadata.", "data:write",
             {"title": {"type": "string"}}, ["title"], write=True),
    ]
    registry = {
        item["name"]: (item, fixture_call, Draft202012Validator(item["input_schema"]))
        for item in definitions
    }
    monkeypatch.setattr(mcp_gateway, "_registry", lambda: registry)
    monkeypatch.setattr(mcp_gateway, "_TOOL_TEXT", {
        "read_fixture": {"zh": ("读取样例", "读取样例元数据。"), "en": ("Read sample", "Read sample metadata.")},
        "change_fixture": {"zh": ("修改样例", "修改样例元数据。"), "en": ("Edit sample", "Edit sample metadata.")},
    })
    with TestClient(webui.app, client=("127.0.0.1", 50000)) as client:
        yield client, calls, mcp_environment


def login(client, username="fixture_owner", password=PASSWORD):
    payload = {"username": username}
    if password is not None:
        payload["password"] = password
    result = client.post("/api/auth/login", json=payload)
    assert result.status_code == 200, result.text


def issue(client, scope):
    result = client.post("/api/mcp/tokens", json={"label": "Synthetic client", "scopes": [scope]})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "private, no-store"
    return result.json()


def rpc(client, method, *, token="", version="2025-11-25", params=None, origin=None):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": version}
    if token:
        headers["Authorization"] = "Bearer " + token
    if origin is not None:
        headers["Origin"] = origin
    arguments = dict(params or {})
    if version == "2026-07-28":
        headers["Mcp-Method"] = method
        if method == "tools/call":
            headers["Mcp-Name"] = arguments["name"]
        arguments["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "fixture-agent", "version": "1"},
        }
    return client.post("/mcp", headers=headers,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": arguments})


def test_mcp_is_disabled_by_default_and_owner_requires_a_session(panel):
    client, _, _ = panel
    assert rpc(client, "tools/list").status_code == 404
    assert not mcp_control.CONTROL_PATH.exists()
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 401
    login(client)
    status = client.get("/api/mcp/status?lang=en").json()
    assert status["owner"] and status["endpoint"] == "/mcp" and len(status["tools"]) == 2
    assert not status["enabled"] and status["scopes"][0]["label"] == "Read settings"
    assert status["tools"][0]["title"] == "Read sample"
    assert client.get("/api/mcp/status?lang=zh").json()["tools"][0]["title"] == "读取样例"
    assert client.post("/api/mcp/settings", json={"enabled": 1}).status_code == 400
    assert client.post("/api/mcp/settings", json={"enabled": True},
                       headers={"Origin": "https://elsewhere.example.org"}).status_code == 403


@pytest.mark.parametrize("actor, expected", [("anonymous", 401), ("guest", 403), ("auth-disabled", 403)])
def test_mcp_management_requires_an_eligible_signed_in_account(panel, actor, expected):
    client, _, environment = panel
    if actor == "guest":
        login(client, "fixture_guest", password=None)
    elif actor == "auth-disabled":
        login(client)
        environment["WEBUI_AUTH_ENABLED"] = "false"

    assert client.get("/api/mcp/status").status_code == expected
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == expected
    assert client.post("/api/mcp/tokens", json={
        "label": "Synthetic client", "scopes": ["reports:read"],
    }).status_code == expected
    assert client.delete("/api/mcp/tokens/" + "0" * 24).status_code == expected
    assert not mcp_control.CONTROL_PATH.exists()


def test_signed_in_roles_manage_separate_tokens_and_only_owner_toggles_service(panel, monkeypatch):
    owner, _, _ = panel
    monkeypatch.setattr(mcp_control, "_MAX_TOKENS", 1)
    with ExitStack() as stack:
        clients = {"owner": owner}
        for role in ("advanced", "user"):
            clients[role] = stack.enter_context(TestClient(webui.app, client=("127.0.0.1", 50000)))
        for role, client in clients.items():
            login(client, "fixture_" + role)

        assert owner.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        for role in ("advanced", "user"):
            assert clients[role].post("/api/mcp/settings", json={"enabled": False}).status_code == 403
        tokens = {role: issue(client, "reports:read") for role, client in clients.items()}
        assert owner.post("/api/mcp/tokens", json={"label": "Second token", "scopes": ["reports:read"]}).status_code == 400

        for role, client in clients.items():
            response = client.get("/api/mcp/status?lang=en")
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "private, no-store"
            status = response.json()
            assert status["enabled"] and status["owner"] is (role == "owner")
            scopes = {scope["id"] for scope in status["scopes"]}
            assert {"config:write", "papers:preference", "papers:rescore"} <= scopes
            assert ("data:write" in scopes) is (role != "user")
            expected = ["read_fixture"] if role == "user" else ["read_fixture", "change_fixture"]
            assert [tool["name"] for tool in status["tools"]] == expected
            assert [token["id"] for token in status["tokens"]] == [tokens[role]["id"]]
            assert all(token["token"] not in response.text for token in tokens.values())

        for role, other in (("owner", "advanced"), ("advanced", "user"), ("user", "owner")):
            clients[role].delete("/api/mcp/tokens/" + tokens[other]["id"])

        for role, token in tokens.items():
            # The bearer supplies the role even when the browser has an owner session.
            response = rpc(owner, "tools/call", token=token["token"], params={"name": "read_fixture"})
            assert response.status_code == 200, response.text
            assert response.json()["result"]["structuredContent"]["data"]["role"] == role
            response = rpc(owner, "tools/call", token=token["token"], params={
                "name": "change_fixture", "arguments": {"title": "Synthetic edit"},
            })
            assert response.json()["result"]["structuredContent"]["error"]["code"] == "INSUFFICIENT_SCOPE"
            assert clients[role].delete("/api/mcp/tokens/" + token["id"]).status_code == 200
            assert clients[role].get("/api/mcp/status").json()["tokens"] == []
            assert rpc(owner, "tools/list", token=token["token"]).status_code == 401


@pytest.mark.parametrize("change", ["role", "password", "remove"])
def test_bearer_is_invalid_when_issuing_account_changes(panel, accounts, change):
    client, _, environment = panel
    login(client)
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
    owner_token = issue(client, "reports:read")["token"]
    login(client, "fixture_advanced")
    token = issue(client, "reports:read")["token"]
    assert rpc(client, "tools/list", token=token).status_code == 200

    advanced = next(account for account in accounts if account.username == "fixture_advanced")
    current = tuple(account for account in accounts if account != advanced)
    password = PASSWORD
    if change == "role":
        current += (replace(advanced, role="user"),)
    elif change == "password":
        password = "fixture-new-password"
        current += (replace(advanced, password_hash=hash_password(password)),)
    environment["WEBUI_ACCOUNTS"] = serialize_accounts(current)

    assert rpc(client, "tools/list", token=token).status_code == 401
    assert rpc(client, "tools/list", token=owner_token).status_code == 200
    if change != "remove":
        login(client, advanced.username, password=password)
        assert client.get("/api/mcp/status").json()["tokens"] == []
        assert rpc(client, "tools/list", token=issue(client, "reports:read")["token"]).status_code == 200


def test_regular_user_can_edit_business_settings_without_access_to_llm_workspace_writes(mcp_environment):
    write_config_json(build_config_dict(log_keep_days=30), path=webui.backend.DEFAULT_CONFIG_PATH)
    with TestClient(webui.app, client=("127.0.0.1", 50000)) as client:
        login(client)
        assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        login(client, "fixture_user")
        token = issue(client, "config:write")["token"]

        def call(name, arguments):
            response = rpc(client, "tools/call", token=token, params={"name": name, "arguments": arguments})
            assert response.status_code == 200
            return response.json()["result"]["structuredContent"]

        path = "logging.keep_days"
        protected = "llm_workspace.roles"
        schema = call("get_config_schema", {"paths": [path, protected]})["data"]
        assert {field["path"]: field["editable"] for field in schema["fields"]} == {path: True, protected: False}
        before = call("get_config", {"paths": [path]})["data"]
        changes = {"expected_revision": before["revision"], "changes": [{"path": path, "value": 45}]}
        assert call("preview_config_changes", changes)["ok"]
        assert call("apply_config_changes", {**changes, "request_id": str(uuid4())})["ok"]
        after = call("get_config", {"paths": [path]})["data"]
        assert after["settings"] == [{"path": path, "value": 45}]
        rejected = call("apply_config_changes", {
            "expected_revision": after["revision"], "request_id": str(uuid4()),
            "changes": [{"path": protected, "value": {}}],
        })
        assert rejected["error"]["code"] == "FORBIDDEN"


def test_large_config_and_preview_are_revision_bound_and_readable_over_mcp(mcp_environment, monkeypatch):
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-config-page-key")
    path = "keywords.primary_keywords.entries"
    before = [{"keyword": f"旧{i}研究🔬" + "材料" * 245, "weight": 0.5} for i in range(100)]
    after = [{"keyword": f"新{i}结果🔬" + "物理" * 245, "weight": 0.25} for i in range(100)]
    write_config_json(build_config_dict(primary_keyword_entries=before), path=webui.backend.DEFAULT_CONFIG_PATH)

    with TestClient(webui.app, client=("127.0.0.1", 50000)) as client:
        login(client)
        assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        login(client, "fixture_user")
        token = issue(client, "config:write")["token"]
        other_token = issue(client, "config:write")["token"]

        def call(name, arguments, bearer=token):
            response = rpc(client, "tools/call", token=bearer, params={"name": name, "arguments": arguments})
            assert response.status_code == 200
            result = response.json()["result"]
            assert len(result["content"][0]["text"].encode("utf-8")) <= MAX_RESULT_BYTES
            return result["structuredContent"]

        def read_document(name, arguments):
            pages = []
            cursor = None
            first = None
            while True:
                response = call(name, {**arguments, **({"cursor": cursor} if cursor else {})})
                assert response["ok"], response
                page = response["data"]
                assert page["paged"] and page["content_type"] == "application/json"
                first = first or page
                assert page["revision"] == first["revision"]
                assert page["offset"] == sum(map(len, pages))
                pages.append(page["text"])
                cursor = page["next_cursor"]
                if cursor is None:
                    document = "".join(pages)
                    assert len(document) == first["total_chars"]
                    return json.loads(document), first["next_cursor"]

        read = {"paths": [path]}
        document, read_cursor = read_document("get_config", read)
        assert document["settings"] == [{"path": path, "value": before}]
        assert read_cursor
        preview = {"expected_revision": document["revision"], "changes": [{"path": path, "value": after}]}
        document, preview_cursor = read_document("preview_config_changes", preview)
        assert document["base_revision"] == preview["expected_revision"]
        assert document["diff"] == [{"path": path, "before": before, "after": after, "effect": "next_run"}]
        assert document["warnings"] == []
        assert preview_cursor

        assert call("get_config", {**read, "cursor": read_cursor}, other_token)["error"]["code"] == "STALE_CURSOR"
        changed = call("get_config", {**read, "max_chars": 100, "cursor": read_cursor})
        assert changed["error"]["code"] == "STALE_CURSOR"
        small_request = {"paths": ["logging.keep_days"]}
        small = call("get_config", small_request)["data"]
        assert set(small) == {"revision", "settings"}
        assert read_document("get_config", {**small_request, "max_chars": 16_000}) == (small, None)
        saved = call("apply_config_changes", {**preview, "request_id": str(uuid4())})
        assert saved["ok"]
        assert saved["data"]["revision"] != preview["expected_revision"]
        assert call("get_config", {**read, "cursor": read_cursor})["error"]["code"] == "STALE_CURSOR"
        stale = call("preview_config_changes", {**preview, "cursor": preview_cursor})
        assert stale["error"]["code"] == "STALE_CURSOR"
        assert call("preview_config_changes", preview)["error"]["code"] == "REVISION_CONFLICT"


def test_keyword_tracker_config_is_discoverable_under_run(mcp_environment):
    write_config_json(build_config_dict(keyword_trend_default_days=45), path=webui.backend.DEFAULT_CONFIG_PATH)
    actor = {"role": "user", "scopes": ["config:read"]}
    category = "keyword_tracker"
    path = "keyword_tracker.trend_view.default_days"

    schema = mcp_config.call("get_config_schema", {"category": category}, actor)
    assert schema["categories"] == [{"id": category, "navigation": "run", "label": "关键词趋势追踪"}]
    assert {field["category"] for field in schema["fields"]} == {category}
    assert len(schema["fields"]) == 9
    advanced = mcp_config.call("get_config_schema", {"category": "advanced"}, actor)
    assert {field["path"] for field in schema["fields"]}.isdisjoint(field["path"] for field in advanced["fields"])

    old = {"category": "advanced", "paths": [path]}
    current = {"category": category, "paths": [path]}
    assert mcp_config.call("get_config_schema", old, actor) == mcp_config.call("get_config_schema", current, actor)
    value = mcp_config.call("get_config", current, actor)
    assert value["settings"] == [{"path": path, "value": 45}]
    assert mcp_config.call("get_config", old, actor) == value


def test_regular_user_can_only_grant_permitted_scopes_and_legacy_tokens_keep_favorites(mcp_environment):
    with TestClient(webui.app, client=("127.0.0.1", 50000)) as client:
        login(client)
        assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        login(client, "fixture_user")
        rejected = client.post("/api/mcp/tokens", json={
            "label": "Synthetic metadata token", "scopes": ["data:write"],
        })
        assert rejected.status_code == 403
        assert rejected.json()["detail"] == "当前账户无权授予所选 MCP 权限。"
        status = client.get("/api/mcp/status").json()
        assert not status["tokens"]
        assert "update_paper" not in {tool["name"] for tool in status["tools"]}
        assert "set_paper_preference" in {tool["name"] for tool in status["tools"]}
        token = issue(client, "papers:preference")
        favorites_scopes = ["papers:preference", "papers:read"]
        assert client.get("/api/mcp/status").json()["tokens"][0]["scopes"] == favorites_scopes

        # Use a row from before the split between shared metadata and favorites.
        with mcp_control._connect() as connection:
            connection.execute("UPDATE tokens SET scopes = ? WHERE id = ?", (
                json.dumps(["data:write", "papers:read"]), token["id"],
            ))
        assert client.get("/api/mcp/status").json()["tokens"][0]["scopes"] == favorites_scopes
        listed = rpc(client, "tools/list", token=token["token"]).json()["result"]["tools"]
        assert {tool["name"] for tool in listed} == {
            "search_papers", "get_paper", "list_datasets", "query_dataset", "set_paper_preference",
        }
        result = rpc(client, "tools/call", token=token["token"], params={"name": "update_paper"}).json()["result"]
        assert result["structuredContent"]["error"]["code"] == "INSUFFICIENT_SCOPE"


def test_webui_tool_catalog_translates_every_registered_tool(accounts):
    scopes = mcp_control.account_scopes(accounts[0])
    zh = mcp_gateway.tool_catalog("zh", scopes)
    en = mcp_gateway.tool_catalog("en", scopes)
    assert len(zh) == len(en) == len(mcp_gateway._registry())
    assert zh == mcp_gateway.tool_catalog("unsupported", scopes)
    for chinese, english in zip(zh, en, strict=True):
        for key in ("name", "scope", "group", "write"):
            assert chinese[key] == english[key]
        for key in ("title", "description"):
            assert any("\u4e00" <= character <= "\u9fff" for character in chinese[key])
            assert english[key].isascii()


def test_permanent_tokens_survive_expiry_cleanup_and_can_be_revoked(panel, monkeypatch):
    client, _, _ = panel
    login(client)
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
    body = {"label": "Fixture token", "scopes": ["reports:read"]}
    now = 1_800_000_000
    monkeypatch.setattr(mcp_control, "time", SimpleNamespace(time=lambda: now))

    for invalid in (0, -1, 366, True, "permanent"):
        assert client.post("/api/mcp/tokens", json={**body, "expires_in_days": invalid}).status_code == 400
    timed = client.post("/api/mcp/tokens", json={**body, "expires_in_days": 1}).json()
    permanent = client.post("/api/mcp/tokens", json={**body, "expires_in_days": None}).json()
    assert rpc(client, "tools/list", token=timed["token"]).status_code == 200

    tokens = {item["id"]: item for item in client.get("/api/mcp/status").json()["tokens"]}
    assert tokens[timed["id"]]["expires_at"] is not None
    assert tokens[permanent["id"]]["expires_at"] is None
    assert permanent["token"] not in client.get("/api/mcp/status").text

    now += 400 * 86400
    assert rpc(client, "tools/list", token=timed["token"]).status_code == 401
    assert client.post("/api/mcp/tokens", json=body).status_code == 200
    remaining = {item["id"] for item in client.get("/api/mcp/status").json()["tokens"]}
    assert permanent["id"] in remaining and timed["id"] not in remaining
    assert rpc(client, "tools/list", token=permanent["token"]).status_code == 200
    assert client.delete("/api/mcp/tokens/" + permanent["id"]).status_code == 200
    assert rpc(client, "tools/list", token=permanent["token"]).status_code == 401


def test_bearer_authorizes_current_and_legacy_clients_and_filters_tools(panel):
    client, calls, _ = panel
    login(client)
    token = issue(client, "reports:read")["token"]
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
    assert rpc(client, "tools/list").headers["www-authenticate"].startswith("Bearer ")
    assert rpc(client, "tools/list", token=token, origin="http://testserver").status_code == 403
    assert token not in client.get("/api/mcp/status").text
    assert token.encode() not in mcp_control.CONTROL_PATH.read_bytes()
    assert mcp_control.CONTROL_PATH.stat().st_mode & 0o777 == 0o600

    handshake = rpc(client, "initialize", token=token, params={
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "fixture-agent", "version": "1"},
    })
    assert handshake.json()["result"]["protocolVersion"] == "2025-11-25"
    discover = rpc(client, "server/discover", token=token, version="2026-07-28")
    assert discover.status_code == 200, discover.text
    assert "2026-07-28" in discover.json()["result"]["supportedVersions"]
    for version in ("2025-11-25", "2026-07-28"):
        listed = rpc(client, "tools/list", token=token, version=version).json()["result"]
        assert [item["name"] for item in listed["tools"]] == ["read_fixture"]
        result = rpc(client, "tools/call", token=token, version=version,
                     params={"name": "read_fixture"}).json()["result"]
        assert result["structuredContent"] == json.loads(result["content"][0]["text"])
        assert result["structuredContent"]["data"]["title"] == "Synthetic report"
        denied = rpc(client, "tools/call", token=token, version=version, params={
            "name": "change_fixture", "arguments": {"title": "synthetic edit"},
        }).json()["result"]
        assert denied["isError"] and denied["structuredContent"]["error"]["code"] == "INSUFFICIENT_SCOPE"
    assert calls == ["read_fixture", "read_fixture"]
    assert client.get("/api/mcp/status").json()["tokens"][0]["last_used_at"]


def test_scoped_mutation_validation_and_revocation(panel):
    client, calls, environment = panel
    login(client)
    token = issue(client, "data:write")
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
    assert set(client.get("/api/mcp/status").json()["tokens"][0]["scopes"]) == {
        "data:write", "papers:read", "papers:preference",
    }
    base = {"name": "change_fixture"}
    wrong = rpc(client, "tools/call", token=token["token"], params={**base, "arguments": {"title": 123}})
    assert wrong.json()["result"]["structuredContent"]["error"]["code"] == "INVALID_ARGUMENT"
    right = rpc(client, "tools/call", token=token["token"], params={**base, "arguments": {"title": "new fixture"}})
    assert right.json()["result"]["structuredContent"]["ok"] and calls == ["change_fixture"]
    assert client.delete("/api/mcp/tokens/" + token["id"]).status_code == 200
    assert rpc(client, "tools/list", token=token["token"]).status_code == 401

    again = issue(client, "reports:read")
    environment["WEBUI_AUTH_ENABLED"] = "false"
    assert rpc(client, "tools/list", token=again["token"]).status_code == 401
    assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 403


@pytest.fixture
def task_panel(monkeypatch, mcp_environment, tmp_path):
    data_dir = tmp_path / "data"
    locks = []
    flat = {
        "zotero_keywords_enabled": True,
        "zotero_library_kind": "user",
        "zotero_library_id": "12345",
        "zotero_collection_keys": ["DEMO1234"],
    }
    monkeypatch.setattr(webui.backend, "DEFAULT_DATA_DIR", data_dir)
    monkeypatch.setattr(webui.backend, "configured_data_dir", lambda *_: data_dir)
    monkeypatch.setattr(webui.backend, "flat_config", flat.copy)
    monkeypatch.setattr(webui.backend, "read_env", lambda: {"ZOTERO_API_KEY": "synthetic-zotero-key"})
    monkeypatch.setattr(webui.backend, "active_locks", lambda *_: locks)
    with TestClient(webui.app, client=("127.0.0.1", 50000)) as client:
        login(client)
        assert client.post("/api/mcp/settings", json={"enabled": True}).status_code == 200
        yield client, data_dir, locks, flat


def call_task(client, token, name, **args):
    response = rpc(client, "tools/call", token=token, params={"name": name, "arguments": args})
    assert response.status_code == 200, response.text
    return response.json()["result"]["structuredContent"]


def test_task_scopes_follow_webui_roles_and_limit_older_tokens(task_panel):
    client, data_dir, _, _ = task_panel
    task_tools = {
        "run_daily_research", "run_past_daily", "resume_past_daily", "run_trend_research",
        "run_history_maintenance", "run_zotero_keyword_sync", "list_tasks", "get_task_status",
        "retry_history_task", "stop_task",
    }
    for username in ("fixture_owner", "fixture_advanced", "fixture_user"):
        login(client, username)
        token = issue(client, "tasks:run")
        panel = client.get("/api/mcp/status").json()
        assert {tool["name"] for tool in panel["tools"] if tool["group"] == "tasks"} == task_tools
        assert next(row["scopes"] for row in panel["tokens"] if row["id"] == token["id"]) == [
            "tasks:read", "tasks:run",
        ]
        tools = rpc(client, "tools/list", token=token["token"]).json()["result"]["tools"]
        assert {tool["name"] for tool in tools} == task_tools
        daily = next(tool for tool in tools if tool["name"] == "run_daily_research")
        assert daily["annotations"]["openWorldHint"]

    status_token = issue(client, "tasks:read")["token"]
    tools = rpc(client, "tools/list", token=status_token).json()["result"]["tools"]
    assert {tool["name"] for tool in tools} == {"list_tasks", "get_task_status"}
    assert call_task(client, status_token, "run_daily_research")["error"]["code"] == "INSUFFICIENT_SCOPE"
    old_token = issue(client, "config:write")["token"]
    assert call_task(client, old_token, "list_tasks")["error"]["code"] == "INSUFFICIENT_SCOPE"

    login(client, "fixture_guest", password=None)
    assert client.get("/api/mcp/status").status_code == 403
    assert client.post("/api/mcp/tokens", json={"label": "Task client", "scopes": ["tasks:run"]}).status_code == 403
    assert client.post("/api/tasks/daily_research", json={"args": {}}).status_code == 403
    assert not list(webui_trigger.trigger_directory(data_dir).glob("*.json"))


def test_mcp_submits_all_webui_jobs_and_reads_a_real_worker_receipt(task_panel, tmp_path):
    client, data_dir, _, _ = task_panel
    login(client, "fixture_user")
    token = issue(client, "tasks:run")["token"]
    dates = {"date_from": "2025-01-01", "date_to": "2025-01-02"}
    trend = {**dates, "keywords": ["surface code", "spin/orbit coupling"],
             "categories": ["quant-ph"], "max_results": 5, "analysis_prompt": "---\nDescribe the results."}
    history = {
        "steps": list(webui.backend.HISTORY_MAINTENANCE_STEPS), "import_scope": "all", "max_papers_per_step": 5,
        "run_mode": "time_window", "time_window_start": "23:30", "time_window_end": "02:00",
        "target_version": "v2",
    }
    requests = [
        ("run_daily_research", {}, "daily_research", {}),
        ("run_past_daily", dates, "backfill_run", dates),
        ("resume_past_daily", {}, "backfill_run", {"resume_pending": True}),
        ("run_trend_research", trend, "trend_research", {**trend, "sort_order": "ascending"}),
        ("run_history_maintenance", history, "history_maintenance", history),
        ("run_zotero_keyword_sync", {}, "zotero_keyword_sync", {}),
    ]
    queue = webui_trigger.trigger_directory(data_dir)
    ids = {}
    for name, args, mode, normalized in requests:
        result = call_task(client, token, name, **args)
        assert result["ok"], result
        request_id = result["data"]["request_id"]
        ids[name] = request_id
        (path,) = queue.glob(f"*_{request_id}.json")
        payload = webui_trigger.read_trigger_payload(path)
        assert payload["mode"] == result["data"]["mode"] == mode
        assert payload["args"] == normalized
        status = call_task(client, token, "get_task_status", request_id=request_id)["data"]
        assert status["state"] == "queued"
        assert "args" not in status and "command" not in status

    zotero = client.post("/api/tasks/zotero_keyword_sync", json={"args": {}}).json()
    assert zotero["already_active"] and zotero["request_id"] == ids["run_zotero_keyword_sync"]
    assert len(list(queue.glob("*.json"))) == len(requests)
    past = call_task(client, token, "list_tasks", kind="past", limit=1)["data"]["items"]
    assert [row["request_id"] for row in past] == [ids["resume_past_daily"]]

    worker = tmp_path / "worker"
    worker.mkdir()
    (worker / "main.py").write_text(
        "import sys\n"
        "assert sys.argv[1:3] == ['--mode', 'trend_research']\n"
        "assert '--analysis-prompt=---\\nDescribe the results.' in sys.argv\n",
        encoding="utf-8",
    )
    trend_id = ids["run_trend_research"]
    (queued,) = queue.glob(f"*_{trend_id}.json")
    claim = queued.rename(queued.with_suffix(".running"))
    assert webui_trigger.execute_trigger_request(claim, project_root=worker) == 0
    finished = call_task(client, token, "get_task_status", request_id=trend_id)["data"]
    assert finished["state"] == "succeeded"
    assert finished["started_at"] and finished["updated_at"]
    assert not claim.exists()


def test_mcp_tasks_reject_invalid_requests_before_writing_to_the_queue(task_panel):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    checks = [
        ("run_daily_research", {"mode": "daily_research"}, "INVALID_ARGUMENT"),
        ("run_daily_research", {"idempotency_key": "x" * 32}, "INVALID_ARGUMENT"),
        ("run_past_daily", {"date_from": "2025-01-01", "date_to": "2999-01-01"}, "TASK_REJECTED"),
        ("run_history_maintenance", {"steps": ["legacy_supplement"]}, "TASK_REJECTED"),
        ("run_trend_research", {
            "keywords": ["量" * 500] * 32, "date_from": "2025-01-01", "date_to": "2025-01-02", "max_results": 1,
        }, "TASK_REJECTED"),
    ]
    for name, args, code in checks:
        assert call_task(client, token, name, **args)["error"]["code"] == code
    unknown_id = call_task(client, token, "get_task_status", request_id=str(uuid4()))
    assert unknown_id["error"]["code"] == "TASK_NOT_FOUND"
    assert not list(webui_trigger.trigger_directory(data_dir).glob("*.json"))


def test_mcp_task_idempotency_is_scoped_and_survives_worker_completion(task_panel, tmp_path):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    key = str(uuid4())
    dates = {"date_from": "2025-01-01", "date_to": "2025-01-02"}
    queue = webui_trigger.trigger_directory(data_dir)

    def submit():
        return call_task(client, token, "run_past_daily", **dates, idempotency_key=key)["data"]

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = (future.result() for future in [executor.submit(submit), executor.submit(submit)])
    request_id = first["request_id"]
    assert second["request_id"] == request_id
    assert {first["created"], second["created"]} == {False, True}
    (pending,) = queue.glob("*.json")
    assert key not in pending.read_text()
    assert webui_trigger.read_trigger_payload(pending)["args"] == dates

    worker = tmp_path / "worker"
    worker.mkdir()
    (worker / "main.py").write_text("", encoding="utf-8")
    claim = pending.rename(pending.with_suffix(".running"))
    assert webui_trigger.execute_trigger_request(claim, project_root=worker) == 0
    assert submit() == {**first, "created": False}
    conflict = call_task(client, token, "run_past_daily", **{**dates, "date_to": "2025-01-03"}, idempotency_key=key)
    assert conflict["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert not list(queue.glob("*.json"))
    restricted = issue(client, "tasks:read")["token"]
    assert call_task(client, restricted, "run_past_daily", **dates, idempotency_key=key)["error"]["code"] == (
        "INSUFFICIENT_SCOPE"
    )

    resume = call_task(client, token, "resume_past_daily", idempotency_key=key)["data"]
    assert resume["created"] and resume["request_id"] != request_id
    login(client, "fixture_user")
    other = issue(client, "tasks:run")["token"]
    separate = call_task(client, other, "run_past_daily", **dates, idempotency_key=key)["data"]
    assert separate["created"] and separate["request_id"] != request_id
    unkeyed = [call_task(client, token, "run_daily_research")["data"]["request_id"] for _ in range(2)]
    assert unkeyed[0] != unkeyed[1]


def test_mcp_zotero_key_recovers_coalesced_sync_after_settings_change(task_panel, monkeypatch):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    key = str(uuid4())
    first = client.post("/api/tasks/zotero_keyword_sync", json={"args": {}}).json()
    result = call_task(client, token, "run_zotero_keyword_sync", idempotency_key=key)["data"]
    assert result["request_id"] == first["request_id"]
    assert result["created"] is False
    queue = webui_trigger.trigger_directory(data_dir)
    (pending,) = queue.glob("*.json")
    payload = webui_trigger.read_trigger_payload(pending)
    webui_trigger._write_status(data_dir, payload, "succeeded")
    pending.unlink()
    monkeypatch.setattr(webui.backend, "read_env", lambda: {})
    assert call_task(client, token, "run_zotero_keyword_sync", idempotency_key=key)["data"] == result
    assert not list(queue.glob("*.json"))


def test_webui_and_mcp_share_one_history_retry_and_follow_the_latest_attempt(task_panel):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    root = webui_trigger.build_trigger_payload("history_maintenance", steps=["history_url_repair"])
    root_id = root["request_id"]
    webui_trigger._write_status(data_dir, root, "partial")

    def mcp_retry(request_id):
        return call_task(client, token, "retry_history_task", request_id=request_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        mcp_result = executor.submit(mcp_retry, root_id)
        web_result = executor.submit(client.post, f"/api/history/{root_id}/retry")
        first, second = mcp_result.result()["data"], web_result.result().json()
    assert first["request_id"] == second["request_id"]
    assert {first["created"], second["created"]} == {False, True}
    attempt_id = first["request_id"]
    queue = webui_trigger.trigger_directory(data_dir)
    (pending,) = queue.glob("*.json")
    attempt = webui_trigger.read_trigger_payload(pending)
    assert attempt["retry_of"] == root_id
    webui_trigger._write_status(data_dir, attempt, "failed")
    pending.unlink()
    assert attempt_id in mcp_retry(root_id)["error"]["message"]
    assert not call_task(client, token, "get_task_status", request_id=root_id)["data"]["retryable"]

    latest = mcp_retry(attempt_id)["data"]
    assert latest["created"] and latest["retry_of"] == attempt_id
    (pending,) = queue.glob("*.json")
    webui_trigger._write_status(data_dir, webui_trigger.read_trigger_payload(pending), "succeeded")
    pending.unlink()
    assert mcp_retry(root_id)["data"] == {**latest, "created": False}
    assert not list(queue.glob("*.json"))


def test_mcp_retries_history_and_targets_a_single_running_request(task_panel):
    client, data_dir, locks, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    previous = webui_trigger.build_trigger_payload("history_maintenance", steps=["history_url_repair"])
    previous_id = previous["request_id"]
    webui_trigger._write_status(data_dir, previous, "partial", error_summary="Sample failed step")
    status = call_task(client, token, "get_task_status", request_id=previous_id)["data"]
    assert status["retryable"] and status["issue"] == "Sample failed step"
    retry = call_task(client, token, "retry_history_task", request_id=previous_id)["data"]
    (queued,) = webui_trigger.trigger_directory(data_dir).glob(f"*_{retry['request_id']}.json")
    payload = webui_trigger.read_trigger_payload(queued)
    assert retry["retry_of"] == payload["retry_of"] == previous_id
    assert payload["args"] == previous["args"]

    ids = {}
    for pid in (12301, 12302):
        path = webui_trigger.enqueue_trigger(data_dir, "trend_research", keywords=["surface code"], max_results=5)
        claim = path.rename(path.with_suffix(".running"))
        content = webui_trigger.read_trigger_payload(claim)
        ids[pid] = content["request_id"]
        locks.append({"name": f"trend_research_{pid}.lock", "pid": pid})
        webui_trigger._write_status(
            data_dir, content, "running", worker_pid=pid,
            started_at="2026-08-29T00:00:03+00:00", command=["fixture"],
        )
    stopped = call_task(client, token, "stop_task", request_id=ids[12301])["data"]
    assert stopped == {"request_id": ids[12301], "stop_requested": True}
    (stop_path,) = webui_trigger.stop_request_directory(data_dir).glob("*.json")
    assert stop_path.name == f"stop_{ids[12301]}.json"
    assert json.loads(stop_path.read_text(encoding="utf-8"))["pid"] == 12301
    assert call_task(client, token, "stop_task", request_id=retry["request_id"])["error"]["code"] == "TASK_REJECTED"


def test_history_retry_uses_sqlite_after_both_receipts_rotate(task_panel, monkeypatch):
    client, data_dir, _, _ = task_panel
    monkeypatch.setattr(webui.backend, "_HISTORY_STATUS_CACHE_TTL_SECONDS", 0)
    monkeypatch.setattr(history_maintenance.settings, "ENABLE_NOTIFICATIONS", False)
    token = issue(client, "tasks:run")["token"]
    store = webui.backend.open_store(create=True)
    request = webui_trigger.build_trigger_payload(
        "history_maintenance", steps=["history_url_repair", "history_html_template_convert"], target_version="v2",
    )
    request_id = request["request_id"]
    attempted = []

    def run_step(key, args, _store):
        attempted.append(key)
        assert args["target_version"] == "v2"
        if key == "history_html_template_convert" and attempted.count(key) == 1:
            return 1, {"error": "Sample conversion failure"}
        return 0, {}

    def rotate_receipt(path):
        expired = time.time() - (webui_trigger.TRIGGER_STATUS_RETENTION_DAYS + 1) * 86400
        os.utime(path, (expired, expired))
        assert path.name in webui_trigger.rotate_trigger_statuses(data_dir)

    monkeypatch.setattr(history_maintenance, "_run_step", run_step)
    assert history_maintenance._execute_task(store, request) == HISTORY_MAINTENANCE_PARTIAL_EXIT_CODE
    rotate_receipt(webui_trigger._write_status(data_dir, request, "partial"))
    original, = client.get("/api/history").json()["tasks"]
    assert original["request_id"] == request_id and original["state"] == "partial"
    assert original["retryable"] and original["started_at"] <= original["completed_at"]
    assert [step["state"] for step in original["steps"]] == ["succeeded", "failed"]
    status = call_task(client, token, "get_task_status", request_id=request_id)["data"]
    assert status["state"] == "partial" and status["progress"]["steps_completed"] == 1

    queue = webui_trigger.trigger_directory(data_dir)
    with database_restore_activity_gate(exclusive=True, data_dir=data_dir):
        busy_response = client.post(f"/api/history/{request_id}/retry")
        assert busy_response.status_code >= 400
        assert not list(queue.glob("*.json"))
    retry_response = client.post(f"/api/history/{request_id}/retry")
    assert retry_response.status_code == 200
    retry_id = retry_response.json()["request_id"]
    retry, = client.get("/api/history").json()["tasks"]
    assert retry["request_id"] == retry_id and retry["retry_of"] == request_id
    assert [step["state"] for step in retry["steps"]] == ["succeeded", "pending"]
    pending, = queue.glob("*.json")
    retry_payload = webui_trigger.read_trigger_payload(pending)
    assert retry_payload["args"] == request["args"]
    assert history_maintenance._execute_task(store, retry_payload) == 0
    pending.unlink()
    assert attempted == ["history_url_repair", "history_html_template_convert", "history_html_template_convert"]
    progress = store.history_maintenance_progress([retry_id])[retry_id]
    assert progress["retry_of"] == request_id and progress["completed_at"]
    # A pre-upgrade Worker saved the steps but left the retry link and finish
    # time in its receipt. Startup preserves that metadata before rotation.
    for key in ("created_at", "retry_of", "completed_at"):
        del progress[key]
    store.save_history_maintenance_progress(retry_id, progress)
    receipt = webui_trigger._write_status(data_dir, retry_payload, "succeeded")
    webui_trigger.recover_worker_state(data_dir, data_dir, store.db_path)
    rotate_receipt(receipt)

    completed, = client.get("/api/history").json()["tasks"]
    assert completed["request_id"] == retry_id and completed["state"] == "succeeded"
    replay = call_task(client, token, "retry_history_task", request_id=request_id)["data"]
    assert replay["created"] is False and replay["request_id"] == retry_id
    assert not list(queue.glob("*.json"))


def test_mcp_task_permission_is_rechecked_after_zotero_preflight(task_panel, monkeypatch, accounts):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")
    preflight = webui.backend._zotero_sync_scope

    def revoke_after_preflight():
        scope = preflight()
        mcp_control.revoke(accounts[0], token["id"])
        return scope

    monkeypatch.setattr(webui.backend, "_zotero_sync_scope", revoke_after_preflight)
    result = call_task(client, token["token"], "run_zotero_keyword_sync")
    assert result["error"]["code"] == "INVALID_TOKEN"
    assert not list(webui_trigger.trigger_directory(data_dir).glob("*.json"))


def test_mcp_deferred_daily_recovers_the_real_ledger_result_and_safe_progress(task_panel, tmp_path, monkeypatch):
    client, data_dir, locks, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    store = DailyResearchStore(data_dir / webui.backend.DEFAULT_DB_RELATIVE_PATH)
    run_id = store.start_run(0)
    store.prepare_scan(run_id, 3, ["arxiv"])
    assert store.defer_daily_run(run_id, 100, "synthetic source cooldown", max_retries=2)
    unrelated_id = store.start_run(0)
    store.complete_run(unrelated_id)
    receipt = call_task(client, token, "run_daily_research")["data"]
    request_id = receipt["request_id"]

    worker = tmp_path / "worker"
    worker.mkdir()
    src = str(Path(webui_trigger.__file__).resolve().parents[1])
    (worker / "main.py").write_text(
        f"import sys\nsys.path.insert(0, {src!r})\n"
        "from utils.webui_trigger import bind_trigger_daily_run\n"
        f"bind_trigger_daily_run({run_id!r})\n"
        "raise SystemExit(69)\n",
        encoding="utf-8",
    )
    (queued,) = webui_trigger.trigger_directory(data_dir).glob(f"*_{request_id}.json")
    claim = queued.rename(queued.with_suffix(".running"))
    write_status = webui_trigger._write_status

    def fail_deferred_publication(directory, payload, state, **details):
        if state == "deferred":
            raise OSError("synthetic interrupted receipt publication")
        return write_status(directory, payload, state, **details)

    monkeypatch.setattr(webui_trigger, "_write_status", fail_deferred_publication)
    assert webui_trigger.execute_trigger_request(claim, project_root=worker) == 69
    assert claim.exists()
    monkeypatch.setattr(webui_trigger, "_write_status", write_status)
    (worker / "main.py").unlink()
    assert webui_trigger.execute_trigger_request(claim, project_root=worker) == 0
    assert not claim.exists()

    def status():
        return call_task(client, token, "get_task_status", request_id=request_id)["data"]

    deferred = status()
    assert deferred["state"] == "deferred"
    assert deferred["continuation"] == {
        "kind": "daily_retry", "run_id": run_id, "attempt": 0, "next_retry_at": "1970-01-01T00:01:40+00:00",
    }
    assert unrelated_id not in str(deferred)
    monkeypatch.setattr("utils.daily_research_store.current_run_owner", lambda: "retry-owner")
    locks.append({"name": "daily_research.lock", "owner": "retry-owner", "pid": 16201})
    restarted = DailyResearchStore(store.db_path)
    assert restarted.claim_daily_retry(101)["run_id"] == run_id
    restarted.record_run_phase(run_id, "scan", current=1, total=3, detail="fixture sensitive information")
    running = status()
    assert running["state"] == "running" and running["continuation"]["attempt"] == 1
    assert running["progress"]["phase"] == "scan"
    assert running["progress"]["current"] == 1 and running["progress"]["total"] == 3
    assert "fixture sensitive information" not in str(running)

    restarted.record_scan_receipt(
        run_id, "arxiv", {"source": "arxiv", "status": "succeeded", "scanned_at": datetime.now(timezone.utc).isoformat()},
    )
    restarted.complete_run(run_id)
    locks.clear()
    result = status()
    assert result["state"] == "succeeded" and result["issue"] is None
    assert result["continuation"]["attempt"] == 1
    assert not result["continuation"]["next_retry_at"]


def test_mcp_backfill_recovers_its_exact_batch_and_keeps_safe_counts(task_panel):
    client, data_dir, locks, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    dates = {"date_from": "2025-01-01", "date_to": "2025-01-02"}
    receipt = call_task(client, token, "run_past_daily", **dates)["data"]
    request_id = receipt["request_id"]
    queue = webui_trigger.trigger_directory(data_dir)
    (queued,) = queue.glob(f"*_{request_id}.json")
    payload = webui_trigger.read_trigger_payload(queued)
    store = DailyResearchStore(data_dir / webui.backend.DEFAULT_DB_RELATIVE_PATH)
    store.enqueue_backfill_range(*dates.values(), request_id=request_id)
    day_one = store.claim_next_backfill_job()
    store.complete_backfill_job(day_one["backfill_id"])
    day_two = store.claim_next_backfill_job()
    store.defer_backfill_job(day_two["backfill_id"], 1, "private raw source payload")
    webui_trigger._write_status(data_dir, payload, "deferred", error_summary="来源冷却中")
    queued.unlink()

    def status():
        return call_task(client, token, "get_task_status", request_id=request_id)["data"]

    deferred = status()
    assert deferred["state"] == "deferred"
    assert deferred["progress"]["days"] == {"total": 2, "pending": 1, "running": 0, "completed": 1, "failed": 0}
    assert deferred["continuation"]["batch_id"] == request_id
    assert deferred["continuation"]["next_retry_at"]
    restarted = DailyResearchStore(store.db_path)
    assert restarted.claim_next_backfill_job() == {
        **day_two, "retry_at": 1.0,
    }
    locks.append({"name": "backfill_run.lock", "started_at": "2025-01-01T00:00:00", "pid": 16202})
    assert status()["state"] == "running"
    restarted.fail_backfill_job(day_two["backfill_id"], "another private raw error")
    locks.clear()
    final = status()
    assert final["state"] == "failed"
    assert final["progress"]["days"]["failed"] == 1
    assert "private raw" not in str(final) and "date_from" not in str(final)


def test_mcp_lists_history_steps_and_zotero_counts_without_checkpoint_text(task_panel):
    client, data_dir, _, _ = task_panel
    token = issue(client, "tasks:run")["token"]
    store = DailyResearchStore(data_dir / webui.backend.DEFAULT_DB_RELATIVE_PATH)
    history = webui_trigger.build_trigger_payload("history_maintenance", steps=["history_url_repair"])
    store.save_history_maintenance_progress(history["request_id"], {
        "args": history["args"], "state": "succeeded",
        "steps": {"history_url_repair": {"state": "succeeded", "issue": "private diagnostic"}},
    })
    webui_trigger._write_status(data_dir, history, "succeeded")
    zotero = webui_trigger.build_trigger_payload("zotero_keyword_sync")
    webui_trigger._write_status(data_dir, zotero, "succeeded", progress={
        "phase": "completed", "papers_total": 20, "collections": 2, "source": "private diagnostic",
    })

    rows = call_task(client, token, "list_tasks")["data"]["items"]
    progress = {row["request_id"]: row["progress"] for row in rows}
    assert progress[history["request_id"]] == {
        "steps": [{"key": "history_url_repair", "state": "succeeded"}], "steps_completed": 1, "steps_total": 1,
    }
    assert progress[zotero["request_id"]] == {"phase": "completed", "papers_total": 20, "collections": 2}
    assert "private diagnostic" not in str(rows)


def test_cursor_is_signed_bound_to_its_purpose_and_expiring(monkeypatch):
    from modern_webui import mcp_common

    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"fixture-private-key")
    token = encode_cursor({"offset": 2}, "reports")
    assert decode_cursor(token, "reports") == {"offset": 2}
    with pytest.raises(McpError, match="游标失效"):
        decode_cursor(token, "papers")
    body, signature = token.split(".")
    with pytest.raises(McpError, match="游标失效"):
        decode_cursor(("A" if body[0] != "A" else "B") + body[1:] + "." + signature, "reports")
    monkeypatch.setattr(mcp_common.time, "time", lambda: 9_999_999_999)
    with pytest.raises(McpError, match="游标失效"):
        decode_cursor(token, "reports")
