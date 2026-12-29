import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from requests.exceptions import ReadTimeout

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sources.base_source import PaperMetadata  # noqa: E402
from sources.openalex_source import OpenAlexFetchError, OpenAlexSource  # noqa: E402
from sources.huggingface_papers_source import HuggingFacePapersSource  # noqa: E402
from sources.arxiv_source import ARXIV_ID_LOOKUP_BATCH_SIZE, ArxivSource  # noqa: E402
from sources.search_agent import SearchAgent  # noqa: E402
from notifications.notifier import RunResult  # noqa: E402
from modes.daily_research import DailyResearchPipeline  # noqa: E402
from config import settings  # noqa: E402
from utils.arxiv_client import ArxivTransportSession  # noqa: E402
from utils.arxiv_collector import ArxivCollectorClient  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402


def _work(index: int) -> dict:
    """Return the smallest valid OpenAlex work used by pagination tests."""
    return {
        "id": f"https://openalex.org/W{index}",
        "doi": f"https://doi.org/10.9999/test.{index}",
        "title": f"Paper {index}",
        "authorships": [{"author": {"display_name": "Test Author"}}],
        "abstract_inverted_index": {"test": [0], "abstract": [1]},
        "publication_date": "2026-08-12",
        "primary_location": {},
        "open_access": {},
        "locations": [],
    }


def _page(results: list, *, total: int | None = None, next_cursor: str | None = None) -> dict:
    return {
        "results": results,
        "meta": {"count": len(results) if total is None else total, "next_cursor": next_cursor},
    }


def _arxiv_record(arxiv_id: str) -> PaperMetadata:
    return PaperMetadata(
        paper_id=f"{arxiv_id}v1",
        title="Batched arXiv title",
        authors=["Test Author"],
        abstract="arXiv enriched abstract",
        published_date=datetime(2026, 8, 12),
        url=f"https://arxiv.org/abs/{arxiv_id}",
        source="arxiv",
        pdf_url=f"https://arxiv.org/pdf/{arxiv_id}.pdf",
        categories=["quant-ph"],
    )


