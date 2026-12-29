"""End-to-end tool handlers with synthetic archived reports and ledger rows."""

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from datetime import datetime
import errno
import json
import sqlite3
import uuid

import pytest

from modern_webui import backend, mcp_common, mcp_data, mcp_gateway, mcp_reports, report_archive
from modern_webui.mcp_common import MAX_RESULT_BYTES, McpError
from sources.base_source import PaperMetadata
from utils.daily_research_store import DailyResearchStore
from utils.paper_search_index import PaperSearchIndex
from utils.run_lock import database_restore_activity_gate
from utils import webui_trigger


@pytest.fixture(autouse=True)
def _report_search_state(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_reports, "_report_index_state", lambda: tmp_path / "search-state")


def test_statistics_use_scoped_fixed_dimensions_and_page_grouped_rows(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    store.record_token_usage(
        "first", {"model-a": {"prompt": 10, "cached_prompt": 2, "completion": 3, "total": 15},
                  "model-b": {"prompt": 20, "completion": 5, "total": 25}},
        recorded_at="2026-12-01T12:00:00",
    )
    store.record_token_usage(
        "second", {"model-a": {"prompt": 2, "cached_prompt": 1, "completion": 1, "total": 4}},
        recorded_at="2026-12-01T13:00:00",
    )
    store.record_token_usage(
        "third", {"model-a": {"prompt": 99, "completion": 1, "total": 100}},
        recorded_at="2026-12-02T13:00:00",
    )
    actor = {"scopes": ["stats:read"]}
    catalog = {row["name"]: row for row in mcp_data.call("list_datasets", {}, actor)["datasets"]}
    assert set(catalog) == {"runs", "model_usage"}
    assert "model" in catalog["model_usage"]["aggregation"]["group_by"]
    request = {
        "dataset": "model_usage", "mode": "aggregate", "group_by": ["day", "model"], "limit": 1,
        "filters": {"date_from": "2026-12-01", "date_to": "2026-12-01"},
    }
    first = mcp_data.call("query_dataset", request, actor)
    assert first["items"] == [{
        "day": "2026-12-01", "model": "model-a", "run_count": 2, "prompt_tokens": 12,
        "cached_prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 19,
    }]
    second = mcp_data.call("query_dataset", {**request, "offset": first["next_offset"]}, actor)
    assert second["items"][0]["model"] == "model-b" and second["next_offset"] is None
    with pytest.raises(McpError) as invalid:
        mcp_data.call("query_dataset", {**request, "group_by": ["source"]}, actor)
    assert invalid.value.code == "INVALID_ARGUMENT"
    with pytest.raises(McpError) as denied:
        mcp_data.call("query_dataset", {"dataset": "deliveries"}, actor)
    assert denied.value.code == "INSUFFICIENT_SCOPE"


def test_usage_date_bounds_include_legacy_dates_and_use_timestamp_index(monkeypatch, tmp_path):
    db = tmp_path / "legacy.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript(
            "CREATE TABLE run_token_usage (run_id TEXT, model TEXT, prompt_tokens INTEGER, "
            "completion_tokens INTEGER, total_tokens INTEGER, recorded_at TEXT); "
            "CREATE INDEX idx_run_token_usage_recorded ON run_token_usage (recorded_at);"
        )
        conn.executemany(
            "INSERT INTO run_token_usage VALUES (?, 'model', 1, 0, 1, ?)",
            [
                ("previous_day", "2026-11-30T23:59:59.999999"),
                ("legacy_date", "2026-12-01"),
                ("midnight", "2026-12-01T00:00:00"),
                ("legacy_datetime", "2026-12-01 23:59:59"),
                ("last_microsecond", "2026-12-01T23:59:59.999999-08:00"),
                ("next_day", "2026-12-02T00:00:00"),
                ("last_supported_day", "9999-12-31T23:59:59"),
            ],
        )

    actor = {"scopes": ["stats:read"]}
    with mcp_data._read_database(db) as conn:
        monkeypatch.setattr(mcp_data, "_read_database", lambda _: nullcontext(conn))
        statements = []
        conn.set_trace_callback(statements.append)
        request = {
            "dataset": "model_usage",
            "filters": {"date_from": "2026-12-01", "date_to": "2026-12-01"},
        }
        page = mcp_data.call("query_dataset", request, actor)
        assert [row["run_id"] for row in page["items"]] == [
            "last_microsecond", "midnight", "legacy_datetime", "legacy_date",
        ]
        grouped = mcp_data.call("query_dataset", {**request, "mode": "aggregate", "group_by": ["day", "mode"]}, actor)
        assert grouped["items"] == [{
            "day": "2026-12-01", "mode": "daily_research", "run_count": 4, "prompt_tokens": 4,
            "cached_prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 4,
        }]
        selects = [stmt for stmt in statements if stmt.startswith("SELECT ")]
        assert len(selects) == 2
        for statement in selects:
            plan = conn.execute(f"EXPLAIN QUERY PLAN {statement}")
            assert any("SEARCH run_token_usage USING INDEX idx_run_token_usage_recorded" in row["detail"]
                       for row in plan)

        last = {**request, "filters": {"date_from": "9999-12-31", "date_to": "9999-12-31"}}
        assert [row["run_id"] for row in mcp_data.call("query_dataset", last, actor)["items"]] == ["last_supported_day"]


