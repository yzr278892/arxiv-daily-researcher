import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import fitz
import httpx
from openai import BadRequestError, OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents import analysis_agent  # noqa: E402
from agents.analysis_agent import AnalysisAgent, FullTextInputLimitError, WeightedScoreResponse  # noqa: E402
from config import settings  # noqa: E402
from modes import daily_research  # noqa: E402
from report.daily.modules.base_module import FormatHelper  # noqa: E402
from report.daily.modules.renderers import DeepAnalysisRenderer  # noqa: E402
from report.daily.reporter import Reporter  # noqa: E402
from sources.base_source import PaperMetadata  # noqa: E402
from utils import daily_research_fingerprints  # noqa: E402
from utils.llm_protocol import LLMResponseError  # noqa: E402
from utils.llm_model_identity import ModelConfiguration  # noqa: E402
from utils.llm_resilience import is_retryable_llm_error  # noqa: E402
from utils.deep_analysis_contract import (  # noqa: E402
    ANALYSIS_META_KEY,
    CONTENT_SOURCE_ABSTRACT_FALLBACK,
    CONTENT_SOURCE_KEY,
    CONTENT_SOURCE_PDF,
)


def _template():
    return {
        "layout": {"section_title": "深度分析"},
        "modules": [
            {
                "id": "summary",
                "name": "内容摘要",
                "label": "摘要",
                "enabled": True,
                "order": 1,
                "format": "quote",
                "prompt": "概括论文内容",
            },
            {
                "id": "full_text_tldr",
                "name": "全文 TL;DR",
                "label": "全文 TL;DR（基于 PDF）",
                "enabled": True,
                "order": 2,
                "format": "quote",
                "prompt": "仅根据全文总结论文",
            },
        ],
        "prompts": {"analysis_template": "{field_prompts}"},
    }


def _paper_data():
    paper = PaperMetadata(
        paper_id="2501.12345v1",
        title="A paper",
        authors=["Author"],
        abstract="Abstract",
        published_date=datetime.now(timezone.utc),
        url="https://arxiv.org/abs/2501.12345v1",
        source="arxiv",
    )
    score = WeightedScoreResponse(
        total_score=9,
        keyword_scores={"keyword": 9},
        author_bonus=0,
        expert_authors_found=[],
        passing_score=5,
        is_qualified=True,
        reasoning="relevant",
        tldr="score tldr",
        extracted_keywords=["keyword"],
    )
    return {
        "paper_metadata": paper,
        "paper_id": paper.paper_id,
        "title": paper.title,
        "authors": paper.get_authors_string(),
        "abstract": paper.abstract,
        "abstract_cn": "中文摘要",
        "url": paper.url,
        "published": paper.published_date.strftime("%Y-%m-%d"),
        "score_response": score,
    }


