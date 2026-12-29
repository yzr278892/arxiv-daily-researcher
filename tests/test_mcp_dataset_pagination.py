"""MCP record pagination across the offset limit and legacy SQLite rows."""

from contextlib import closing
import sqlite3

import pytest

from modern_webui import mcp_common, mcp_data
from modern_webui.mcp_common import McpError
from utils.daily_research_store import DailyResearchStore


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-dataset-pagination-key")
    return db


@pytest.mark.parametrize(("dataset", "table", "columns", "values", "id_field", "scope"), [
    ("runs", "daily_runs", "run_id, started_at, status",
     "?, '2026-12-01T12:00:00', 'succeeded'", "run_id", "stats:read"),
    ("deliveries", "paper_deliveries", "paper_id, canonical_id, delivered_at, source, run_id",
     "?, ?, '2026-12-01T12:00:00', 'arxiv', 'run'", "paper_id", "papers:read"),
    ("model_usage", "run_token_usage", "run_id, recorded_at, model",
     "?, '2026-12-01T12:00:00', 'fixture-model'", "run_id", "stats:read"),
])
def test_dataset_rows_continue_past_offset_limit(ledger, dataset, table, columns, values, id_field, scope):
    store = DailyResearchStore(ledger)
    record_count = 100_102
    with store._connect() as conn:
        conn.executemany(
            f"INSERT INTO {table} ({columns}) VALUES ({values})",
            ((f"item-{index:06d}",) * values.count("?") for index in range(record_count)),
        )

    actor = {"token_id": "reader", "scopes": [scope]}
    args = {"dataset": dataset, "limit": 50}
    start = mcp_data.call("query_dataset", args, actor)
    assert start["next_offset"] == 50 and start["next_cursor"]
    second = mcp_data.call("query_dataset", {**args, "offset": start["next_offset"]}, actor)
    assert second["items"][0][id_field] == "item-100051"

    page = mcp_data.call("query_dataset", {**args, "offset": 99_999}, actor)
    assert page["next_cursor"] and page["next_offset"] is None
    ids = [item[id_field] for item in page["items"]]
    for page_size in (50, 3):
        page = mcp_data.call("query_dataset", {**args, "cursor": page["next_cursor"]}, actor)
        assert len(page["items"]) == page_size and page["next_offset"] is None
        ids.extend(item[id_field] for item in page["items"])
    assert ids == [f"item-{index:06d}" for index in range(102, -1, -1)]
    assert page["next_cursor"] is None


@pytest.mark.parametrize(("dataset", "table_definition", "table", "id_field", "fallbacks"), [
    ("runs", "daily_runs (started_at TEXT, run_id TEXT, total_papers INTEGER)",
     "daily_runs", "total_papers", {"run_kind": "daily", "completed_at": None}),
    ("deliveries", "paper_deliveries (delivered_at TEXT, run_id TEXT, unused INTEGER, "
                   "source TEXT DEFAULT 'arxiv', paper_id TEXT DEFAULT 'fixture')",
     "paper_deliveries", "delivery_id", {"canonical_id": "fixture", "version": 0, "has_report": False}),
    ("model_usage", "run_token_usage (recorded_at TEXT, run_id TEXT, total_tokens INTEGER, "
                    "model TEXT DEFAULT 'fixture-model')",
     "run_token_usage", "total_tokens", {"mode": "daily_research", "cached_prompt_tokens": 0}),
])
def test_dataset_cursor_keeps_legacy_ties_and_nulls_in_order(ledger, dataset, table_definition, table,
                                                           id_field, fallbacks):
    same_day = "2026-12-01"
    with closing(sqlite3.connect(ledger)) as conn, conn:
        conn.execute(f"CREATE TABLE {table_definition}")
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")][:3]
        insert = f"INSERT INTO {table} ({', '.join(columns)}) VALUES (?, ?, ?)"
        conn.executemany(insert, [
            (same_day, "old-run", 1),
            (same_day, "old-run", 2),
            (same_day, "old-run", 3),
            (same_day, None, 4),
            (None, "old-run", 5),
            (None, "old-run", 6),
        ])

    actor = {"token_id": "reader", "scopes": ["papers:read", "stats:read"]}
    args = {"dataset": dataset, "limit": 1}
    first = mcp_data.call("query_dataset", args, actor)
    item = first["items"][0]
    assert item[id_field] == 3
    assert {field: item[field] for field in fallbacks} == fallbacks
    assert "cursor_rowid" not in item
    continuation = {**args, "cursor": first["next_cursor"]}

    wrong_dataset = "model_usage" if dataset == "runs" else "runs"
    body, signature = continuation["cursor"].split(".")
    bad_char = "A" if signature[0] != "A" else "B"
    for request, reader in (
        (continuation, {**actor, "token_id": "other-reader"}),
        ({**continuation, "dataset": wrong_dataset}, actor),
        ({**continuation, "filters": {"run_id": "old-run"}}, actor),
        ({**continuation, "limit": 2}, actor),
        ({**continuation, "cursor": f"{body}.{bad_char}{signature[1:]}"}, actor),
    ):
        with pytest.raises(McpError) as stale:
            mcp_data.call("query_dataset", request, reader)
        assert stale.value.code == "STALE_CURSOR"
    with pytest.raises(McpError) as invalid:
        mcp_data.call("query_dataset", {**continuation, "offset": 0}, actor)
    assert invalid.value.code == "INVALID_ARGUMENT" and invalid.value.details["field"] == "offset"
    with pytest.raises(McpError) as invalid:
        mcp_data.call("query_dataset", {**continuation, "mode": "aggregate"}, actor)
    assert invalid.value.code == "INVALID_ARGUMENT" and invalid.value.details["field"] == "cursor"

    with closing(sqlite3.connect(ledger)) as conn, conn:
        conn.execute(insert, ("2026-12-02", "new-run", 7))
        conn.execute(insert, (same_day, "old-run", 8))
        conn.execute(f"DELETE FROM {table} WHERE rowid = 3")

    page = first
    for expected_id in (2, 1, 4, 6, 5):
        page = mcp_data.call("query_dataset", {**args, "cursor": page["next_cursor"]}, actor)
        assert [item[id_field] for item in page["items"]] == [expected_id]
        assert page["next_offset"] is None
    assert page["next_cursor"] is None


def test_dataset_cursor_can_resume_after_an_oversized_model_name(ledger):
    store = DailyResearchStore(ledger)
    long_name = "z" * 5_000
    store.record_token_usage("run", {"short-model": {}, long_name: {}}, recorded_at="2026-12-01")
    actor = {"token_id": "reader", "scopes": ["stats:read"]}
    args = {"dataset": "model_usage", "limit": 1}

    first = mcp_data.call("query_dataset", args, actor)
    assert first["items"][0]["model"] == long_name
    assert 0 < len(first["next_cursor"]) <= 4_096
    continuation = {**args, "cursor": first["next_cursor"]}
    last = mcp_data.call("query_dataset", continuation, actor)
    assert last["items"][0]["model"] == "short-model" and last["next_cursor"] is None

    with store._connect() as conn:
        conn.execute("UPDATE run_token_usage SET model = 'changed-model' WHERE model = ?", (long_name,))
    with pytest.raises(McpError) as stale:
        mcp_data.call("query_dataset", continuation, actor)
    assert stale.value.code == "STALE_CURSOR"