def test_paper_edit_uses_revision_and_survives_source_refresh(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    run = store.start_run(1)

    def fresh_paper(abstract):
        return PaperMetadata(
            paper_id="2612.00001v1", source="arxiv", title="Synthetic paper", abstract=abstract,
            authors=["Fixture Author"], published_date=datetime(2026, 12, 1),
            url="https://example.org/paper", journal="Fixture Journal",
        )

    store.register_paper_candidates(run, {"arxiv": [fresh_paper("Original abstract")]})
    identity = {"source": "arxiv", "paper_id": "2612.00001v1"}
    actor = {"scopes": ["papers:read", "data:write"]}
    before = mcp_data.call("get_paper", identity, actor)
    request = {
        **identity, "expected_revision": before["revision"],
        "changes": {"title": "Corrected paper", "journal": None, "preference": "like"},
    }
    with database_restore_activity_gate(data_dir=tmp_path):
        with pytest.raises(McpError) as busy:
            mcp_data.call("update_paper", request, actor)
        assert busy.value.code == "DATABASE_BUSY" and busy.value.retryable
    change = mcp_data.call("update_paper", request, actor)
    assert change["changes"]["title"] == {"before": "Synthetic paper", "after": "Corrected paper"}
    with pytest.raises(McpError) as stale:
        mcp_data.call("update_paper", request, actor)
    assert stale.value.code == "REVISION_CONFLICT"

    store.register_paper_candidates(run, {"arxiv": [fresh_paper("Fresh abstract")]})
    paper = fresh_paper("Next abstract")
    store.upsert_paper_seen(run, "arxiv", paper)
    assert paper.title == "Corrected paper" and paper.journal is None
    after = mcp_data.call("get_paper", identity, actor)
    assert after["title"] == "Corrected paper" and after["abstract"] == "Next abstract"
    assert after["journal"] is None and after["preference"] == "like"
    reader = {"scopes": ["papers:read", "papers:preference"]}
    with database_restore_activity_gate(data_dir=tmp_path):
        preference = mcp_data.call("set_paper_preference", {
            **identity, "expected_revision": after["revision"], "preference": "dislike",
        }, reader)
    assert preference["changes"] == {"preference": {"before": "like", "after": "dislike"}}
    updated = mcp_data.call("get_paper", identity, reader)
    assert updated["title"] == "Corrected paper" and updated["preference"] == "dislike"


def test_mcp_score_filter_matches_webui_for_legacy_scores(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    actor = {"scopes": ["papers:read"]}
    with store._connect() as conn:
        conn.executemany(
            "INSERT INTO daily_papers (source, paper_id, first_seen_at, last_seen_at, paper_json, score_json) "
            "VALUES ('arxiv', ?, '2026-12-01', '2026-12-01', '{}', ?)",
            [(key, json.dumps({"total_score": score})) for key, score in
             (("legacy", "3.5"), ("flag", True), ("invalid", "NaN"))],
        )
    assert mcp_data.call("search_papers", {"min_score": 4}, actor)["items"] == []
    data = mcp_data.call("query_dataset", {"dataset": "papers", "filters": {"min_score": 3.5}}, actor)
    assert [(row["paper_id"], row["total_score"]) for row in data["items"]] == [("legacy", 3.5)]


def test_mcp_paper_search_uses_trigrams_and_matches_pending_and_id_only_rows(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    actor = {"scopes": ["papers:read"]}
    query = {"query": "spectral_%"}
    day = "2026-12-01T00:00:00"

    def insert(conn, paper_id, title, score=None, completed=None, source="arxiv"):
        conn.execute(
            "INSERT INTO daily_papers (source, paper_id, canonical_id, first_seen_at, last_seen_at, "
            "paper_json, score_json, completed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source, paper_id, paper_id, day, day, json.dumps({"title": title}),
             json.dumps(score) if score else None, completed),
        )

    with store._connect() as writer:
        for index in range(64):
            insert(writer, f"other-{index}", "Synthetic paper " + "sample " * 100)
        insert(writer, "archived", "A spectral_% measurement", completed=day)
        insert(writer, "score-only", "Synthetic result", {"tldr": "spectral_%"})
        insert(writer, "key-spectral_%", "Paper ID is separate")
        insert(writer, "wildcard", "spectral_AX is a different text")

    def search():
        return mcp_data.call("search_papers", query, actor)

    fallback = search()
    assert {row["paper_id"] for row in fallback["items"]} == {"archived", "score-only", "key-spectral_%"}
    assert any(row["completed_at"] is None and row["entity_id"] is None for row in fallback["items"])
    with store._connect() as writer:
        if not PaperSearchIndex().prepare(writer):
            pytest.skip("SQLite trigram support is unavailable")
        assert writer.execute("SELECT complete FROM paper_search_progress").fetchone()[0]

    with monkeypatch.context() as sample, mcp_data._read_database(db) as reader:
        sample.setattr(mcp_data, "_read_database", lambda _: nullcontext(reader))
        statements = []
        reader.set_trace_callback(statements.append)
        assert search() == fallback
        dataset = mcp_data.call("query_dataset", {"dataset": "papers", "filters": query}, actor)
        assert dataset == {"dataset": "papers", **fallback}
        traced = [statement.strip() for statement in statements if statement.lstrip().startswith("WITH")]
        assert len(traced) == 2
        for statement in traced:
            plan = [row["detail"] for row in reader.execute(f"EXPLAIN QUERY PLAN {statement}")]
            assert any("paper_search_trigrams VIRTUAL TABLE" in step for step in plan)
            assert any("SCAN daily_papers USING COVERING INDEX" in step for step in plan)
            assert any("SEARCH dp USING INDEX" in step and "source=? AND paper_id=?" in step for step in plan)

    with store._connect() as writer:
        insert(writer, "pending", "Added spectral_%", source="fixture")
        writer.execute("UPDATE daily_papers SET paper_json = ? WHERE paper_id = 'wildcard'",
                       (json.dumps({"title": "Now spectral_%"}),))
        writer.execute("DELETE FROM daily_papers WHERE paper_id = 'archived'")
        writer.execute("UPDATE daily_papers SET score_json = NULL WHERE paper_id = 'score-only'")
    fresh = search()
    assert {(row["source"], row["paper_id"]) for row in fresh["items"]} == {
        ("arxiv", "key-spectral_%"), ("arxiv", "wildcard"), ("fixture", "pending"),
    }
    with store._connect() as writer:
        assert writer.execute("SELECT COUNT(*) FROM paper_search_documents WHERE pending = 1").fetchone()[0] == 4
        writer.execute("UPDATE paper_search_progress SET complete = 0")
    assert search() == fresh
    with store._connect() as writer:
        assert writer.execute("SELECT complete FROM paper_search_progress").fetchone()[0] == 0


@pytest.mark.parametrize("with_dates", [False, True])
def test_paper_cursor_keeps_entity_order_after_newer_insert(monkeypatch, tmp_path, with_dates):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-paper-cursor-key")
    store = DailyResearchStore(db)
    actor = {"token_id": "fixture", "scopes": ["papers:read"]}
    day = "2026-12-01"

    def insert(paper_id, *, time=day, published=day, entity=None, source="arxiv"):
        with store._connect() as conn:
            conn.execute(
                "INSERT INTO daily_papers(source, paper_id, entity_id, first_seen_at, last_seen_at, paper_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (source, paper_id, entity, time, time, json.dumps({"published_date": published})),
            )

    insert("a", entity="shared")
    insert("a-variant", entity="shared", source="fixture")
    insert("b", published=day + "T23:59:59.999Z")
    insert("excluded-date", time="2026-11-30", published="2026-12-02")
    filters = {"date_from": day, "date_to": day} if with_dates else {}
    args = {"dataset": "papers", "filters": filters, "limit": 1}
    with monkeypatch.context() as sample, mcp_data._read_database(db) as reader:
        sample.setattr(mcp_data, "_read_database", lambda _: nullcontext(reader))
        statements = []
        reader.set_trace_callback(statements.append)
        first = mcp_data.call("query_dataset", args, actor)
        query = next(sql for sql in statements if sql.strip().startswith("WITH"))
        plan = [row["detail"] for row in reader.execute("EXPLAIN QUERY PLAN " + query)]
        assert any(("idx_daily_papers_published" if with_dates else "idx_daily_papers_activity") in step
                   for step in plan)
    assert first["items"][0]["paper_id"] == "a"
    assert first["next_offset"] == 1
    insert("newer", time="2026-12-03")
    continuation = {**args, "cursor": first["next_cursor"]}
    second = mcp_data.call("query_dataset", continuation, actor)
    assert second["items"][0]["paper_id"] == "b"
    assert bool(second["next_cursor"]) is not with_dates
    with pytest.raises(McpError, match="第一页"):
        mcp_data.call("query_dataset", continuation, {**actor, "token_id": "different"})
    with pytest.raises(McpError, match="第一页"):
        mcp_data.call("query_dataset", {**continuation, "limit": 2}, actor)


def test_get_paper_reads_complete_large_sections_and_binds_cursor(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-paper-section-key")
    store = DailyResearchStore(db)
    run = store.start_run(1)
    identity = {"source": "arxiv", "paper_id": "2612.00001v1"}
    store.upsert_paper_seen(run, "arxiv", PaperMetadata(
        **identity, title="Synthetic paper", abstract="Fixture abstract",
        authors=["Fixture Author"], published_date=datetime(2026, 12, 1),
        url="https://example.org/paper",
    ))
    actor = {"token_id": "fixture", "scopes": ["papers:read", "papers:rescore"]}
    before = mcp_data.call("get_paper", identity, actor)
    assert "section_status" not in before
    missing = mcp_data.call("get_paper", {**identity, "view": "analysis"}, actor)
    assert (missing["status"], missing["text"], missing["next_cursor"]) == ("missing", "", None)
    analysis = {"findings": ("研究🔬\n" * 9_000)}
    score = {
        "total_score": 8.5, "is_qualified": True, "strategy_id": "core_relevance_v2",
        "reasoning": ("评分🔬\\\n" * 12_000),
    }
    store.update_analysis(run, **identity, analysis=analysis)
    queued = mcp_data.call("rescore_paper", {
        **identity, "expected_revision": before["revision"], "request_id": str(uuid.uuid4()),
    }, actor)
    queue = webui_trigger.trigger_directory(tmp_path)
    request_path, = queue.glob("*.json")
    payload = webui_trigger.read_trigger_payload(request_path)
    assert payload["request_id"] == queued["request_id"]
    store.commit_paper_rescore(payload, json.dumps(score, ensure_ascii=False), "synthetic-score", {})
    details = mcp_data.call("get_paper", identity, actor)
    assert details["section_status"] == {"score": "paged", "analysis": "paged"}
    assert details["score"] == details["analysis"] == {}
    assert not mcp_gateway._result({"ok": True, "data": details}).is_error

    def call_page(request, requester=actor):
        page = mcp_data.call("get_paper", request, requester)
        result = mcp_gateway._result({"ok": True, "data": page})
        assert not result.is_error
        assert len(result.content[0].text.encode()) <= MAX_RESULT_BYTES
        assert page["revision"] == details["revision"]
        assert page["status"] == "available" and page["content_type"] == "application/json"
        return page

    for view, expected in (("score", score), ("analysis", analysis)):
        args = {**identity, "view": view, "max_chars": 16_000}
        page = first = call_page(args)
        pieces = [page["text"]]
        while page["next_cursor"]:
            page = call_page({**args, "cursor": page["next_cursor"]})
            assert page["content_revision"] == first["content_revision"]
            assert page["offset"] == sum(map(len, pieces))
            pieces.append(page["text"])
        decoded = "".join(pieces)
        assert json.loads(decoded) == expected
        assert len(decoded) == first["total_chars"]

    continuation = {**args, "cursor": first["next_cursor"]}
    for request, requester in (
        ({**continuation, "max_chars": 8_000}, actor),
        (continuation, {**actor, "token_id": "other"}),
    ):
        with pytest.raises(McpError) as changed:
            mcp_data.call("get_paper", request, requester)
        assert changed.value.code == "STALE_CURSOR"
    with pytest.raises(McpError) as denied:
        mcp_data.call("get_paper", continuation, {**actor, "scopes": ["data:write"]})
    assert denied.value.code == "INSUFFICIENT_SCOPE"

    store.update_analysis(run, **identity, analysis={"findings": "Revised result"})
    assert mcp_data.call("get_paper", identity, actor)["revision"] == details["revision"]
    with pytest.raises(McpError) as stale:
        mcp_data.call("get_paper", continuation, actor)
    assert stale.value.code == "STALE_CURSOR"


def test_paper_metadata_pages_preserve_long_unicode_edits(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-metadata-key")
    store = DailyResearchStore(db)
    run = store.start_run(1)
    identity = {"source": "arxiv", "paper_id": "2612.00202v1"}
    store.upsert_paper_seen(run, "arxiv", PaperMetadata(
        **identity, title="Fixture", abstract="Original abstract", authors=[], categories=[],
        published_date=datetime(2026, 12, 1), url="https://example.test/paper",
    ))
    actor = {"token_id": "fixture", "scopes": ["papers:read", "data:write"]}
    before = mcp_data.call("get_paper", identity, actor)
    abstract = "研究🔬" * 4_000
    updated = mcp_data.call("update_paper", {
        **identity, "expected_revision": before["revision"], "changes": {"abstract": abstract},
    }, actor)
    details = mcp_data.call("get_paper", identity, actor)
    assert "abstract" in details["truncated_fields"]
    args = {**identity, "view": "metadata", "max_chars": 16_000}
    first = page = mcp_data.call("get_paper", args, actor)
    pieces = [page["text"]]
    while page["next_cursor"]:
        page = mcp_data.call("get_paper", {**args, "cursor": page["next_cursor"]}, actor)
        assert mcp_common.result_size(page) <= MAX_RESULT_BYTES
        pieces.append(page["text"])
    assert json.loads("".join(pieces))["abstract"] == abstract
    mcp_data.call("update_paper", {
        **identity, "expected_revision": updated["revision"], "changes": {"abstract": "New"},
    }, actor)
    with pytest.raises(McpError, match="第一页"):
        mcp_data.call("get_paper", {**args, "cursor": first["next_cursor"]}, actor)


def test_rescore_key_replays_live_and_completed_work_after_preference_changes(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    run = store.start_run(1)
    identity = {"source": "arxiv", "paper_id": "2612.00001v1"}
    store.upsert_paper_seen(run, "arxiv", PaperMetadata(
        **identity, title="Synthetic paper", abstract="Synthetic abstract",
        authors=["Fixture Author"], published_date=datetime(2026, 12, 1), url="https://example.org/paper",
    ))
    actor = {"username": "fixture", "scopes": ["papers:read", "papers:preference", "papers:rescore", "data:write"]}
    revision = mcp_data.call("get_paper", identity, actor)["revision"]
    args = {**identity, "expected_revision": revision, "idempotency_key": str(uuid.uuid4())}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: mcp_data.call("rescore_paper", args, actor), range(8)))
    assert sum(result["created"] for result in results) == 1
    request_id, = {result["request_id"] for result in results}
    queue = webui_trigger.trigger_directory(tmp_path)
    request_path, = queue.glob("*.json")
    claimed = request_path.rename(request_path.with_suffix(".running"))
    payload = webui_trigger.read_trigger_payload(claimed)
    assert mcp_data.call("rescore_paper", args, actor)["state"] == "running"

    with database_restore_activity_gate(data_dir=tmp_path):
        preference = mcp_data.call("update_paper", {
            **identity, "expected_revision": revision, "changes": {"preference": "like"},
        }, actor)
        assert preference["changes"]["preference"]["after"] == "like"
        score = {"total_score": 8.5, "is_qualified": True, "strategy_id": "core_relevance_v2"}
        store.commit_paper_rescore(payload, json.dumps(score), "synthetic-score", {})
    claimed.unlink()

    replay = mcp_data.call("rescore_paper", args, actor)
    assert replay["request_id"] == request_id and replay["state"] == "succeeded"
    assert replay["total_score"] == 8.5 and not replay["created"]
    assert not list(queue.glob("*.json"))
    assert "request_fingerprint" not in replay
    status = mcp_data.call("get_rescore_status", {"request_id": request_id}, actor)
    assert status["state"] == "succeeded" and "request_fingerprint" not in status
    with pytest.raises(McpError) as mismatch:
        mcp_data.call("rescore_paper", {**args, "expected_revision": replay["revision"]}, actor)
    assert mismatch.value.code == "IDEMPOTENCY_CONFLICT"

    attempt = {**identity, "idempotency_key": uuid.uuid4().hex}
    fresh = mcp_data.call("rescore_paper", attempt, actor)
    assert fresh["created"] and fresh["request_id"] != request_id
    queued, = queue.glob("*.json")
    webui_trigger._write_status(tmp_path, webui_trigger.read_trigger_payload(queued), "failed")
    queued.unlink()
    failed = mcp_data.call("rescore_paper", attempt, actor)
    assert failed["state"] == "failed" and not failed["created"]
    retry = mcp_data.call("rescore_paper", {
        **identity, "idempotency_key": uuid.uuid4().hex, "retry_of": failed["request_id"],
    }, actor)
    assert retry["created"] and retry["request_id"] != failed["request_id"]


def test_rescore_status_observes_a_result_committed_before_the_receipt(monkeypatch, tmp_path):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    identity = {"source": "arxiv", "paper_id": "2612.00001v1"}
    store.upsert_paper_seen(store.start_run(1), "arxiv", PaperMetadata(
        **identity, title="Synthetic paper", abstract="Synthetic abstract",
        authors=["Fixture Author"], published_date=datetime(2026, 12, 1), url="https://example.org/paper",
    ))
    actor = {"username": "fixture", "scopes": ["papers:rescore"]}
    submitted = mcp_data.call("rescore_paper", identity, actor)
    queued, = webui_trigger.trigger_directory(tmp_path).glob("*.json")
    claimed = queued.rename(queued.with_suffix(".running"))
    payload = webui_trigger.read_trigger_payload(claimed)

    def finish_then_read(queue_dir, request_id):
        score = {"total_score": 8.5, "is_qualified": True, "strategy_id": "core_relevance_v2"}
        store.commit_paper_rescore(payload, json.dumps(score), "synthetic-score", {})
        webui_trigger._write_status(queue_dir, payload, "succeeded")
        claimed.unlink()
        return webui_trigger.read_paper_rescore_status(queue_dir, request_id)

    args = {"request_id": submitted["request_id"]}
    with monkeypatch.context() as worker:
        worker.setattr(mcp_data, "read_paper_rescore_status", finish_then_read)
        status = mcp_data.call("get_rescore_status", args, actor)
    assert status["state"] == "succeeded" and not status["retryable"]
    assert status["total_score"] == 8.5
    with pytest.raises(McpError) as retry:
        mcp_data.call("rescore_paper", {**identity, "retry_of": args["request_id"]}, actor)
    assert retry.value.code == "REQUEST_NOT_RETRYABLE"

    db = tmp_path / "replacement.sqlite"
    DailyResearchStore(db)
    status = mcp_data.call("get_rescore_status", args, actor)
    assert status["state"] == "result_unavailable" and status["retryable"]


@pytest.mark.parametrize("terminal_state", ["failed", "interrupted"])
def test_rescore_uses_terminal_claim_when_receipt_publication_fails(monkeypatch, tmp_path, terminal_state):
    db = tmp_path / "ledger.sqlite"
    monkeypatch.setattr(mcp_data, "_paths", lambda: (db, tmp_path, tmp_path))
    store = DailyResearchStore(db)
    identity = {"source": "arxiv", "paper_id": "2612.00003v1"}
    store.upsert_paper_seen(store.start_run(1), "arxiv", PaperMetadata(
        **identity, title="Synthetic paper", abstract="Synthetic abstract",
        authors=["Fixture Author"], published_date=datetime(2026, 12, 1), url="https://example.invalid/paper",
    ))
    actor = {"username": "fixture", "scopes": ["papers:rescore"]}
    args = {**identity, "idempotency_key": uuid.uuid4().hex}
    submission = mcp_data.call("rescore_paper", args, actor)
    status_args = {"request_id": submission["request_id"]}
    queued, = webui_trigger.trigger_directory(tmp_path).glob("*.json")
    claimed = queued.rename(queued.with_suffix(".running"))
    payload = webui_trigger.read_trigger_payload(claimed)
    webui_trigger._write_status(tmp_path, payload, "running")

    def unavailable(*args, **kwargs):
        raise OSError("Synthetic receipt storage error")

    with monkeypatch.context() as worker:
        worker.setattr(webui_trigger, "_write_status", unavailable)
        webui_trigger._publish_trigger_outcome(
            claimed, tmp_path, payload, terminal_state, {"error_summary": "Synthetic worker stopped"},
        )
    assert claimed.exists()
    status = mcp_data.call("get_rescore_status", status_args, actor)
    assert status["state"] == terminal_state and status["retryable"]
    assert status["issue"] == "Synthetic worker stopped"
    assert mcp_data.call("rescore_paper", args, actor) == {**status, "created": False}
    retry = mcp_data.call("rescore_paper", {
        **identity, "idempotency_key": uuid.uuid4().hex, "retry_of": status_args["request_id"],
    }, actor)
    assert retry["created"] and retry["request_id"] != status_args["request_id"]

    score = {"total_score": 8.5, "is_qualified": True, "strategy_id": "core_relevance_v2"}
    store.commit_paper_rescore(payload, json.dumps(score), "synthetic-score", {})
    success = mcp_data.call("get_rescore_status", status_args, actor)
    assert success["state"] == "succeeded" and not success["retryable"]
    with monkeypatch.context() as missing:
        missing.setattr(mcp_data, "read_paper_rescore_status", unavailable)
        assert mcp_data.call("get_rescore_status", status_args, actor) == success
        assert mcp_data.call("rescore_paper", args, actor) == {**success, "created": False}


def test_report_search_excludes_terms_and_read_cursor_follows_revision(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", lambda: set())
    folder = tmp_path / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)
    report = folder / "ARXIV_Report_2026-12-01_12-00-00.md"
    report.write_text("# Quantum memory\n\nReport on syndrome extraction for topological qubits.\n")
    (folder / "ARXIV_Report_2026-12-02_12-00-00.md").write_text(
        "# Quantum memory\n\nA withdrawn result on syndrome extraction for topological qubits.\n"
    )
    (folder / "ARXIV_Report_2026-12-03_12-00-00.md").symlink_to(report)
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    results = mcp_reports.call("search_reports", {
        "title": {"keywords": ["quantum"]}, "body": {
            "phrases": ["syndrome extraction"], "keywords": ["qubits"], "exclude": ["withdrawn"],
        },
        "source": "arxiv", "kind": "daily", "sort": "relevance",
    }, actor)
    assert len(results["items"]) == 1
    args = {"report_id": results["items"][0]["report_id"], "view": "markdown", "max_chars": 16}
    first = mcp_reports.call("read_report", args, actor)
    args["cursor"] = first["next_cursor"]
    second = mcp_reports.call("read_report", args, actor)
    assert first["text"] + second["text"] == report.read_text()[:32]
    report.write_text(report.read_text() + "\nFurther corroboration.\n")
    with pytest.raises(McpError) as stale:
        mcp_reports.call("read_report", args, actor)
    assert stale.value.code == "STALE_CURSOR"


def _assert_report_result_fits(page):
    response = mcp_gateway._result({"ok": True, "data": page})
    assert not response.is_error
    assert response.structured_content["data"] == page
    assert len(response.content[0].text.encode("utf-8")) <= MAX_RESULT_BYTES


@pytest.mark.parametrize("with_papers", [False, True])
def test_large_manifest_header_and_utf8_page_budget(monkeypatch, tmp_path, with_papers):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    folder = tmp_path / "daily_research" / "manifest" / "arxiv"
    folder.mkdir(parents=True)
    weights = [{"name": f"{index:03d}" + "量" * 497, "weight": 1.25} for index in range(100)]
    papers = []
    if with_papers:
        oversized = ["😀" * 240] * 50
        papers = [
            {"paper_id": "first", "abstract": "摘" * 4000, "keywords": oversized,
             "matched_keywords": oversized, "authors": oversized},
            {"paper_id": "second"},
        ]
    report = folder / "ARXIV_Report_2026-12-01_12-00-00.json"
    report.write_text(json.dumps({
        "schema_version": "1", "mode": "daily_research",
        "report": {"title": "大型清单", "run_id": "fixture", "keywords": weights}, "papers": papers,
    }, ensure_ascii=False), encoding="utf-8")

    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    row, = mcp_reports.call("list_reports", {"run_id": "fixture"}, actor)["items"]
    assert row["title"] == "大型清单" and row["formats"] == ["manifest"]
    args = {"report_id": row["report_id"], "view": "manifest", "limit": 1}
    page = mcp_reports.call("read_report", args, actor)
    _assert_report_result_fits(page)
    assert page["manifest"]["keyword_weights_truncated"]
    if with_papers:
        paper, = page["manifest"]["papers"]
        assert paper["paper_id"] == "first" and len(paper["abstract"]) == 4000
        second = mcp_reports.call("read_report", {**args, "cursor": page["next_cursor"]}, actor)
        _assert_report_result_fits(second)
        assert [item["paper_id"] for item in second["manifest"]["papers"]] == ["second"]
        assert second["next_cursor"] is None
        page = second
    else:
        assert page["manifest"]["papers"] == [] and page["next_cursor"] is None
    returned = page["manifest"]["keyword_weights"]
    assert 0 < len(returned) < len(weights)
    assert returned == weights[:len(returned)]


def test_large_report_lists_page_by_serialized_bytes_without_skipping_results(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    folder = tmp_path / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)
    for number in range(100):
        (folder / f"ARXIV_Report_2026-12-01_12-{number // 2:02d}-{number % 2:02d}.md").write_text(
            "# Synthetic " + "量" * 490, encoding="utf-8",
        )

    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    for tool, filters in (
        ("list_reports", {}),
        ("search_reports", {"title": {"keywords": ["synthetic"]}}),
        ("search_reports", {"title": {"keywords": ["synthetic"]}, "sort": "relevance"}),
    ):
        args = {**filters, "limit": 100}
        first = mcp_reports.call(tool, args, actor)
        _assert_report_result_fits(first)
        assert 0 < len(first["items"]) < 100
        second = mcp_reports.call(tool, {**args, "cursor": first["next_cursor"]}, actor)
        _assert_report_result_fits(second)
        assert second["next_cursor"] is None
        ids = [item["report_id"] for page in (first, second) for item in page["items"]]
        assert len(ids) == len(set(ids)) == 100


@pytest.mark.parametrize("fmt", ["markdown", "html"])
def test_report_visible_text_search_projects_inline_markup_and_keeps_raw_views(tmp_path, monkeypatch, fmt):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    folder = tmp_path / "daily_research" / fmt
    folder.mkdir(parents=True)
    if fmt == "markdown":
        content = (
            "# A **synthetic** report\n\n"
            "An inter*fero*meter detected a [phase shift](https://example.invalid/private-slug).\n\n"
            "See a [second label](javascript:alert('another-destination')).\n\n"
            "Equation \\(x_{2} + \\frac{a}{b}\\).\n\n"
            "$$\ny_{2} =  x^2\n$$\n\n"
            "| Device | Reading |\n| --- | --- |\n| Probe | Stable |\n\n"
            "```text\nif ready:\n    read_sample()\n```\n"
        )
        raw_view, suffix = "markdown", ".md"
    else:
        content = (
            "<head><title>Alternate title</title><style>.secret-style {}</style></head>"
            "<h1>A <em>synthetic</em> report</h1>"
            "<p>An inter<em>fero</em>meter detected a "
            "<a href='https://example.invalid/private-slug'>phase <b>shift</b></a>.</p>"
            "<template><template>nested template</template>hidden template</template>"
            "<span hidden>hidden element</span><script>hidden script</script>"
            "<p>Equation \\(x_{2} + \\frac{a}{b}\\).</p>"
            "<div>$$\ny_{2} =  x^2\n$$</div>"
            "<table><tr><th>Device</th><th>Reading</th></tr><tr><td>Probe</td><td>Stable</td></tr></table>"
            "<pre><code>if ready:\n    read_sample()\n</code></pre>"
        )
        raw_view, suffix = "html_source", ".html"
    (folder / f"ARXIV_Report_2026-12-03_12-00-00{suffix}").write_text(content)
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    results = mcp_reports.call("search_reports", {
        "title": {"phrases": ["A synthetic report"]},
        "body": {
            "keywords": ["interferometer"], "phrases": ["phase shift", "Probe Stable"],
            "exclude": ["private-slug", "hidden element", "hidden template", "hidden script"],
        },
    }, actor)
    (row,) = results["items"]
    assert row["title"] == "A synthetic report"
    args = {"report_id": row["report_id"]}
    visible = mcp_reports.call("read_report", args, actor)["text"]
    assert visible.startswith("A synthetic report\nAn interferometer detected a phase shift.")
    assert "Equation \\(x_{2} + \\frac{a}{b}\\)." in visible
    assert "$$\ny_{2} =  x^2\n$$" in visible
    assert "Device Reading\nProbe Stable" in visible
    assert visible.endswith("if ready:\n    read_sample()")
    assert "another-destination" not in visible
    assert mcp_reports.call("read_report", {**args, "view": raw_view}, actor)["text"] == content



def test_indexed_report_shares_inventory_and_rechecks_only_requested_files(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "_known_supplement_references", set)
    monkeypatch.setattr(backend, "_report_source_labels", dict)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    monkeypatch.setattr(report_archive, "TIMESTAMP_GRACE_NS", 0)
    base = root / "daily_research"
    for fmt in ("markdown", "html", "manifest"):
        (base / fmt / "arxiv").mkdir(parents=True, exist_ok=True)
    html = base / "html" / "arxiv"
    stem = "ARXIV_Report_2026-12-03_12-00-00"
    (html / f"{stem}.html").write_text("<html data-report-template='v2'><h1>Synthetic report</h1></html>")
    markdown = base / "markdown" / "arxiv" / f"{stem}.md"
    markdown.write_text("# Synthetic report\n\nFirst paragraph.")
    (base / "manifest" / "arxiv" / f"{stem}.json").write_text(
        '{"schema_version":"1","report":{"title":"Synthetic report"},"papers":[]}'
    )
    (html / "ARXIV_Report_2026-12-02_12-00-00.html").write_text("<h1>Legacy v1 report</h1>")
    (html / "symlink.html").symlink_to(html / f"{stem}.html")
    assert len(backend.report_directory_page()["daily"]) == 2
    with pytest.raises(backend.ModernWebUIError):
        backend.report_file(backend._report_token(html / "symlink.html", root))

    stat = report_archive.artifact_at
    observed = []

    def track_files(fd, parts):
        observed.append(parts)
        return stat(fd, parts)

    monkeypatch.setattr(report_archive, "artifact_at", track_files)
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    listing = mcp_reports.call("list_reports", {"limit": 1}, actor)
    row = listing["items"][0]
    assert row["title"] == "Synthetic report"
    assert row["formats"] == ["markdown", "html", "manifest"]
    assert {parts[1] for parts in observed} == {"markdown", "manifest"}
    observed.clear()
    next_page = mcp_reports.call("list_reports", {"limit": 1, "cursor": listing["next_cursor"]}, actor)
    assert next_page["items"][0]["title"] == "Legacy v1 report"
    assert {parts[-1] for parts in observed} == {
        f"{stem}.html", f"{stem}.md", f"{stem}.json", "ARXIV_Report_2026-12-02_12-00-00.html",
    }
    observed.clear()

    markdown.write_text("# Synthetic report\n\nChanged externally.")
    with monkeypatch.context() as direct:
        direct.setattr(mcp_reports, "_indexed_archive", lambda *_: pytest.fail("Known ID walked the archive"))
        content = mcp_reports.call("read_report", {"report_id": row["report_id"], "view": "markdown"}, actor)
    assert "Changed externally" in content["text"]
    assert {parts[-1] for parts in observed} == {f"{stem}{suffix}" for suffix in (".md", ".html", ".json")}

    markdown.unlink()
    content = mcp_reports.call("read_report", {"report_id": row["report_id"]}, actor)
    assert content["report"]["formats"] == ["html", "manifest"]
    (html / "ARXIV_Report_2026-12-04_12-00-00.html").write_text("<h1>Added externally</h1>")
    with pytest.raises(McpError) as stale:
        mcp_reports.call("list_reports", {"limit": 1, "cursor": listing["next_cursor"]}, actor)
    assert stale.value.code == "STALE_CURSOR"


def test_archive_catalog_reuses_rows_across_pages_and_reprojects_only_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    known = set()
    monkeypatch.setattr(mcp_reports, "_known_supplements", lambda: known)
    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", 0)
    monkeypatch.setattr(mcp_reports, "_METADATA_CACHE", OrderedDict())
    monkeypatch.setattr(mcp_reports, "_METADATA_CACHE_LIMIT", 1)
    folder = tmp_path / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)

    def write_report(day, title):
        path = folder / f"ARXIV_Report_2026-12-{day:02d}_12-00-00.md"
        path.write_text(f"# {title}")
        return path

    original = [write_report(index, f"Fixture {index}") for index in (1, 2, 3)]
    metadata = mcp_reports._metadata
    sort_rows = mcp_reports._sort_rows
    projected, sorts = [], []

    def track_metadata(root, report, known_supplements):
        projected.append(report.relative[-1])
        return metadata(root, report, known_supplements)

    def track_sort(rows, order):
        sorts.append(order)
        sort_rows(rows, order)

    monkeypatch.setattr(mcp_reports, "_metadata", track_metadata)
    monkeypatch.setattr(mcp_reports, "_sort_rows", track_sort)
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    list_args = {"limit": 1}
    first = mcp_reports.call("list_reports", list_args, actor)
    assert [row["title"] for row in first["items"]] == ["Fixture 3"]
    assert len(projected) == 3 and sorts == ["date_desc"]
    projected.clear()
    mcp_reports.call("list_reports", {**list_args, "cursor": first["next_cursor"]}, actor)
    assert projected == [] and sorts == ["date_desc"]

    changed = write_report(3, "Updated fixture")
    added = write_report(4, "New fixture")
    with pytest.raises(McpError) as stale:
        mcp_reports.call("list_reports", {**list_args, "cursor": first["next_cursor"]}, actor)
    assert stale.value.code == "STALE_CURSOR" and projected == []
    refreshed = mcp_reports.call("list_reports", list_args, actor)
    assert [row["title"] for row in refreshed["items"]] == ["New fixture"]
    assert set(projected) == {changed.stem, added.stem}

    projected.clear()
    known.add(original[0].relative_to(tmp_path).as_posix().casefold())
    supplement, = mcp_reports.call("list_reports", {"kind": "supplement"}, actor)["items"]
    assert supplement["title"] == "Fixture 1"
    assert projected == [original[0].stem]


def test_supplement_mapping_reuses_sqlite_revision_and_refreshes_after_restore(tmp_path, monkeypatch):
    db_path = tmp_path / "ledger.sqlite"
    archive = tmp_path / "archive"
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: archive)
    monkeypatch.setattr(mcp_reports.backend, "configured_db_path", lambda: db_path)
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-supplement-key")
    cache = mcp_reports._SupplementCache()
    monkeypatch.setattr(mcp_reports, "_SUPPLEMENTS", cache)
    folder = archive / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)
    references = []
    for day in (1, 2):
        artifact = folder / f"ARXIV_Report_2026-12-{day:02d}_12-00-00.md"
        artifact.write_text(f"# Fixture {day}\n\nArchive text.\n")
        references.append("data/reports/" + artifact.relative_to(archive).as_posix())
    scans = []
    load = mcp_reports._load_known_supplements

    def tracked_load(connection):
        scans.append(connection)
        return load(connection)

    monkeypatch.setattr(mcp_reports, "_load_known_supplements", tracked_load)
    actor = {"token_id": "fixture", "scopes": ["reports:read"]}
    with closing(sqlite3.connect(db_path)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        with writer:
            writer.execute("CREATE TABLE daily_runs (run_kind TEXT, report_paths_json TEXT)")
            writer.execute("INSERT INTO daily_runs VALUES ('supplement', ?)",
                           (json.dumps({"markdown": references[0]}),))

        first = mcp_reports.call("list_reports", {"limit": 1}, actor)
        row, = first["items"]
        assert row["title"] == "Fixture 2" and row["kind"] == "daily"
        second = mcp_reports.call("list_reports", {"limit": 1, "cursor": first["next_cursor"]}, actor)
        assert second["items"][0]["kind"] == "supplement"
        reader = {"report_id": row["report_id"], "view": "markdown", "max_chars": 6}
        content = mcp_reports.call("read_report", reader, actor)
        assert content["next_cursor"]
        mcp_reports.call("read_report", {**reader, "cursor": content["next_cursor"]}, actor)
        assert len(scans) == 1

        with writer:
            writer.execute("UPDATE daily_runs SET report_paths_json = ?",
                           (json.dumps({"markdown": references[1]}),))
        with pytest.raises(McpError) as stale:
            mcp_reports.call("list_reports", {"limit": 1, "cursor": first["next_cursor"]}, actor)
        assert stale.value.code == "STALE_CURSOR"
        assert mcp_reports.call("read_report", reader, actor)["report"]["kind"] == "supplement"
        assert len(scans) == 2 and scans[0] is scans[1]
        assert writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0

    replacement = tmp_path / "replacement.sqlite"
    with closing(sqlite3.connect(replacement)) as legacy, legacy:
        legacy.execute("CREATE TABLE daily_runs (run_id TEXT)")
    replacement.replace(db_path)
    assert mcp_reports.call("read_report", reader, actor)["report"]["kind"] == "daily"
    assert len(scans) == 3 and scans[2] is not scans[1]
    assert mcp_reports._known_supplements() == frozenset() and len(scans) == 3
    db_path.unlink()
    assert mcp_reports._known_supplements() == frozenset() and not db_path.exists()
    assert cache._connection is None


def test_supplement_mapping_returns_large_snapshot_without_retaining_it(tmp_path, monkeypatch):
    db_path = tmp_path / "ledger.sqlite"
    with closing(sqlite3.connect(db_path)) as writer, writer:
        writer.execute("CREATE TABLE daily_runs (run_kind TEXT, report_paths_json TEXT)")
        writer.execute("""INSERT INTO daily_runs VALUES ('supplement', '{"markdown":"reports/sample.md"}')""")
    monkeypatch.setattr(mcp_reports, "_SUPPLEMENT_CACHE_BYTES", 1)
    cache = mcp_reports._SupplementCache()
    try:
        first = cache.read(db_path)
        second = cache.read(db_path)
        assert first == second == {"sample.md"}
        assert first is not second and cache._version is None
    finally:
        cache._reset()


def test_relevance_pages_reuse_rankings_and_validate_archive_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-relevance-key")
    monkeypatch.setattr(mcp_reports, "_RANKING_CACHE_LIMIT", 2)
    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", float("inf"))
    folder = tmp_path / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)
    paths = []
    for day, title in enumerate(("Quantum memory", "Fixture 2", "Fixture 3"), 1):
        path = folder / f"ARXIV_Report_2026-12-{day:02d}_12-00-00.md"
        path.write_text(f"# {title}\n\nQuantum memory experiment.\n")
        paths.append(path)

    calls = []
    real_search_body = mcp_reports._search_body

    def tracked_body(root, report):
        calls.append(report.report_id)
        return real_search_body(root, report)

    monkeypatch.setattr(mcp_reports, "_search_body", tracked_body)
    actor = {"token_id": "fixture", "scopes": ["reports:read"]}
    args = {"keywords": ["quantum"], "sort": "relevance", "limit": 1}
    first = mcp_reports.call("search_reports", args, actor)
    assert first["items"][0]["title"] == "Quantum memory"
    assert first["items"][0]["relevance"] == 2
    assert first["scanned"] == len(calls) == 3
    calls.clear()
    second = mcp_reports.call("search_reports", {**args, "cursor": first["next_cursor"]}, actor)
    assert second["items"][0]["title"] == "Fixture 3"
    third = mcp_reports.call("search_reports", {**args, "cursor": second["next_cursor"]}, actor)
    assert third["items"][0]["title"] == "Fixture 2" and third["next_cursor"] is None
    assert third["scanned"] == first["scanned"] and calls == []

    for word in ("memory", "experiment"):
        mcp_reports.call("search_reports", {**args, "keywords": [word]}, actor)
    assert len(mcp_reports._archive_cache(tmp_path).catalog._rankings) == 2
    calls.clear()
    continuation = {**args, "cursor": first["next_cursor"]}
    rebuilt = mcp_reports.call("search_reports", continuation, actor)
    assert rebuilt["items"] == second["items"] and rebuilt["next_cursor"]
    assert calls == []

    paths[-1].write_text("# Fixture 3\n\nRevised archive text.\n")
    with pytest.raises(McpError) as stale:
        mcp_reports.call("search_reports", continuation, actor)
    assert stale.value.code == "STALE_CURSOR" and calls == []

    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", 0)
    refreshed = mcp_reports.call("search_reports", args, actor)
    refreshed = mcp_reports.call("search_reports", {**args, "cursor": refreshed["next_cursor"]}, actor)
    assert refreshed["items"][0]["title"] == "Fixture 2" and refreshed["next_cursor"] is None
    with pytest.raises(McpError) as stale:
        mcp_reports.call("search_reports", continuation, actor)
    assert stale.value.code == "STALE_CURSOR"


