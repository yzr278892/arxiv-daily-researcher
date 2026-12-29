"""Exercise the daily failure path and notification recovery with fake providers."""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from requests.exceptions import SSLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import settings  # noqa: E402
from modes import daily_research as daily  # noqa: E402
from notifications.notifier import NotifierAgent, WebhookNotifier  # noqa: E402
from sources import (  # noqa: E402
    ArxivFetchError,
    HuggingFacePapersFetchError,
    OpenAlexFetchError,
    PaperMetadata,
    SourceScanReceiptError,
)
from utils.arxiv_request import ArxivRequestDeferred  # noqa: E402
from utils.daily_research_store import DailyResearchStore  # noqa: E402


@pytest.fixture
def daily_failure_pipeline(tmp_path, monkeypatch):
    db_path = tmp_path / "daily.db"
    overrides = {
        "DAILY_RESEARCH_DB_PATH": db_path,
        "TOKEN_TRACKING_ENABLED": False,
        "ENABLE_NOTIFICATIONS": True,
        "NOTIFY_ON_FAILURE": True,
        "NOTIFY_ATTACH_REPORTS": False,
        "RETRY_MAX_ATTEMPTS": 100,
        "RETRY_MIN_WAIT": 60,
        "RETRY_MAX_WAIT": 60,
        "USE_MANUAL_KEYWORD_LIBRARY": True,
        "ENABLE_REFERENCE_EXTRACTION": False,
        "PRIMARY_KEYWORDS": ["synthetic topic"],
        "ENABLED_SOURCES": ["arxiv"],
        "TARGET_DOMAINS": ["quant-ph"],
        "TARGET_JOURNALS": [],
        "HISTORY_DIR": tmp_path / "history",
    }
    for name, value in overrides.items():
        monkeypatch.setattr(settings, name, value)
    keyword_agent = Mock()
    keyword_agent.get_all_keywords.return_value = {"synthetic topic": 1.0}
    search_agent = Mock()
    search_agent.get_enabled_sources.return_value = ["arxiv"]
    monkeypatch.setattr(daily, "KeywordAgent", lambda: keyword_agent)
    monkeypatch.setattr(daily, "SearchAgent", lambda **kwargs: search_agent)
    monkeypatch.setattr("utils.backup.run_scheduled_backup", lambda **kwargs: None)

    def configure_channels(notifier):
        notifier._register_notifier(
            "email", WebhookNotifier("generic", "https://first.example.test/receiver")
        )
        notifier._register_notifier(
            "wechat_work", WebhookNotifier("wechat_work", "https://second.example.test/receiver")
        )

    monkeypatch.setattr(NotifierAgent, "_setup_notifiers", configure_channels)
    return db_path, search_agent


@pytest.mark.parametrize(
    "failure_type, stage_summary",
    [
        (SourceScanReceiptError, "数据源扫描收据失败"),
        (ArxivFetchError, "ArXiv 抓取失败"),
        (HuggingFacePapersFetchError, "Hugging Face Papers 抓取失败"),
        (OpenAlexFetchError, "OpenAlex 期刊抓取失败"),
    ],
)
def test_known_source_failure_persists_before_one_notice_per_channel(
    daily_failure_pipeline, monkeypatch, failure_type, stage_summary
):
    db_path, search_agent = daily_failure_pipeline
    original = "synthetic source failure https://[2001:db8::1]/hidden-path?key=fixture"
    search_agent.fetch_all_papers.side_effect = failure_type(original)
    run_states = []
    response = Mock()
    response.json.return_value = {"errcode": 0}

    def post(*args, **kwargs):
        with DailyResearchStore(db_path)._connect() as conn:
            run_states.append(conn.execute("SELECT status, error FROM daily_runs").fetchone())
        return response

    receiver = Mock(side_effect=post)
    monkeypatch.setattr("notifications.notifier.requests.post", receiver)
    with patch.object(NotifierAgent, "notify_error", autospec=True) as duplicate:
        result = daily.DailyResearchPipeline().run()
    assert not result.success
    assert result.error_message == f"{stage_summary}: {original}"
    assert [tuple(state) for state in run_states] == [("failed", original)] * 2
    assert receiver.call_count == 2
    payloads = {call.args[0]: call.kwargs["json"] for call in receiver.call_args_list}
    generic = payloads["https://first.example.test/receiver"]
    wechat = payloads["https://second.example.test/receiver"]
    assert "ArXiv Daily Researcher - FAILED" in generic["subject"]
    for body in (generic["body"], wechat["markdown"]["content"]):
        assert "运行失败" in body
        assert stage_summary in body
        assert "synthetic source failure" in body
        assert "hidden-path" not in body
        assert "fixture" not in body
    duplicate.assert_not_called()
    assert DailyResearchStore(db_path).get_pending_notification_count() == 0
    search_agent.close.assert_called_once()


