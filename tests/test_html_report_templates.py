"""Tests for HTML report template v1/v2 rendering, compatibility, and batch conversion."""

import os
import stat
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from config import settings  # noqa: E402
from modes.history_html_template_convert import (  # noqa: E402
    HISTORY_HTML_TEMPLATE_CONVERT_STATE_KEY,
    run_history_html_template_convert,
)
from sources.base_source import PaperMetadata  # noqa: E402
from report.daily.reporter import Reporter  # noqa: E402
from report.keyword_trend.reporter import KeywordTrendReporter  # noqa: E402
from report.trend.reporter import TrendReporter  # noqa: E402
from utils.config_io import (  # noqa: E402
    build_config_dict,
    flatten_config_dict,
    validate_config_document,
)
from utils.daily_research_store import DailyResearchStore  # noqa: E402
from utils.history_report_patch import patch_html_report  # noqa: E402
from utils.html_report_templates import (  # noqa: E402
    convert_report_html,
    detect_report_kind,
    detect_report_template_version,
    parse_daily_report_html,
    render_daily_report_html,
    render_keyword_trend_report_html,
    render_trend_report_html,
)
from utils.legacy_history import parse_legacy_report_file  # noqa: E402
from utils.webui_trigger import (  # noqa: E402
    TRIGGER_SCHEMA_VERSION,
    TriggerValidationError,
    build_main_command,
    validate_trigger_payload,
)


class _DummyScore:
    def __init__(self, *, is_qualified: bool = True, v2: bool = True):
        self.strategy_id = "core_relevance_v2" if v2 else "weighted_keyword_v1"
        self.relevance_score = 8.8 if is_qualified else 3.4
        self.qualification_threshold = 7.0
        self.ranking_score = 9.4 if is_qualified else 1.9
        self.total_score = self.ranking_score if v2 else (12.4 if is_qualified else 4.0)
        self.core_keyword_scores = {"quantum sensing": 9.5 if is_qualified else 4.0}
        self.core_keyword_min_score = 7.0
        self.zotero_ranking_adjustment = 0.6 if is_qualified else 0.0
        self.is_qualified = is_qualified
        self.keyword_scores = {"quantum sensing": 9.5 if is_qualified else 4.0}
        self.negative_keyword_scores = {"superconducting qubit": 0.0 if is_qualified else 9.0}
        self.negative_keyword_weights = {"superconducting qubit": 0.5}
        self.author_bonus = 0.6 if is_qualified else 0.0
        self.author_preference_bonus = 0.6 if is_qualified else 0.0
        self.expert_authors_found = ["L. Chen"] if is_qualified else []
        self.reasoning = "核心方向高度契合" if is_qualified else "命中负向关键词"
        self.tldr = "提出自校准磁力计方案。" if is_qualified else "研究超导低温封装。"
        self.extracted_keywords = ["quantum sensing", "atomic magnetometer"]
        self.semantic_scholar_tldr_source = None
        self.semantic_scholar_tldr_cn = None


class _DummyTrendItem:
    def __init__(self, keyword: str, daily_counts: dict):
        self.keyword = keyword
        self.daily_counts = daily_counts


def _sample_daily_papers():
    p1_meta = PaperMetadata(
        paper_id="2601.12345v3",
        title="Self-calibrating atomic magnetometers",
        authors=["A. Vance", "L. Chen"],
        abstract="We show $\\Delta\\omega = \\gamma(B_0 + \\delta B)$ drift suppression.",
        url="https://arxiv.org/abs/2601.12345v3",
        published_date=datetime(2026, 11, 17),
        categories=["quant-ph"],
        source="arxiv",
        version=3,
    )
    p1_meta.semantic_scholar_tldr = "Self-calibrating magnetometer suppresses drift."
    s1 = _DummyScore(is_qualified=True, v2=True)
    s1.semantic_scholar_tldr_source = p1_meta.semantic_scholar_tldr
    s1.semantic_scholar_tldr_cn = "自校准磁力计有效抑制漂移。"
    p1 = {
        "paper_id": p1_meta.paper_id,
        "title": p1_meta.title,
        "authors": "A. Vance, L. Chen",
        "abstract": p1_meta.abstract,
        "abstract_cn": "本文展示 $\\Delta\\omega = \\gamma(B_0 + \\delta B)$ 漂移抑制。",
        "url": p1_meta.url,
        "published": "2026-11-17",
        "paper_metadata": p1_meta,
        "score_response": s1,
        "revision": {
            "version": 3,
            "previous_version": 2,
            "previous_pushed_at": "2026-09-21T20:55:12",
        },
    }

    p2_meta = PaperMetadata(
        paper_id="2601.99999v1",
        title="Cryogenic packaging for superconducting qubits",
        authors=["J. Park"],
        abstract="Finite-element thermal stress analysis.",
        url="https://arxiv.org/abs/2601.99999v1",
        published_date=datetime(2026, 11, 17),
        categories=["quant-ph"],
        source="arxiv",
        version=1,
    )
    p2 = {
        "paper_id": p2_meta.paper_id,
        "title": p2_meta.title,
        "authors": "J. Park",
        "abstract": p2_meta.abstract,
        "abstract_cn": "低温封装热应力仿真分析。",
        "url": p2_meta.url,
        "published": "2026-11-17",
        "paper_metadata": p2_meta,
        "score_response": _DummyScore(is_qualified=False, v2=True),
    }
    return [p1, p2]


