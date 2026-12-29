import fitz  # pymupdf
import logging
import json
import hashlib
import os
import tempfile
from copy import deepcopy
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, List, Optional
from config import settings
from utils.llm_request_pool import call_chat_completion
from utils.llm_parameters import call_with_adaptive_parameters
from utils.llm_resilience import build_llm_client
from utils.llm_model_identity import freeze_model_config, model_cache_identity
from utils.llm_health import LLMHealthRecorder, record_llm_health
from utils.llm_usage import record_token_usage as record_llm_token_usage
from utils.webui_trigger import sanitize_task_error_summary
from difflib import SequenceMatcher

logger = logging.getLogger(__name__)


class KeywordAgent:
    """
    关键词提取Agent。

    职责:
    - 从参考PDF中提取带权重的关键词
    - 根据重要性分配不同权重（高/中/低）
    - 使用LLM自动提取专业概念
    - 返回带权重的关键词字典
    - 缓存已提取的关键词，避免重复提取
    - 支持增量更新（只提取新PDF）
    - 智能去重相似关键词
    """

    def __init__(self, health_recorder: Optional[LLMHealthRecorder] = None):
        # 初始化低成本LLM客户端
        self.model_config = freeze_model_config(settings.CHEAP_LLM)
        self.client = build_llm_client(
            self.model_config.api_key, self.model_config.base_url,
            model_config=self.model_config,
        )

        # 缓存文件路径
        self.cache_file = settings.DATA_DIR / "keywords" / "keywords_cache.json"
        self._health_recorder = health_recorder

    def _record_llm_health(
        self, success: bool, error: Optional[BaseException] = None
    ) -> None:
        recorder = getattr(self, "_health_recorder", None)
        if recorder is not None:
            record_llm_health(
                recorder, "cheap", self.model_config.model_name, success, error,
                model_config=self.model_config, client=self.client,
            )

    def set_health_recorder(self, health_recorder: Optional[LLMHealthRecorder]) -> None:
        """Attach optional passive observability after agent construction."""
        self._health_recorder = health_recorder

    def _calculate_pdf_hash(self, pdf_path: Path) -> str:
        """
        计算PDF文件的MD5哈希值，用于检测文件是否变化。

        参数:
            pdf_path: PDF文件路径

        返回值:
            str: 文件的MD5哈希值
        """
        try:
            with open(pdf_path, "rb") as f:
                return hashlib.md5(f.read()).hexdigest()
        except Exception as e:
            logger.error(f"计算PDF哈希失败 {pdf_path}: {e}")
            return ""

    def _load_cache(self) -> Dict:
        """
        加载关键词缓存。

        返回值:
            dict: 缓存数据，格式：
            {
                "pdf_hashes": {"filename": "hash_value"},
                "pdf_extraction_fingerprints": {"filename": "contract_hash"},
                "pdf_keyword_tiers": {"filename": {"high_importance": ["term"], ...}},
                "pdf_keywords": {"filename": {"keyword": weight}},
                "keywords": {"keyword": weight}  # 兼容旧版本
            }
        """
        empty = {
            "pdf_hashes": {}, "pdf_extraction_fingerprints": {},
            "pdf_keyword_tiers": {}, "pdf_keywords": {}, "keywords": {},
        }
        if not self.cache_file.exists():
            return empty

        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("关键词缓存必须是 JSON 对象")
                for key in empty:
                    if not isinstance(data.get(key), dict):
                        data[key] = {}
                return data
        except Exception as e:
            logger.warning("加载缓存失败: %s，将重新提取", sanitize_task_error_summary(e))
            return empty

    def _save_cache(self, cache_data: Dict):
        """
        保存关键词缓存。

        参数:
            cache_data: 要保存的缓存数据
        """
        temporary_path = None
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.cache_file.parent,
                prefix=f".{self.cache_file.name}.", suffix=".tmp", delete=False,
            ) as f:
                temporary_path = Path(f.name)
                json.dump(cache_data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary_path, self.cache_file)
            logger.info(f"关键词缓存已保存到 {self.cache_file}")
            return True
        except Exception as e:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("无法清理关键词缓存临时文件")
            logger.error("保存关键词检查点失败: %s", sanitize_task_error_summary(e))
            return False

    def _calculate_similarity(self, str1: str, str2: str) -> float:
        """
        计算两个字符串的相似度（0-1之间）。

        参数:
            str1: 字符串1
            str2: 字符串2

        返回值:
            float: 相似度分数，1.0表示完全相同
        """
        # 转换为小写进行比较
        s1 = str1.lower().strip()
        s2 = str2.lower().strip()

        # 完全相同
        if s1 == s2:
            return 1.0

        # 使用SequenceMatcher计算相似度
        return SequenceMatcher(None, s1, s2).ratio()

    def _deduplicate_keywords(self, keywords_dict: Dict[str, float]) -> Dict[str, float]:
        """
        去除相似的关键词，保留权重更高的那个。

        参数:
            keywords_dict: 原始关键词字典 {关键词: 权重}

        返回值:
            Dict[str, float]: 去重后的关键词字典
        """
        if not keywords_dict:
            return {}

        threshold = settings.SIMILARITY_THRESHOLD
        keywords_list = list(keywords_dict.items())
        # Prefer higher weights, then a stable spelling order. Equal-weight
        # fuzzy matches must not depend on filesystem or hash-seed order.
        keywords_list.sort(key=lambda item: (-item[1], item[0].casefold(), item[0]))

        deduplicated = {}
        removed_count = 0

        for keyword, weight in keywords_list:
            # 检查是否与已保留的关键词相似
            is_duplicate = False
            for existing_keyword in deduplicated.keys():
                similarity = self._calculate_similarity(keyword, existing_keyword)
                if similarity >= threshold:
                    is_duplicate = True
                    logger.debug(
                        f"去重: '{keyword}' 与 '{existing_keyword}' 相似度 {similarity:.2f} >= {threshold}，已跳过"
                    )
                    removed_count += 1
                    break

            if not is_duplicate:
                deduplicated[keyword] = weight

        if removed_count > 0:
            logger.info(f"关键词去重: 移除了 {removed_count} 个相似关键词")

        return deduplicated

    def _extract_text_from_pdf(self, pdf_path) -> str:
        """
        从 PDF 的前两页提取文本。

        优化：仅提取前两页以减少文本处理量，
        通过快速提取摘要和引言页面的核心概念。

        参数:
            pdf_path: PDF文件的路径

        返回值:
            str: 提取的文本，失败时返回空串
        """
        try:
            with fitz.open(pdf_path) as doc:
                text = ""
                # 只提取前两页
                for i, page in enumerate(doc):
                    if i >= 2:
                        break
                    text += page.get_text()
                return text
        except Exception as e:
            logger.error(f"PDF无法读取 {pdf_path}: {e}")
            return ""

    @staticmethod
    def _reference_system_prompt() -> str:
        # This prefix is identical for every PDF in one extraction contract.
        return f"""你是一名研究助理。基于用户提供的学术论文摘录，提取真正核心的技术概念和术语。

研究背景:
{settings.RESEARCH_CONTEXT if settings.RESEARCH_CONTEXT else "通用学术研究"}

请按重要性分为三个层级提取关键词：
1. 高重要性关键词（最多{settings.REFERENCE_COUNT_HIGH}个）：核心技术、主要算法、关键问题
2. 中重要性关键词（最多{settings.REFERENCE_COUNT_MEDIUM}个）：相关技术、辅助方法、应用领域
3. 低重要性关键词（最多{settings.REFERENCE_COUNT_LOW}个）：周边概念、通用术语、背景知识

**重要原则**：
- 只提取真正核心和重要的关键词，不要为了凑数而提取不重要的内容
- 如果论文在某个层级没有足够核心的内容，宁可少提取或不提取
- 每个层级的关键词数量可以少于最大数量，甚至可以为空
- 关键词质量比数量更重要

要求：
- 关键词应为专业术语或短语
- 关键词应具体且有辨识度，能够代表论文的核心贡献
- 避免过于宽泛的词汇（如"机器学习"、"人工智能"、"优化"等）
- 优先使用英文术语
- 避免提取相似或重复的关键词
- 关键词之间应有明显区别
- 只提取与研究背景高度相关的核心概念

输出格式: 仅输出JSON对象，包含三个数组。如果某个层级没有足够核心的关键词，数组可以为空或包含较少元素。
示例:
{{
  "high_importance": ["quantum error correction", "topological qubits"],
  "medium_importance": ["decoherence"],
  "low_importance": []
}}
"""

    def _reference_extraction_fingerprint(self, system_prompt: str) -> str:
        contract = {
            "version": 2,
            "model": model_cache_identity(self.model_config, 0.3),
            "system_prompt": system_prompt,
            "pdf_pages": 2,
            "excerpt_characters": 2000,
        }
        return hashlib.sha256(
            json.dumps(contract, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _validate_keyword_tiers(data) -> Dict[str, List[str]]:
        """An explicitly empty tier is valid; missing or malformed output is not."""
        if not isinstance(data, dict):
            raise ValueError("参考关键词结果必须是 JSON 对象")
        result = {}
        for tier in ("high_importance", "medium_importance", "low_importance"):
            terms = data.get(tier)
            if not isinstance(terms, list) or any(
                not isinstance(term, str) or not term.strip() for term in terms
            ):
                raise ValueError("参考关键词结果必须包含三个有效的术语数组")
            result[tier] = [term.strip() for term in terms]
        return result

    @staticmethod
    def _weight_keyword_tiers(tiers: Dict[str, List[str]]) -> Dict[str, float]:
        """Weights are local policy and never require a model to repeat extraction."""
        weighted = {}
        for tier, count, weight in (
            ("high_importance", settings.REFERENCE_COUNT_HIGH, settings.REFERENCE_WEIGHT_HIGH),
            ("medium_importance", settings.REFERENCE_COUNT_MEDIUM, settings.REFERENCE_WEIGHT_MEDIUM),
            ("low_importance", settings.REFERENCE_COUNT_LOW, settings.REFERENCE_WEIGHT_LOW),
        ):
            for term in tiers[tier][:count]:
                weighted[term] = max(weighted.get(term, weight), weight)
        return dict(sorted(weighted.items(), key=lambda item: (-item[1], item[0].casefold(), item[0])))

    def _extract_pdf_keyword_tiers(
        self, filename: str, text: str, system_prompt: str
    ) -> Dict[str, List[str]]:
        prompt = "论文摘录:\n" + json.dumps(
            {"filename": filename, "excerpt": text}, ensure_ascii=False
        )
        model = self.model_config
        try:
            response = call_with_adaptive_parameters(
                lambda **kwargs: call_chat_completion(self.client, **kwargs),
                model_name=model.model_name,
                base_url=model.base_url,
                endpoint="chat_completions",
                parameter_mode=model.parameter_mode,
                temperature=0.3,
                reasoning_effort=model.reasoning_effort,
                extra={
                    "model": model.model_name,
                    "messages": [
                        {"role": "system", "content": system_prompt.strip()},
                        {"role": "user", "content": prompt},
                    ],
                    "response_format": {"type": "json_object"},
                },
                log=logger,
            )
            usage = getattr(response, "usage", None)
            if settings.TOKEN_TRACKING_ENABLED and usage:
                record_llm_token_usage(model.model_name, usage, len(system_prompt + prompt) // 4)
            content = response.choices[0].message.content
            if not isinstance(content, str) or not content.strip():
                raise ValueError("参考关键词模型未返回可用正文")
            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            elif "```" in content:
                content = content.split("```")[1].split("```")[0].strip()
            tiers = self._validate_keyword_tiers(json.loads(content))
        except Exception as exc:
            self._record_llm_health(False, exc)
            raise
        self._record_llm_health(True)
        return tiers

    def generate_weighted_keywords(self, *, force_enabled: Optional[bool] = None) -> Dict[str, float]:
        """Extract each PDF independently and checkpoint only completed work.

        Changed files and extraction contracts are retried; deleted files and
        stale results stop contributing. Importance tiers are retained so a
        weight or similarity-policy change can be applied without an LLM call.
        """
        self._prepared_reference_cache = None
        reference_enabled = (
            settings.ENABLE_REFERENCE_EXTRACTION
            if force_enabled is None
            else bool(force_enabled)
        )
        if not reference_enabled:
            logger.info("Reference关键词提取未启用，跳过。")
            return {}
        max_keywords = settings.MAX_REFERENCE_KEYWORDS
        if isinstance(max_keywords, bool) or not isinstance(max_keywords, int) or max_keywords < 1:
            raise ValueError("参考关键词数量上限必须是正整数")

        pdf_files = sorted(
            settings.REF_PDF_DIR.glob("*.pdf"), key=lambda path: (path.name.casefold(), path.name)
        )
        current_pdf_names = [pdf.name for pdf in pdf_files]
        current_hashes = {pdf.name: self._calculate_pdf_hash(pdf) for pdf in pdf_files}
        logger.info("发现 %s 个参考PDF，正在检查逐文件提取缓存...", len(pdf_files))
        cache = self._load_cache()
        previous_checkpoint = deepcopy(cache)
        cache["schema_version"] = 2
        cached_hashes = cache["pdf_hashes"]
        cached_fingerprints = cache["pdf_extraction_fingerprints"]
        cached_tiers = cache["pdf_keyword_tiers"]
        system_prompt = self._reference_system_prompt()
        fingerprint = self._reference_extraction_fingerprint(system_prompt)

        # Legacy weighted-only caches cannot prove which document/contract
        # produced a term. Invalidate those entries once instead of marking
        # never-extracted or failed documents as complete again.
        cached_names = set(cached_hashes) | set(cached_fingerprints) | set(cached_tiers)
        for filename in cached_names:
            valid = bool(current_hashes.get(filename)) and (
                cached_hashes.get(filename) == current_hashes[filename]
                and cached_fingerprints.get(filename) == fingerprint
            )
            if valid:
                try:
                    cached_tiers[filename] = self._validate_keyword_tiers(cached_tiers.get(filename))
                except ValueError:
                    valid = False
            if not valid:
                cached_hashes.pop(filename, None)
                cached_fingerprints.pop(filename, None)
                cached_tiers.pop(filename, None)

        def checkpoint(*, aggregate=False):
            nonlocal previous_checkpoint
            if aggregate:
                pdf_keywords = {}
                merged = {}
                for filename in current_pdf_names:
                    if filename not in cached_tiers:
                        continue
                    terms = self._weight_keyword_tiers(cached_tiers[filename])
                    pdf_keywords[filename] = terms
                    for term, weight in terms.items():
                        merged[term] = max(merged.get(term, weight), weight)
                cache["pdf_keywords"] = pdf_keywords
                deduplicated = self._deduplicate_keywords(merged)
                # This cap is a local aggregation policy. Keep all per-PDF
                # tiers so increasing it can reveal cached terms immediately.
                cache["keywords"] = dict(list(deduplicated.items())[:max_keywords])
            if cache != previous_checkpoint and self._save_cache(cache):
                previous_checkpoint = deepcopy(cache)

        # Persist removals and invalidation even if the next model call is
        # interrupted. Successful per-file checkpoints then accumulate safely.
        checkpoint(aggregate=True)
        pending = [pdf for pdf in pdf_files if pdf.name not in cached_hashes]
        logger.info("参考PDF缓存命中 %s/%s，待提取 %s 份", len(cached_hashes), len(pdf_files), len(pending))
        failures = 0
        for index, pdf in enumerate(pending, 1):
            stage = "PDF读取"
            logger.info("参考PDF提取 %s/%s: %s", index, len(pending), pdf.name)
            try:
                if not current_hashes[pdf.name]:
                    raise ValueError("无法读取 PDF 内容哈希")
                excerpt = self._extract_text_from_pdf(pdf)[:2000].strip()
                if not excerpt:
                    raise ValueError("PDF 前两页没有可提取的文本")
                stage = "关键词提取"
                tiers = self._extract_pdf_keyword_tiers(pdf.name, excerpt, system_prompt)
                cached_tiers[pdf.name] = tiers
                cached_hashes[pdf.name] = current_hashes[pdf.name]
                cached_fingerprints[pdf.name] = fingerprint
                cache["pdf_keywords"][pdf.name] = self._weight_keyword_tiers(tiers)
                # Persist the document immediately; expensive fuzzy merging
                # runs once after extraction (or at the start of a resumed run).
                checkpoint()
            except Exception as exc:
                failures += 1
                logger.warning(
                    "参考PDF%s失败 [%s]: %s；下次运行将重试",
                    stage, pdf.name, sanitize_task_error_summary(exc),
                )

        checkpoint(aggregate=True)
        if failures:
            logger.warning(
                "参考PDF关键词准备部分完成：%s/%s 份可用，%s 份待重试",
                len(cached_hashes), len(pdf_files), failures,
            )
        else:
            logger.info(
                "参考PDF关键词准备完成：%s 份，%s 个关键词（数量上限 %s）",
                len(pdf_files), len(cache["keywords"]), max_keywords,
            )
        # Daily research mirrors this same snapshot into SQLite immediately
        # after preparation. Do not issue a second failed LLM request merely
        # because the optional library mirror consumes the prepared result.
        self._prepared_reference_cache = deepcopy(cache)
        return cache["keywords"]

    def get_all_keywords(
        self,
        *,
        use_manual_source: bool = True,
        use_reference_source: Optional[bool] = None,
    ) -> Dict[str, float]:
        """
        获取所有关键词（主要关键词 + reference关键词）的合并字典。

        返回值:
            Dict[str, float]: 合并后的关键词-权重字典
        """
        # Source toggles are call-scoped. Do not mutate global settings while a
        # concurrent run or WebUI request may be reading them.
        all_keywords = (
            settings.get_merged_keywords() if use_manual_source else {}
        )

        # 关闭时连缓存读取/合并都不进行。这样旧的关键词缓存仍可在以后
        # 重新启用时复用，但不会影响当前这次研究的评分或排序。
        use_reference = (
            settings.ENABLE_REFERENCE_EXTRACTION
            if use_reference_source is None
            else bool(use_reference_source)
        )
        if use_reference:
            reference_keywords = self.generate_weighted_keywords(force_enabled=True)
        else:
            reference_keywords = {}
            logger.info("Reference 关键词来源已关闭。")

        # 合并（主要关键词优先，不会被覆盖）
        negative_keys = set()
        if settings.normalized_score_strategy() == "weighted_keyword_with_penalties_v1":
            negative_keys = {
                keyword.casefold() for keyword in settings.NEGATIVE_KEYWORDS
            }
        for kw, weight in reference_keywords.items():
            # A reference PDF can yield a configured penalty term.  Do not
            # score the same term as both positive and negative evidence.
            if kw.casefold() not in negative_keys and kw not in all_keywords:
                all_keywords[kw] = weight

        logger.info(f"关键词总数: {len(all_keywords)} 个")
        logger.info(f"总权重: {sum(all_keywords.values()):.2f}")

        return all_keywords

    def sync_keyword_library(self, store, *, include_reference: bool = True) -> Dict[str, Dict]:
        """Mirror direct and reference keyword inputs into the source-aware store.

        This is an explicit integration hook for the daily-run coordinator. It
        is separate from ``get_all_keywords`` so legacy scoring remains
        unchanged until a caller opts into source toggles and ranking policy.
        """
        result: Dict[str, Dict] = {}
        manual = settings.get_merged_keywords()
        manual_items = [{
                "item_key": "configured-keywords",
                "fingerprint": hashlib.sha256(
                    json.dumps(manual, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest(),
                "metadata": {"kind": "direct_configuration"},
                "terms": [
                    {"term": term, "term_type": "keyword", "weight": weight}
                    for term, weight in manual.items()
                ],
            }] if manual else []
        result["manual"] = self._replace_keyword_source_if_changed(
            store, "manual", "global", manual_items
        )

        if not include_reference:
            result["reference"] = {"source": "reference", "items": 0, "terms": 0, "skipped": True}
            return result

        cache = getattr(self, "_prepared_reference_cache", None)
        if cache is None:
            self.generate_weighted_keywords(force_enabled=True)
            cache = self._prepared_reference_cache
        self._prepared_reference_cache = None
        if cache is None:
            cache = self._load_cache()
        cached_pdf_keywords = cache.get("pdf_keywords", {})
        cached_hashes = cache.get("pdf_hashes", {})
        pdf_files = {path.name: path for path in settings.REF_PDF_DIR.glob("*.pdf")}
        reference_items = []
        for filename, path in sorted(pdf_files.items()):
            terms = cached_pdf_keywords.get(filename, {})
            if not isinstance(terms, dict):
                terms = {}
            observed_at = None
            try:
                observed_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            except OSError:
                pass
            pdf_fingerprint = str(cached_hashes.get(filename) or self._calculate_pdf_hash(path))
            term_rows = [
                {"term": term, "term_type": "keyword", "weight": weight}
                for term, weight in terms.items()
                if isinstance(term, str) and isinstance(weight, (int, float))
            ]
            fingerprint = hashlib.sha256(
                json.dumps(
                    {"pdf": pdf_fingerprint, "terms": term_rows},
                    ensure_ascii=False,
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            reference_items.append({
                "item_key": filename,
                "fingerprint": fingerprint,
                "observed_at": observed_at,
                "metadata": {"filename": filename},
                "terms": term_rows,
            })
        result["reference"] = self._replace_keyword_source_if_changed(
            store, "reference", "reference-pdfs", reference_items
        )
        return result

    @staticmethod
    def _replace_keyword_source_if_changed(store, source: str, scope_key: str, items: List[Dict]) -> Dict:
        """Avoid rewriting a whole source snapshot when its effective rows match."""
        existing = {
            item["item_key"]: item
            for item in store.get_keyword_library_snapshot(source, scope_key)
        }

        def normalized_terms(rows):
            result = {}
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                term = str(row.get("term") or "").strip()
                term_type = str(row.get("term_type") or "keyword")
                if not term:
                    continue
                key = (term.casefold(), term_type)
                result[key] = (
                    term,
                    float(row.get("weight", 1.0)),
                    row.get("metadata") if isinstance(row.get("metadata"), dict) else {},
                )
            return result

        unchanged = len(existing) == len(items)
        if unchanged:
            for item in items:
                previous = existing.get(item["item_key"])
                if previous is None or any(
                    previous.get(field) != item.get(field)
                    for field in ("fingerprint", "observed_at", "metadata")
                ) or normalized_terms(previous.get("terms")) != normalized_terms(item.get("terms")):
                    unchanged = False
                    break
        if unchanged:
            term_count = sum(len(item.get("terms") or []) for item in items)
            return {
                "source": source,
                "scope_key": scope_key,
                "items": len(items),
                "terms": term_count,
                "updated": False,
            }
        return {
            **store.replace_keyword_library_snapshot(source, scope_key, items),
            "updated": True,
        }