@pytest.mark.parametrize("field", ["body", "title"])
@pytest.mark.parametrize("was_match", [False, True])
@pytest.mark.parametrize("sort", ["relevance", "date_desc"])
def test_report_cursor_rejects_in_place_edits_outside_requested_page(tmp_path, monkeypatch, field, was_match, sort):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", frozenset)
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-relevance-key")
    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", float("inf"))
    folder = tmp_path / "daily_research" / "markdown" / "arxiv"
    folder.mkdir(parents=True)

    def write_report(day, matches):
        term = "Spectral " if matches else "Other "
        title = f"{term if field == 'title' else ''}Fixture {day}"
        body = f"{term if field == 'body' else ''}measurements."
        path = folder / f"ARXIV_Report_2026-12-{day:02d}_12-00-00.md"
        path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")

    write_report(1, was_match)
    write_report(2, True)
    write_report(3, True)
    stamp = report_archive.file_revision(folder.stat())
    actor = {"token_id": "fixture", "scopes": ["reports:read"]}
    args = {"keywords": ["spectral"], "field": field, "sort": sort, "limit": 1}
    first = mcp_reports.call("search_reports", args, actor)
    assert first["items"][0]["title"].endswith("Fixture 3")
    continuation = {**args, "cursor": first["next_cursor"]}
    second = mcp_reports.call("search_reports", continuation, actor)
    assert second["items"][0]["title"].endswith("Fixture 2")
    if sort == "date_desc":
        tail = mcp_reports.call("search_reports", {**args, "cursor": second["next_cursor"]}, actor)
        assert bool(tail["items"]) is was_match
    else:
        assert bool(second["next_cursor"]) is was_match

    write_report(1, not was_match)
    assert report_archive.file_revision(folder.stat()) == stamp
    with pytest.raises(McpError) as stale:
        mcp_reports.call("search_reports", continuation, actor)
    assert stale.value.code == "STALE_CURSOR"

    refreshed = mcp_reports.call("search_reports", args, actor)
    second = mcp_reports.call("search_reports", {**args, "cursor": refreshed["next_cursor"]}, actor)
    assert second["items"][0]["title"].endswith("Fixture 2")
    if sort == "date_desc":
        tail = mcp_reports.call("search_reports", {**args, "cursor": second["next_cursor"]}, actor)
        assert bool(tail["items"]) is (not was_match)
    else:
        assert bool(second["next_cursor"]) is (not was_match)


