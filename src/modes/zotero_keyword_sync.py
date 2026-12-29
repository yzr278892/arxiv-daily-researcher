"""Synchronize the selected Zotero collection into the local keyword library.

The scheduled entry point runs weekly. A WebUI-triggered run uses the same
workflow without requiring cron or making the panel perform long LLM calls.
"""

from __future__ import annotations

import argparse
import logging
import uuid
from datetime import date
from pathlib import Path

from config import settings
from utils.config_io import read_env
from utils.daily_research_store import DailyResearchStore
from utils.llm_model_identity import freeze_model_config, model_cache_identity
from utils.run_lock import daily_workflow_gate, legacy_import_activity_gate, run_lock
from utils.token_counter import token_counter
from utils.zotero import ZoteroClient, validate_scope
from utils.zotero_keyword_library import ZoteroKeywordLibrary
from utils.webui_trigger import (
    enqueue_trigger_once,
    safe_zotero_progress,
    sanitize_task_error_summary,
)

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
TRIGGER_DATA_DIR = PROJECT_ROOT / "data"


def safe_error_summary(error: object, *, api_key: str = "") -> str:
    message = str(error or "")
    if api_key:
        message = message.replace(api_key, "<凭据已隐藏>")
    return sanitize_task_error_summary(message)


def scheduled_sync_due(today: date) -> bool:
    """Use the configured weekly cadence and its stable Monday execution slot."""
    frequency = str(settings.ZOTERO_SYNC_FREQUENCY or "weekly").strip().lower()
    return frequency == "weekly" and today.weekday() == 0


def _replace_zotero_scope(store: DailyResearchStore, active_scope: str) -> None:
    """Prune stale Zotero scopes only after the active scope refresh succeeds."""
    with store._lock, store._connect() as conn:
        conn.execute(
            "DELETE FROM keyword_library_entries WHERE source = 'zotero' AND scope_key <> ?",
            (active_scope,),
        )
        conn.execute(
            "DELETE FROM keyword_library_items WHERE source = 'zotero' AND scope_key <> ?",
            (active_scope,),
        )
        conn.execute(
            "DELETE FROM keyword_library_sync_state WHERE source = 'zotero' AND scope_key <> ?",
            (active_scope,),
        )


