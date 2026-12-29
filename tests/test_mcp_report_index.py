"""Exercise persistent MCP body search against synthetic report archives."""

from contextlib import closing, nullcontext
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from modern_webui import mcp_common, mcp_report_index, mcp_reports
from modern_webui.mcp_common import McpError

_ACTOR = {"token_id": "fixture", "scopes": ["reports:read"]}


@pytest.fixture
def report_search(tmp_path, monkeypatch):
    root, state = tmp_path / "archive", tmp_path / "search-state"
    monkeypatch.setattr(mcp_reports, "_archive_root", lambda: root)
    monkeypatch.setattr(mcp_reports, "_known_supplements", frozenset)
    monkeypatch.setattr(mcp_reports, "_report_index_state", lambda: state)
    monkeypatch.setattr(mcp_common, "_cursor_key", lambda: b"synthetic-report-index-key")
    return root, state


def _report(root, day, title, body):
    folder = root / "daily_research" / "html" / "arxiv"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"ARXIV_Report_2026-12-{day:02d}_12-00-00.html"
    path.write_text(f"<h1>{title}</h1><p>{body}</p>", encoding="utf-8")
    return path


def _search(**args):
    return mcp_reports.call("search_reports", args, _ACTOR)


def test_relevance_continues_after_restart_beyond_time_order_scan_budget(report_search, monkeypatch):
    root, state = report_search
    monkeypatch.setattr(mcp_reports, "_MAX_ARTIFACT_BYTES", 4096)
    monkeypatch.setattr(mcp_reports, "_SEARCH_BYTES_PER_PAGE", 1024)
    _report(root, 1, "Spectral fixture", "low noise " * 200 + " spectral measurement")
    _report(root, 2, "Newer fixture", "high noise " * 200 + " spectral measurement")
    _report(root, 3, "Oversized fixture", "oversized " * 500)
    folder = root / "daily_research" / "manifest" / "arxiv"
    folder.mkdir(parents=True)
    (folder / "ARXIV_Report_2026-12-04_12-00-00.json").write_text(
        '{"schema_version":"1","mode":"daily_research","report":{"title":"Broken fixture"},"papers":[',
        encoding="utf-8",
    )
    args = {"keywords": ["spectral"], "sort": "relevance", "limit": 1}
    first = _search(**args)
    assert [(row["title"], row["relevance"]) for row in first["items"]] == [("Spectral fixture", 2)]
    assert (first["scanned"], first["skipped_unreadable"]) == (4, 2)
    assert first["next_cursor"]

    date_page = _search(keywords=["spectral"], sort="date_desc")
    assert [row["title"] for row in date_page["items"]] == ["Newer fixture"]
    assert (date_page["scanned"], date_page["skipped_unreadable"]) == (3, 2)
    assert date_page["next_cursor"]
    title_page = _search(keywords=["oversized"], field="all", sort="relevance")
    assert [row["title"] for row in title_page["items"]] == ["Oversized fixture"]
    assert title_page["skipped_unreadable"] == 2

    script = """
from contextlib import redirect_stdout
import json
from pathlib import Path
import sys

with redirect_stdout(sys.stderr):
    from modern_webui import mcp_common, mcp_reports

mcp_reports._archive_root = lambda: Path(sys.argv[1])
mcp_reports._known_supplements = frozenset
mcp_reports._report_index_state = lambda: Path(sys.argv[2])
mcp_reports._MAX_ARTIFACT_BYTES = 4096
mcp_common._cursor_key = lambda: b"synthetic-report-index-key"

def unexpected_projection(*args):
    raise AssertionError("A persisted body was projected again")

mcp_reports._search_body = unexpected_projection
print(json.dumps(mcp_reports.call("search_reports", json.loads(sys.argv[3]), json.loads(sys.argv[4]))))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(root), str(state),
         json.dumps({**args, "cursor": first["next_cursor"]}), json.dumps(_ACTOR)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    second = json.loads(result.stdout)
    assert [(row["title"], row["relevance"]) for row in second["items"]] == [("Newer fixture", 1)]
    assert (second["scanned"], second["skipped_unreadable"]) == (4, 2)
    assert second["next_cursor"] is None


@pytest.mark.parametrize("with_trigram", [True, False])
def test_index_matches_exact_title_body_unicode_and_literal_search(report_search, monkeypatch, with_trigram):
    if with_trigram and not mcp_report_index._supports_trigram():
        pytest.skip("SQLite trigram tokenizer is unavailable")
    monkeypatch.setattr(mcp_report_index, "_supports_trigram", lambda: with_trigram)
    root, state = report_search
    _report(root, 1, "Straße fixture", 'Ｑuantum　memory C++ [x] a"b 激光測量 '
            '<a href="/synthetic-hidden-destination">calibration</a>')
    _report(root, 2, "Other fixture", 'STRASSE quantum memory C++ [x] a"b 激光測量 withdrawn')
    _report(root, 3, "Straße boundary fixture", "prequantum memory measurements")
    _report(root, 4, "NUL fixture", 'prefix\x00 C++ [x] a"b quantum memory')
    requests = (
        {"keywords": ["ＳＴＲＡＳＳＥ"], "query": '"quantum memory"', "exclude": ["withdrawn"]},
        {"body": {"match": "any", "keywords": ["量", "C++"], "exclude": ["withdrawn"]}},
        {"body": {"keywords": ["C++", "[x]", 'a"b'], "exclude": ["withdrawn"]}},
        {"body": {"exclude": ["withdrawn", "synthetic-hidden-destination"]}},
        {"field": "title", "keywords": ["straße"], "body": {"match": "any", "keywords": ["光測", "ignored"]}},
    )
    with monkeypatch.context() as exact:
        exact.setattr(mcp_reports, "_search_index", lambda *_: nullcontext())
        expected = [_search(**args, sort="relevance") for args in requests]
    assert [[row["title"] for row in page["items"]] for page in expected] == [
        ["Straße fixture"],
        ["Straße fixture", "NUL fixture"],
        ["NUL fixture", "Straße fixture"],
        ["NUL fixture", "Straße boundary fixture", "Straße fixture"],
        ["Straße fixture"],
    ]

    _search(body={"exclude": ["fixture-query-marker"]}, sort="relevance")
    monkeypatch.setattr(mcp_reports, "_search_body", lambda *_: pytest.fail("Persisted body was projected again"))
    assert [_search(**args, sort="relevance") for args in requests] == expected
    (database,) = state.glob("*/*.sqlite3")
    with closing(sqlite3.connect(database)) as db:
        bodies = db.execute("SELECT body, indexed FROM report_bodies").fetchall()
    assert all(
        "synthetic-hidden-destination" not in body and "fixture-query-marker" not in body for body, _ in bodies
    )
    assert sum(indexed for _, indexed in bodies) == (3 if with_trigram else 0)


def test_changed_artifact_and_rotated_archive_replace_stale_index_entries(report_search, monkeypatch):
    root, state = report_search
    changed = _report(root, 1, "Old fixture", "old needle")
    _report(root, 2, "Newer fixture", "original needle")
    args = {"field": "body", "keywords": ["needle"], "sort": "relevance", "limit": 1}
    first = _search(**args)
    assert [row["title"] for row in first["items"]] == ["Newer fixture"]
    continuation = {**args, "cursor": first["next_cursor"]}

    projected = []
    real_search_body = mcp_reports._search_body

    def track(fd, report):
        projected.append(report.relative[-1])
        return real_search_body(fd, report)

    monkeypatch.setattr(mcp_reports, "_search_body", track)
    observed = changed.stat()
    _report(root, 1, "Old fixture", "new signal")
    os.utime(changed, ns=(observed.st_atime_ns, observed.st_mtime_ns))
    with pytest.raises(McpError) as stale:
        _search(**continuation)
    assert stale.value.code == "STALE_CURSOR" and projected == []
    assert [row["title"] for row in _search(**{**args, "keywords": ["signal"]})["items"]] == ["Old fixture"]
    assert projected == [changed.stem]

    root.rename(root.with_name("retired-archive"))
    _report(root, 2, "Replacement fixture", "rotated needle")
    assert [row["title"] for row in _search(**args)["items"]] == ["Replacement fixture"]
    with pytest.raises(McpError) as stale:
        _search(**continuation)
    assert stale.value.code == "STALE_CURSOR"
    (database,) = state.glob("*/*.sqlite3")
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT body FROM report_bodies").fetchall() == [("rotated needle",)]


def test_report_search_works_when_the_private_index_directory_is_unavailable(report_search):
    root, state = report_search
    _report(root, 1, "Fixture", "searchable measurement")
    state.mkdir()
    elsewhere = state.with_name("other-state")
    elsewhere.mkdir()
    (state / mcp_report_index._INDEX_DIRECTORY).symlink_to(elsewhere, target_is_directory=True)
    result = _search(field="body", keywords=["searchable"], sort="relevance")
    assert [row["title"] for row in result["items"]] == ["Fixture"]
    assert not list(elsewhere.iterdir())