class HtmlReportTemplateConfigTests(unittest.TestCase):
    def test_config_io_defaults_to_v2_and_validates_boolean(self):
        cfg = build_config_dict()
        self.assertTrue(cfg["report_settings"]["html_report_template_v2"])
        flat = flatten_config_dict(cfg)
        self.assertTrue(flat["html_report_template_v2"])

        # Older config.json without html_report_template_v2 defaults to True.
        legacy_cfg = {"report_settings": {"enable_html_report": True}}
        self.assertTrue(flatten_config_dict(legacy_cfg)["html_report_template_v2"])

        cfg_v1 = build_config_dict(html_report_template_v2=False)
        self.assertFalse(cfg_v1["report_settings"]["html_report_template_v2"])
        self.assertFalse(flatten_config_dict(cfg_v1)["html_report_template_v2"])

        bad_cfg = build_config_dict()
        bad_cfg["report_settings"]["html_report_template_v2"] = "yes"
        with self.assertRaises(ValueError):
            validate_config_document(bad_cfg)


class HtmlReportTemplateRenderAndConvertTests(unittest.TestCase):
    def test_batch_skips_unrecognized_html_inside_report_directories(self):
        titles_by_folder = {
            "daily_research/html": "arXiv Research Report",
            "trend_research/html": "研究趋势报告",
            "keyword_trend/html": "关键词趋势分析报告",
            "other_reports/supplement/html": "arXiv 补充报告 (Supplement Report)",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "reports"
            files = {}
            for folder, title in titles_by_folder.items():
                path = root / folder / "note.html"
                path.parent.mkdir(parents=True)
                text = (
                    '<!DOCTYPE html><!-- <html data-report-template="v2" data-report-kind="daily"> -->'
                    "<html><body><h1>" + title + "</h1>\r\n"
                    "<p>Custom archive reference.</p></body></html>\r\n"
                )
                files[path] = text.encode("utf-8")
                path.write_bytes(files[path])
                self.assertIsNone(detect_report_kind(text, path))

            store = DailyResearchStore(Path(temp_dir) / "test.db")
            for target in ("v2", "v1"):
                with self.subTest(target=target):
                    code, _, summary = run_history_html_template_convert(
                        target_version=target, store=store, notify=False, reports_dir=root
                    )
                    self.assertEqual(code, 0)
                    self.assertEqual(summary["scanned_files"], len(files))
                    self.assertEqual(summary["converted_files"], 0)
                    self.assertEqual(summary["skipped_files"], len(files))
                    for path, original in files.items():
                        self.assertEqual(path.read_bytes(), original)

    def test_batch_leaves_reports_at_target_version_byte_identical(self):
        for version in ("v1", "v2"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir) / "reports"
                report = root / "daily_research" / "html" / "report.html"
                report.parent.mkdir(parents=True)
                html = render_daily_report_html({"h1": "arXiv Research Report"}, version)
                annotated = html.replace("</body>", "<aside>Local archive notes</aside>\n</body>")
                original = annotated.replace("\n", "\r\n").encode("utf-8")
                report.write_bytes(original)

                store = DailyResearchStore(Path(temp_dir) / "test.db")
                code, _, summary = run_history_html_template_convert(
                    target_version=version, store=store, notify=False, reports_dir=root
                )
                self.assertEqual(code, 0)
                self.assertEqual(summary["converted_files"], 0)
                self.assertEqual(summary["unchanged_files"], 1)
                self.assertEqual(report.read_bytes(), original)

    def test_unmarked_empty_reports_round_trip(self):
        report_types = (
            ("daily", render_daily_report_html, "arXiv Research Report"),
            ("daily", render_daily_report_html, "arXiv 补充报告 (Supplement Report)"),
            ("trend", render_trend_report_html, "研究趋势报告"),
            ("keyword_trend", render_keyword_trend_report_html, "关键词趋势分析报告"),
        )
        for kind, render, title in report_types:
            with self.subTest(title=title):
                # Archived v1 reports have no kind/version attributes and may contain no papers.
                v1 = render({"title_tag": title, "h1": title}, "v1")
                self.assertEqual(detect_report_kind(v1), kind)
                v2, changed, converted_kind = convert_report_html(v1, "v2")
                self.assertTrue(changed)
                self.assertEqual(converted_kind, kind)
                self.assertEqual(detect_report_template_version(v2), "v2")

                # The embedded v2 stylesheet and summary also identify an archived copy
                # whose root attributes were removed.
                unmarked = v2.replace(' data-report-template="v2"', "").replace(
                    f' data-report-kind="{kind}"', ""
                )
                self.assertEqual(detect_report_kind(unmarked), kind)
                self.assertEqual(detect_report_template_version(unmarked), "v2")
                v1_again, changed, converted_kind = convert_report_html(unmarked, "v1")
                self.assertTrue(changed)
                self.assertEqual(converted_kind, kind)
                self.assertEqual(v1_again, v1)

    def test_daily_report_preserves_negative_ranking_with_zotero_adjustment(self):
        paper = _sample_daily_papers()[1]
        response = paper["score_response"]
        response.relevance_score = 0.4
        response.ranking_score = -1.2
        response.zotero_ranking_adjustment = -1.6

        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(settings, "ENABLE_MARKDOWN_REPORT", False),
            patch.object(settings, "ENABLE_HTML_REPORT", True),
            patch.object(settings, "INCLUDE_ALL_IN_REPORT", True),
        ):
            reporter = Reporter()
            reports = {}
            for version in ("v1", "v2"):
                reporter.report_base_dir = Path(temp_dir) / version
                with patch.object(settings, "HTML_REPORT_TEMPLATE_V2", version == "v2"):
                    paths = reporter.generate_reports_by_source(
                        {"arxiv": [paper]}, {"quantum sensing": 1.0}
                    )
                reports[version] = paths["arxiv_html"].read_text(encoding="utf-8")

        self.assertEqual(reports["v1"].count("Ranking: -1.2"), 2)
        converted, changed, kind = convert_report_html(reports["v1"], "v2")
        self.assertTrue(changed)
        self.assertEqual(kind, "daily")
        for label, report in (("generated", reports["v2"]), ("converted", converted)):
            with self.subTest(report=label):
                self.assertEqual(detect_report_template_version(report), "v2")
                card = parse_daily_report_html(report)["cards"][0]
                self.assertEqual(card["score"]["ranking"], "-1.2")
                self.assertEqual(card["zotero_adjustment"], {"adjustment": "-1.6", "ranking": "-1.2"})

    def test_daily_report_preserves_negative_passing_score(self):
        paper = _sample_daily_papers()[0]
        paper["score_response"] = _DummyScore(is_qualified=True, v2=False)
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.object(settings, "ENABLE_MARKDOWN_REPORT", False),
            patch.object(settings, "ENABLE_HTML_REPORT", True),
            patch.object(settings, "SCORE_STRATEGY", "legacy_weighted_keyword_v1"),
            patch.object(settings, "PASSING_SCORE_BASE", -2.0),
            patch.object(settings, "PASSING_SCORE_WEIGHT_COEFFICIENT", 0.5),
        ):
            reporter = Reporter()
            reports = {}
            for version in ("v1", "v2"):
                reporter.report_base_dir = Path(temp_dir) / version
                with patch.object(settings, "HTML_REPORT_TEMPLATE_V2", version == "v2"):
                    paths = reporter.generate_reports_by_source(
                        {"arxiv": [paper]}, {"quantum sensing": 1.0}
                    )
                reports[version] = paths["arxiv_html"].read_text(encoding="utf-8")

        converted, changed, kind = convert_report_html(reports["v1"], "v2")
        self.assertTrue(changed)
        self.assertEqual(kind, "daily")
        restored, changed, kind = convert_report_html(converted, "v1")
        self.assertTrue(changed)
        self.assertEqual(kind, "daily")
        for stage, report in (
            ("new v2 report", reports["v2"]),
            ("archive converted to v2", converted),
            ("archive converted back to v1", restored),
        ):
            with self.subTest(stage=stage):
                score = parse_daily_report_html(report)["cards"][0]["score"]
                self.assertEqual(score, {"strategy": "v1", "total": "12.4", "passing": "-1.5"})

    def test_daily_v2_generation_and_roundtrip_and_compat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            reporter = Reporter()
            reporter.report_base_dir = Path(temp_dir)
            papers = _sample_daily_papers()
            analyses = [
                {
                    "paper_id": "2601.12345v3",
                    "analysis": {
                        "summary": "采用双频调制实现长期自校准。",
                        "innovations": ["无外部参考场", "在线卡尔曼漂移补偿"],
                    },
                }
            ]
            token_usage = {
                "has_data": True,
                "total": 48920,
                "total_prompt": 26400,
                "total_cached_prompt": 15800,
                "total_completion": 6720,
            }

            with patch.object(settings, "ENABLE_MARKDOWN_REPORT", False), patch.object(
                settings, "ENABLE_HTML_REPORT", True
            ), patch.object(settings, "HTML_REPORT_TEMPLATE_V2", True), patch.object(
                settings, "TOKEN_TRACKING_ENABLED", True
            ):
                paths = reporter.generate_reports_by_source(
                    {"arxiv": papers},
                    {"quantum sensing": 1.0},
                    analyses_by_source={"arxiv": analyses},
                    token_usage=token_usage,
                )

            v2_path = paths["arxiv_html"]
            v2_html = v2_path.read_text(encoding="utf-8")
            self.assertEqual(detect_report_template_version(v2_html), "v2")
            self.assertEqual(detect_report_kind(v2_html, v2_path), "daily")
            self.assertIn('class="nr-tri-grid tabular"', v2_html)
            revision_label = "🔁 修订版 v3（上一版本 v2 于 2026-09-21 20:55:12 推送）"
            revision_data = f'data-revision-full="{revision_label}"'
            self.assertIn(f'<span class="nr-revision-pill tabular" {revision_data}>', v2_html)
            self.assertIn("<strong>v2</strong><span>2026-09-21 20:55:12</span>", v2_html)
            self.assertIn('class="nr-score-row"', v2_html)
            self.assertIn('class="nr-token-card tabular"', v2_html)
            self.assertIn('class="nr-kw-chip"', v2_html)
            self.assertIn('class="nr-deep-grid"', v2_html)

            # legacy_history parser reads V2 daily report cards cleanly for WebUI actions & import.
            parsed_cards = parse_legacy_report_file(v2_path, source="arxiv")
            self.assertEqual(len(parsed_cards), 2)
            self.assertEqual(parsed_cards[0]["title"], "Self-calibrating atomic magnetometers")
            self.assertTrue(parsed_cards[0]["score_payload"]["is_qualified"])
            self.assertEqual(parsed_cards[0]["version"], 3)
            self.assertEqual(parsed_cards[0]["authors"], ["A. Vance", "L. Chen"])
            self.assertEqual(parsed_cards[0]["score_payload"]["tldr"], "提出自校准磁力计方案。")
            self.assertIn("quantum sensing", parsed_cards[0]["score_payload"]["extracted_keywords"])
            self.assertEqual(parsed_cards[0]["score_payload"]["relevance_score"], 8.8)
            self.assertFalse(parsed_cards[1]["score_payload"]["is_qualified"])

            # history_report_patch works cleanly on V2 cards.
            patched = patch_html_report(
                v2_path,
                source="arxiv",
                paper_id="2601.99999v1",
                canonical_id="2601.99999",
                title="Cryogenic packaging for superconducting qubits",
                updates={"tldr": "补全后的 V2 TL;DR。"},
            )
            self.assertTrue(patched)
            patched_html = v2_path.read_text(encoding="utf-8")
            self.assertIn("补全后的 V2 TL;DR。", patched_html)
            self.assertEqual(detect_report_template_version(patched_html), "v2")

            # Round-trip V2 -> V1 -> V2 preserves content and is idempotent.
            v1_html, ch1, kind1 = convert_report_html(v2_html, "v1", path=v2_path)
            self.assertTrue(ch1)
            self.assertEqual(kind1, "daily")
            self.assertEqual(detect_report_template_version(v1_html), "v1")
            self.assertIn(revision_label, v1_html)
            self.assertIn("Zotero ranking adjustment:", v1_html)

            old_v2_html = v2_html.replace(revision_data, f'title="{revision_label}"', 1)
            self.assertEqual(parse_daily_report_html(old_v2_html)["cards"][0]["revision_full"], revision_label)

            v2_again, ch2, _ = convert_report_html(v1_html, "v2", path=v2_path)
            self.assertTrue(ch2)
            self.assertEqual(v2_again, v2_html)
            v2_noop, ch3, _ = convert_report_html(v2_again, "v2", path=v2_path)
            self.assertFalse(ch3)
            self.assertEqual(v2_noop, v2_html)

    def test_trend_and_keyword_trend_v2_and_batch_convert_task(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "reports"
            daily_reporter = Reporter()
            daily_reporter.report_base_dir = root

            # Generate 1 V1 daily report, 1 V1 trend report, 1 V1 keyword trend report.
            with patch.object(settings, "REPORTS_DIR", root), patch.object(
                settings, "RESEARCH_REPORTS_DIR", root / "trend_research"
            ), patch.object(
                settings, "ENABLE_MARKDOWN_REPORT", False
            ), patch.object(settings, "ENABLE_HTML_REPORT", True), patch.object(
                settings, "HTML_REPORT_TEMPLATE_V2", False
            ):
                daily_paths = daily_reporter.generate_reports_by_source(
                    {"arxiv": _sample_daily_papers()},
                    {"quantum sensing": 1.0},
                )
                trend_paths = TrendReporter().render(
                    keywords=["quantum sensing", "magnetometer"],
                    date_from=date(2026, 8, 1),
                    date_to=date(2026, 11, 18),
                    papers=[_sample_daily_papers()[0]["paper_metadata"]],
                    tldrs={"2601.12345v3": "双轴射频调制抑制磁场漂移。"},
                    trend_analysis={"methodology_trends": "### 路线\n- 自校准方案升温"},
                    token_usage={
                        "has_data": True,
                        "total": 124600,
                        "total_prompt": 72000,
                        "total_cached_prompt": 38400,
                        "total_completion": 14200,
                        "by_model": {
                            "gpt-5.5-mini": {"prompt": 31200, "cached_prompt": 16400, "completion": 5800, "total": 53400},
                            "gpt-5.5": {"prompt": 40800, "cached_prompt": 22000, "completion": 8400, "total": 71200},
                        },
                    },
                )
                kw_paths = KeywordTrendReporter().render(
                    top_keywords=[
                        {"keyword": "quantum sensing", "count": 28, "category": "Core"},
                        {"keyword": "atomic magnetometer", "count": 19, "category": "Sensor"},
                    ],
                    trends=[
                        _DummyTrendItem("quantum sensing", {date(2026, 11, 1): 4, date(2026, 11, 8): 9}),
                        _DummyTrendItem("atomic magnetometer", {date(2026, 11, 1): 3, date(2026, 11, 8): 6}),
                    ],
                    bar_chart="",
                    trend_chart="",
                    today=date(2026, 11, 18),
                    days=30,
                )

            daily_html = daily_paths["arxiv_html"]
            trend_html = trend_paths["html"]
            kw_html = kw_paths["html"]
            if os.name == "posix":
                daily_html.chmod(0o640)

            # Non-report HTML should be skipped safely.
            non_report = root / "other.html"
            non_report.write_text("<html><body><p>Custom note</p></body></html>", encoding="utf-8")

            store = DailyResearchStore(Path(temp_dir) / "test.db")

            # Batch convert all reports V1 -> V2
            code, run_id, summary = run_history_html_template_convert(
                target_version="v2", store=store, notify=False, reports_dir=root
            )
            self.assertEqual(code, 0)
            self.assertTrue(run_id)
            self.assertEqual(summary["target_version"], "v2")
            self.assertEqual(summary["scanned_files"], 4)
            self.assertEqual(summary["converted_files"], 3)
            self.assertEqual(summary["skipped_files"], 1)
            self.assertEqual(summary["by_kind"], {"daily": 1, "trend": 1, "keyword_trend": 1})
            self.assertTrue(store.get_app_state(HISTORY_HTML_TEMPLATE_CONVERT_STATE_KEY))

            for path in (daily_html, trend_html, kw_html):
                self.assertEqual(detect_report_template_version(path.read_text(encoding="utf-8")), "v2")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(daily_html.stat().st_mode), 0o640)

            # Keyword trend V2 preserves multi-color palette heatmap tiles.
            kw_v2 = kw_html.read_text(encoding="utf-8")
            self.assertIn("nr-heat-tile is-filled", kw_v2)
            self.assertIn("#3b82f6", kw_v2)
            self.assertIn("#22c55e", kw_v2)

            # Idempotent second run to V2 converts 0 files.
            code2, _, summary2 = run_history_html_template_convert(
                target_version="v2", store=store, notify=False, reports_dir=root
            )
            self.assertEqual(code2, 0)
            self.assertEqual(summary2["converted_files"], 0)
            self.assertEqual(summary2["unchanged_files"], 3)

            # Convert all reports back V2 -> V1 cleanly (including keyword categories).
            code3, _, summary3 = run_history_html_template_convert(
                target_version="v1", store=store, notify=False, reports_dir=root
            )
            self.assertEqual(code3, 0)
            self.assertEqual(summary3["converted_files"], 3)
            for path in (daily_html, trend_html, kw_html):
                self.assertEqual(detect_report_template_version(path.read_text(encoding="utf-8")), "v1")
            kw_v1_back = kw_html.read_text(encoding="utf-8")
            self.assertIn("legend-table", kw_v1_back)
            self.assertIn("<td>Core</td>", kw_v1_back)
            self.assertIn("<td>Sensor</td>", kw_v1_back)


