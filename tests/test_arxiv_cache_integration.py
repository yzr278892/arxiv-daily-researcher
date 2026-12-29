"""Real SDK pagination through an isolated, synthetic shared collector."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from threading import Thread
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import arxiv
import pytest

from test_arxiv_cache import atom_page
from sources.arxiv_source import ArxivSource
from utils.arxiv_cache import ArxivPageCache
from utils.arxiv_client import ArxivTransportSession
from utils.arxiv_collector import ArxivCollectorClient, make_collector_server
from utils.arxiv_request import ArxivRequestController, ArxivRequestDeferred


URL = "https://export.arxiv.org/api/query?search_query=cat%3Aquant-ph&max_results=1"
TOKEN = "synthetic-collector-token-0123456789abcdef"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 11, 17, 12, tzinfo=timezone.utc).timestamp()

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Response:
    def __init__(self, content=b"", status=200, headers=None):
        self.content, self.status_code = content, status
        self.headers = headers or {"Content-Type": "application/atom+xml"}
        self.closed = False

    def iter_content(self, chunk_size):
        yield self.content

    def close(self):
        self.closed = True


class Upstream:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        assert self.responses, "unexpected extra upstream request"
        return self.responses.pop(0)


def controller(root, clock, upstream):
    return ArxivRequestController(root, session=upstream, clock=clock, sleep=clock.sleep,
                                  jitter=lambda: 0, cache=ArxivPageCache(root, clock=clock))


def source(root, transport):
    with patch("utils.arxiv_client.create_arxiv_transport", return_value=transport):
        result = ArxivSource(root, load_legacy_history=False)
    result.client = arxiv.Client(page_size=1, delay_seconds=0, num_retries=0)
    result.client._session.close()
    result.client._session = transport
    return result


def test_failed_second_page_resumes_after_restart_without_refetching_success(tmp_path):
    clock = Clock()
    upstream = Upstream([
        Response(atom_page(["2611.00001v1"], total=2, items_per_page=1)),
        Response(status=429, headers={"Retry-After": "120"}),
        Response(atom_page(["2611.00002v1"], start=1, total=2, items_per_page=1)),
    ])
    first = controller(tmp_path, clock, upstream)
    scanner = source(tmp_path, ArxivTransportSession(tmp_path, controller=first))
    scan = lambda s: s.fetch_domain_papers_between(date(2026, 11, 17), date(2026, 11, 17), ["quant-ph"])
    with pytest.raises(ArxivRequestDeferred) as failure:
        scan(scanner)
    assert len(upstream.calls) == 2
    restarted = controller(tmp_path, clock, upstream)
    second_scanner = source(tmp_path, ArxivTransportSession(tmp_path, controller=restarted))
    with pytest.raises(ArxivRequestDeferred):
        scan(second_scanner)
    assert len(upstream.calls) == 2
    clock.now = failure.value.retry_at
    papers = scan(second_scanner)
    assert {paper.paper_id for paper in papers} == {"2611.00001v1", "2611.00002v1"}
    assert len(upstream.calls) == 3
    assert restarted.status()["pending_requests"] == 0
    assert len(scan(source(tmp_path, ArxivTransportSession(tmp_path, controller=restarted)))) == 2
    assert len(upstream.calls) == 3


def test_partitioned_daily_scan_reuses_pages_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr("sources.arxiv_source._ARXIV_MAX_DAILY_QUERY_PAGES", 2)
    clock = Clock()
    anchor = datetime.fromtimestamp(clock.now, timezone.utc)
    new_id = "2611.00001v1"
    revised_id = "hep-th/9108001v2"
    old_published = "1991-08-15T00:00:00Z"
    upstream = Upstream([
        Response(atom_page([new_id], items_per_page=1)),
        Response(atom_page([new_id], total=3, items_per_page=1)),
        Response(atom_page([revised_id], start=1, total=3, items_per_page=1, published=old_published)),
        Response(atom_page([new_id], items_per_page=1)),
        Response(atom_page([revised_id], total=2, items_per_page=1, published=old_published)),
        Response(status=429, headers={"Retry-After": "120"}),
        Response(atom_page(
            ["hep-th/9108002v1"], start=1, total=2, items_per_page=1,
            published=old_published, updated=old_published,
        )),
    ])
    options = {"days": 60, "domains": ["quant-ph"], "scan_started_at": anchor}
    receipts = []
    first = source(tmp_path, ArxivTransportSession(
        tmp_path, controller=controller(tmp_path, clock, upstream)
    ))
    with pytest.raises(ArxivRequestDeferred) as failure:
        first.fetch_papers(**options, scan_receipt_callback=receipts.append)
    assert receipts[0]["status"] == "failed"
    initial_urls = list(upstream.calls)
    assert len(initial_urls) == 6
    parts = [parse_qs(urlsplit(url).query) for url in initial_urls]
    assert parts[2]["start"] == ["1"]
    assert parts[3]["search_query"] == ["cat:quant-ph AND submittedDate:[202609160000 TO 202611180000]"]
    assert parts[5]["search_query"] == ["cat:quant-ph AND submittedDate:[199101010000 TO 202609160000]"]
    assert parts[5]["start"] == ["1"]
    assert all(part["sortBy"] == ["lastUpdatedDate"] for part in parts[1:])

    restarted = source(tmp_path, ArxivTransportSession(
        tmp_path, controller=controller(tmp_path, clock, upstream)
    ))
    clock.now = failure.value.retry_at
    papers = restarted.fetch_papers(**options, scan_receipt_callback=receipts.append)
    assert {paper.paper_id for paper in papers} == {new_id, revised_id}
    assert receipts[1]["status"] == "succeeded"
    assert upstream.calls == [*initial_urls, initial_urls[-1]]


def test_two_http_clients_share_one_physical_request_and_cached_cooldown_page(tmp_path):
    clock = Clock()
    upstream = Upstream([Response(atom_page(["2611.00001v1"], items_per_page=1)),
                         Response(status=429, headers={"Retry-After": "120"})])
    budget = controller(tmp_path, clock, upstream)
    server = make_collector_server(("127.0.0.1", 0), TOKEN, budget.get)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    clients = [ArxivCollectorClient(f"http://127.0.0.1:{server.server_port}", TOKEN) for _ in range(2)]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pages = list(pool.map(lambda client: client.get(URL), clients))
        assert all(page.status_code == 200 for page in pages)
        assert len(upstream.calls) == 1
        with pytest.raises(ArxivRequestDeferred):
            clients[0].get(URL.replace("quant-ph", "cs.AI"))
        assert clients[1].get(URL).status_code == 200
        with pytest.raises(ArxivRequestDeferred):
            clients[1].get(URL.replace("quant-ph", "cs.LG"))
        assert len(upstream.calls) == 2
    finally:
        for client in clients:
            client.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_index_change_invalidates_all_query_pages_and_requires_complete_rescan(tmp_path):
    clock = Clock()
    first = atom_page(["2611.00001v1"], total=2, items_per_page=1)
    changed = atom_page(["2611.00002v1"], start=1, total=3, items_per_page=1)
    upstream = Upstream([Response(first), Response(changed)])
    budget = controller(tmp_path, clock, upstream)
    budget.get(URL)
    with pytest.raises(ArxivRequestDeferred) as failure:
        budget.get(URL + "&start=1")
    assert failure.value.status_code == 503
    assert failure.value.upstream_status == 200
    assert failure.value.page_start == 1
    assert failure.value.pagination_conflict
    assert "索引已更新" in str(failure.value)
    assert "HTTP 200" in str(failure.value)
    assert "HTTP 503" not in str(failure.value)
    assert budget.cache.get(URL) is None
    assert budget.cache.get(URL + "&start=1") is None

    restarted = controller(tmp_path, clock, upstream)
    with pytest.raises(ArxivRequestDeferred) as blocked:
        restarted.get(URL)
    assert str(blocked.value) == str(failure.value)
    assert blocked.value.page_start == 1
    assert blocked.value.upstream_status == 200
    assert not blocked.value.pagination_conflict
    assert len(upstream.calls) == 2


@pytest.mark.parametrize(("later_id", "later_total", "reason"), [
    ("2611.00002v1", 3, "索引已更新"),
    ("2611.00001v1", 2, "重复论文"),
])
def test_paging_inconsistency_across_cache_cycles_defers_scan(tmp_path, later_id, later_total, reason):
    clock = Clock()
    upstream = Upstream([
        Response(atom_page(["2611.00001v1"], total=2, items_per_page=1)),
        Response(atom_page([later_id], start=1, total=later_total, items_per_page=1)),
    ])
    budget = controller(tmp_path, clock, upstream)
    session = ArxivTransportSession(tmp_path, controller=budget)
    session.get(URL)
    clock.now += 24 * 3600
    with pytest.raises(ArxivRequestDeferred, match=reason):
        session.get(URL + "&start=1")
    assert budget.cache.get(URL + "&start=1") is None


def test_repeated_paper_on_two_pages_defers_range_and_restarts_from_page_zero(tmp_path):
    clock = Clock()
    upstream = Upstream([
        Response(atom_page(["2611.00001v1"], total=2, items_per_page=1)),
        Response(atom_page(["2611.00001v1"], start=1, total=2, items_per_page=1)),
        Response(atom_page(["2611.00002v1"], total=2, items_per_page=1)),
        Response(atom_page(["2611.00001v1"], start=1, total=2, items_per_page=1)),
    ])
    day = date(2026, 11, 17)
    scanner = source(tmp_path, ArxivTransportSession(tmp_path, controller=controller(tmp_path, clock, upstream)))
    scan = lambda s: s.fetch_domain_papers_between(day, day, ["quant-ph"])
    with pytest.raises(ArxivRequestDeferred) as failure:
        scan(scanner)
    assert "重复论文" in str(failure.value)
    assert failure.value.pagination_conflict
    page_zero, page_one = upstream.calls
    restarted = controller(tmp_path, clock, upstream)
    assert restarted.cache.get(page_zero) is None
    assert restarted.cache.get(page_one) is None
    clock.now = failure.value.retry_at
    papers = scan(source(tmp_path, ArxivTransportSession(tmp_path, controller=restarted)))
    assert {paper.paper_id for paper in papers} == {"2611.00001v1", "2611.00002v1"}
    assert upstream.calls == [page_zero, page_one, page_zero, page_one]


@pytest.mark.parametrize("body", [b"<html>rate exceeded</html>", b"invalid", atom_page([], total=1, items_per_page=1)])
def test_invalid_200_response_never_becomes_cached_empty_success(tmp_path, body):
    clock = Clock()
    upstream = Upstream([Response(body)])
    budget = controller(tmp_path, clock, upstream)
    with pytest.raises(ArxivRequestDeferred):
        budget.get(URL)
    assert budget.cache.get(URL) is None
    with pytest.raises(ArxivRequestDeferred):
        budget.get(URL)
    assert len(upstream.calls) == 1


def test_query_invalidation_preserves_other_categories(tmp_path):
    cache = ArxivPageCache(tmp_path)
    cache.put(URL, atom_page(["2611.00001v1"], total=2, items_per_page=1))
    cache.put(URL + "&start=1", atom_page(["2611.00002v1"], start=1, total=2, items_per_page=1))
    other = URL.replace("quant-ph", "cs.AI")
    cache.put(other, atom_page(["2611.00003v1"], items_per_page=1))
    cache.invalidate_query(URL)
    assert cache.get(URL) is None
    assert cache.get(URL + "&start=1") is None
    assert cache.get(other) is not None


def test_daily_retry_uses_identical_day_envelope_and_preserves_lookback(tmp_path):
    scanner = source(tmp_path, Mock())
    scanner.client = Mock(page_size=100)
    scanner.client.results.return_value = []
    queries = []
    for hour in (12, 13):
        current = datetime(2026, 11, 17, hour, tzinfo=timezone.utc)
        with patch("sources.arxiv_source.datetime") as dates:
            dates.now.return_value = current
            scanner.fetch_papers(1, domains=["quant-ph"])
        queries.append([call.args[0].query for call in scanner.client.results.call_args_list])
        scanner.client.results.reset_mock()
    assert queries[0] == queries[1]
    assert "202611140000 TO 202611180000" in queries[0][0]


def test_daily_scan_keeps_a_typical_multi_page_window_in_single_responses(tmp_path):
    clock = Clock()
    ids = [f"2611.{number:05}v1" for number in range(1, 511)]
    upstream = Upstream([
        Response(atom_page(ids[:200], items_per_page=1000)),
        Response(atom_page(ids, items_per_page=1000)),
    ])
    transport = ArxivTransportSession(tmp_path, controller=controller(tmp_path, clock, upstream))
    with patch("utils.arxiv_client.create_arxiv_transport", return_value=transport):
        scanner = ArxivSource(tmp_path, load_legacy_history=False)

    papers = scanner.fetch_papers(
        days=1, domains=["quant-ph"],
        scan_started_at=datetime.fromtimestamp(clock.now, timezone.utc),
    )

    assert {paper.paper_id for paper in papers} == set(ids)
    pages = [parse_qs(urlsplit(url).query) for url in upstream.calls]
    assert [(page["start"], page["max_results"]) for page in pages] == [
        (["0"], ["1000"]), (["0"], ["1000"]),
    ]



@pytest.mark.parametrize(("later_updated", "same_cycle"), [
    ("2026-11-17T12:00:07Z", True),
    ("2026-11-17T20:00:07+08:00", True),
    ("2026-11-18T01:00:07Z", False),
])
@pytest.mark.parametrize("cross_cache_cycle", [False, True])
def test_paging_uses_publication_cycle_instead_of_exact_feed_timestamp(
    tmp_path, later_updated, same_cycle, cross_cache_cycle,
):
    clock = Clock()
    upstream = Upstream([
        Response(atom_page(
            ["2611.00001v1"], total=2, items_per_page=1,
            feed_updated="2026-11-17T12:00:00Z",
        )),
        Response(atom_page(
            ["2611.00002v1"], start=1, total=2, items_per_page=1,
            feed_updated=later_updated,
        )),
    ])
    budget = controller(tmp_path, clock, upstream)
    session = ArxivTransportSession(tmp_path, controller=budget)
    session.get(URL)
    if cross_cache_cycle:
        clock.now += 24 * 3600

    if same_cycle:
        assert session.get(URL + "&start=1").status_code == 200
        assert budget.cache.get(URL + "&start=1") is not None
    else:
        with pytest.raises(ArxivRequestDeferred, match="索引已更新"):
            session.get(URL + "&start=1")
