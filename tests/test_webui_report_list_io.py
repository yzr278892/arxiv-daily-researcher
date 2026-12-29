"""Regression tests for report archive listing I/O and freshness."""

import os
from pathlib import Path
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from modern_webui import app as modern_app
from modern_webui import backend, report_archive
from utils.daily_research_store import DailyResearchStore


@pytest.mark.parametrize("warm_store", [False, True])
def test_report_html_remains_available_with_corrupt_sqlite(tmp_path, monkeypatch, warm_store):
    root = tmp_path / "reports"
    archive = root / "daily_research" / "html" / "arxiv"
    archive.mkdir(parents=True)
    reports = {
        "daily": "<title>Daily report</title><p>Archived paper</p>",
        "other": "<title>Supplement Report</title><p>Archived supplement</p>",
    }
    for index, content in enumerate(reports.values()):
        (archive / f"arxiv_Report_2026-09-0{index + 1}_12-00-00.html").write_text(content)

    ledger = tmp_path / "daily_research.db"
    monkeypatch.setattr(backend, "configured_db_path", lambda _config: ledger)
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    monkeypatch.setattr(modern_app, "read_env", lambda: {"WEBUI_AUTH_ENABLED": "false"})
    backend._invalidate_runtime_caches()

    with TestClient(modern_app.app, raise_server_exceptions=False) as client:
        url = "/api/reports?group_limit=50"
        if warm_store:
            store = DailyResearchStore(ledger)
            assert client.get(url).status_code == 200
            # Simulate a ledger whose supplemental-report index cannot be read
            # even though the process already has a store for this file.
            with store._connect() as connection:
                connection.execute("DROP TABLE daily_runs")
        else:
            damaged_content = b"not a SQLite database"
            ledger.write_bytes(damaged_content)

        listing = client.get(url)
        assert listing.status_code == 200
        for group, content in reports.items():
            (report,) = listing.json()[group]
            detail = client.get(f"/api/reports/{report['id']}/detail")
            assert detail.status_code == 200
            assert detail.json() == report
            preview = client.get(f"/api/reports/{report['id']}/file")
            assert preview.status_code == 200
            assert preview.text == content
            assert preview.headers["Content-Security-Policy"] == "sandbox"
        if not warm_store:
            assert ledger.read_bytes() == damaged_content


