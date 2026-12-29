import multiprocessing
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from html import escape
from pathlib import Path
from unittest.mock import patch

import arxiv

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from utils.arxiv_cache import (  # noqa: E402
    ArxivCacheValidationError,
    ArxivPageCache,
    announcement_cycle_id,
    canonical_arxiv_query_url,
    validate_arxiv_atom_page,
)


QUERY = "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&max_results=100"
CYCLE = "synthetic-announcement"


def atom_page(
    ids=(), *, start=0, total=None, items_per_page=100, feed_updated="2026-11-17T00:00:00Z",
    published="2026-11-17T00:00:00Z", updated="2026-11-17T00:00:00Z",
):
    """Minimal valid SDK-compatible page; every record is synthetic."""
    ids = list(ids)
    if total is None:
        total = start + len(ids)
    entries = "".join(
        f'''<entry><id>https://arxiv.org/abs/{escape(paper_id)}</id>
        <title>Synthetic paper {escape(paper_id)}</title><summary>Synthetic abstract.</summary>
        <published>{escape(published)}</published><updated>{escape(updated)}</updated>
        <author><name>Synthetic Author</name></author>
        <arxiv:primary_category term="quant-ph"/>
        <category term="quant-ph" scheme="http://arxiv.org/schemas/atom"/>
        <link href="https://arxiv.org/abs/{escape(paper_id)}" rel="alternate" type="text/html"/>
        <link href="https://arxiv.org/pdf/{escape(paper_id)}" title="pdf" rel="related" type="application/pdf"/>
        </entry>'''
        for paper_id in ids
    )
    return f'''<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom">
    <id>urn:synthetic:query</id><title>Synthetic arXiv query</title><updated>{escape(feed_updated)}</updated>
    <opensearch:totalResults>{total}</opensearch:totalResults>
    <opensearch:startIndex>{start}</opensearch:startIndex>
    <opensearch:itemsPerPage>{items_per_page}</opensearch:itemsPerPage>{entries}</feed>'''.encode()


def _put_process(root, index, results):
    try:
        cache = ArxivPageCache(Path(root))
        for number in range(3):
            paper_id = f"2611.{index * 3 + number:05}v1"
            url = f"https://export.arxiv.org/api/query?id_list={paper_id}"
            cache.put(url, atom_page([paper_id], items_per_page=10), cycle_id=CYCLE)
            if cache.get(url, cycle_id=CYCLE) is None:
                raise AssertionError("writer could not recover its committed page")
        results.put(None)
    except BaseException as exc:
        results.put(str(exc))
        raise