class TriggerValidationTests(unittest.TestCase):
    def test_trigger_payload_and_command_for_template_convert(self):
        base = {
            "schema_version": TRIGGER_SCHEMA_VERSION,
            "request_id": "12345678-1234-5678-1234-567812345678",
            "mode": "history_html_template_convert",
            "created_at": "2026-12-01T10:00:00",
        }
        payload = validate_trigger_payload(
            {
                **base,
                "args": {"target_version": "v1"},
            }
        )
        self.assertEqual(payload["args"], {"target_version": "v1"})
        cmd = build_main_command(payload, Path("/app"))
        self.assertIn("--mode", cmd)
        self.assertIn("history_html_template_convert", cmd)
        self.assertIn("--target-template-version", cmd)
        self.assertIn("v1", cmd)

        with self.assertRaises(TriggerValidationError):
            validate_trigger_payload(
                {
                    **base,
                    "args": {"target_version": "v9"},
                }
            )
        with self.assertRaises(TriggerValidationError):
            validate_trigger_payload(
                {
                    **base,
                    "args": {"target_version": "v2", "extra": True},
                }
            )


class BackendV2TokenUsageImportTests(unittest.TestCase):
    def test_backend_parses_v2_daily_and_trend_token_usage_and_timestamp(self):
        from modern_webui.backend import (
            _historical_token_recorded_at,
            _parse_historical_token_usage,
        )
        from utils.html_report_templates import (
            render_daily_report_html,
            render_trend_report_html,
        )

        daily_v2 = render_daily_report_html(
            {
                "title_tag": "arXiv Research Report",
                "h1": "arXiv Research Report",
                "generated_at": "2026-11-18 08:04:12",
                "policy_label_text": "Core relevance threshold: 7.0/10",
                "stats": {"total": 1, "qualified": 1, "analyzed": 1},
                "cards": [],
                "token_usage": {
                    "total": 12345,
                    "prompt": 8000,
                    "cached_prompt": 2000,
                    "completion": 2345,
                    "has_cached": True,
                },
            },
            template_version="v2",
        )
        parsed_daily = _parse_historical_token_usage(Path("report.html"), daily_v2)
        self.assertIsNotNone(parsed_daily)
        self.assertEqual(parsed_daily["total"], 12345)
        self.assertEqual(parsed_daily["prompt"], 8000)
        self.assertEqual(parsed_daily["cached_prompt"], 2000)
        self.assertEqual(parsed_daily["completion"], 2345)

        recorded_at = _historical_token_recorded_at(Path("custom_name.html"), daily_v2)
        self.assertEqual(recorded_at, datetime(2026, 11, 18, 8, 4, 12))

        trend_v2 = render_trend_report_html(
            {
                "title_tag": "研究趋势报告",
                "h1": "研究趋势报告",
                "timestamp": "2026-11-19 09:30:00",
                "date_range": "2026-11-01 ~ 2026-11-19",
                "keywords": ["quantum"],
                "papers": [],
                "stats": {"total_papers": 10, "analyzed_papers": 5},
                "token_usage": {
                    "total": 9000,
                    "prompt": 5000,
                    "cached_prompt": 1000,
                    "completion": 3000,
                    "has_cached": True,
                    "by_model": [
                        {
                            "model": "gpt-4.1-mini",
                            "prompt": 5000,
                            "cached_prompt": 1000,
                            "completion": 3000,
                            "total": 9000,
                        }
                    ],
                },
            },
            template_version="v2",
        )
        parsed_trend = _parse_historical_token_usage(Path("trend.html"), trend_v2)
        self.assertIsNotNone(parsed_trend)
        self.assertEqual(parsed_trend["total"], 9000)
        self.assertIn("gpt-4.1-mini", parsed_trend["by_model"])
        self.assertEqual(parsed_trend["by_model"]["gpt-4.1-mini"]["cached_prompt"], 1000)



    def test_mermaid_labels_are_sanitized_and_katex_cdn_tags_include_sri(self):
        from keyword_tracker.mermaid_generator import KeywordTrendData, MermaidGenerator
        from utils.html_report_templates import DEFAULT_KATEX_HEAD_HTML

        gen = MermaidGenerator()
        bar = gen.generate_bar_chart([("kw", 3)], title='Top "Evil"\n```\nInjected', y_label='Y"Axis')
        self.assertNotIn("```\nInjected", bar)
        self.assertIn("title \"Top 'Evil' ''' Injected\"", bar)
        self.assertIn("y-axis \"Y'Axis\"", bar)

        line = gen.generate_line_chart(
            [KeywordTrendData(keyword='a"b\n`c', daily_counts={date.today(): 2})],
            title='Trend\n"Title"',
        )
        self.assertIn("a'b 'c", line)
        self.assertIn("title \"Trend 'Title'\"", line)

        self.assertEqual(DEFAULT_KATEX_HEAD_HTML.count('integrity="sha384-'), 3)


    def test_extract_katex_head_rejects_smuggled_scripts_and_legacy_tags(self):
        from utils.html_report_templates import DEFAULT_KATEX_HEAD_HTML, _extract_katex_head

        poisoned = (
            "<!doctype html><html><head>"
            '<script data-katex="1">alert("xss")</script>'
            '<link rel="stylesheet" href="https://evil.example/katex.css">'
            "</head><body><p>ok</p></body></html>"
        )
        extracted = _extract_katex_head(poisoned)
        self.assertEqual(extracted, DEFAULT_KATEX_HEAD_HTML)
        self.assertNotIn("alert(", extracted)
        self.assertNotIn("evil.example", extracted)


    def test_katex_cdn_version_and_sri_match_vendored_webui_assets(self):
        import base64
        import hashlib
        from utils.html_report_templates import DEFAULT_KATEX_HEAD_HTML

        vendor_root = Path(__file__).resolve().parents[1] / "src/modern_webui/static/vendor/katex/0.19.1"
        self.assertIn("katex@0.19.1", DEFAULT_KATEX_HEAD_HTML)
        self.assertNotIn("0.16.9", DEFAULT_KATEX_HEAD_HTML)
        for rel in ("katex.min.css", "katex.min.js", "contrib/auto-render.min.js"):
            digest = base64.b64encode(hashlib.sha384((vendor_root / rel).read_bytes()).digest()).decode("ascii")
            self.assertIn(f'integrity="sha384-{digest}"', DEFAULT_KATEX_HEAD_HTML)

if __name__ == "__main__":
    unittest.main()