def test_report_chunks_reuse_body_and_manifest_but_revalidate_access(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    base = tmp_path / "daily_research"
    stem = "ARXIV_Report_2026-12-03_12-00-00"
    markdown = base / "markdown" / f"{stem}.md"
    manifest = base / "manifest" / f"{stem}.json"
    for path in (markdown, manifest):
        path.parent.mkdir(parents=True)
    raw = "# Synthetic report\n\nThe inter*fero*meter remained stable."
    markdown.write_text(raw)

    def write_manifest(first):
        manifest.write_text(json.dumps({
            "schema_version": "1", "report": {"title": "Synthetic report"},
            "papers": [{"title": first}, {"title": "Paper two"}],
        }))

    write_manifest("Paper one")
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    row, = mcp_reports.call("list_reports", {}, actor)["items"]
    read_bytes = mcp_reports._read_bytes
    render = mcp_reports._visible_report
    decode = mcp_reports._decode_manifest
    full_reads, rendered, parsed = [], [], []

    def track_read(root, artifact, limit, *, prefix=False):
        if not prefix:
            full_reads.append(artifact.parts[-1])
        return read_bytes(root, artifact, limit, prefix=prefix)

    def track_render(value, fmt, **options):
        if options["include_heading"]:
            rendered.append(fmt)
        return render(value, fmt, **options)

    def track_manifest(value):
        parsed.append(True)
        return decode(value)

    monkeypatch.setattr(mcp_reports, "_read_bytes", track_read)
    monkeypatch.setattr(mcp_reports, "_visible_report", track_render)
    monkeypatch.setattr(mcp_reports, "_decode_manifest", track_manifest)
    identity = {"report_id": row["report_id"]}
    text_args = {**identity, "max_chars": 12}
    text = mcp_reports.call("read_report", text_args, actor)
    continuation = {**text_args, "cursor": text["next_cursor"]}
    text_next = mcp_reports.call("read_report", continuation, actor)
    assert text["text"] + text_next["text"] == "Synthetic report\nThe interferometer remained stable."[:24]
    assert full_reads == [markdown.name] and rendered == ["markdown"]
    raw_args = {**text_args, "view": "markdown"}
    raw_first = mcp_reports.call("read_report", raw_args, actor)
    raw_next = mcp_reports.call("read_report", {**raw_args, "cursor": raw_first["next_cursor"]}, actor)
    assert raw_first["text"] + raw_next["text"] == raw[:24]
    assert full_reads == [markdown.name]

    manifest_args = {**identity, "view": "manifest", "limit": 1}
    first = mcp_reports.call("read_report", manifest_args, actor)
    following = {**manifest_args, "cursor": first["next_cursor"]}
    second = mcp_reports.call("read_report", following, actor)
    assert [page["manifest"]["papers"][0]["title"] for page in (first, second)] == ["Paper one", "Paper two"]
    assert full_reads == [markdown.name, manifest.name] and parsed == [True]
    with pytest.raises(McpError) as other_actor:
        mcp_reports.call("read_report", following, {**actor, "token_id": "another-fixture"})
    assert other_actor.value.code == "STALE_CURSOR"

    def deny_artifact(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Synthetic denial")

    with monkeypatch.context() as denied:
        denied.setattr(report_archive, "open_artifact", deny_artifact)
        with pytest.raises(McpError) as inaccessible:
            mcp_reports.call("read_report", continuation, actor)
        assert inaccessible.value.code == "ARCHIVE_UNAVAILABLE"

    write_manifest("Revised paper")
    with pytest.raises(McpError) as stale:
        mcp_reports.call("read_report", following, actor)
    assert stale.value.code == "STALE_CURSOR"
    revised = mcp_reports.call("read_report", manifest_args, actor)
    assert revised["manifest"]["papers"][0]["title"] == "Revised paper"
    assert full_reads == [markdown.name, manifest.name, manifest.name] and parsed == [True, True]


def test_content_cache_limits_entries_and_decoded_unicode_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_reports, "_known_supplements", set)
    monkeypatch.setattr(mcp_reports, "_CONTENT_CACHE", OrderedDict())
    monkeypatch.setattr(mcp_reports, "_CONTENT_CACHE_WEIGHT", 0)
    monkeypatch.setattr(mcp_reports, "_CONTENT_CACHE_LIMIT", 1)
    monkeypatch.setattr(mcp_reports, "_CONTENT_CACHE_BYTES", 1024)
    folder = tmp_path / "daily_research" / "markdown"
    folder.mkdir(parents=True)
    for index, content in enumerate(("# Small A", "# Small B", "# 😀" + "a" * 300), start=1):
        (folder / f"ARXIV_Report_2026-12-0{index}_12-00-00.md").write_text(content, encoding="utf-8")
    actor = {"token_id": "synthetic", "scopes": ["reports:read"]}
    rows = list(reversed(mcp_reports.call("list_reports", {}, actor)["items"]))
    read_bytes = mcp_reports._read_bytes
    reads = []

    def track(root, artifact, limit, *, prefix=False):
        if not prefix:
            reads.append(artifact.parts[-1])
        return read_bytes(root, artifact, limit, prefix=prefix)

    monkeypatch.setattr(mcp_reports, "_read_bytes", track)

    def read(index):
        return mcp_reports.call("read_report", {"report_id": rows[index]["report_id"], "view": "markdown"}, actor)["text"]

    assert read(0) == read(0) == "# Small A" and len(reads) == 1
    assert read(1) == "# Small B" and len(reads) == 2
    assert read(0) == "# Small A" and len(reads) == 3
    assert read(2) == read(2) == "# 😀" + "a" * 300 and len(reads) == 5
    assert read(0) == "# Small A" and len(reads) == 5
    assert len(mcp_reports._CONTENT_CACHE) == 1


def test_markdown_metadata_reads_reference_headings_and_legacy_timestamps():
    heading = "# A [synthetic title][archive]\n\n[archive]: https://example.invalid\n"
    assert mcp_reports._text_header(heading, "markdown", need_timestamp=False) == ("A synthetic title", None)
    legacy = "# Legacy **report**\n\n> **Generated at**: 2026-12-01 12:05:00"
    title, timestamp = mcp_reports._text_header(legacy, "markdown", need_timestamp=True)
    assert title == "Legacy report"
    assert timestamp.startswith("2026-12-01T12:05:00")
