"""A throttled source stops once, without restarting successful queries."""

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sources.arxiv_source import ArxivSource
from utils.arxiv_request import ArxivRequestDeferred


@pytest.mark.parametrize("operation", ["daily", "trend", "range", "ids"])
def test_every_source_entry_defers_once_with_original_retry_deadline(tmp_path, operation):
    source = ArxivSource(tmp_path, load_legacy_history=False)
    assert source.client.num_retries == 0
    assert source.client.delay_seconds == 0
    failure = ArxivRequestDeferred(4_000_000_000, status_code=429, headers={"Retry-After": "3600"})
    source.client = Mock()
    source.client.page_size = 100
    source.client.results.side_effect = failure
    receipts = []
    with patch("sources.arxiv_source.time.sleep") as sleep, pytest.raises(ArxivRequestDeferred) as raised:
        if operation == "daily":
            source.fetch_papers(1, domains=["quant-ph", "cs.AI"], scan_receipt_callback=receipts.append)
        elif operation == "trend":
            source.search_by_keywords(["quantum"], date(2026, 1, 1), date(2026, 1, 2))
        elif operation == "range":
            source.fetch_domain_papers_between(date(2026, 1, 1), date(2026, 1, 2), ["quant-ph"])
        else:
            source.fetch_papers_by_ids(["2601.00001"])
    assert raised.value is failure
    assert source.client.results.call_count == 1
    sleep.assert_not_called()
    if operation == "daily":
        assert receipts[0]["status"] == "failed"
        assert receipts[0]["domain_receipts"][0]["next_retry_at"]
        assert receipts[0]["domain_receipts"][0]["queries"]["submitted"]["attempts"] == 1


@pytest.mark.parametrize("submitted_failure", [True, False])
def test_only_conflict_observed_in_submitted_query_triggers_split(tmp_path, submitted_failure):
    source = ArxivSource(tmp_path, load_legacy_history=False)
    source.client = Mock(page_size=100)
    conflict = ArxivRequestDeferred(
        4_000_000_000, status_code=503, upstream_status=200,
        page_start=100, pagination_conflict=True,
    )
    source.client.results.side_effect = [conflict] if submitted_failure else [iter(()), conflict]
    with pytest.raises(ArxivRequestDeferred) as caught:
        source.fetch_papers(days=1, scan_started_at=datetime(2026, 11, 19, tzinfo=timezone.utc))
    assert caught.value.submitted_pagination_conflict is submitted_failure
