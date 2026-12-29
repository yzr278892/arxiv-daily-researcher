"""Worker entry point for rescoring one exact paper already in the ledger."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

from agents import AnalysisAgent, KeywordAgent
from config import settings
from modes.daily_research import (
    _keyword_configuration_error,
    _load_learned_terms,
    _load_zotero_ranking_terms,
)
from utils.daily_research_fingerprints import (
    build_score_audit_metadata,
    build_stage_input_fingerprints,
    stage_input_fingerprint,
)
from utils.daily_research_store import DailyResearchStore
from utils.llm_health import make_llm_health_recorder
from utils.llm_request_budget import llm_request_budget
from utils.logger import setup_logger
from utils.token_counter import token_counter
from utils.webui_trigger import PAPER_RESCORE_MODE

logger = setup_logger("PaperRescore")


class PaperRescoreError(RuntimeError):
    """A stage-level failure message safe for a worker receipt."""


def run_paper_rescore(request: dict) -> dict:
    """Reapply the current scoring workflow without refetching or redelivering."""
    request_id = request["request_id"]
    source = request["args"]["source"]
    paper_id = request["args"]["paper_id"]
    db_path = Path(settings.DAILY_RESEARCH_DB_PATH)
    if not db_path.is_file():
        raise PaperRescoreError("SQLite 历史库尚未初始化。")
    with DailyResearchStore.read_only_connection(db_path) as conn:
        previous_result = DailyResearchStore.select_rescore_result(conn, request_id)
        if previous_result is not None:
            return previous_result
        row = DailyResearchStore.select_exact_paper(conn, source, paper_id)
    if row is None:
        raise PaperRescoreError("指定的论文版本已不存在。")
    DailyResearchStore.check_paper_rescore_revision(row, request["args"]["expected_revision"])

    logger.info("论文重评 %s：准备已保存的论文和评分权重", request_id)
    metadata = DailyResearchStore._paper_payload_from_row(row)
    title = metadata.get("title")
    abstract = metadata.get("abstract") or ""
    authors = metadata.get("authors") or []
    if (
        not isinstance(title, str) or not title.strip() or not isinstance(abstract, str)
        or not isinstance(authors, list) or any(not isinstance(author, str) for author in authors)
    ):
        raise PaperRescoreError("已保存的论文题录不完整。请检查标题、摘要和作者后重试。")
    paper = SimpleNamespace(source=source, paper_id=paper_id, title=title, abstract=abstract, authors=authors)
    store = DailyResearchStore(db_path)
    recorder = make_llm_health_recorder(store)
    token_counter.reset()
    try:
        use_manual = bool(settings.USE_MANUAL_KEYWORD_LIBRARY)
        use_reference = bool(settings.ENABLE_REFERENCE_EXTRACTION and settings.USE_REFERENCE_KEYWORD_LIBRARY)
        primary = settings.PRIMARY_KEYWORDS if use_manual else []
        keyword_error = _keyword_configuration_error(None, primary, use_reference)
        if keyword_error:
            raise PaperRescoreError(keyword_error)
        keyword_agent = KeywordAgent()
        keyword_agent.set_health_recorder(recorder)
        keywords = keyword_agent.get_all_keywords(
            use_manual_source=use_manual, use_reference_source=use_reference,
        )
        keyword_error = _keyword_configuration_error(keywords, primary, use_reference)
        if keyword_error:
            raise PaperRescoreError(keyword_error)
        primary_set = set(primary)
        effective_primary = [keyword for keyword in keywords if keyword in primary_set] or list(keywords)
        learned_terms = _load_learned_terms(store)
        zotero_terms = _load_zotero_ranking_terms(store)
        zotero_fingerprint = None
        if zotero_terms:
            zotero_fingerprint = stage_input_fingerprint({
                "as_of_date": date.today().isoformat(),
                "terms": [
                    [row.get("term"), row.get("term_type"), row.get("weight"), row.get("observed_at")]
                    for row in zotero_terms
                ],
            })

        logger.info("论文重评 %s：执行评分并校验模型输出", request_id)
        agent = AnalysisAgent(health_recorder=recorder)
        with llm_request_budget(settings.LLM_RETRY_MAX_ATTEMPTS):
            try:
                score = agent.score_paper_with_keywords(
                    title=paper.title,
                    authors=paper.authors,
                    abstract=paper.abstract,
                    keywords_dict=keywords,
                    learned_terms=learned_terms,
                    primary_keywords_override=effective_primary,
                    zotero_ranking_terms=zotero_terms,
                    zotero_time_weight_half_life_days=settings.ZOTERO_TIME_WEIGHT_HALF_LIFE_DAYS,
                    zotero_ranking_dampening=settings.ZOTERO_RANKING_DAMPENING,
                    zotero_term_weight_cap=settings.ZOTERO_TERM_WEIGHT_CAP,
                    zotero_adjustment_cap=settings.ZOTERO_ADJUSTMENT_CAP,
                )
            except Exception as exc:
                raise PaperRescoreError("模型评分失败。请检查模型连接和评分输出后重试。") from exc

        # The source-provided TL;DR is independent of the model's new TL;DR.
        previous_score = DailyResearchStore._decode_json_object(row["score_json"])
        previous_tldr_source = previous_score.get("semantic_scholar_tldr_source")
        previous_tldr_cn = previous_score.get("semantic_scholar_tldr_cn")
        if (
            isinstance(previous_tldr_source, str) and previous_tldr_source
            and previous_tldr_source == metadata.get("semantic_scholar_tldr")
            and isinstance(previous_tldr_cn, str)
        ):
            score.semantic_scholar_tldr_source = previous_tldr_source
            score.semantic_scholar_tldr_cn = previous_tldr_cn

        fingerprints = build_stage_input_fingerprints(
            paper, keywords, agent.deep_template,
            primary_keywords_override=effective_primary,
            zotero_ranking_fingerprint=zotero_fingerprint,
            model_configs=agent.model_configs,
        )
        audit = build_score_audit_metadata(
            paper, keywords, fingerprints["score"],
            primary_keywords_override=effective_primary,
            zotero_ranking_fingerprint=zotero_fingerprint,
            model_configs=agent.model_configs, learned_terms=learned_terms,
        )
        audit["rescore_request_id"] = request_id
        logger.info("论文重评 %s：保存新评分并校验数据库记录", request_id)
        return store.commit_paper_rescore(request, score.model_dump_json(), fingerprints["score"], audit)
    finally:
        try:
            by_model = token_counter.get_summary().get("by_model") or {}
            if by_model:
                try:
                    store.record_token_usage(request_id, by_model, mode=PAPER_RESCORE_MODE)
                except Exception as exc:
                    logger.warning("论文重评 %s 的模型用量记录失败（%s）", request_id, type(exc).__name__)
        finally:
            store.close()