class OpenAlexFetchTests(unittest.TestCase):
    def test_daily_replay_uses_original_publication_and_feed_dates(self):
        scan_started_at = datetime(2026, 8, 12, 0, 30, tzinfo=timezone(timedelta(hours=8)))
        journal_work = _work(1)
        journal_work["publication_date"] = "2026-08-01"
        requests = []
        feed_dates = []

        def fetch_page(_url, params):
            requests.append(params["filter"])
            complete_range = (
                "from_publication_date:2026-07-31,to_publication_date:2026-08-12"
                in params["filter"]
            )
            return _page([journal_work] if complete_range else [])

        def fetch_feeds(dates, *, filter_processed):
            self.assertTrue(filter_processed)
            feed_dates.extend(dates)
            return []

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            journal = OpenAlexSource(base, journals=["prl", "pra"], load_legacy_history=False)
            journal._api_request = fetch_page
            hf = HuggingFacePapersSource(base, availability_lag_days=0, lookback_grace_days=0)
            hf._fetch_feed_dates = fetch_feeds
            agent = SearchAgent.__new__(SearchAgent)
            agent.sources = {"openalex": journal, "huggingface_papers": hf}
            agent._journal_codes = ["prl", "pra"]
            agent.enable_semantic_scholar = False
            journal_receipts = []
            hf_receipts = []
            papers = agent.fetch_all_papers(
                days=12,
                days_by_source={"prl": 12, "pra": 2, "huggingface_papers": 3},
                scan_started_at=scan_started_at,
                scan_window_options={
                    "huggingface_availability_lag_days": 2,
                    "huggingface_lookback_grace_days": 2,
                },
                scan_receipt_callbacks={
                    "prl": journal_receipts.append,
                    "huggingface_papers": hf_receipts.append,
                },
            )

        self.assertEqual(len(requests), 2)
        self.assertIn("from_publication_date:2026-08-10,to_publication_date:2026-08-12", requests[1])
        self.assertEqual([paper.paper_id for paper in papers["prl"]], [journal_work["doi"]])
        self.assertEqual(feed_dates, [date(2026, 8, 9) - timedelta(days=i) for i in range(5)])
        self.assertEqual(journal_receipts[0]["total_new_candidates"], 1)
        self.assertEqual(hf_receipts[0]["status"], "succeeded")

    def test_daily_scan_follows_short_cursor_pages_and_ignores_max_results(self):
        first_page = [_work(index) for index in range(1, 42)]
        second_page = [_work(index) for index in range(42, 106)]
        requests = []

        def fake_api_request(_url, params):
            requests.append(params.copy())
            if params["cursor"] == "*":
                return _page(first_page, total=105, next_cursor="next-page")
            if params["cursor"] == "next-page":
                return _page(second_page, total=105, next_cursor="end")
            if params["cursor"] == "end":
                return _page([], total=105)
            self.fail(f"unexpected cursor: {params['cursor']}")

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"], max_results=1, api_key="test-key")
            source._api_request = fake_api_request
            papers = source.fetch_papers(days=1)

        self.assertEqual([paper.paper_id for paper in papers], [work["doi"] for work in first_page + second_page])
        self.assertEqual([request["cursor"] for request in requests], ["*", "next-page", "end"])
        self.assertTrue(all(request["per_page"] == 100 for request in requests))
        self.assertTrue(all("page" not in request for request in requests))

    def test_missing_continuation_on_full_page_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"], api_key="test-key")
            source._api_request = lambda _url, _params: {
                "results": [_work(i) for i in range(100)], "meta": {"count": 101},
            }
            with self.assertRaisesRegex(OpenAlexFetchError, "next_cursor"):
                source.fetch_papers(days=1)

    def test_cursor_pagination_refuses_incomplete_or_repeated_results(self):
        first = _page([_work(1)], total=2, next_cursor="second")
        for final, error in (
            (_page([], total=2), "只抓取 1/2 条"),
            (_page([_work(2)], total=2, next_cursor="second"), "next_cursor 未推进"),
            (_page([_work(1)], total=2), "分页重复返回"),
        ):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temp_dir:
                source = OpenAlexSource(Path(temp_dir), journals=["prl"], api_key="test-key")
                with patch.object(source, "_api_request", side_effect=[first, final]):
                    with self.assertRaisesRegex(OpenAlexFetchError, error):
                        source.fetch_papers(days=1)

    def test_anonymous_scan_uses_bounded_offset_pagination(self):
        first = _page([_work(i) for i in range(1, 101)], total=101)
        final_work = _work(101)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            with patch.object(source, "_api_request", side_effect=[first, _page([final_work], total=101)]) as api:
                papers = source.fetch_papers(days=1)
            requests = [call.args[1] for call in api.call_args_list]

        self.assertEqual([request["page"] for request in requests], [1, 2])
        self.assertTrue(all("cursor" not in request for request in requests))
        self.assertEqual(len(papers), 101)
        self.assertEqual(papers[-1].paper_id, final_work["doi"])

    def test_anonymous_scan_refuses_an_unreachable_or_truncated_offset_range(self):
        results = [_work(i) for i in range(1, 100)]
        for count, error in ((10_001, "请配置免费 OpenAlex API Key"), (101, "结果数与分页总数不一致")):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as temp_dir:
                source = OpenAlexSource(Path(temp_dir), journals=["prl"])
                with patch.object(source, "_api_request", return_value=_page(results, total=count)) as api:
                    with self.assertRaisesRegex(OpenAlexFetchError, error):
                        source.fetch_papers(days=1)
                    self.assertEqual(api.call_count, 1)

    def test_api_key_uses_authorization_header_not_query_parameter(self):
        requests = []
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(
                Path(temp_dir), journals=["prl"], api_key="test-key"
            )
            source._api_request = lambda _url, params: requests.append(params.copy()) or _page([])
            source.fetch_papers(days=1)

        self.assertEqual(source.session.headers.get("Authorization"), "Bearer test-key")
        self.assertNotIn("api_key", requests[0])

    def test_historical_range_uses_inclusive_date_filters_and_ignores_legacy_history(self):
        requests = []
        work = _work(1)
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source.history[work["doi"]] = "2026-08-12T00:00:00"
            source._api_request = (
                lambda _url, params: requests.append(params.copy())
                or _page([work])
            )
            papers = source.fetch_papers_between(
                date(2026, 8, 10), date(2026, 8, 12), journals=["prl"]
            )

        self.assertEqual([paper.paper_id for paper in papers], [work["doi"]])
        self.assertIn("from_publication_date:2026-08-10", requests[0]["filter"])
        self.assertIn("to_publication_date:2026-08-12", requests[0]["filter"])

    def test_second_journal_failure_does_not_return_partial_first_journal_results(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl", "pra"])

            def fake_fetch(*, issn_list, journal_code, journal_name, from_date, to_date=None, enrich_arxiv=True):
                if journal_code == "prl":
                    return [_work(1)]
                raise RuntimeError("network unavailable")

            source._fetch_journal_papers = fake_fetch
            with self.assertRaisesRegex(OpenAlexFetchError, "pra .*network unavailable"):
                source.fetch_papers(days=1)

    def test_unknown_journal_and_malformed_results_are_configuration_or_fetch_errors(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["not-a-journal"])
            with self.assertRaisesRegex(OpenAlexFetchError, "未知期刊"):
                source.fetch_papers(days=1)

            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: {"results": {"not": "a list"}}
            with self.assertRaisesRegex(OpenAlexFetchError, "results"):
                source.fetch_papers(days=1)

    def test_missing_results_fails_on_first_and_following_pages(self):
        invalid_page = {"meta": {"count": 0, "next_cursor": None}}
        first_page = _page([_work(index) for index in range(100)], total=101)
        for pages in ([invalid_page], [first_page, invalid_page]):
            with self.subTest(page=len(pages)), tempfile.TemporaryDirectory() as temp_dir:
                source = OpenAlexSource(Path(temp_dir), journals=["prl"])
                with patch.object(source, "_api_request", side_effect=pages):
                    with self.assertRaisesRegex(OpenAlexFetchError, f"第 {len(pages)} 页.*results"):
                        source.fetch_papers(days=1)

    def test_explicit_empty_results_completes_the_scan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            with patch.object(source, "_api_request", return_value=_page([])):
                self.assertEqual(source.fetch_papers(days=1), [])

    def test_missing_abstract_is_valid_but_malformed_required_metadata_fails_closed(self):
        missing_abstract = _work(1)
        missing_abstract["abstract_inverted_index"] = None

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page([missing_abstract])
            papers = source.fetch_papers(days=1)

        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0].abstract, "")

        malformed_cases = [
            ("id", None, "缺少 DOI 和有效 OpenAlex work ID"),
            ("id", "https://example.test/not-openalex", "OpenAlex work ID 无效"),
            ("doi", "", "DOI 不是非空字符串"),
            ("title", "<b> </b>", "缺少标题"),
            ("publication_date", "not-a-date", "publication_date 格式无效"),
            ("authorships", {"not": "a list"}, "authorships 不是列表"),
            ("abstract_inverted_index", {"bad": [0, "1"]}, "摘要倒排索引"),
        ]
        for field, value, error in malformed_cases:
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp_dir:
                work = _work(2)
                if field == "id":
                    work["doi"] = None
                work[field] = value
                source = OpenAlexSource(Path(temp_dir), journals=["prl"])
                source._api_request = lambda _url, _params, work=work: _page([work])
                with self.assertRaisesRegex(OpenAlexFetchError, error):
                    source.fetch_papers(days=1)

    def test_valid_openalex_id_is_a_stable_doi_fallback(self):
        work = _work(1)
        work["doi"] = None
        work["id"] = "W12345"

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page([work])
            papers = source.fetch_papers(days=1)

        self.assertEqual(papers[0].paper_id, "openalex:W12345")
        self.assertEqual(papers[0].url, "https://openalex.org/W12345")
        self.assertIsNone(papers[0].doi)
        self.assertEqual(papers[0].openalex_work_id, "W12345")

    def test_doi_changes_do_not_repeat_an_already_delivered_work(self):
        from modes.daily_research import _exclude_sqlite_delivered_papers
        from utils.daily_research_store import DailyResearchStore

        for first_has_doi in (False, True):
            with self.subTest(first_has_doi=first_has_doi), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                source = OpenAlexSource(root, journals=["prl"], load_legacy_history=False)
                work = _work(1)
                doi = work["doi"]
                work["doi"] = doi if first_has_doi else None
                source._api_request = lambda *_: _page([work])
                first, = source.fetch_papers(days=1)
                store = DailyResearchStore(root / "ledger.sqlite")
                run = store.start_run(0)
                if first_has_doi:
                    store.register_paper_candidates(run, {"prl": [first]})
                else:
                    # A legacy fallback row had no separate OpenAlex work field.
                    first.openalex_work_id = None
                    store.upsert_paper_seen(run, "prl", first)
                with store._connect() as conn:
                    conn.execute("UPDATE daily_papers SET completed_at = '2026-08-12'")
                work["doi"] = None if first_has_doi else doi
                again = source.fetch_papers(days=1)
                self.assertNotEqual(again[0].paper_id, first.paper_id)
                self.assertEqual(_exclude_sqlite_delivered_papers(store, {"prl": again}), {"prl": []})

    def test_malformed_entry_fails_entire_journal_before_a_watermark_can_advance(self):
        valid = _work(1)
        invalid = _work(2)
        invalid["publication_date"] = "2026-99-99"

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page([valid, invalid])
            with self.assertRaisesRegex(OpenAlexFetchError, "第 1 页条目 2"):
                source.fetch_papers(days=1)

        # The exception is the important contract: no partial list escapes
        # for a caller to mistake as a complete source scan.

    def test_arxiv_enriched_journal_paper_keeps_doi_as_its_history_identity(self):
        work = _work(1)
        work["locations"] = [
            {
                "source": {"display_name": "arXiv"},
                "landing_page_url": "https://arxiv.org/abs/2501.12345v2",
            }
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page([work])
            source._fetch_arxiv_records = lambda ids: {arxiv_id: _arxiv_record(arxiv_id) for arxiv_id in ids}

            first_scan = source.fetch_papers(days=1)
            self.assertEqual(first_scan[0].paper_id, work["doi"])
            source.mark_as_processed(first_scan[0].paper_id)
            second_scan = source.fetch_papers(days=1)

        self.assertEqual(second_scan, [])

    def test_daily_journal_enrichment_waits_for_delivery_filter_and_queue_limit(self):
        from modes.daily_research import _exclude_sqlite_delivered_papers
        from utils.daily_research_store import DailyResearchStore

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            works = [_work(index) for index in range(1, 4)]
            for index, work in enumerate(works, 1):
                work["locations"] = [{
                    "source": {"display_name": "arXiv"},
                    "landing_page_url": f"https://arxiv.org/abs/2608.{index:05d}",
                }]
            journal = OpenAlexSource(root, journals=["prl"], load_legacy_history=False)
            journal._api_request = lambda *_: _page(works)
            arxiv_lookups, doi_lookups = [], []
            journal._fetch_arxiv_records = lambda ids: (
                arxiv_lookups.extend(ids) or {identifier: _arxiv_record(identifier) for identifier in ids}
            )
            agent = SearchAgent.__new__(SearchAgent)
            agent.sources = {"openalex": journal}
            agent._journal_codes = ["prl"]
            agent.enable_semantic_scholar = True
            agent.semantic_scholar_enricher = SimpleNamespace(enrich_many=lambda ids: doi_lookups.extend(ids) or {})
            candidates = agent.fetch_all_papers(days=1, defer_journal_enrichment=True)
            self.assertEqual(arxiv_lookups, [])
            self.assertEqual(doi_lookups, [])

            store = DailyResearchStore(root / "ledger.sqlite")
            run = store.start_run(0)
            store.upsert_paper_seen(run, "prl", candidates["prl"][0])
            with store._connect() as conn:
                conn.execute("UPDATE daily_papers SET completed_at = '2026-08-12'")
            candidates = _exclude_sqlite_delivered_papers(store, candidates)
            store.register_paper_candidates(run, candidates)
            selected, count = store.select_pending_papers(["prl"], 1)
            self.assertEqual(count, 2)
            paper, = selected["prl"]
            agent.enrich_selected_journal_papers([paper])
            self.assertEqual(arxiv_lookups, [paper.arxiv_id])
            self.assertEqual(doi_lookups, [paper.doi])
            self.assertEqual(paper.abstract, "arXiv enriched abstract")

    def test_legacy_arxiv_key_suppresses_one_time_duplicate_journal_delivery(self):
        work = _work(1)
        work["locations"] = [
            {
                "source": {"display_name": "arXiv"},
                "landing_page_url": "https://arxiv.org/abs/2501.12345v2",
            }
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source.history["2501.12345v2"] = "2026-08-01T00:00:00"
            source._api_request = lambda _url, _params: _page([work])
            source._fetch_arxiv_records = lambda *_args: self.fail("legacy item must be skipped")

            papers = source.fetch_papers(days=1)

        self.assertEqual(papers, [])

    def test_shared_arxiv_preprint_preserves_each_openalex_identity_and_publication_date(self):
        arxiv_id = "2501.12345"
        preprint = PaperMetadata(
            paper_id=f"{arxiv_id}v2",
            title="Shared preprint",
            authors=["Test Author"],
            abstract="Original arXiv abstract",
            published_date=datetime(2025, 1, 2),
            url=f"https://arxiv.org/abs/{arxiv_id}v2",
            source="arxiv",
        )
        works = [_work(index) for index in range(1, 4)]
        works[-1]["doi"] = None
        for index, work in enumerate(works, start=11):
            work["publication_date"] = f"2026-08-{index}"
            work["locations"] = [{
                "source": {"display_name": "arXiv"},
                "landing_page_url": preprint.url,
            }]

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            with (
                patch.object(source, "_api_request", return_value=_page(works)),
                patch.object(source, "_fetch_arxiv_records", return_value={arxiv_id: preprint}) as lookup,
            ):
                papers = source.fetch_papers(days=1)
            lookup.assert_called_once_with([arxiv_id])

        self.assertEqual(
            [paper.paper_id for paper in papers],
            [works[0]["doi"], works[1]["doi"], "openalex:W3"],
        )
        self.assertEqual([paper.doi for paper in papers], [works[0]["doi"], works[1]["doi"], None])
        self.assertEqual([paper.source_date for paper in papers], [date(2026, 8, day) for day in (11, 12, 13)])
        self.assertTrue(all(paper.title == preprint.title for paper in papers))
        papers[0].authors.append("Added Author")
        self.assertEqual(papers[1].authors, ["Test Author"])
        self.assertEqual(preprint.authors, ["Test Author"])
        self.assertEqual(preprint.source_date, date(2025, 1, 2))

    def test_sqlite_mode_does_not_let_legacy_arxiv_history_hide_a_candidate(self):
        work = _work(1)
        work["locations"] = [
            {
                "source": {"display_name": "arXiv"},
                "landing_page_url": "https://arxiv.org/abs/2501.12345v2",
            }
        ]

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source.history["2501.12345v2"] = "2026-08-01T00:00:00"
            source.set_history_filtering_enabled(False)
            source._api_request = lambda _url, _params: _page([work])
            source._fetch_arxiv_records = lambda ids: {arxiv_id: _arxiv_record(arxiv_id) for arxiv_id in ids}

            papers = source.fetch_papers(days=1)

        self.assertEqual([work["doi"]], [paper.paper_id for paper in papers])

    def test_one_batched_lookup_resolves_every_arxiv_version_on_a_page(self):
        """Several arXiv versions on one page must not cost one request each."""
        works = []
        for index, arxiv_id in ((11, "2501.10011"), (12, "2501.10012")):
            work = _work(index)
            work["locations"] = [
                {
                    "source": {"display_name": "arXiv"},
                    "landing_page_url": f"https://arxiv.org/abs/{arxiv_id}v1",
                }
            ]
            works.append(work)

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page(works)
            calls = []

            def fake_records(arxiv_ids):
                calls.append(list(arxiv_ids))
                return {arxiv_id: _arxiv_record(arxiv_id) for arxiv_id in arxiv_ids}

            source._fetch_arxiv_records = fake_records
            papers = source.fetch_papers(days=1)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], ["2501.10011", "2501.10012"])
        self.assertEqual(
            [paper.paper_id for paper in papers], [work["doi"] for work in works]
        )
        self.assertEqual([paper.arxiv_id for paper in papers], ["2501.10011", "2501.10012"])
        for paper in papers:
            self.assertEqual(paper.title, "Batched arXiv title")
            self.assertEqual(paper.journal, source.get_journal_info("prl")["full_name"])

    def test_remote_collector_timeout_uses_openalex_for_the_failed_batch(self):
        works = [_work(index) for index in range(1, 13)]
        for index, work in enumerate(works, start=10001):
            work["locations"] = [{
                "source": {"display_name": "arXiv"},
                "landing_page_url": f"https://arxiv.org/abs/2501.{index}",
            }]

        with tempfile.TemporaryDirectory() as temp_dir:
            base = Path(temp_dir)
            session = Mock()
            session.post.side_effect = ReadTimeout("synthetic timeout")
            collector = ArxivCollectorClient("https://collector.example.test", "x" * 32, session=session)
            transport = ArxivTransportSession(base, controller=collector)
            with patch("utils.arxiv_client.create_arxiv_transport", return_value=transport):
                arxiv = ArxivSource(base, load_legacy_history=False)
            source = OpenAlexSource(base, journals=["prl"])
            source.set_arxiv_lookup_source(arxiv)
            source._api_request = lambda _url, _params: _page(works)
            papers = source.fetch_papers(days=1)

        self.assertEqual(session.post.call_count, 1)
        self.assertEqual([paper.paper_id for paper in papers], [work["doi"] for work in works])
        self.assertEqual([paper.title for paper in papers], [work["title"] for work in works])

    def test_only_ids_missing_from_a_successful_batch_get_one_single_lookup(self):
        first_batch = [f"2501.{10000 + index}" for index in range(ARXIV_ID_LOOKUP_BATCH_SIZE)]
        missing_id = first_batch[4]
        failed_id = "2501.20000"
        works = []
        for index, arxiv_id in enumerate([*first_batch, failed_id, missing_id], start=1):
            work = _work(index)
            work["locations"] = [{
                "source": {"display_name": "arXiv"},
                "landing_page_url": f"https://arxiv.org/abs/{arxiv_id}",
            }]
            works.append(work)

        with tempfile.TemporaryDirectory() as temp_dir:
            source = OpenAlexSource(Path(temp_dir), journals=["prl"])
            source._api_request = lambda _url, _params: _page(works)
            first_records = {
                arxiv_id: _arxiv_record(arxiv_id) for arxiv_id in first_batch if arxiv_id != missing_id
            }
            with patch.object(source, "_fetch_arxiv_records", side_effect=[
                first_records, RuntimeError("second batch failed"), {missing_id: _arxiv_record(missing_id)},
            ]) as lookup:
                papers = source.fetch_papers(days=1)
            calls = [call.args[0] for call in lookup.call_args_list]

        self.assertEqual(calls, [first_batch, [failed_id], [missing_id]])
        self.assertEqual([paper.paper_id for paper in papers], [work["doi"] for work in works])
        self.assertEqual(papers[-2].title, works[-2]["title"])
        self.assertTrue(all(paper.title == "Batched arXiv title" for paper in papers[:len(first_batch)]))
        self.assertEqual(papers[-1].title, "Batched arXiv title")

    def test_search_agent_rejects_unknown_source_instead_of_ignoring_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "未知数据源代码"):
                SearchAgent(
                    Path(temp_dir),
                    enabled_sources=["arxiv", "typo-source"],
                    enable_semantic_scholar=False,
                )

    def test_search_agent_rejects_unknown_journal_configuration(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "未知 OpenAlex 期刊代码"):
                SearchAgent(
                    Path(temp_dir),
                    enabled_sources=["arxiv"],
                    journals=["typo-journal"],
                    enable_semantic_scholar=False,
                )

    def test_search_agent_accepts_declarative_openalex_journal(self):
        definition = {
            "type": "openalex_journal",
            "code": "custom_physics",
            "display_name": "Custom Phys.",
            "full_name": "Custom Physics Journal",
            "issn": ["1234-567X"],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            agent = SearchAgent(
                Path(temp_dir),
                enabled_sources=["custom_physics"],
                extra_source_definitions=[definition],
                enable_semantic_scholar=False,
                use_legacy_history_filter=False,
            )

            self.assertEqual(agent.get_enabled_sources(), ["custom_physics"])
            self.assertEqual(
                agent.sources["openalex"].get_journal_info("custom_physics")["issn"],
                ["1234-567X"],
            )

    def test_search_agent_openalex_switch_prevents_all_journal_requests(self):
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "sources.search_agent.OpenAlexSource"
        ) as openalex_source:
            agent = SearchAgent(
                Path(temp_dir),
                enabled_sources=["arxiv", "prl"],
                enable_openalex=False,
                enable_semantic_scholar=False,
            )

        openalex_source.assert_not_called()
        self.assertEqual(agent.get_enabled_sources(), ["arxiv"])

        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "sources.search_agent.OpenAlexSource"
        ) as openalex_source:
            agent = SearchAgent(
                Path(temp_dir),
                enabled_sources=["arxiv", "prl"],
                enable_openalex="false",
                enable_semantic_scholar=False,
            )

        openalex_source.assert_not_called()
        self.assertEqual(agent.get_enabled_sources(), ["arxiv"])

        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(ValueError, "OpenAlex 已关闭"):
                SearchAgent(
                    Path(temp_dir),
                    enabled_sources=["prl"],
                    enable_openalex=False,
                    enable_semantic_scholar=False,
                )

    def test_pipeline_returns_failed_result_and_keeps_openalex_watermark_on_fetch_error(self):
        class _SearchAgent:
            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["prl"]

            def fetch_all_papers(self, **_kwargs):
                raise OpenAlexFetchError("malformed upstream work")

        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "daily.db"
            fake_settings = SimpleNamespace(
                TOKEN_TRACKING_ENABLED=False,
                DAILY_RESEARCH_PERSISTENCE_ENABLED=True,
                DAILY_RESEARCH_DB_PATH=db_path,
                ENABLE_MARKDOWN_REPORT=True,
                ENABLE_HTML_REPORT=False,
                REPORTS_DIR=Path(temp_dir) / "reports",
                ENABLE_NOTIFICATIONS=False,
                ENABLED_SOURCES=["prl"],
                TARGET_DOMAINS=[],
                TARGET_JOURNALS=["prl"],
                DAILY_SCAN_WINDOW_DAYS=3,
                ENABLE_REFERENCE_EXTRACTION=False,
                PRIMARY_KEYWORDS=["quantum"],
                PRIMARY_KEYWORD_WEIGHT=1.0,
                SCORE_STRATEGY="core_relevance_v2",
                CORE_RELEVANCE_THRESHOLD=6.0,
                CORE_KEYWORD_MIN_SCORE=8.0,
                HISTORY_DIR=Path(temp_dir) / "history",
                OPENALEX_API_KEY="",
                ENABLE_SEMANTIC_SCHOLAR_TLDR=False,
                SEMANTIC_SCHOLAR_API_KEY="",
                KEYWORD_TRACKER_ENABLED=False,
                DAILY_ENABLE_DEEP_ANALYSIS=False,
                normalized_score_strategy=lambda: "core_relevance_v2",
            )
            with (
                patch("modes.daily_research.settings", fake_settings),
                patch("modes.daily_research.SearchAgent", _SearchAgent),
                patch("modes.daily_research.KeywordAgent", _KeywordAgent),
            ):
                result = DailyResearchPipeline().run()

            self.assertIsInstance(result, RunResult)
            self.assertFalse(result.success)
            self.assertIn("OpenAlex 期刊抓取失败", result.error_message)
            store = DailyResearchStore(db_path)
            recent = store.get_recent_runs(1)[0]
            self.assertEqual(recent["status"], "failed")
            self.assertEqual(recent["scanned_sources"], ["prl"])
            self.assertIsNone(store.get_scan_watermark("prl"))

    def test_pipeline_registers_every_source_receipt_before_advancing_watermarks(self):
        class _SearchAgent:
            received_callback_sources = set()

            def __init__(self, **_kwargs):
                pass

            def get_enabled_sources(self):
                return ["huggingface_papers", "prl"]

            def fetch_all_papers(self, **kwargs):
                callbacks = kwargs["scan_receipt_callbacks"]
                self.__class__.received_callback_sources = set(callbacks)
                for source, callback in callbacks.items():
                    callback(
                        {
                            "source": source,
                            "status": "succeeded",
                            "scanned_at": "2026-08-13T08:00:00+00:00",
                            "receipt_kind": "source_summary_v1",
                            "domain_receipts": [],
                            "total_new_candidates": 0,
                        }
                    )
                return {}

        class _KeywordAgent:
            def get_all_keywords(self):
                return {"quantum": 1.0}

        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "daily.db"
            fake_settings = SimpleNamespace(
                TOKEN_TRACKING_ENABLED=False,
                DAILY_RESEARCH_PERSISTENCE_ENABLED=True,
                DAILY_RESEARCH_DB_PATH=db_path,
                ENABLE_MARKDOWN_REPORT=True,
                ENABLE_HTML_REPORT=False,
                REPORTS_DIR=Path(temp_dir) / "reports",
                ENABLE_NOTIFICATIONS=False,
                ENABLED_SOURCES=["huggingface_papers", "prl"],
                TARGET_DOMAINS=[],
                TARGET_JOURNALS=["prl"],
                DAILY_SCAN_WINDOW_DAYS=3,
                ENABLE_REFERENCE_EXTRACTION=False,
                PRIMARY_KEYWORDS=["quantum"],
                PRIMARY_KEYWORD_WEIGHT=1.0,
                SCORE_STRATEGY="core_relevance_v2",
                CORE_RELEVANCE_THRESHOLD=6.0,
                CORE_KEYWORD_MIN_SCORE=8.0,
                HISTORY_DIR=Path(temp_dir) / "history",
                OPENALEX_API_KEY="",
                ENABLE_SEMANTIC_SCHOLAR_TLDR=False,
                SEMANTIC_SCHOLAR_API_KEY="",
                KEYWORD_TRACKER_ENABLED=False,
                DAILY_ENABLE_DEEP_ANALYSIS=False,
                normalized_score_strategy=lambda: "core_relevance_v2",
            )
            with (
                patch("modes.daily_research.settings", fake_settings),
                patch("modes.daily_research.SearchAgent", _SearchAgent),
                patch("modes.daily_research.KeywordAgent", _KeywordAgent),
            ):
                result = DailyResearchPipeline().run()

            store = DailyResearchStore(db_path)
            recent = store.get_recent_runs(1)[0]
            watermarks = {
                source: store.get_scan_watermark(source)
                for source in ("huggingface_papers", "prl")
            }

        self.assertTrue(result.success)
        self.assertEqual({"huggingface_papers", "prl"}, _SearchAgent.received_callback_sources)
        self.assertEqual("completed", recent["status"])
        self.assertEqual(
            {"huggingface_papers", "prl"}, {receipt["source"] for receipt in recent["receipts"]}
        )
        self.assertTrue(all(watermarks.values()))


if __name__ == "__main__":
    unittest.main()
