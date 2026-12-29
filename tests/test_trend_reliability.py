"""Offline trend outcomes, partial reports, and worker retry-state contracts."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import main
from agents.trend_agent import TrendAgent
from config import settings
from modes import trend_research
from modern_webui import backend
from notifications.notifier import NotifierAgent, WebhookNotifier
from sources.base_source import PaperMetadata
from utils.webui_trigger import enqueue_trigger, execute_trigger_request, trigger_status_directory


def paper(index: int = 1) -> PaperMetadata:
    return PaperMetadata(
        paper_id=f"2611.{index:05d}v1", title=f"Synthetic paper {index}",
        authors=["Test Author"], abstract="A synthetic abstract.",
        published_date=datetime(2026, 11, 1, tzinfo=timezone.utc),
        url="https://example.test/paper", source="arxiv",
    )


def agent() -> TrendAgent:
    result = TrendAgent.__new__(TrendAgent)
    result.skills = {"skills": [{
        "name": "comprehensive_analysis", "label": "综合分析", "instruction": "合成分析要求",
    }]}
    result._health_recorder = None
    return result


class TrendOutcomeTests(unittest.TestCase):
    def run_pipeline(self, root: Path, *, concurrent=False, tldr_failure=False, analysis_failure=False):
        config = SimpleNamespace(
            HISTORY_DIR=root / "history", RESEARCH_GENERATE_TLDR=True,
            ENABLE_CONCURRENCY=concurrent, CONCURRENCY_WORKERS=2,
            RESEARCH_TLDR_BATCH_SIZE=2, RESEARCH_ENABLED_SKILLS=["comprehensive_analysis"],
            ENABLE_NOTIFICATIONS=True,
        )
        pipeline = trend_research.TrendResearchPipeline(
            config, ["synthetic"], date(2026, 11, 1), date(2026, 11, 2), max_results=5,
            categories=["cs.AI"],
        )
        model = agent()

        def generate_tldr(prompt, **_kwargs):
            if tldr_failure and (tldr_failure == "all" or "Synthetic paper 2" in prompt):
                raise RuntimeError("Synthetic TLDR provider unavailable")
            return "合成摘要。"

        output = io.StringIO()
        with (
            patch.object(trend_research, "settings", SimpleNamespace(TOKEN_TRACKING_ENABLED=False)),
            patch.object(trend_research, "ArxivSource") as source,
            patch.object(trend_research, "TrendAgent", return_value=model),
            patch.object(model, "_call_cheap_llm_plain", side_effect=generate_tldr),
            patch.object(model, "_call_smart_llm_plain", side_effect=(
                RuntimeError("Synthetic analysis provider unavailable") if analysis_failure else None
            ), return_value="合成综合分析。"),
            patch.object(settings, "RESEARCH_REPORTS_DIR", root / "reports"),
            patch.object(settings, "RESEARCH_OUTPUT_FORMATS", ["markdown", "html"]),
            patch.object(settings, "TOKEN_TRACKING_ENABLED", False),
            patch.object(trend_research, "NotifierAgent") as notifier,
            redirect_stdout(output), redirect_stderr(io.StringIO()),
        ):
            source.return_value.search_by_keywords.return_value = [paper(), paper(2)]
            result = pipeline.run()
        notifier.return_value.notify_trend.assert_called_once()
        notification = notifier.return_value.notify_trend.call_args.args[0]
        self.assertEqual(notification.success, result.success)
        self.assertEqual(notification.error_message, result.error_message)
        return result, output.getvalue()

    def test_partial_tldr_failure_preserves_report_and_fails_the_parent_in_both_modes(self):
        for concurrent in (False, True):
            with self.subTest(concurrent=concurrent), tempfile.TemporaryDirectory() as directory:
                result, _ = self.run_pipeline(Path(directory), concurrent=concurrent, tldr_failure=True)
                self.assertFalse(result.success)
                self.assertEqual(result.tldr_count, 1)
                self.assertEqual(result.trend_skills_count, 1)
                self.assertEqual(main._result_exit_code(result), 1)
                self.assertIn("TL;DR", result.error_message)
                self.assertIn("Synthetic TLDR provider unavailable", result.error_message)
                html = Path(result.report_paths["html"]).read_text(encoding="utf-8")
                markdown = Path(result.report_paths["markdown"]).read_text(encoding="utf-8")
                self.assertIn("任务未完成", html)
                self.assertIn("Synthetic paper 2", html)
                self.assertIn("状态：未完成", markdown)
                self.assertIn("合成综合分析", html)

    def test_missing_required_analysis_never_reports_success(self):
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.run_pipeline(Path(directory), tldr_failure="all", analysis_failure=True)
            self.assertFalse(result.success)
            self.assertEqual(result.tldr_count, 0)
            self.assertEqual(result.trend_skills_count, 0)
            self.assertIn("综合分析未完成", result.error_message)
            self.assertIn("Synthetic analysis provider unavailable", result.error_message)

    def test_successful_result_has_no_incomplete_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            result, _ = self.run_pipeline(Path(directory))
            self.assertTrue(result.success)
            self.assertIsNone(result.error_message)
            self.assertEqual(main._result_exit_code(result), 0)
            self.assertNotIn("任务未完成", Path(result.report_paths["html"]).read_text(encoding="utf-8"))
            metadata = json.loads(Path(result.report_paths["metadata"]).read_text(encoding="utf-8"))
            self.assertEqual(metadata["categories"], ["cs.AI"])
            self.assertEqual(metadata["max_results"], 5)

    def test_search_failure_renders_one_trend_alert_with_the_stage_and_reason(self):
        endpoint = "https://example.test/receiver"

        def configure_channels(notifier):
            notifier._register_notifier("generic", WebhookNotifier("generic", endpoint))

        with tempfile.TemporaryDirectory() as directory:
            config = SimpleNamespace(
                HISTORY_DIR=Path(directory) / "history",
                ENABLE_NOTIFICATIONS=True,
                NOTIFY_ON_FAILURE=True,
                NOTIFY_ATTACH_REPORTS=False,
                TOKEN_TRACKING_ENABLED=False,
            )
            pipeline = trend_research.TrendResearchPipeline(
                config, ["synthetic topic"], date(2026, 11, 1), date(2026, 11, 2), max_results=5,
            )
            with (
                patch("config.settings", config),
                patch.object(trend_research, "settings", config),
                patch.object(trend_research, "ArxivSource") as source,
                patch.object(NotifierAgent, "_setup_notifiers", configure_channels),
                patch("notifications.notifier.requests.post") as post,
                redirect_stdout(io.StringIO()),
            ):
                source.return_value.search_by_keywords.side_effect = RuntimeError(
                    "Synthetic search unavailable at https://example.test/private-path?token=fixture"
                )
                result = pipeline.run()

        self.assertFalse(result.success)
        self.assertEqual(result.report_paths, {})
        post.assert_called_once()
        self.assertEqual(post.call_args.args, (endpoint,))
        payload = post.call_args.kwargs["json"]
        self.assertIn("ArXiv Trend Research - FAILED", payload["subject"])
        self.assertIn("研究趋势分析失败", payload["body"])
        self.assertIn("趋势研究论文检索失败", payload["body"])
        self.assertIn("Synthetic search unavailable", payload["body"])
        self.assertIn("synthetic topic", payload["body"])
        self.assertIn("2026-11-01 ~ 2026-11-02", payload["body"])
        self.assertNotIn("private-path", payload["body"])
        self.assertNotIn("fixture", payload["body"])

    def test_failed_worker_receipt_keeps_report_and_allows_resubmission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, output = self.run_pipeline(root, analysis_failure=True)
            # Run the real worker receipt path with a tiny offline child that
            # forwards the pipeline's result and exit code, never a real scan.
            (root / "main.py").write_text(
                "import sys\n" + f"print({output!r})\n" + f"sys.exit({main._result_exit_code(result)})\n",
                encoding="utf-8",
            )
            data = root / "data"
            queued = enqueue_trigger(data, "trend_research", keywords=["synthetic"], max_results=5)
            claimed = queued.with_suffix(".running")
            queued.replace(claimed)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(execute_trigger_request(claimed, project_root=root), 1)
            receipt_path = next(trigger_status_directory(data).glob("*.json"))
            receipt = backend._read_status_file(receipt_path)
            self.assertEqual(receipt["state"], "failed")
            self.assertIn("综合分析未完成", receipt["issue"])
            self.assertTrue(Path(result.report_paths["html"]).is_file())
            with (
                patch.object(backend, "trigger_queue_state", return_value={"stale": False}),
                patch.object(backend, "open_store", return_value=None),
            ):
                status = backend.run_status("trend", records=[receipt], locks=[], flat={})
            self.assertEqual(status["task"]["state"], "failed")
            self.assertIn("综合分析未完成", status["task"]["detail"])
            self.assertTrue(status["can_start"])


class TrendBatchFailureTests(unittest.TestCase):
    def test_failed_batch_is_visible_while_successful_batch_is_retained(self):
        model = agent()
        with patch.object(model, "_run_single_skill", side_effect=["第一批结果", RuntimeError("batch unavailable")]):
            result = model.analyze_trends(
                ["synthetic"], [paper(i) for i in range(1, 152)], date(2026, 11, 1), date(2026, 11, 2), {},
            )
        self.assertEqual(result["comprehensive_analysis"], "第一批结果")
        self.assertIn("第 2/2 批", result.issues[0])
        self.assertIn("batch unavailable", result.issues[0])

    def test_merge_failure_retains_batches_and_explains_the_failed_stage(self):
        model = agent()
        with (
            patch.object(model, "_run_single_skill", side_effect=["第一批结果", "第二批结果"]),
            patch.object(model, "_merge_batch_results", side_effect=RuntimeError("merge unavailable")),
        ):
            result = model.analyze_trends(
                ["synthetic"], [paper(i) for i in range(1, 152)], date(2026, 11, 1), date(2026, 11, 2), {},
            )
        self.assertIn("第一批结果", result["comprehensive_analysis"])
        self.assertIn("第二批结果", result["comprehensive_analysis"])
        self.assertIn("趋势汇总未完成", result.issues[0])

    def test_empty_analysis_and_missing_template_are_explicit_failures(self):
        model = agent()
        with patch.object(model, "_run_single_skill", return_value=""):
            result = model.analyze_trends(["synthetic"], [paper()], date(2026, 11, 1), date(2026, 11, 2), {})
        self.assertFalse(result)
        self.assertIn("未返回可用正文", result.issues[0])
        model.skills = {"skills": []}
        result = model.analyze_trends(["synthetic"], [paper()], date(2026, 11, 1), date(2026, 11, 2), {})
        self.assertIn("缺少可用", result.issues[0])

    def test_failure_details_hide_credentials_and_urls(self):
        model = agent()
        with patch.object(model, "_run_single_skill", side_effect=RuntimeError(
            "API_KEY=synthetic-secret https://example.test/private?token=synthetic-token"
        )):
            result = model.analyze_trends(["synthetic"], [paper()], date(2026, 11, 1), date(2026, 11, 2), {})
        self.assertNotIn("synthetic-secret", result.issues[0])
        self.assertNotIn("example.test", result.issues[0])


if __name__ == "__main__":
    unittest.main()


def test_trend_agent_batching_respects_count_and_token_limits():
    from datetime import date
    from types import SimpleNamespace
    from agents.trend_agent import TrendAgent, _estimate_tokens

    agent = TrendAgent.__new__(TrendAgent)
    seen_batch_sizes = []
    agent._run_single_skill = lambda skill, kw, batch_data, **kw2: (seen_batch_sizes.append(len(batch_data)) or "batch ok")
    agent._merge_batch_results = lambda *a, **kw: "merged ok"

    papers = [
        SimpleNamespace(
            paper_id=f"2601.{i:05d}",
            title=f"Title {i}",
            authors=["A"],
            published_date=date(2026, 1, 1),
            categories=["quant-ph"],
            abstract="short abstract",
        )
        for i in range(120)
    ]
    res = agent._analyze_trends_batched(
        ["quantum"], papers, {}, date(2026, 1, 1), date(2026, 1, 2), [{"name": "s1", "label": "S1"}]
    )
    assert seen_batch_sizes == [100, 20]
    assert res["s1"] == "merged ok"
    assert _estimate_tokens("中文测试文本" * 10) > _estimate_tokens("a" * 60)
