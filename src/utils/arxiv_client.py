"""Connect arxiv.py's parser to the application's shared HTTP budget."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit
from xml.etree import ElementTree

from utils.arxiv_cache import arxiv_paging_signature, atom_page_paper_ids
from utils.arxiv_request import (
    ARXIV_RETRY_INITIAL_SECONDS,
    ArxivRequestController,
    ArxivRequestDeferred,
)


@dataclass
class _PagingSnapshot:
    total: int
    publication_cycle: str
    paper_offsets: dict[str, int] = field(default_factory=dict)


class ArxivTransportSession:
    """The small Session interface used by arxiv.py, with shared scheduling.

    Keep ``proxies`` compatible with the SDK Session while passing explicit
    proxies at request level, where requests gives them precedence over its
    environment defaults. Every new Client still uses the same on-disk budget.
    """

    def __init__(self, data_dir: Path, *, proxy_dict=None, controller=None):
        self.proxies = dict(proxy_dict or {})
        self.controller = controller or ArxivRequestController(Path(data_dir))
        self._query_pages: dict[str, _PagingSnapshot] = {}

    def get(self, url: str, **kwargs):
        response = self.controller.get(url, proxies=self.proxies or None, **kwargs)
        if response.status_code == 200:
            self._check_paging_snapshot(url, response.content)
        return response

    def _check_paging_snapshot(self, url: str, content: bytes) -> None:
        """Reject mixed snapshots and cross-page duplicates, including across cache cycles."""
        params = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
        start = int(params.pop("start", "0"))
        key = urlencode(sorted(params.items()))
        feed = ElementTree.fromstring(content)
        total, publication_cycle = arxiv_paging_signature(
            feed.findtext("{http://a9.com/-/spec/opensearch/1.1/}totalResults"),
            feed.findtext("{http://www.w3.org/2005/Atom}updated"),
        )
        paper_ids = atom_page_paper_ids(feed)
        previous = self._query_pages.get(key) if start else None
        snapshot = previous or _PagingSnapshot(total, publication_cycle)
        problem = ""
        if (snapshot.total, snapshot.publication_cycle) != (total, publication_cycle):
            problem = "arXiv 分页期间索引已更新"
        elif any(snapshot.paper_offsets.get(paper_id, start) != start for paper_id in paper_ids):
            problem = "arXiv 同一查询的分页包含重复论文"
        if problem:
            self._query_pages.pop(key, None)
            cache = getattr(self.controller, "cache", None)
            if cache is not None:
                cache.invalidate_query(url)
            now = time.time()
            raise ArxivRequestDeferred(
                now + ARXIV_RETRY_INITIAL_SECONDS,
                status_code=503,
                reason=f"{problem}，重跑时将重新核对完整窗口",
                now=now,
                upstream_status=200,
                page_start=start,
                pagination_conflict=True,
            )
        if start + len(paper_ids) >= total:
            self._query_pages.pop(key, None)
            return
        snapshot.paper_offsets.update(dict.fromkeys(paper_ids, start))
        self._query_pages[key] = snapshot
        if len(self._query_pages) > 256:
            self._query_pages.pop(next(iter(self._query_pages)))

    def close(self) -> None:
        close = getattr(self.controller, "close", None)
        if callable(close):
            close()


def create_local_transport(settings: Any = None, *, proxy_dict=None):
    """Build the local collector transport without importing runtime eagerly."""
    if settings is None:
        from config import settings

    if proxy_dict is None:
        proxy_dict = settings.get_proxy_dict("arxiv")
    from utils.arxiv_cache import ArxivPageCache

    controller = ArxivRequestController(
        settings.DATA_DIR,
        cache=ArxivPageCache(settings.DATA_DIR),
        contact_email=getattr(settings, "ARXIV_CONTACT_EMAIL", ""),
    )
    return ArxivTransportSession(settings.DATA_DIR, proxy_dict=proxy_dict, controller=controller)


def create_arxiv_transport(settings: Any = None, *, proxy_dict=None):
    """Select the sole upstream collector, with no automatic direct fallback."""
    if settings is None:
        from config import settings

    collector_url = str(getattr(settings, "ARXIV_COLLECTOR_URL", "") or "").strip()
    if collector_url and getattr(settings, "ARXIV_COLLECTOR_ENABLED", None) is not False:
        from utils.arxiv_collector import ArxivCollectorClient

        remote = ArxivCollectorClient(collector_url, getattr(settings, "ARXIV_COLLECTOR_TOKEN", ""))
        return ArxivTransportSession(settings.DATA_DIR, controller=remote)
    return create_local_transport(settings, proxy_dict=proxy_dict)