def test_empty_daily_run_keeps_status_notices_after_delivery_is_interrupted(daily_failure_pipeline, monkeypatch):
    db_path, search_agent = daily_failure_pipeline
    monkeypatch.setattr(settings, "NOTIFY_ON_SUCCESS", True)

    def quiet_day(**kwargs):
        kwargs["scan_receipt_callbacks"]["arxiv"]({
            "source": "arxiv", "status": "succeeded", "total_new_candidates": 0,
            "scanned_at": "2026-12-01T12:00:00Z",
        })
        return {"arxiv": []}

    search_agent.fetch_all_papers.side_effect = quiet_day
    with patch.object(NotifierAgent, "deliver_pending_run_results", side_effect=RuntimeError("interrupted")):
        result = daily.DailyResearchPipeline().run()
    assert result.success
    reopened = DailyResearchStore(db_path)
    assert reopened.get_pending_notification_count() == 2
    assert reopened.get_scan_watermark("arxiv")
    sent = []

    def send(_notifier, channel, notice):
        sent.append(channel)
        assert notice.success and notice.total_papers_fetched == 0

    monkeypatch.setattr(NotifierAgent, "send_run_result_to_channel", send)
    NotifierAgent().deliver_pending_run_results(reopened)
    assert sorted(sent) == ["email", "wechat_work"]
    assert reopened.get_pending_notification_count() == 0


@pytest.mark.parametrize("concurrent", [False, True])
def test_model_auth_failure_leaves_unattempted_papers_pending(daily_failure_pipeline, monkeypatch, concurrent):
    db_path, search_agent = daily_failure_pipeline
    for setting, value in {
        "ENABLE_NOTIFICATIONS": False, "ENABLE_CONCURRENCY": concurrent, "CONCURRENCY_WORKERS": 2,
        "DAILY_MAX_PAPERS_PER_RUN": 5, "DAILY_ENABLE_DEEP_ANALYSIS": False,
    }.items():
        monkeypatch.setattr(settings, setting, value)

    def scan(**kwargs):
        kwargs["scan_receipt_callbacks"]["arxiv"]({
            "source": "arxiv", "status": "succeeded", "total_new_candidates": 5,
            "scanned_at": "2026-12-01T12:00:00Z",
        })
        return {"arxiv": [PaperMetadata(
            paper_id=f"2612.{index:05d}v1", source="arxiv", title=f"Fixture {index}",
            authors=[], abstract="Synthetic paper", published_date=datetime(2026, 12, 1),
            url=f"https://arxiv.org/abs/2612.{index:05d}v1",
        ) for index in range(1, 6)]}

    class AccessDenied(RuntimeError):
        status_code = 401

    agent = Mock(deep_template={}, model_configs=None)
    agent.score_paper_with_keywords.side_effect = AccessDenied("synthetic credential rejected")
    search_agent.fetch_all_papers.side_effect = scan
    monkeypatch.setattr(daily, "AnalysisAgent", lambda: agent)
    with pytest.raises(RuntimeError, match="synthetic credential rejected"):
        daily.DailyResearchPipeline().run()
    calls = agent.score_paper_with_keywords.call_count
    assert 1 <= calls <= (2 if concurrent else 1)
    store = DailyResearchStore(db_path)
    pending, count = store.select_pending_papers(["arxiv"], 0)
    assert len(pending["arxiv"]) == count == 5
    with store._connect() as conn:
        assert conn.execute("SELECT count(*) FROM daily_papers WHERE score_status = 'failed'").fetchone()[0] == calls