class FullTextTldrProvenanceTests(unittest.TestCase):
    def _agent(self, parsed_text, response, prompts, system_prompts):
        agent = AnalysisAgent.__new__(AnalysisAgent)
        agent.deep_template = _template()
        agent._download_and_parse_pdf = lambda _url: parsed_text

        def _call(prompt, **kwargs):
            prompts.append(prompt)
            system_prompts.append(kwargs.get("system_prompt", ""))
            return response

        agent._call_smart_llm = _call
        return agent

    def test_analysis_marks_pdf_and_abstract_fallback_without_asking_for_fake_full_text(self):
        pdf_prompts = []
        pdf_system_prompts = []
        pdf_agent = self._agent(
            "parsed PDF text",
            '{"summary": "PDF summary", "full_text_tldr": "PDF-only TLDR"}',
            pdf_prompts,
            pdf_system_prompts,
        )
        pdf_result = pdf_agent.deep_analyze("A paper", "https://example.test/paper.pdf", "Abstract")
        self.assertEqual(
            pdf_result[ANALYSIS_META_KEY][CONTENT_SOURCE_KEY], CONTENT_SOURCE_PDF
        )
        self.assertIn("full_text_tldr", pdf_system_prompts[0])
        self.assertIn("parsed PDF text", pdf_prompts[0])

        fallback_prompts = []
        fallback_system_prompts = []
        fallback_agent = self._agent(
            None,
            # A nonconforming provider can still send the field; the renderer
            # must not trust it after a local abstract fallback.
            '{"summary": "Abstract summary", "full_text_tldr": "must stay hidden"}',
            fallback_prompts,
            fallback_system_prompts,
        )
        fallback_result = fallback_agent.deep_analyze(
            "A paper", "https://example.test/paper.pdf", "Abstract"
        )
        self.assertEqual(
            fallback_result[ANALYSIS_META_KEY][CONTENT_SOURCE_KEY],
            CONTENT_SOURCE_ABSTRACT_FALLBACK,
        )
        self.assertNotIn("full_text_tldr", fallback_system_prompts[0])
        self.assertEqual(fallback_result[ANALYSIS_META_KEY]["parsed_text_characters"], 0)
        self.assertEqual(fallback_result[ANALYSIS_META_KEY]["submitted_text_characters"], len("Abstract"))

    def test_complete_long_pdf_including_pages_after_twenty_reaches_one_model_request(self):
        with fitz.open() as document:
            for page_number in range(1, 25):
                page = document.new_page()
                lines = [f"SYNTHETIC_PAGE_{page_number}"]
                lines.extend(
                    f"Synthetic extraction coverage sentence on page {page_number}, line {index}."
                    for index in range(18)
                )
                lines.append(f"SYNTHETIC_END_{page_number}")
                page.insert_text((72, 72), "\n".join(lines), fontsize=10)
            pdf_bytes = document.tobytes()
        prompts, system_prompts = [], []
        agent = self._agent(
            None,
            '{"summary":"Synthetic summary","full_text_tldr":"Synthetic conclusion",'
            '"__meta":{"parsed_text_characters":1,"content_source":"forged"}}',
            prompts, system_prompts,
        )
        # Exercise the actual download and parser with a synthetic interrupted response.
        del agent._download_and_parse_pdf
        interrupted = Mock(status_code=200, headers={})
        complete = Mock(status_code=200, headers={})

        def interrupted_chunks():
            yield b"%PDF-1.7\nSynthetic interrupted body"
            raise OSError("Synthetic interrupted download")

        interrupted.iter_content.return_value = interrupted_chunks()
        complete.iter_content.return_value = iter((pdf_bytes[:8], pdf_bytes[8:]))

        def request_pdf(_url, **_kwargs):
            if interrupted.close.called:
                [temporary_pdf] = list(Path(directory).iterdir())
                self.assertEqual(temporary_pdf.stat().st_size, 0)
                return complete
            return interrupted

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.multiple(
                settings, DOWNLOAD_DIR=Path(directory), PDF_PARSER_MODE="pymupdf",
                RETRY_MAX_ATTEMPTS=2, RETRY_MIN_WAIT=0, RETRY_MAX_WAIT=0,
            ),
            patch("utils.safe_download.requests.utils.get_environ_proxies", return_value={}),
            patch("utils.safe_download.resolve_public_address", return_value="93.184.216.34"),
            patch.object(analysis_agent, "public_get", side_effect=request_pdf) as request,
            self.assertLogs(analysis_agent.logger, level="INFO") as logs,
        ):
            result = agent.deep_analyze("Synthetic long paper", "https://example.test/full.pdf", "Abstract")
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(request.call_count, 2)
        interrupted.close.assert_called_once()
        complete.close.assert_called_once()
        self.assertEqual(len(prompts), 1)
        body = prompts[0].split("论文内容:\n", 1)[1]
        self.assertGreater(len(body), 15000)
        self.assertGreater(body.index("SYNTHETIC_PAGE_21"), 15000)
        self.assertIn("SYNTHETIC_END_24", body)
        metadata = result[ANALYSIS_META_KEY]
        self.assertEqual(metadata[CONTENT_SOURCE_KEY], CONTENT_SOURCE_PDF)
        self.assertEqual(metadata["parsed_text_characters"], len(body))
        self.assertEqual(metadata["submitted_text_characters"], len(body))
        self.assertFalse(metadata["content_truncated"])
        self.assertIn("读取 24 页", "\n".join(logs.output))
        self.assertNotIn("SYNTHETIC_PAGE_21", "\n".join(logs.output))

    def test_prepared_unicode_text_is_complete_and_does_not_download_again(self):
        prompts, system_prompts = [], []
        prepared = "合成正文" * 4000 + "SYNTHETIC_LAST_SECTION"
        agent = self._agent(None, '{"summary":"Synthetic summary"}', prompts, system_prompts)
        with patch.object(agent, "_download_and_parse_pdf") as download:
            result = agent.deep_analyze("Prepared paper", "https://example.test/paper.pdf", "Abstract", pdf_text=prepared)
        download.assert_not_called()
        self.assertEqual(len(prompts), 1)
        self.assertTrue(prompts[0].endswith(prepared))
        self.assertEqual(result[ANALYSIS_META_KEY]["submitted_text_characters"], len(prepared))

    def test_empty_pdf_pages_still_use_abstract_fallback(self):
        with fitz.open() as document:
            document.new_page()
            document.new_page()
            pdf_bytes = document.tobytes()
        prompts, systems = [], []
        agent = self._agent(None, '{"summary":"Synthetic abstract summary"}', prompts, systems)
        del agent._download_and_parse_pdf

        def download_pdf(_url, output):
            output.write(pdf_bytes)

        with tempfile.TemporaryDirectory() as directory, patch.object(
            settings, "DOWNLOAD_DIR", Path(directory)
        ), patch.object(settings, "PDF_PARSER_MODE", "pymupdf"), patch.object(
            agent, "_download_pdf_file", side_effect=download_pdf
        ):
            result = agent.deep_analyze("Blank synthetic PDF", "https://example.test/blank.pdf", "Synthetic abstract")
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(result[ANALYSIS_META_KEY][CONTENT_SOURCE_KEY], CONTENT_SOURCE_ABSTRACT_FALLBACK)
        self.assertEqual(result[ANALYSIS_META_KEY]["parsed_text_characters"], 0)
        self.assertNotIn("full_text_tldr", systems[0])

    def test_failed_pdf_download_cleans_up_and_uses_abstract_fallback(self):
        agent = self._agent(None, '{"summary":"Synthetic abstract summary"}', [], [])
        del agent._download_and_parse_pdf

        def fail_download(_url, output):
            output.write(b"%PDF-1.7\nSynthetic partial body")
            raise OSError("Synthetic download failure")

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.multiple(settings, DOWNLOAD_DIR=Path(directory), PDF_PARSER_MODE="pymupdf"),
            patch.object(agent, "_download_pdf_file", side_effect=fail_download),
        ):
            result = agent.deep_analyze("Synthetic missing PDF", "https://example.test/paper.pdf", "Synthetic abstract")
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(result[ANALYSIS_META_KEY][CONTENT_SOURCE_KEY], CONTENT_SOURCE_ABSTRACT_FALLBACK)

    def test_complete_text_contract_invalidates_only_the_old_analysis_cache(self):
        fingerprint_module = daily_research_fingerprints
        paper = SimpleNamespace(
            source="arxiv", paper_id="2611.00001v1", title="Synthetic paper",
            authors=["Synthetic Author"], abstract="Synthetic abstract", updated_date=None,
        )
        model = SimpleNamespace(
            model_name="synthetic-model", api_key="synthetic-key", temperature=0.3,
            base_url="https://example.test/v1", parameter_mode="auto", reasoning_effort="medium",
        )
        kwargs = {"model_configs": {"cheap": model, "smart": model}}
        current = fingerprint_module.build_stage_input_fingerprints(paper, {"synthetic": 1.0}, _template(), **kwargs)
        real_fingerprint = fingerprint_module.stage_input_fingerprint

        def old_contract(value):
            value = deepcopy(value)
            if value.get("schema") == "daily-research-analysis-input-v1":
                value["pdf_parser"]["content_limit_characters"] = 15000
                value["pdf_parser"]["pymupdf_page_limit"] = 20
                value["prompt_revision"] = "daily-deep-analysis-v3"
            return real_fingerprint(value)

        with patch.object(fingerprint_module, "stage_input_fingerprint", side_effect=old_contract):
            old = fingerprint_module.build_stage_input_fingerprints(paper, {"synthetic": 1.0}, _template(), **kwargs)
        self.assertEqual(current["score"], old["score"])
        self.assertEqual(current["translation"], old["translation"])
        self.assertNotEqual(current["analysis"], old["analysis"])

    def test_provider_context_limit_keeps_its_cause_and_stops_the_outer_retry_loop(self):
        provider_error = BadRequestError(
            "maximum context length exceeded",
            response=httpx.Response(400, request=httpx.Request("POST", "https://example.test/v1/chat/completions")),
            body={"error": {"code": "context_length_exceeded", "message": "synthetic input limit"}},
        )
        wrapped_error = LLMResponseError("Synthetic compatible provider rejected the input")
        wrapped_error.__cause__ = provider_error
        agent = self._agent("synthetic complete text " * 1000, "", [], [])
        agent._call_smart_llm = Mock(side_effect=wrapped_error)
        with patch.object(settings, "RETRY_MAX_ATTEMPTS", 4), patch.object(
            settings, "RETRY_MIN_WAIT", 0
        ), patch.object(settings, "RETRY_MAX_WAIT", 0):
            with self.assertRaises(daily_research.PaperStageError) as raised:
                daily_research._deep_analyze_single_paper({
                    "paper_id": "2611.00001v1", "title": "Synthetic large paper",
                    "abstract": "Synthetic abstract", "pdf_url": "https://example.test/large.pdf",
                }, agent)
        agent._call_smart_llm.assert_called_once()
        cause = raised.exception.__cause__
        self.assertIsInstance(cause, FullTextInputLimitError)
        self.assertIs(cause.__cause__, wrapped_error)
        self.assertIs(wrapped_error.__cause__, provider_error)
        self.assertFalse(is_retryable_llm_error(cause))
        self.assertIn("输入容量", str(raised.exception))
        self.assertIn("更长上下文", str(raised.exception))

    def test_gateway_request_size_limit_is_explicit_but_transient_errors_keep_their_identity(self):
        class GatewayError(Exception):
            def __init__(self, status, message):
                super().__init__(message)
                self.status_code = status

        for status in (413, 429, 503):
            with self.subTest(status=status):
                error = GatewayError(status, "request context window could not be accepted")
                agent = self._agent("synthetic text", "", [], [])
                agent._call_smart_llm = Mock(side_effect=error)
                if status == 413:
                    with self.assertRaises(FullTextInputLimitError) as raised:
                        agent.deep_analyze("Synthetic paper", "https://example.test/paper.pdf", "Abstract")
                    self.assertIs(raised.exception.__cause__, error)
                    self.assertFalse(is_retryable_llm_error(raised.exception))
                else:
                    with self.assertRaises(GatewayError) as raised:
                        agent.deep_analyze("Synthetic paper", "https://example.test/paper.pdf", "Abstract")
                    self.assertIs(raised.exception, error)
                    self.assertTrue(is_retryable_llm_error(error))

    def test_context_and_gateway_limits_stop_after_one_real_sdk_request_with_complete_text(self):
        prepared = "合成正文" * 4000 + "SYNTHETIC_LAST_SECTION"
        for status in (400, 413):
            with self.subTest(status=status), ExitStack() as stack:
                requests = []

                def transport(request):
                    requests.append(request)
                    body = json.loads(request.content)
                    self.assertTrue(body["messages"][-1]["content"].endswith(prepared))
                    code = "context_length_exceeded" if status == 400 else "request_body_too_large"
                    return httpx.Response(status, json={"error": {
                        "message": "synthetic input limit", "code": code,
                    }})

                client = stack.enter_context(OpenAI(
                    api_key="synthetic-only", base_url="https://capacity.example.test/v1", max_retries=2,
                    http_client=httpx.Client(transport=httpx.MockTransport(transport)),
                ))
                for name, value in {
                    "LLM_RETRY_MAX_ATTEMPTS": 4, "RETRY_MAX_ATTEMPTS": 5,
                    "LLM_REQUEST_POOL_ENABLED": False, "TOKEN_TRACKING_ENABLED": False,
                    "RETRY_MIN_WAIT": 0, "RETRY_MAX_WAIT": 0,
                }.items():
                    stack.enter_context(patch.object(settings, name, value))
                stack.enter_context(patch("tenacity.wait_exponential_jitter", return_value=lambda _: 0))
                agent = AnalysisAgent.__new__(AnalysisAgent)
                agent.smart_client = client
                agent._health_recorder = None
                agent.model_configs = {"smart": ModelConfiguration(
                    api_key="synthetic-only", base_url="https://capacity.example.test/v1", model_name="synthetic-model",
                )}
                agent.deep_template = _template()
                agent._download_and_parse_pdf = Mock(return_value=prepared)
                with self.assertRaises(daily_research.PaperStageError) as raised:
                    daily_research._deep_analyze_single_paper({
                        "paper_id": "2611.00001v1", "title": "Synthetic long paper",
                        "abstract": "Synthetic abstract", "pdf_url": "https://example.test/full.pdf",
                    }, agent)
                self.assertEqual(len(requests), 1)
                self.assertIn("输入容量", str(raised.exception))
                self.assertEqual(client.max_retries, 2)

    def test_invalid_model_json_logs_lengths_without_echoing_document_content(self):
        private_content = "SYNTHETIC_PRIVATE_DOCUMENT_TEXT"
        agent = self._agent("synthetic text", private_content, [], [])
        with self.assertLogs(analysis_agent.logger, level="ERROR") as logs:
            with self.assertRaises(json.JSONDecodeError):
                agent.deep_analyze("Synthetic paper", "https://example.test/paper.pdf", "Abstract")
        self.assertNotIn(private_content, "\n".join(logs.output))

    def test_markdown_renderer_only_shows_full_text_tldr_for_pdf_provenance(self):
        renderer = DeepAnalysisRenderer(FormatHelper("mkdocs"), _template())
        fallback = {
            "summary": "Abstract summary",
            "full_text_tldr": "must stay hidden",
            ANALYSIS_META_KEY: {CONTENT_SOURCE_KEY: CONTENT_SOURCE_ABSTRACT_FALLBACK},
        }
        fallback_rendered = "\n".join(renderer.render({"analysis": fallback}, {}))
        self.assertIn("深度分析（摘要降级）", fallback_rendered)
        self.assertIn("Abstract summary", fallback_rendered)
        self.assertNotIn("must stay hidden", fallback_rendered)

        pdf = {
            "summary": "PDF summary",
            "full_text_tldr": "PDF-only TLDR",
            ANALYSIS_META_KEY: {CONTENT_SOURCE_KEY: CONTENT_SOURCE_PDF},
        }
        pdf_rendered = "\n".join(renderer.render({"analysis": pdf}, {}))
        self.assertIn("深度分析（PDF 全文）", pdf_rendered)
        self.assertIn("全文 TL;DR（基于 PDF）", pdf_rendered)
        self.assertIn("PDF-only TLDR", pdf_rendered)

    def test_html_renderer_hides_metadata_and_unverified_full_text_tldr(self):
        reporter = Reporter()
        reporter.deep_template = _template()
        paper = _paper_data()
        fallback = {
            "summary": "Abstract summary",
            "full_text_tldr": "must stay hidden",
            ANALYSIS_META_KEY: {CONTENT_SOURCE_KEY: CONTENT_SOURCE_ABSTRACT_FALLBACK},
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            html_path = Path(temp_dir) / "report.html"
            reporter._generate_html_report(
                html_path,
                "arxiv",
                "ArXiv",
                [paper],
                {"keyword": 1.0},
                [{"paper_id": paper["paper_id"], "analysis": fallback}],
                has_deep_analysis=True,
            )
            fallback_html = html_path.read_text(encoding="utf-8")

            pdf = {
                "summary": "PDF summary",
                "full_text_tldr": "PDF-only TLDR",
                ANALYSIS_META_KEY: {CONTENT_SOURCE_KEY: CONTENT_SOURCE_PDF},
            }
            reporter._generate_html_report(
                html_path,
                "arxiv",
                "ArXiv",
                [paper],
                {"keyword": 1.0},
                [{"paper_id": paper["paper_id"], "analysis": pdf}],
                has_deep_analysis=True,
            )
            pdf_html = html_path.read_text(encoding="utf-8")

        self.assertIn("深度分析（摘要降级）", fallback_html)
        self.assertIn("Abstract summary", fallback_html)
        self.assertNotIn("must stay hidden", fallback_html)
        self.assertNotIn("__meta", fallback_html)
        self.assertIn("深度分析（PDF 全文）", pdf_html)
        self.assertIn("全文 TL;DR（基于 PDF）", pdf_html)
        self.assertIn("PDF-only TLDR", pdf_html)


if __name__ == "__main__":
    unittest.main()
