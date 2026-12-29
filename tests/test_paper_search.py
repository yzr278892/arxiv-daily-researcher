"""论文检索：元数据匹配、过滤条件与分页。"""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.backup import restore_backup_archive  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.paper_search_index import PaperSearchIndex  # noqa: E402
from utils.run_lock import database_restore_activity_gate  # noqa: E402


def _seed_paper(
    store: DailyResearchStore,
    *,
    paper_id: str,
    title: str,
    authors: list[str],
    completed_at: str,
    total_score: float | None = None,
    qualified: bool | None = None,
    tldr: str = "",
    extracted: list[str] | None = None,
) -> None:
    paper_json = json.dumps(
        {
            "paper_id": paper_id,
            "source": "arxiv",
            "title": title,
            "authors": authors,
            "url": f"https://example.org/{paper_id}",
            "categories": ["cs.LG"],
        },
        ensure_ascii=False,
    )
    score_json = None
    if total_score is not None:
        score_json = json.dumps(
            {
                "total_score": total_score,
                "is_qualified": qualified,
                "strategy_id": "legacy_weighted_keyword_v1",
                "tldr": tldr,
                "extracted_keywords": extracted or [],
            },
            ensure_ascii=False,
        )
    with store._connect() as conn:
        conn.execute(
            """
            INSERT INTO daily_papers(
                source, paper_id, canonical_id, first_seen_at, last_seen_at,
                paper_json, score_json, completed_at
            ) VALUES (?, ?, '', ?, ?, ?, ?, ?)
            """,
            ("arxiv", paper_id, completed_at, completed_at, paper_json, score_json, completed_at),
        )


class SearchPapersTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.store = DailyResearchStore(
            Path(self._tmp.name) / "daily_research.db"
        )
        _seed_paper(
            self.store,
            paper_id="a1",
            title="Diffusion Models for Speech Synthesis",
            authors=["Alice Smith", "Bob Jones"],
            completed_at="2026-08-01T08:00:00",
            total_score=12.5,
            qualified=True,
            tldr="本文提出一种语音扩散模型。",
            extracted=["diffusion", "speech synthesis"],
        )
        _seed_paper(
            self.store,
            paper_id="a2",
            title="Transformer Quantization Survey",
            authors=["Carol White"],
            completed_at="2026-08-10T08:00:00",
            total_score=3.0,
            qualified=False,
            tldr="量化方法综述。",
            extracted=["quantization", "transformer"],
        )
        _seed_paper(
            self.store,
            paper_id="a3",
            title="Unscored Draft Paper",
            authors=["Dan Brown"],
            completed_at="2026-08-15T08:00:00",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _require_index(self):
        self.store.search_papers(query="Diffusion", limit=1)
        if not self.store._paper_search_index.backfill_complete(self.store._connect()):
            self.skipTest("This SQLite build does not support FTS5 trigram indexes")

    def test_empty_query_lists_all_completed(self):
        result = self.store.search_papers()
        self.assertEqual(result["total"], 3)
        # newest first
        self.assertEqual(result["items"][0]["paper_id"], "a3")

    def test_title_query_matches_case_insensitively(self):
        result = self.store.search_papers(query="diffusion")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["paper_id"], "a1")

    def test_query_matches_tldr_and_extracted_keywords(self):
        by_tldr = self.store.search_papers(query="量化")
        self.assertEqual(by_tldr["total"], 1)
        self.assertEqual(by_tldr["items"][0]["paper_id"], "a2")

        by_keyword = self.store.search_papers(query="speech synthesis")
        self.assertEqual(by_keyword["total"], 1)
        self.assertEqual(by_keyword["items"][0]["paper_id"], "a1")

    def test_query_matches_authors(self):
        result = self.store.search_papers(query="Alice Smith")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["paper_id"], "a1")

    def test_like_wildcards_match_literally(self):
        result = self.store.search_papers(query="100%")
        self.assertEqual(result["total"], 0)

    def test_trigram_and_literal_search_return_identical_results(self):
        _seed_paper(
            self.store, paper_id="a4", title='ärea 100%_fine "quoted" \\path',
            authors=["Elaine"], completed_at="2026-08-23T08:00:00",
            total_score=9.0, tldr="中英文混合",
        )
        self._require_index()
        for query, total in (
            ("100%_f", 1), ("100%xf", 0), ("_fine", 1), ("\\\\path", 1),
            ('\\"quoted\\"', 1), ("AREA", 0), ("ÄREA", 0), ("äREA", 1),
            ("中文", 0), ("文", 2), ("英文混", 1), ("speech synthesis", 1),
        ):
            with self.subTest(query=query):
                with patch.object(self.store._paper_search_index, "prepare", return_value=False):
                    exact = self.store.search_papers(query=query, limit=5)
                self.assertEqual(total, exact["total"])
                self.assertEqual(exact, self.store.search_papers(query=query, limit=5))

    def test_entity_link_probe_ignores_unrelated_writes_and_repairs_deleted_entities(self):
        self.store.search_papers()
        with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
            writer.execute("UPDATE paper_entity_link_state SET needs_repair = 0")
            writer.execute("INSERT INTO app_state(key, value, updated_at) VALUES ('fixture', '1', 'now')")
        with patch.object(self.store, "_repair_paper_entity_links", wraps=self.store._repair_paper_entity_links) as repair:
            self.assertEqual(self.store.search_papers()["total"], 3)
            repair.assert_not_called()
            with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
                writer.execute(
                    "DELETE FROM paper_entities WHERE entity_id = (SELECT entity_id FROM daily_papers WHERE paper_id = 'a1')"
                )
            result = self.store.search_papers(query="diffusion")
            self.assertEqual([item["paper_id"] for item in result["items"]], ["a1"])
            repair.assert_called_once()

    def test_dirty_keys_preserve_cross_process_updates_deletes_and_reused_rowids(self):
        self._require_index()
        stamp = "2026-08-25T08:00:00"
        with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
            writer.execute(
                """UPDATE daily_papers SET paper_json = json_set(paper_json, '$.title', ?),
                   score_json = json_set(score_json, '$.tldr', ?) WHERE paper_id = 'a1'""",
                ("Friction research", "Updated energy overview"),
            )
            rowid = writer.execute("SELECT rowid FROM daily_papers WHERE paper_id = 'a3'").fetchone()[0]
            writer.execute("DELETE FROM daily_papers WHERE paper_id = 'a3'")
            writer.execute(
                """INSERT INTO daily_papers(rowid, source, paper_id, first_seen_at,
                   last_seen_at, completed_at, paper_json) VALUES (?, 'arxiv', ?, ?, ?, ?, ?)""",
                (rowid, "a5", stamp, stamp, stamp, json.dumps({"title": "New indexing candidate"})),
            )
        self.store.search_papers(limit=1)  # finish legacy entity coverage
        with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            for query, total in (
                ("Diffusion Models", 0), ("Unscored Draft", 0), ("Friction research", 1),
                ("Updated energy", 1), ("New indexing candidate", 1),
            ):
                with self.subTest(query=query):
                    self.assertEqual(self.store.search_papers(query=query)["total"], total)
        self.assertEqual(self.store.search_papers(query="New indexing candidate")["total"], 1)
        self.assertFalse(self.store._paper_search_index._work_remains(self.store._connect()))

    def test_unavailable_trigram_build_keeps_full_literal_search(self):
        with patch.object(
            PaperSearchIndex, "_create_trigrams",
            side_effect=sqlite3.OperationalError("no such tokenizer: trigram"),
        ):
            self.assertEqual(self.store.search_papers(query="Speech Synthesis")["total"], 1)
            self.assertEqual(self.store.search_papers(query="量化")["total"], 1)
            self.assertEqual(self.store.search_papers(query="100%")["total"], 0)
        self.assertIsNone(self.store._connect().execute(
            "SELECT name FROM sqlite_schema WHERE name = 'paper_search_documents'"
        ).fetchone())

    def test_existing_index_is_optional_for_other_sqlite_builds(self):
        self._require_index()
        with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
            # Reopen this disposable fixture with a virtual table module that
            # SQLite cannot load, as on a build without FTS5.
            writer.execute("PRAGMA writable_schema = ON")
            writer.execute(
                """UPDATE sqlite_schema SET sql = replace(sql, 'USING fts5', 'USING missing_fts5')
                   WHERE name = 'paper_search_trigrams'"""
            )
            writer.execute("PRAGMA writable_schema = OFF")
        reopened = DailyResearchStore(self.store.db_path)
        with reopened._connect() as conn:
            conn.execute(
                "UPDATE daily_papers SET paper_json = json_set(paper_json, '$.title', ?) WHERE paper_id = 'a3'",
                ("Portable archive paper",),
            )
        self.assertEqual(reopened.search_papers(query="Portable archive")["total"], 1)
        self.assertEqual(reopened.search_papers(query="Unscored Draft")["total"], 0)

    def test_incomplete_index_schema_rechecks_untracked_worker_writes(self):
        self._require_index()
        with closing(sqlite3.connect(self.store.db_path)) as writer, writer:
            writer.execute("DROP TRIGGER paper_search_update")
            writer.execute(
                "UPDATE daily_papers SET paper_json = json_set(paper_json, '$.title', ?) WHERE paper_id = 'a3'",
                ("Rediscovered archive paper",),
            )
        self.assertEqual(self.store.search_papers(query="Rediscovered")["total"], 1)
        self.assertTrue(self.store._paper_search_index.backfill_complete(self.store._connect()))

    def test_lazy_index_resumes_at_last_committed_key_after_reopen(self):
        clock = SimpleNamespace(monotonic=Mock(side_effect=[0, 0, 1] * 2))
        with patch("utils.paper_search_index._BATCH_ROWS", 1), patch("utils.paper_search_index.time", clock):
            self.assertEqual(self.store.search_papers(query="Unscored Draft")["total"], 1)
            first_conn = self.store._connect()
            progress_sql = "SELECT last_paper_id, complete FROM paper_search_progress WHERE id = 1"
            if not self.store._paper_search_index._schema_exists(first_conn):
                self.skipTest("This SQLite build does not support FTS5 trigram indexes")
            self.assertEqual(tuple(first_conn.execute(progress_sql).fetchone()), ("a1", 0))
            reopened = DailyResearchStore(self.store.db_path)
            self.assertEqual(reopened.search_papers(query="Unscored Draft")["total"], 1)
            self.assertEqual(tuple(reopened._connect().execute(progress_sql).fetchone()), ("a2", 0))
        self.assertEqual(reopened.search_papers(query="Unscored Draft")["total"], 1)
        self.assertTrue(reopened._paper_search_index.backfill_complete(reopened._connect()))

    def test_restore_rebuilds_the_index_from_the_replacement_ledger(self):
        legacy = DailyResearchStore(Path(self._tmp.name) / "legacy.sqlite")
        _seed_paper(
            legacy, paper_id="restored", title="Restored archive paper",
            authors=["Author"], completed_at="2026-08-22T08:00:00",
        )
        snapshot = Path(self._tmp.name) / "legacy-backup.sqlite"
        with closing(sqlite3.connect(snapshot)) as destination:
            legacy._connect().backup(destination)
        self._require_index()
        restore_backup_archive(Path(self._tmp.name), snapshot, snapshot.name, database=self.store.db_path)
        self.assertEqual(self.store.search_papers(query="Restored archive")["total"], 1)
        self.assertEqual(self.store.search_papers(query="Diffusion Models")["total"], 0)

    def test_dense_queries_keep_the_exact_scan_plan(self):
        self._require_index()
        conn = self.store._connect()
        statements = []
        with patch("utils.paper_search_index._MAX_CANDIDATES", 1):
            conn.set_trace_callback(statements.append)
            try:
                self.assertEqual(self.store.search_papers(query="authors")["total"], 3)
            finally:
                conn.set_trace_callback(None)
        query = next(statement for statement in statements if "WITH matches AS MATERIALIZED" in statement)
        self.assertNotIn("paper_search_trigrams", query)
        self.assertIn("dp.paper_json LIKE", query)

    def test_webui_paper_search_uses_the_shared_index_and_exact_total(self):
        from modern_webui import app as modern_app
        from starlette.testclient import TestClient

        self._require_index()
        with (
            patch.object(modern_app, "read_env", return_value={"WEBUI_AUTH_ENABLED": "false"}),
            patch.object(modern_app.backend, "configured_db_path", return_value=self.store.db_path),
            patch.object(modern_app.backend, "configured_data_dir", return_value=Path(self._tmp.name)),
            TestClient(modern_app.app, client=("127.0.0.1", 50000)) as client,
        ):
            response = client.get("/api/papers", params={
                "query": "speech synthesis", "source": "arxiv", "min_score": "5", "summary": "1",
            })
            self.assertEqual(response.status_code, 200, response.text)
            page = response.json()
            self.assertEqual(page["total"], 1)
            self.assertEqual([item["paper_id"] for item in page["items"]], ["a1"])
            self.assertTrue(page["summary"])
            past_end = client.get("/api/papers", params={"query": "speech synthesis", "offset": "50"})
            self.assertEqual(past_end.status_code, 200, past_end.text)
            self.assertEqual(past_end.json()["total"], 1)
            self.assertEqual(past_end.json()["items"], [])
            with database_restore_activity_gate(data_dir=Path(self._tmp.name), exclusive=True):
                for filters in ({}, {"sources_only": "1"}, {"query": "speech synthesis"}):
                    busy = client.get("/api/papers", params=filters)
                    self.assertEqual(busy.status_code, 400)
                    self.assertIn("数据库正在恢复或维护", busy.json()["detail"])

    def test_min_score_filter_excludes_unscored(self):
        result = self.store.search_papers(min_score=5.0)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["paper_id"], "a1")

    def test_min_score_handles_legacy_strings_and_malformed_rows(self):
        with self.store._connect() as conn:
            conn.execute("UPDATE daily_papers SET score_json = ? WHERE paper_id = 'a1'", ('{"total_score":"3.5"}',))
            conn.execute("UPDATE daily_papers SET score_json = ? WHERE paper_id = 'a2'", ('{broken JSON',))
        for details in (True, False):
            with self.subTest(details=details):
                self.assertEqual(self.store.search_papers(min_score=4, include_details=details)["total"], 0)
                result = self.store.search_papers(min_score=3.5, include_details=details)
                self.assertEqual(result["total"], 1)
                self.assertEqual(result["items"][0]["paper_id"], "a1")
                self.assertEqual(result["items"][0]["total_score"], 3.5)

    def test_date_range_filter(self):
        result = self.store.search_papers(
            completed_from="2026-08-05", completed_to="2026-08-12"
        )
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["paper_id"], "a2")

    def test_liked_only_filter(self):
        self.store.set_paper_preference(
            "arxiv",
            "a2",
            preference="like",
            title="Transformer Quantization Survey",
        )
        result = self.store.search_papers(liked_only=True)
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["paper_id"], "a2")
        self.assertEqual(result["items"][0]["preference"], "like")

    def test_pagination_limit_and_offset(self):
        page1 = self.store.search_papers(limit=2)
        self.assertEqual(page1["total"], 3)
        self.assertEqual([i["paper_id"] for i in page1["items"]], ["a3", "a2"])

        page2 = self.store.search_papers(limit=2, offset=2)
        self.assertEqual([i["paper_id"] for i in page2["items"]], ["a1"])

    def test_page_queries_remain_bounded_with_many_papers(self):
        for index in range(70):
            _seed_paper(
                self.store, paper_id=f"synthetic-{index:03d}",
                title=f"Synthetic research {index}", authors=["Example Author"],
                completed_at="2026-09-01T08:00:00", total_score=8.0,
            )
        # Finish migrations before measuring the recurring archive page queries.
        self.store.search_papers(query="Synthetic research", limit=1)
        self.store.search_papers(limit=1)
        connection = self.store._connect()
        for filters in ({}, {"min_score": 5.0}, {"query": "Synthetic research"}):
            with self.subTest(filters=filters):
                statements = []
                connection.set_trace_callback(statements.append)
                try:
                    result = self.store.search_papers(limit=50, **filters)
                finally:
                    connection.set_trace_callback(None)
                self.assertEqual(len(result["items"]), 50)
                self.assertTrue(all(len(item["variants"]) == 1 for item in result["items"]))
                selects = [sql for sql in statements if sql.lstrip().upper().startswith("SELECT")]
                # Page queries, the indexed coverage probe, and FTS readiness.
                self.assertLessEqual(len(selects), 5)
        self.assertEqual(self.store.search_papers(offset=100)["items"], [])

    def test_filtered_pagination_keeps_total_when_page_is_empty(self):
        result = self.store.search_papers(query="diffusion", limit=1, offset=1)
        self.assertEqual(result, {"total": 1, "items": []})

    def test_item_metadata_hydration(self):
        result = self.store.search_papers(query="Diffusion")
        item = result["items"][0]
        self.assertEqual(item["source"], "arxiv")
        self.assertEqual(item["title"], "Diffusion Models for Speech Synthesis")
        self.assertEqual(item["authors"], ["Alice Smith", "Bob Jones"])
        self.assertEqual(item["url"], "https://example.org/a1")
        self.assertEqual(item["total_score"], 12.5)
        self.assertTrue(item["is_qualified"])
        self.assertEqual(item["extracted_keywords"], ["diffusion", "speech synthesis"])

    def test_cross_source_records_merge_one_entity_and_keep_variants(self):
        run_id = self.store.start_run(2, run_kind="legacy_import")
        records = [
            {
                "source": "arxiv",
                "paper_id": "2601.12345v1",
                "canonical_id": "2601.12345",
                "version": 1,
                "paper_json": {
                    "paper_id": "2601.12345v1",
                    "source": "arxiv",
                    "title": "Shared Quantum Result",
                    "authors": ["Alice"],
                    "abstract": "arXiv abstract",
                    "url": "https://arxiv.org/abs/2601.12345v1",
                    "doi": "10.1000/shared-result",
                    "arxiv_id": "2601.12345v1",
                    "categories": ["quant-ph"],
                },
                "score": {
                    "total_score": 11.0,
                    "is_qualified": True,
                    "tldr": "arXiv TLDR",
                    "extracted_keywords": ["Quantum", "Optics"],
                },
                "abstract_cn": "arXiv 翻译",
                "analysis": {"summary": "arXiv analysis"},
            },
            {
                "source": "prl",
                "paper_id": "https://doi.org/10.1000/shared-result",
                "canonical_id": "10.1000/shared-result",
                "version": 0,
                "paper_json": {
                    "paper_id": "https://doi.org/10.1000/shared-result",
                    "source": "prl",
                    "title": "Shared quantum result",
                    "authors": ["Alice", "Bob"],
                    "abstract": "Journal abstract",
                    "url": "https://doi.org/10.1000/shared-result",
                    "doi": "10.1000/shared-result",
                    "arxiv_id": "2601.12345v1",
                    "arxiv_url": "https://arxiv.org/abs/2601.12345v1",
                    "categories": ["journal"],
                },
                "score": {
                    "total_score": 12.0,
                    "is_qualified": True,
                    "tldr": "Journal TLDR",
                    "extracted_keywords": ["optics", "Journal"],
                },
                "abstract_cn": "期刊翻译",
                "analysis": {"summary": "Journal analysis"},
            },
        ]
        for record in records:
            payload = {
                "source": record["source"],
                "paper_id": record["paper_id"],
                "canonical_id": record["canonical_id"],
                "version": record["version"],
                "paper_json": record["paper_json"],
                "score_json": json.dumps(record["score"], ensure_ascii=False),
                "abstract_cn": record["abstract_cn"],
                "analysis_json": json.dumps(record["analysis"], ensure_ascii=False),
                "score_status": "succeeded",
                "tldr_status": "succeeded",
                "translation_status": "succeeded",
                "analysis_status": "succeeded",
                "completed_at": "2026-08-20T08:00:00",
                "report_path": f"/reports/{record['source']}.html",
                "report_at": "2026-08-20T08:00:00",
                "delivered_at": "2026-08-20T08:00:00",
                "delivery_run_id": run_id,
            }
            self.store.import_legacy_paper(payload, delivered=True)

        result = self.store.search_papers(query="shared")
        self.assertEqual(result["total"], 1)
        item = result["items"][0]
        self.assertEqual(item["sources"], ["arxiv", "prl"])
        self.assertEqual(item["merged_keywords"], ["Quantum", "Optics", "Journal"])
        self.assertEqual(len(item["variants"]), 2)
        self.assertEqual(
            {variant["tldr"] for variant in item["variants"]},
            {"arXiv TLDR", "Journal TLDR"},
        )
        self.assertEqual(item["variants"], self.store.get_entity_variants(item["entity_id"]))
        self.assertEqual(
            {variant["analysis"]["summary"] for variant in item["variants"]},
            {"arXiv analysis", "Journal analysis"},
        )
        self.assertEqual(self.store.search_papers(source="prl")["total"], 1)
        prl_item = self.store.search_papers(source="prl")["items"][0]
        self.assertEqual(prl_item["source"], "prl")
        self.assertEqual(prl_item["total_score"], 12.0)
        high_score_item = self.store.search_papers(min_score=11.5)["items"][0]
        self.assertEqual(high_score_item["source"], "prl")
        self.assertEqual(high_score_item["total_score"], 12.0)
        # A text hit on one variant can coexist with source and score filters
        # on another variant of the same logical paper.
        cross_variant = self.store.search_papers(query="arXiv TLDR", source="prl", min_score=11.5)
        self.assertEqual(cross_variant["total"], 1)
        self.assertEqual(cross_variant["items"][0]["source"], "prl")
        entity = self.store.get_paper_entity("prl", records[1]["paper_id"])
        self.assertIsNotNone(entity)
        self.assertEqual(entity["entity_id"], item["entity_id"])

        summary = self.store.search_papers(source="prl", include_details=False)
        self.assertEqual(summary["total"], 1)
        brief = summary["items"][0]
        self.assertEqual(brief, {key: prl_item[key] for key in brief})
        self.assertEqual(brief["total_score"], 12.0)
        self.assertIs(brief["is_qualified"], True)
        for detail_field in ("variants", "authors", "abstract", "merged_keywords", "tldr"):
            self.assertNotIn(detail_field, brief)

        expanded = self.store.get_paper_entity(
            brief["source"], brief["paper_id"], expected_entity_id=brief["entity_id"]
        )
        self.assertEqual(expanded, prl_item)
        self.assertIsNone(self.store.get_paper_entity(
            brief["source"], brief["paper_id"], expected_entity_id="obsolete-fixture"
        ))

    def test_versionless_mirror_merges_when_arxiv_version_arrives_later(self):
        run_id = self.store.start_run(2, run_kind="legacy_import")
        base = {
            "score_json": json.dumps(
                {
                    "total_score": 8.0,
                    "is_qualified": True,
                    "tldr": "summary",
                    "extracted_keywords": ["mirror"],
                }
            ),
            "score_status": "succeeded",
            "tldr_status": "succeeded",
            "translation_status": "not_required",
            "analysis_status": "not_required",
            "completed_at": "2026-08-21T08:00:00",
            "report_at": "2026-08-21T08:00:00",
            "delivered_at": "2026-08-21T08:00:00",
            "delivery_run_id": run_id,
        }
        mirror_id = "hf:2601.54321"
        self.store.import_legacy_paper(
            {
                **base,
                "source": "huggingface_papers",
                "paper_id": mirror_id,
                "canonical_id": mirror_id,
                "version": 0,
                "paper_json": {
                    "paper_id": mirror_id,
                    "source": "huggingface_papers",
                    "title": "Mirror first",
                    "authors": [],
                    "abstract": "",
                    "url": "https://arxiv.org/abs/2601.54321",
                    "arxiv_id": "2601.54321",
                },
            },
            delivered=True,
        )
        self.store.import_legacy_paper(
            {
                **base,
                "source": "arxiv",
                "paper_id": "2601.54321v1",
                "canonical_id": "2601.54321",
                "version": 1,
                "paper_json": {
                    "paper_id": "2601.54321v1",
                    "source": "arxiv",
                    "title": "Canonical later",
                    "authors": [],
                    "abstract": "",
                    "url": "https://arxiv.org/abs/2601.54321v1",
                    "arxiv_id": "2601.54321v1",
                },
            },
            delivered=True,
        )

        result = self.store.search_papers(query="Canonical later")
        self.assertEqual(result["total"], 1)
        self.assertEqual(
            result["items"][0]["sources"], ["arxiv", "huggingface_papers"]
        )


if __name__ == "__main__":
    unittest.main()