def test_failed_webhook_is_retried_by_the_next_daily_run(daily_failure_pipeline, monkeypatch):
    db_path, search_agent = daily_failure_pipeline
    failure = ArxivRequestDeferred(4600.0, now=1000.0, status_code=429)
    search_agent.fetch_all_papers.side_effect = failure
    receiver_calls = []
    fail_webhook = True
    response = Mock()
    response.json.return_value = {"errcode": 0}

    def post(url, **kwargs):
        payload = kwargs["json"]
        receiver_calls.append((url, payload))
        if fail_webhook and "second.example.test" in url:
            raise SSLError("TLS failed at https://example.test/hidden-webhook?key=fixture")
        return response

    monkeypatch.setattr("notifications.notifier.requests.post", post)
    monkeypatch.setattr("utils.daily_retry.MAX_DAILY_RETRIES", 0)
    with patch("notifications.notifier.time.sleep") as sleep:
        result = daily.DailyResearchPipeline().run()
    sleep.assert_not_called()
    assert not result.success
    assert "HTTP 429" in result.error_message
    assert len(receiver_calls) == 2

    reopened_store = DailyResearchStore(db_path)
    with reopened_store._connect() as conn:
        run = conn.execute("SELECT run_id, status, error FROM daily_runs").fetchone()
        rows = conn.execute(
            "SELECT channel, status, attempt_count, last_error, payload_json, next_attempt_at "
            "FROM notification_outbox ORDER BY channel"
        ).fetchall()
    assert run["status"] == "failed"
    assert "HTTP 429" in run["error"]
    assert [(row["channel"], row["status"], row["attempt_count"]) for row in rows] == [
        ("email", "sent", 1),
        ("wechat_work", "pending", 1),
    ]
    pending = rows[1]
    assert pending["last_error"] == "SSLError"
    assert "HTTP 429" in json.loads(pending["payload_json"])["result"]["error_message"]
    assert "hidden-webhook" not in pending["payload_json"]
    assert reopened_store.claim_due_notifications() == []

    # Advance the queue clock and trigger the normal retry at the start of a
    # later daily run. Disable new failure notices so only the old one is sent.
    with reopened_store._connect() as conn:
        due_at = (datetime.now() - timedelta(seconds=1)).isoformat()
        conn.execute(
            "UPDATE notification_outbox SET next_attempt_at = ? WHERE status = 'pending'",
            (due_at,),
        )
    fail_webhook = False
    monkeypatch.setattr(settings, "NOTIFY_ON_FAILURE", False)
    search_agent.fetch_all_papers.side_effect = ArxivFetchError("second synthetic failure")
    result = daily.DailyResearchPipeline().run()
    assert not result.success
    assert len(receiver_calls) == 3
    assert receiver_calls[2] == receiver_calls[1]
    assert reopened_store.get_pending_notification_count() == 0
    with reopened_store._connect() as conn:
        rows = conn.execute(
            "SELECT run_id, channel, status, attempt_count FROM notification_outbox ORDER BY channel"
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        (run["run_id"], "email", "sent", 1),
        (run["run_id"], "wechat_work", "sent", 2),
    ]


def test_unavailable_outbox_preserves_the_original_source_failure(
    daily_failure_pipeline, monkeypatch
):
    db_path, search_agent = daily_failure_pipeline
    search_agent.fetch_all_papers.side_effect = ArxivFetchError("synthetic source failure")
    store = DailyResearchStore(db_path)
    with store._connect() as conn:
        conn.execute(
            """
            CREATE TRIGGER refuse_test_notice BEFORE INSERT ON notification_outbox
            BEGIN
                SELECT RAISE(ABORT, 'synthetic outbox write failure');
            END
            """
        )
    send = Mock()
    monkeypatch.setattr(NotifierAgent, "send_run_result_to_channel", send)

    result = daily.DailyResearchPipeline().run()

    assert not result.success
    assert "synthetic source failure" in result.error_message
    send.assert_not_called()
    with store._connect() as conn:
        status, error = conn.execute("SELECT status, error FROM daily_runs").fetchone()
    assert (status, error) == ("failed", "synthetic source failure")
    assert store.get_pending_notification_count() == 0