class ArxivPageValidationTests(unittest.TestCase):
    def test_parameter_order_and_explicit_defaults_share_key(self):
        one = "https://export.arxiv.org/api/query?search_query=all%3Aelectron"
        two = ("https://EXPORT.ARXIV.ORG:443/api/query?sortOrder=descending&start=000&"
               "id_list=&max_results=10&search_query=all%3Aelectron&sortBy=relevance")
        self.assertEqual(canonical_arxiv_query_url(one), canonical_arxiv_query_url(two))

    def test_expression_id_order_page_and_sort_semantics_remain_distinct(self):
        query_one = "https://export.arxiv.org/api/query?search_query=all%3A%22quantum++spin%22"
        query_two = "https://export.arxiv.org/api/query?search_query=all%3A%22quantum+spin%22"
        self.assertNotEqual(canonical_arxiv_query_url(query_one), canonical_arxiv_query_url(query_two))
        first = "https://export.arxiv.org/api/query?id_list=2611.00001v1,2611.00002v1"
        second = "https://export.arxiv.org/api/query?id_list=2611.00002v1,2611.00001v1"
        self.assertNotEqual(canonical_arxiv_query_url(first), canonical_arxiv_query_url(second))
        for different in [QUERY + "&start=100", QUERY + "&sortBy=submittedDate", QUERY + "&sortOrder=ascending"]:
            self.assertNotEqual(canonical_arxiv_query_url(QUERY), canonical_arxiv_query_url(different))

    def test_unsafe_unsupported_and_duplicate_queries_are_rejected(self):
        invalid = [
            "http://export.arxiv.org/api/query?search_query=x",
            "https://arxiv.org/api/query?search_query=x",
            "https://export.arxiv.org.evil.test/api/query?search_query=x",
            "https://user:password@export.arxiv.org/api/query?search_query=x",
            "https://export.arxiv.org:444/api/query?search_query=x",
            "https://export.arxiv.org/api/query/?search_query=x",
            "https://export.arxiv.org/api/%71uery?search_query=x",
            "https://export.arxiv.org/api/query?search_query=x#fragment",
            QUERY + "&search_query=y", QUERY + "&url=https%3A%2F%2Fexample.test",
            QUERY + "&start=-1", QUERY + "&start=30001", QUERY + "&start=1.5",
            QUERY.replace("max_results=100", "max_results=2001"),
            QUERY.replace("max_results=100", "max_results=0"),
            QUERY + "&sortOrder=sideways", QUERY + "&sortBy=title",
            "https://export.arxiv.org/api/query?id_list=not-a-paper",
            "https://export.arxiv.org/api/query?id_list=2611.00001,,2611.00002",
            "https://export.arxiv.org/api/query?search_query=x%0Ay",
            "https://export.arxiv.org/api/query",
        ]
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ArxivCacheValidationError):
                canonical_arxiv_query_url(url)

    def test_valid_empty_final_and_server_sized_pages_are_accepted(self):
        for per_page in (0, 100):
            validate_arxiv_atom_page(QUERY, atom_page([], total=0, items_per_page=per_page))
        for per_page in (3, 100):
            validate_arxiv_atom_page(QUERY + "&start=100", atom_page(
                ["2611.00001v1", "2611.00002v1", "2611.00003v1"],
                start=100, total=103, items_per_page=per_page))
        validate_arxiv_atom_page(QUERY, atom_page(["2611.00001v1"], total=101, items_per_page=1))
        validate_arxiv_atom_page(QUERY + "&start=200", atom_page([], start=200, total=100))

    def test_page_counters_match_request_and_received_entries(self):
        invalid_pages = [
            atom_page(["2611.00001v1"], start=1),
            atom_page(["2611.00001v1"], total=0),
            atom_page([], total=1),
            atom_page(["2611.00001v1"], items_per_page=0),
            atom_page(["2611.00001v1"], items_per_page=101),
            atom_page(["2611.00001v1"], total=100, items_per_page=100),
            atom_page(["2611.00001v1"]).replace(b"<opensearch:totalResults>1", b"<opensearch:totalResults>-1"),
        ]
        for page in invalid_pages:
            with self.subTest(page=page[:70]), self.assertRaises(ArxivCacheValidationError):
                validate_arxiv_atom_page(QUERY, page)

    def test_invalid_atom_and_error_responses_are_rejected(self):
        good = atom_page(["2611.00001v1"])
        invalid = [
            b"rate exceeded", b"<html><body>Too many requests</body></html>", b"<feed/>",
            b'<!DOCTYPE feed [<!ENTITY x "bad">]>' + good,
            good.replace(b"https://arxiv.org/abs/2611.00001v1", b"http://arxiv.org/api/errors#invalid_query"),
            good.replace(b"<summary>Synthetic abstract.</summary>", b""),
            good.replace(b"<published>2026-11-17T00:00:00Z</published>", b""),
            good.replace(b"2026-11-17T00:00:00Z", b"2026-11-17T00:00:00"),
            good.replace(b"<author><name>Synthetic Author</name></author>", b""),
            good.replace(b'<arxiv:primary_category term="quant-ph"/>', b""),
            atom_page(["2611.00001v1", "2611.00001v1"]),
        ]
        for page in invalid:
            with self.subTest(page=page[:70]), self.assertRaises(ArxivCacheValidationError):
                validate_arxiv_atom_page(QUERY, page)
        with self.assertRaises(ArxivCacheValidationError):
            validate_arxiv_atom_page(QUERY, good, {"Content-Type": "text/html"})
        with patch("utils.arxiv_cache.MAX_ARXIV_PAGE_BYTES", len(good) - 1):
            with self.assertRaises(ArxivCacheValidationError):
                validate_arxiv_atom_page(QUERY, good)

    def test_announcement_boundaries_and_dst_use_eastern_time(self):
        def cycle(value):
            return announcement_cycle_id(datetime.fromisoformat(value).timestamp())
        self.assertEqual(cycle("2026-11-17T19:59:59-05:00"), "2026-11-17:day")
        self.assertEqual(cycle("2026-11-17T20:00:00-05:00"), "2026-11-17:announcement")
        self.assertEqual(cycle("2026-11-17T22:30:00-05:00"), "2026-11-17:indexing")
        self.assertEqual(cycle("2026-11-18T00:00:00-05:00"), "2026-11-18:day")
        self.assertEqual(cycle("2026-07-17T23:59:59-04:00"), "2026-07-17:indexing")


class ArxivPersistentPageCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = datetime.fromisoformat("2026-11-17T12:00:00+00:00").timestamp()
        self.cache = ArxivPageCache(self.root, clock=lambda: self.now)
        self.page = atom_page(["2611.00001v1"])

    def test_valid_page_survives_restart_and_credentials_are_not_cached(self):
        self.cache.put(QUERY, self.page, {"Content-Type": "application/atom+xml; charset=UTF-8",
            "Authorization": "synthetic", "Set-Cookie": "synthetic", "X-Other": "ignored"}, cycle_id=CYCLE)
        restarted = ArxivPageCache(self.root, clock=lambda: self.now)
        hit = restarted.get(QUERY, cycle_id=CYCLE)
        self.assertEqual(hit.content, self.page)
        self.assertEqual(hit.status_code, 200)
        self.assertEqual(hit.headers, {"content-type": "application/atom+xml; charset=UTF-8"})

    def test_explicit_cycle_isolation_retains_successful_prior_page_for_resume(self):
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        missing_next = QUERY + "&start=100"
        self.assertIsNone(self.cache.get(missing_next, cycle_id=CYCLE))
        self.assertEqual(self.cache.get(QUERY, cycle_id=CYCLE).content, self.page)
        self.assertIsNone(self.cache.get(QUERY, cycle_id="next-announcement"))

    def test_cached_page_is_consumed_by_the_actual_arxiv_sdk(self):
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        client = arxiv.Client(page_size=100, delay_seconds=6, num_retries=0)
        with patch.object(client._session, "get", side_effect=lambda url, **_kwargs: self.cache.get(url, cycle_id=CYCLE)) as request:
            result = list(client.results(arxiv.Search(query="cat:quant-ph", max_results=None)))
        self.assertEqual(request.call_count, 1)
        self.assertEqual([paper.get_short_id() for paper in result], ["2611.00001v1"])
        self.assertEqual(result[0].summary, "Synthetic abstract.")
        self.assertEqual(result[0].primary_category, "quant-ph")
        self.assertEqual(result[0].authors[0].name, "Synthetic Author")
        self.assertEqual(result[0].pdf_url, "https://arxiv.org/pdf/2611.00001v1")

    def test_default_cycle_invalidates_at_new_announcements(self):
        self.now = datetime.fromisoformat("2026-11-17T19:59:00-05:00").timestamp()
        self.cache.put(QUERY, self.page)
        self.assertIsNotNone(self.cache.get(QUERY))
        self.now += 60
        self.assertIsNone(self.cache.get(QUERY))

    def test_invalid_page_is_rejected_and_does_not_replace_valid_cache(self):
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        with self.assertRaises(ArxivCacheValidationError):
            self.cache.put(QUERY, b"rate exceeded", cycle_id=CYCLE)
        self.assertEqual(self.cache.get(QUERY, cycle_id=CYCLE).content, self.page)

    def test_corrupt_row_is_evicted_without_losing_other_pages(self):
        second = QUERY + "&sortBy=submittedDate"
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        self.cache.put(second, self.page, cycle_id=CYCLE)
        with sqlite3.connect(self.cache.path) as connection:
            connection.execute("UPDATE cached_pages SET content=? WHERE url=?", (b"bad cached body", canonical_arxiv_query_url(QUERY)))
        self.assertIsNone(self.cache.get(QUERY, cycle_id=CYCLE))
        self.assertIsNotNone(self.cache.get(second, cycle_id=CYCLE))

    def test_corrupt_database_rebuilds_only_disposable_cache(self):
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        authoritative = self.root / "daily.db"
        authoritative.write_bytes(b"synthetic authoritative state")
        self.cache.path.write_bytes(b"not an SQLite database")
        self.assertIsNone(self.cache.get(QUERY, cycle_id=CYCLE))
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        self.assertEqual(self.cache.get(QUERY, cycle_id=CYCLE).content, self.page)
        self.assertEqual(authoritative.read_bytes(), b"synthetic authoritative state")

    def test_expired_pages_and_backwards_clock_do_not_return_stale_data(self):
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        self.now += self.cache.retention_seconds + 1
        self.assertIsNone(self.cache.get(QUERY, cycle_id=CYCLE))
        self.cache.put(QUERY, self.page, cycle_id=CYCLE)
        self.now -= 120
        self.assertIsNone(self.cache.get(QUERY, cycle_id=CYCLE))

    def test_lru_count_and_byte_budgets_are_enforced(self):
        cache = ArxivPageCache(self.root, clock=lambda: self.now, max_entries=2, max_bytes=len(self.page) * 2)
        first, second, third = QUERY, QUERY + "&sortBy=submittedDate", QUERY + "&sortBy=lastUpdatedDate"
        cache.put(first, self.page, cycle_id=CYCLE)
        self.now += 1
        cache.put(second, self.page, cycle_id=CYCLE)
        self.now += 1
        cache.get(first, cycle_id=CYCLE)
        self.now += 1
        cache.put(third, self.page, cycle_id=CYCLE)
        self.assertIsNone(cache.get(second, cycle_id=CYCLE))
        self.assertIsNotNone(cache.get(first, cycle_id=CYCLE))
        self.assertIsNotNone(cache.get(third, cycle_id=CYCLE))
        with sqlite3.connect(cache.path) as connection:
            count, size = connection.execute("SELECT count(*),sum(byte_size) FROM cached_pages").fetchone()
        self.assertLessEqual(count, 2)
        self.assertLessEqual(size, len(self.page) * 2)

    def test_valid_page_larger_than_configured_cache_budget_remains_usable(self):
        cache = ArxivPageCache(self.root, clock=lambda: self.now, max_bytes=len(self.page) - 1)
        page = cache.put(QUERY, self.page, cycle_id=CYCLE)
        self.assertEqual(page.content, self.page)
        self.assertIsNone(cache.get(QUERY, cycle_id=CYCLE))

    def test_multiple_processes_commit_and_recover_their_pages(self):
        context = multiprocessing.get_context("fork")
        results = context.Queue()
        processes = [context.Process(target=_put_process, args=(str(self.root), index, results)) for index in range(3)]
        for process in processes:
            process.start()
        try:
            for process in processes:
                process.join(10)
                self.assertFalse(process.is_alive())
                self.assertEqual(process.exitcode, 0)
            self.assertEqual([results.get(timeout=2) for _ in processes], [None, None, None])
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
        cache = ArxivPageCache(self.root)
        for number in range(9):
            url = f"https://export.arxiv.org/api/query?id_list=2611.{number:05}v1"
            self.assertIsNotNone(cache.get(url, cycle_id=CYCLE))


if __name__ == "__main__":
    unittest.main()