def test_report_listing_reads_only_visible_legacy_html_prefixes(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    html = root / "daily_research" / "html"
    visible = html / "arxiv" / "arxiv_Report_2026-09-01_12-00-00.html"
    known = html / "arxiv" / "arxiv_Report_2026-09-01_13-00-00.html"
    hidden = html / "openalex" / "OpenAlex_Report_2026-09-01_14-00-00.html"
    markdown = (
        root / "daily_research" / "markdown" / "arxiv" / visible.with_suffix(".md").name
    )
    for path in (visible, known, hidden, markdown):
        path.parent.mkdir(parents=True, exist_ok=True)
    visible.write_text("<title>Daily report</title>" + "x" * 262_144, encoding="utf-8")
    known.write_text("<title>Daily report</title>", encoding="utf-8")
    hidden.write_text("<title>Supplement Report</title>", encoding="utf-8")
    markdown.write_text("# Supplement Report\n", encoding="utf-8")

    store = Mock()
    store.supplement_report_paths.return_value = [f"data/reports/{known.relative_to(root).as_posix()}"]
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", lambda: store)
    monkeypatch.setattr(
        backend, "_report_source_labels", lambda: {"arxiv": "arXiv", "openalex": "OpenAlex"}
    )
    reads = []
    read_header = backend.legacy_supplement_marked

    def track_header(header, **kwargs):
        reads.append(len(header))
        return read_header(header, **kwargs)

    monkeypatch.setattr(backend, "legacy_supplement_marked", track_header)

    first = backend.list_reports()
    assert [row["name"] for row in first["daily"]] == [visible.name]
    assert [row["name"] for row in first["other"]] == [known.name]
    assert first["daily"][0]["size_bytes"] == visible.stat().st_size
    assert first["daily"][0]["source_label"] == "arXiv"
    assert backend.list_reports() == first
    assert reads == [131_072]

    all_sources = backend.list_reports(show_non_arxiv=True)
    assert [row["name"] for row in all_sources["other"]] == [hidden.name, known.name]
    assert all_sources["other"][0]["source_label"] == "OpenAlex"
    assert reads == [131_072, hidden.stat().st_size]

    store.supplement_report_paths.return_value = []
    assert [row["name"] for row in backend.list_reports()["daily"]] == [
        known.name, visible.name,
    ]


def test_report_directory_cache_skips_html_stats_until_validation(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    daily = root / "daily_research" / "html" / "arxiv"
    daily.mkdir(parents=True)
    first = daily / "arxiv_Report_2026-09-01_12-00-00.html"
    first.write_text("<title>Daily report</title>", encoding="utf-8")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    backend._invalidate_runtime_caches()

    original_stat = report_archive.artifact_at
    original_scandir = os.scandir
    html_stats = []
    directory_scans = []
    # Exercise the steady state after directory timestamps have settled.
    monkeypatch.setattr(report_archive, "TIMESTAMP_GRACE_NS", 0)

    def track_scandir(path):
        directory_scans.append(path)
        return original_scandir(path)

    def track_stat(fd, parts):
        if parts[-1].endswith(".html"):
            html_stats.append(parts[-1])
        return original_stat(fd, parts)

    monkeypatch.setattr(report_archive, "artifact_at", track_stat)
    monkeypatch.setattr(os, "scandir", track_scandir)
    assert len(backend.list_reports()["daily"]) == 1
    assert html_stats
    assert directory_scans
    html_stats.clear()
    directory_scans.clear()

    assert backend.list_reports()["daily"][0]["name"] == first.name
    assert html_stats == []
    assert directory_scans == []

    added = daily / "arxiv_Report_2026-09-02_12-00-00.html"
    added.write_text("<title>Daily report</title>", encoding="utf-8")
    assert len(backend.list_reports()["daily"]) == 2
    assert html_stats == [added.name]
    added.unlink()

    first.write_text("<title>Supplement Report</title>", encoding="utf-8")
    assert backend.list_reports()["daily"][0]["name"] == first.name
    assert backend.list_reports(refresh=True)["daily"] == []
    assert backend.list_reports(refresh=True)["other"][0]["name"] == first.name

    second = daily / "arxiv_Report_2026-09-02_12-00-00.html"
    second.write_text("<title>Daily report</title>", encoding="utf-8")
    assert {row["name"] for row in backend.list_reports()["daily"]} == {second.name}
    assert len(backend.list_reports()["other"]) == 1



def test_report_added_with_same_directory_revision_appears_immediately(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    archive = root / "daily_research" / "html" / "arxiv"
    archive.mkdir(parents=True)
    first = archive / "arxiv_Report_2026-09-01_12-00-00.html"
    first.write_text("<title>Daily report</title>", encoding="utf-8")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})

    # Some filesystems report the same metadata for two writes in one tick.
    read_revision = report_archive._directory_revision
    with report_archive.directory_fd(None, archive.parts[1:]) as fd:
        same_tick = read_revision(fd)

    def same_tick_revision(fd):
        revision = read_revision(fd)
        return same_tick if revision[:2] == same_tick[:2] else revision

    monkeypatch.setattr(report_archive, "_directory_revision", same_tick_revision)
    assert backend.report_directory_page()["group_totals"] == {"daily:arxiv": 1}
    second = archive / "arxiv_Report_2026-09-02_12-00-00.html"
    second.write_text("<title>Daily report</title>", encoding="utf-8")
    assert backend.report_directory_page()["group_totals"] == {"daily:arxiv": 2}


def test_report_refresh_reuses_metadata_past_legacy_cache_limit(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    archive = root / "daily_research" / "html" / "arxiv"
    archive.mkdir(parents=True)
    reports = [archive / f"arxiv_Report_2026-09-0{day}_12-00-00.html" for day in range(1, 7)]
    for report in reports:
        report.write_text("<title>Daily report</title>", encoding="utf-8")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    monkeypatch.setattr(backend, "_LEGACY_SUPPLEMENT_CACHE", {})
    monkeypatch.setattr(backend, "_LEGACY_SUPPLEMENT_CACHE_LIMIT", 3)

    open_report = report_archive.open_artifact
    reads = []

    def track_reads(fd, parts, stamp=None):
        if parts[-1].endswith(".html"):
            reads.append(root.joinpath(*parts))
        return open_report(fd, parts, stamp)

    monkeypatch.setattr(report_archive, "open_artifact", track_reads)
    first = backend.report_directory_page()
    assert set(reads) == set(reports)
    assert len(backend._LEGACY_SUPPLEMENT_CACHE) == 3

    reads.clear()
    assert backend.report_directory_page(refresh=True) == first
    assert reads == []

    new_report = archive / "old_archive" / "arxiv_Report_2026-09-07_12-00-00.html"
    new_report.parent.mkdir()
    new_report.write_text("<title>Daily report</title>", encoding="utf-8")
    added = backend.report_directory_page()
    assert added["category_totals"]["daily"] == 7
    assert reads == [new_report]

    reads.clear()
    reports[0].write_text("<title>Supplement Report</title>", encoding="utf-8")
    refreshed = backend.report_directory_page(refresh=True)
    assert refreshed["category_totals"] == {"daily": 6, "trend": 0, "other": 1}
    assert reads == [reports[0]]

    reads.clear()
    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", 0)
    reports[1].write_text("<title>Supplement Report</title>", encoding="utf-8")
    revalidated = backend.report_directory_page()
    assert revalidated["category_totals"] == {"daily": 5, "trend": 0, "other": 2}
    assert reads == [reports[1]]


def test_report_directory_pages_preserve_totals_and_group_order(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    daily = root / "daily_research" / "html" / "arxiv"
    daily.mkdir(parents=True)
    names = [f"arxiv_Report_2026-09-{day:02d}_12-00-00.html" for day in range(1, 13)]
    for name in reversed(names):
        (daily / name).write_text("<title>Daily report</title>", encoding="utf-8")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    backend._invalidate_runtime_caches()

    page = backend.report_directory_page(group_limit=5)
    ordered = list(reversed(names))
    assert len(page["daily"]) == 5
    assert page["category_totals"] == {"daily": 12, "trend": 0, "other": 0}
    assert page["group_totals"] == {"daily:arxiv": 12}
    assert [row["name"] for row in page["daily"]] == ordered[:5]

    remainder = backend.report_directory_page(group="daily:arxiv", offset=5, limit=4)
    assert [row["name"] for row in remainder["items"]] == ordered[5:9]
    assert remainder["total"] == 12
    last = backend.report_directory_page(group="daily:arxiv", offset=9, limit=100)
    assert [row["name"] for row in last["items"]] == ordered[9:]
    assert len(backend.list_reports()["daily"]) == 12

    config = {"report_preload_enabled": True, "report_preload_count": 3}
    monkeypatch.setattr(backend, "flat_config", lambda: config)
    preloaded = backend.report_directory_page()
    assert [row["name"] for row in preloaded["daily"]] == ordered[:3]
    config["report_preload_enabled"] = False
    on_demand = backend.report_directory_page()
    assert [row["name"] for row in on_demand["daily"]] == ordered[:1]
    assert on_demand["group_totals"] == {"daily:arxiv": 12}
    on_demand_remainder = backend.report_directory_page(group="daily:arxiv", offset=1)
    assert [row["name"] for row in on_demand_remainder["items"]] == ordered[1:]


def test_malformed_trend_metadata_is_cached_until_the_sidecar_changes(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    daily = root / "daily_research" / "html" / "arxiv"
    daily.mkdir(parents=True)
    for hour in range(3):
        (daily / f"arxiv_Report_2026-09-01_{hour:02d}-00-00.html").write_text("<title>Daily report</title>")
    html = root / "trend_research" / "html" / "research" / "2026-09-01_2026-09-02.html"
    sidecar = root / "trend_research" / "markdown" / "research" / f"{html.stem}_metadata.json"
    html.parent.mkdir(parents=True)
    sidecar.parent.mkdir(parents=True)
    html.write_text("<title>Trend report</title>")
    sidecar.write_text("{ malformed JSON")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    # Validate file revisions on every request, as after the normal validation interval.
    monkeypatch.setattr(report_archive, "VALIDATION_SECONDS", 0)
    parse = Mock(wraps=backend._trend_report_metadata)
    entry = Mock(wraps=backend._report_archive_entry)
    monkeypatch.setattr(backend, "_trend_report_metadata", parse)
    monkeypatch.setattr(backend, "_report_archive_entry", entry)

    first = backend.report_directory_page(group_limit=1)
    assert first["trend"][0]["metadata"] is None
    assert parse.call_count == 1
    cursor = first["group_cursors"]["daily:arxiv"]
    entry.reset_mock()
    for _ in range(3):
        assert len(backend.report_directory_page(group="daily:arxiv", cursor=cursor)["items"]) == 2
    assert parse.call_count == 1
    assert entry.call_count == 0

    sidecar.write_text('{"keyword":"repaired"}')
    assert backend.report_directory_page(group_limit=1)["trend"][0]["metadata"] == {"keyword": "repaired"}
    assert parse.call_count == 2


def test_report_listing_retries_transient_metadata_io(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    html = root / "trend_research" / "html" / "research" / "2026-09-01_2026-09-02.html"
    sidecar = root / "trend_research" / "markdown" / "research" / f"{html.stem}_metadata.json"
    html.parent.mkdir(parents=True)
    sidecar.parent.mkdir(parents=True)
    html.write_text("<title>Trend report</title>")
    sidecar.write_text('{"keyword":"synthetic"}')
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {})
    open_artifact = report_archive.open_artifact
    read_attempts = 0

    def fail_once(fd, parts, stamp=None):
        nonlocal read_attempts
        if parts[-1] == sidecar.name:
            read_attempts += 1
            if read_attempts == 1:
                raise OSError("synthetic read interruption")
        return open_artifact(fd, parts, stamp)

    monkeypatch.setattr(report_archive, "open_artifact", fail_once)
    assert backend.list_reports()["trend"][0]["metadata"] is None
    assert backend.list_reports()["trend"][0]["metadata"] == {"keyword": "synthetic"}
    assert backend.list_reports()["trend"][0]["metadata"] == {"keyword": "synthetic"}
    assert read_attempts == 2


def test_report_listing_refreshes_trend_metadata(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    stem = "2026-08-01_2026-09-01"
    report = root / "trend_research" / "html" / "research" / f"{stem}.html"
    sidecar = root / "trend_research" / "markdown" / "research" / f"{stem}_metadata.json"
    report.parent.mkdir(parents=True)
    sidecar.parent.mkdir(parents=True)
    report.write_text("<title>Trend report</title>", encoding="utf-8")

    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"research": "Research"})

    first = backend.list_reports()["trend"][0]
    assert first["metadata"] is None
    sidecar.write_text('{"keyword":"synthetic","total_papers":3}', encoding="utf-8")
    assert backend.list_reports(refresh=True)["trend"][0]["metadata"] == {
        "keyword": "synthetic",
        "total_papers": 3,
    }
    sidecar.write_text('{"keyword":"changed","total_papers":35}', encoding="utf-8")
    assert backend.list_reports(refresh=True)["trend"][0]["metadata"] == {
        "keyword": "changed",
        "total_papers": 35,
    }
    sidecar.unlink()
    assert backend.list_reports(refresh=True)["trend"] == [first]


def test_report_selection_preserves_page_boundaries_and_respects_source_filter(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    for source in ("arxiv", "openalex"):
        folder = root / "daily_research" / "html" / source
        folder.mkdir(parents=True)
        for day in range(1, 5):
            (folder / f"{source}_Report_2026-11-0{day}_12-00-00.html").write_text("<title>Synthetic report</title>")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(modern_app, "read_env", lambda: {"WEBUI_AUTH_ENABLED": "false"})

    with TestClient(modern_app.app) as client:
        all_reports = client.get("/api/reports?non_arxiv=1").json()["daily"]
        arxiv = [row for row in all_reports if row["source"] == "arxiv"]
        openalex = [row for row in all_reports if row["source"] == "openalex"]
        first = client.get("/api/reports", params={"group_limit": 1, "selected": arxiv[2]["id"]}).json()
        assert first["daily"] == arxiv[:1]
        assert first["group_totals"] == {"daily:arxiv": 4}
        assert first["selection"] == {"item": arxiv[2], "previous": arxiv[3], "next": arxiv[1]}
        group_page = client.get("/api/reports", params={
            "group": "daily:arxiv", "cursor": first["group_cursors"]["daily:arxiv"],
        }).json()
        assert group_page["items"] == arxiv[1:]
        assert client.get("/api/reports", params={"selected": openalex[2]["id"]}).json() is None
        visible = client.get("/api/reports", params={"selected": openalex[2]["id"], "non_arxiv": 1}).json()
        assert visible == {"item": openalex[2], "previous": openalex[3], "next": openalex[1]}


def test_report_cursor_continues_after_removed_boundary_and_archive_insertions(tmp_path, monkeypatch):
    root = tmp_path / "reports"
    archive = root / "daily_research" / "html" / "arxiv"
    archive.mkdir(parents=True)

    def report(day, time="12-00-00"):
        return archive / f"arxiv_Report_2026-09-{day:02d}_{time}.html"

    for day in range(1, 7):
        report(day).write_text("<title>Synthetic report</title>")
    monkeypatch.setattr(backend, "configured_reports_dir", lambda **_: root)
    monkeypatch.setattr(backend, "open_store", Mock(return_value=None))
    monkeypatch.setattr(backend, "_report_source_labels", lambda: {"arxiv": "arXiv"})
    monkeypatch.setattr(modern_app, "read_env", lambda: {"WEBUI_AUTH_ENABLED": "false"})
    with TestClient(modern_app.app) as client:
        first = client.get("/api/reports", params={"group_limit": 2}).json()
        assert [row["name"] for row in first["daily"]] == [report(day).name for day in (6, 5)]
        group = "daily:arxiv"
        cursor = first["group_cursors"][group]
        report(7).write_text("<title>Newer report</title>")
        report(6).unlink()
        report(5).unlink()
        added = report(4, "10-00-00")
        added.write_text("<title>Older report added externally</title>")

        second = client.get("/api/reports", params={"group": group, "cursor": cursor, "limit": 2}).json()
        assert [row["name"] for row in second["items"]] == [report(4).name, added.name]
        third = client.get("/api/reports", params={"group": group, "cursor": second["next_cursor"]}).json()
        assert [row["name"] for row in third["items"]] == [report(day).name for day in (3, 2, 1)]
        assert third["next_cursor"] is None
        assert client.get("/api/reports", params={"group": "trend:arxiv", "cursor": cursor}).status_code == 400
        assert client.get("/api/reports", params={"group": group, "cursor": "bad"}).status_code == 400
        legacy = client.get("/api/reports", params={"group": group, "offset": 2, "limit": 2}).json()
        assert [row["name"] for row in legacy["items"]] == [added.name, report(3).name]