def test_daily_cooldown_retries_original_run_via_due_entrypoint(
    daily_failure_pipeline, monkeypatch
):
    import main
    from modern_webui import backend
    from utils import daily_retry

    db_path, search_agent = daily_failure_pipeline
    monkeypatch.setattr(settings, "DATA_DIR", db_path.parent / "data")
    monkeypatch.setattr(settings, "ARXIV_ANNOUNCEMENT_LOOKBACK_GRACE_DAYS", 2)
    monkeypatch.setattr(settings, "AUTO_UPDATE_ENABLED", False)
    monkeypatch.setattr(type(settings), "ensure_directories", lambda _settings: None)
    monkeypatch.setattr(main, "setup_run_log", lambda _mode: None)
    now = [1000.0]
    monkeypatch.setattr(main, "time", lambda: now[0])
    monkeypatch.setattr(daily_retry, "time", lambda: now[0])
    received = []
    send = Mock()
    monkeypatch.setattr(NotifierAgent, "send_run_result_to_channel", send)
    manual_deferral = ArxivRequestDeferred(
        1600.0, now=now[0], status_code=429, headers={"Retry-After": "600"}
    )

    def unstable_scan(**kwargs):
        received.append(kwargs)
        succeeded = len(received) == 2
        kwargs["scan_receipt_callbacks"]["arxiv"]({
            "source": "arxiv",
            "status": "succeeded" if succeeded else "failed",
            "scanned_at": datetime.now().astimezone().isoformat(),
        })
        if not succeeded:
            raise manual_deferral
        return {"arxiv": []}
    search_agent.fetch_all_papers.side_effect = unstable_scan

    assert main.main([]) == daily_retry.DAILY_DEFERRED_EXIT_CODE
    send.assert_not_called()
    pending = DailyResearchStore.peek_daily_retry(db_path)
    assert (pending["status"], pending["retry_at"], pending["retry_attempt"]) == ("deferred", 1600.0, 0)

    monkeypatch.setattr(backend, "open_store", lambda flat: DailyResearchStore(db_path))
    monkeypatch.setattr(backend, "configured_db_path", lambda flat: db_path)
    status = backend.run_status("daily", records=[], locks=[], flat={})
    assert status["task"]["state"] == "deferred"
    assert datetime.fromisoformat(status["task"]["next_retry_at"]).timestamp() == 1600.0
    assert status["is_active"] and not status["can_start"] and not status["can_stop"]

    # Neither a new manual click nor a scheduled tick can start early.
    assert main.main(["--retry-due"]) == 0
    assert main.main([]) == daily_retry.DAILY_DEFERRED_EXIT_CODE
    assert len(received) == 1
    now[0] = 1600.0
    monkeypatch.setattr(settings, "ARXIV_ANNOUNCEMENT_LOOKBACK_GRACE_DAYS", 0)
    assert main.main(["--retry-due"]) == 0
    assert len(received) == 2
    assert received[1]["days"] == received[0]["days"]
    assert received[0]["scan_started_at"].isoformat() == pending["scan_started_at"]
    assert received[1]["scan_started_at"] == received[0]["scan_started_at"]
    assert received[0]["scan_window_options"] == {"arxiv_announcement_grace_days": 2}
    assert received[1]["scan_window_options"] == received[0]["scan_window_options"]

    reopened = DailyResearchStore(db_path)
    assert reopened.peek_daily_retry(db_path) is None
    with reopened._connect() as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT run_id, status, retry_attempt FROM daily_runs"
        )] == [(pending["run_id"], "completed", 1)]
        assert [tuple(row) for row in conn.execute(
            "SELECT run_id, status FROM daily_scan_receipts"
        )] == [(pending["run_id"], "succeeded")]
        assert [tuple(row) for row in conn.execute(
            "SELECT run_id, successful_scan_started_at FROM daily_scan_watermarks"
        )] == [(pending["run_id"], pending["scan_started_at"])]
    assert main.main(["--retry-due"]) == 0
    assert len(received) == 2


def test_daily_retry_claim_survives_restart_and_keeps_attempt_limit(tmp_path):
    db_path = tmp_path / "daily.db"
    store = DailyResearchStore(db_path)
    run_id = store.start_run(0)
    store.prepare_scan(run_id, 3, ["arxiv"])
    assert store.defer_daily_run(run_id, 2000, "first conflict", max_retries=2, submitted_pagination_conflict=True)
    with store._connect() as conn:
        conn.execute("ALTER TABLE daily_runs DROP COLUMN scan_window_options_json")
    assert DailyResearchStore.peek_daily_retry(db_path)["run_id"] == run_id
    store = DailyResearchStore(db_path)
    first = store.claim_daily_retry(2000)
    assert first["retry_attempt"] == 1
    assert first["retry_submitted_conflicts"] == 1
    original_options = {"arxiv_announcement_grace_days": 2}
    assert store.retry_scan_window_options(run_id, original_options) == original_options

    restarted = DailyResearchStore(db_path)
    resumed = restarted.claim_daily_retry(2100)
    assert resumed["retry_attempt"] == 1
    assert resumed["run_id"] == run_id
    assert restarted.retry_scan_window_options(run_id, {"arxiv_announcement_grace_days": 0}) == original_options
    assert restarted.defer_daily_run(run_id, 2200, "repeat conflict", max_retries=2, submitted_pagination_conflict=True)
    assert restarted.claim_daily_retry(2199) is None
    second = restarted.claim_daily_retry(2200)
    assert second["retry_attempt"] == 2
    assert second["retry_submitted_conflicts"] == 2
    assert not restarted.defer_daily_run(run_id, 2300, "final conflict", max_retries=2)