def run_zotero_keyword_sync(
    *, scheduled: bool = False, today: date | None = None, request_id: str = ""
) -> dict:
    """Refresh only the configured read scope; never write to Zotero."""
    today = today or date.today()
    if scheduled and (not settings.ZOTERO_AUTO_SYNC_ENABLED or not scheduled_sync_due(today)):
        return {"skipped": True, "reason": "schedule"}
    if not settings.ZOTERO_KEYWORDS_ENABLED:
        return {"skipped": True, "reason": "disabled"}

    track_usage = bool(settings.TOKEN_TRACKING_ENABLED)
    # A recovered queue request may keep its request ID while only extracting
    # the remaining batches. Each execution must retain its own consumed tokens.
    usage_run_id = f"zotero_{uuid.uuid4().hex}"
    if track_usage:
        token_counter.reset()

    from utils.config_io import flatten_config_dict, read_config_json

    flat = flatten_config_dict(read_config_json())
    kind, library_id, selected = validate_scope(
        flat.get("zotero_library_kind", "user"),
        flat.get("zotero_library_id", ""),
        flat.get("zotero_collection_keys", []),
    )
    key = str(read_env().get("ZOTERO_API_KEY") or "").strip()
    proxy_url = str(flat.get("proxy_url") or "").strip() if (
        flat.get("proxy_enabled") and flat.get("proxy_zotero")
    ) else ""
    if request_id:
        safe_zotero_progress(TRIGGER_DATA_DIR, request_id, phase="connect")
    max_papers = flat.get("zotero_max_papers_per_sync", 100)
    client = ZoteroClient(key, proxy_url=proxy_url)
    try:
        collections = client.collections(kind, library_id)
        items, included = client.selected_items(
            kind, library_id, selected, collections, max_papers
        )
    finally:
        close = getattr(client.session, "close", None)
        if callable(close):
            close()

    truncated = getattr(items, "truncated", False)
    read_count = getattr(items, "read_count", len(items))
    limit_summary = (
        f"已达本次读取上限（{max_papers} 篇）；未读取的旧文献已保留。"
        "可提高上限或缩小文件夹范围后再次同步。"
    ) if truncated else ""
    if truncated:
        logger.info("Zotero 本次读取已达上限（%s 篇），仅更新本次读取的文献。", max_papers)

    if request_id:
        safe_zotero_progress(
            TRIGGER_DATA_DIR,
            request_id,
            phase="extract",
            collections=included,
            papers_total=len(items),
            result_summary=limit_summary,
        )

    from agents.analysis_agent import AnalysisAgent

    store = DailyResearchStore(settings.DAILY_RESEARCH_DB_PATH)
    agent = AnalysisAgent()

    def report_progress(extracted: int, reused: int) -> None:
        if request_id:
            safe_zotero_progress(
                TRIGGER_DATA_DIR,
                request_id,
                phase="extract",
                collections=included,
                papers_total=len(items),
                papers_reextracted=extracted,
                papers_reused=reused,
                result_summary=(
                    f"已复用 {reused} 篇文献，重新提取 {extracted}/{len(items) - reused} 篇文献"
                    + (f"；{limit_summary}" if truncated else "")
                ),
            )

    try:
        extraction_model = freeze_model_config(agent.cheap_model_config)
        library = ZoteroKeywordLibrary(
            store,
            agent._call_cheap_llm,
            max_terms_per_item=settings.ZOTERO_MAX_TERMS_PER_ITEM,
            model_identity=model_cache_identity(extraction_model, extraction_model.temperature),
        )
        result = library.sync_items(
            items,
            library_kind=kind,
            library_id=library_id,
            collection_keys=selected,
            on_progress=report_progress,
            truncated=truncated,
        )
        _replace_zotero_scope(store, str(result.get("scope_key") or ""))
    finally:
        if track_usage:
            try:
                by_model = token_counter.get_summary().get("by_model")
                if by_model:
                    # Usage has its own ledger; do not create a daily-run row
                    # or change the daily workflow's visible status.
                    store.record_token_usage(
                        usage_run_id, by_model, mode="zotero_keyword_sync"
                    )
            except Exception:
                logger.warning("Zotero 同步 Token 用量写入失败，本次消耗可能未计入统计")
        for session_name in ("cheap_client", "smart_client"):
            session = getattr(agent, session_name, None)
            close = getattr(session, "close", None)
            if callable(close):
                close()
        store.close()
    result_summary = (
        f"{included} 个文件夹，{result['items']} 篇文献，"
        f"{result['terms']} 个词条，{result['extracted']} 篇重新提取，{result['reused']} 篇复用"
    )
    if truncated:
        result_summary = f"本次限量同步完成：{result_summary}。{limit_summary}"
    if request_id:
        safe_zotero_progress(
            TRIGGER_DATA_DIR,
            request_id,
            phase="completed",
            collections=included,
            papers_total=result["items"],
            papers_reextracted=result["extracted"],
            papers_reused=result["reused"],
            terms_total=result["terms"],
            result_summary=result_summary,
        )
    logger.info("Zotero 关键词同步结果：%s", result_summary)
    return {
        **result, "collections": included, "read_count": read_count,
        "max_papers": max_papers, "limit_summary": limit_summary,
        "result_summary": result_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronize Zotero keywords")
    parser.add_argument("--scheduled", action="store_true")
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    try:
        if options.scheduled:
            if not settings.ZOTERO_AUTO_SYNC_ENABLED or not scheduled_sync_due(date.today()):
                logger.info("Zotero 关键词同步跳过：周计划未启用或尚未到执行日")
                return 0
            if not settings.ZOTERO_KEYWORDS_ENABLED:
                logger.info("Zotero 关键词同步跳过：关键词库已关闭")
                return 0
            path, created = enqueue_trigger_once(TRIGGER_DATA_DIR, "zotero_keyword_sync")
            if created:
                logger.info("Zotero 关键词同步已加入 Worker 队列：%s", path.stem.rsplit("_", 1)[-1])
            else:
                logger.info("Zotero 关键词同步已有任务排队或运行中，本次计划合并到现有任务")
            return 0
        with run_lock("zotero_keyword_sync"):
            with daily_workflow_gate(
                logger=logger,
                wait_note="Zotero 同步等待每日研究、补充报告或过去日报完成",
            ):
                with legacy_import_activity_gate(
                    exclusive=True,
                    logger=logger,
                    wait_note="Zotero 同步等待趋势分析及历史维护完成",
                ):
                    result = run_zotero_keyword_sync()
        if result.get("skipped"):
            logger.info("Zotero 关键词同步跳过：%s", result["reason"])
        return 0
    except Exception as exc:
        key = str(read_env().get("ZOTERO_API_KEY") or "").strip()
        summary = safe_error_summary(exc, api_key=key)
        logger.error("Zotero 关键词同步失败：%s", summary)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
