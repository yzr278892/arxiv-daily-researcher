"""
各模块渲染器实现

包含基本报告和深度分析报告的所有模块渲染器。
"""

from typing import List, Dict, Any, Optional
from config import settings
from utils.text_language import has_chinese_text
from scoring_policy import qualification_threshold_for, ranking_score_for, uses_core_relevance_v2
from utils.deep_analysis_contract import (
    FULL_TEXT_TLDR_FIELD,
    analysis_source_label,
    is_pdf_grounded_analysis,
)
from utils.safe_markdown import markdown_link, markdown_math_text, markdown_text
from utils.safe_url import safe_http_url

from .base_module import BaseModuleRenderer, FormatHelper
from .trend_renderer import TrendRenderer


class MetadataRenderer(BaseModuleRenderer):
    """论文元数据渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        """
        渲染论文元数据。

        参数:
            data: 论文数据，包含 paper_metadata 或直接字段
            config: 模块配置

        返回:
            List[str]: 渲染后的Markdown行列表
        """
        if not self.is_enabled(config):
            return []

        lines = []
        paper_meta = data.get('paper_metadata')
        fields_config = config.get('fields', {})
        fmt = self.get_format(config)

        # 提取各字段值（使用有序字典保持顺序）
        field_values = {}

        # 标题
        if fields_config.get('title', {}).get('enabled', True):
            title = paper_meta.title if paper_meta else data.get('title', 'Unknown')
            field_values['title'] = title

            # 标题特殊处理：可以作为标题显示
            if fields_config.get('title', {}).get('as_heading', False):
                level = fields_config.get('title', {}).get('heading_level', 3)
                lines.extend(self.format_helper.format_as_heading(title, level))

        # 作者
        if fields_config.get('authors', {}).get('enabled', True):
            authors = paper_meta.get_authors_string() if paper_meta else data.get('authors', 'Unknown')
            field_values['authors'] = authors

        # 期刊/来源
        if fields_config.get('journal', {}).get('enabled', True):
            journal = data.get('source', '')
            if paper_meta and hasattr(paper_meta, 'source'):
                journal = paper_meta.source
            field_values['journal'] = journal

        # 发布日期
        if fields_config.get('published_date', {}).get('enabled', True):
            if paper_meta and paper_meta.published_date:
                published = paper_meta.published_date.strftime('%Y-%m-%d')
            else:
                published = data.get('published', 'N/A')
            field_values['published_date'] = published

        # 版本（arXiv v1/v2…）：标题旁不再标注，版本只在此字段展示
        if fields_config.get('version', {}).get('enabled', True):
            version = getattr(paper_meta, 'version', None) if paper_meta else None
            if version is None:
                version = data.get('version')
            if version is not None:
                field_values['version'] = f"v{version}"

        # 判断数据源类型
        source = data.get('source', '')
        if paper_meta and hasattr(paper_meta, 'source'):
            source = paper_meta.source
        is_arxiv_source = (source == 'arxiv')

        # 链接处理逻辑：
        # - arxiv来源：显示 "arXiv链接"
        # - 期刊来源：必须显示DOI，如果有arxiv链接则额外显示在DOI上方
        if fields_config.get('url', {}).get('enabled', True):
            if is_arxiv_source:
                # ArXiv 来源：直接显示 arXiv 链接
                if paper_meta and paper_meta.url:
                    url = safe_http_url(paper_meta.url, prefer_https=True)
                    field_values['arxiv_url'] = markdown_link(url, url)
                else:
                    url = safe_http_url(data.get('url', '#'), prefer_https=True)
                    field_values['arxiv_url'] = markdown_link(url, url)
            else:
                # 期刊来源：如果有arXiv链接，显示在DOI上方
                if paper_meta and paper_meta.arxiv_url:
                    url = safe_http_url(paper_meta.arxiv_url, prefer_https=True)
                    field_values['arxiv_url'] = markdown_link(url, url)

                # 期刊来源：必须显示DOI
                doi = paper_meta.doi if paper_meta and hasattr(paper_meta, 'doi') else data.get('doi', '')
                if doi:
                    # 清理 DOI 格式
                    clean_doi = doi.replace('https://doi.org/', '').replace('DOI:', '').strip()
                    doi_url = f"https://doi.org/{clean_doi}"
                    field_values['doi_link'] = markdown_link(clean_doi, doi_url)

        field_values = {key: value for key, value in field_values.items() if value}

        # 根据格式输出
        if fmt == "table":
            rows = []
            headers = ["字段", "值"]
            for field_id, value in field_values.items():
                if field_id == 'title' and fields_config.get('title', {}).get('as_heading', False):
                    continue  # 标题已经单独处理
                # 确定标签
                if field_id == 'arxiv_url':
                    label = "arXiv链接"
                elif field_id == 'doi_link':
                    label = "DOI"
                elif field_id == 'version':
                    label = "Version"
                else:
                    label = fields_config.get(field_id, {}).get('label', field_id)
                rows.append((label, value))
            if rows:
                lines.extend(self.format_helper.format_as_table(rows, headers))
        elif fmt == "list":
            for field_id, value in field_values.items():
                if field_id == 'title' and fields_config.get('title', {}).get('as_heading', False):
                    continue
                # 确定标签
                if field_id == 'arxiv_url':
                    label = "arXiv链接"
                elif field_id == 'doi_link':
                    label = "DOI"
                elif field_id == 'version':
                    label = "Version"
                else:
                    label = fields_config.get(field_id, {}).get('label', field_id)
                lines.append(
                    f"**{markdown_text(label, multiline=False)}**: "
                    f"{markdown_text(value, multiline=False)}"
                )
            lines.append("")
        else:  # inline
            parts = []
            for field_id, value in field_values.items():
                if field_id == 'title' and fields_config.get('title', {}).get('as_heading', False):
                    continue
                if field_id == 'arxiv_url':
                    label = "arXiv链接"
                elif field_id == 'doi_link':
                    label = "DOI"
                elif field_id == 'version':
                    label = "Version"
                else:
                    label = fields_config.get(field_id, {}).get('label', field_id)
                parts.append(
                    f"{markdown_text(label, multiline=False)}: "
                    f"{markdown_text(value, multiline=False)}"
                )
            lines.append(" | ".join(parts))
            lines.append("")

        return lines


class AbstractOriginalRenderer(BaseModuleRenderer):
    """原文摘要渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        paper_meta = data.get('paper_metadata')
        abstract = paper_meta.abstract if paper_meta else data.get('abstract', '')

        if not abstract:
            return []

        label = self.get_label(config)
        lines = []

        # 添加标签（如果不是admonition格式且不是collapsible）
        if label and self.get_format(config) not in ["admonition"] and not self.should_collapsible(config):
            lines.append(f"**{markdown_text(label, multiline=False)}**:")
            lines.append("")

        # 应用格式
        content_lines = self.apply_format(abstract, config)
        lines.extend(content_lines)

        return lines


class AbstractCnRenderer(BaseModuleRenderer):
    """摘要中文翻译渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        abstract_cn = data.get('abstract_cn', '')

        if not abstract_cn:
            return []

        label = self.get_label(config)
        lines = []

        # 添加标签（如果不是admonition格式且不是collapsible）
        if label and self.get_format(config) not in ["admonition"] and not self.should_collapsible(config):
            lines.append(f"**{markdown_text(label, multiline=False)}**:")
            lines.append("")

        content_lines = self.apply_format(markdown_math_text(abstract_cn), config)
        lines.extend(content_lines)

        return lines


class TldrSemanticScholarRenderer(BaseModuleRenderer):
    """Semantic Scholar TLDR渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        # 从paper_metadata获取semantic_scholar_tldr
        paper_meta = data.get('paper_metadata')
        tldr = None

        if paper_meta and hasattr(paper_meta, 'semantic_scholar_tldr'):
            tldr = paper_meta.semantic_scholar_tldr
        if not tldr:
            tldr = data.get('semantic_scholar_tldr')

        if not tldr:
            return []
        tldr = str(tldr).strip()

        score_resp = data.get('score_response')
        translated = (
            getattr(score_resp, 'semantic_scholar_tldr_cn', None)
            if settings.TRANSLATE_SEMANTIC_SCHOLAR_TLDR
            and getattr(score_resp, 'semantic_scholar_tldr_source', None) == tldr
            else None
        )
        if not translated and not has_chinese_text(tldr) and settings.TRANSLATE_SEMANTIC_SCHOLAR_TLDR:
            return [
                "<details><summary>Semantic Scholar TL;DR（原文）</summary>",
                "",
                markdown_text(tldr),
                "",
                "</details>",
                "",
            ]
        label = self.get_label(config)
        if translated:
            label += "（译文）"
        elif not has_chinese_text(tldr):
            label += "（原文）"
        lines = []
        display_text = translated or tldr

        if self.get_format(config) == "inline":
            lines.append(f"**{markdown_text(label, multiline=False)}**: {markdown_text(display_text)}")
            lines.append("")
        else:
            modified_config = dict(config, label=label)
            content_lines = self.apply_format(display_text, modified_config)
            lines.extend(content_lines)

        if translated:
            lines.extend([
                "<details><summary>Semantic Scholar 原文</summary>",
                "",
                markdown_text(tldr),
                "",
                "</details>",
                "",
            ])

        return lines


class TldrAiRenderer(BaseModuleRenderer):
    """AI生成TLDR渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        # 从score_response获取tldr
        score_resp = data.get('score_response')
        tldr = None

        if score_resp and hasattr(score_resp, 'tldr'):
            tldr = score_resp.tldr
        elif 'tldr' in data:
            tldr = data.get('tldr')

        if not tldr:
            return []

        # 获取模型名称作为标签
        from config import settings
        model_name = settings.CHEAP_LLM.model_name
        label = f"{model_name} TL;DR"

        lines = []

        if self.get_format(config) == "inline":
            lines.append(f"**{markdown_text(label, multiline=False)}**: {markdown_text(tldr)}")
            lines.append("")
        else:
            # 使用动态标签替换config中的label
            modified_config = config.copy()
            modified_config['label'] = label
            content_lines = self.apply_format(tldr, modified_config)
            lines.extend(content_lines)

        return lines


class ScoringRenderer(BaseModuleRenderer):
    """评分结果渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        score_resp = data.get('score_response')
        if not score_resp:
            return []

        keywords_dict = data.get('keywords_dict', {})
        label = self.get_label(config)
        fmt = self.get_format(config)
        show_details = config.get('show_details', True)
        show_reasoning = config.get('show_reasoning', True)

        lines = []
        max_score_label = f"{float(settings.MAX_SCORE_PER_KEYWORD):g}"
        status_icon = "✅" if score_resp.is_qualified else "❌"

        # V2 makes the content qualification and post-qualification ranking
        # independently visible.  Legacy history deliberately retains its
        # original one-line total through the fallback branch.
        if uses_core_relevance_v2(score_resp):
            relevance = getattr(score_resp, "relevance_score", 0.0)
            threshold = qualification_threshold_for(score_resp)
            lines.append(
                f"**核心相关度**: {float(relevance):.1f} / {threshold:.1f} {status_icon}"
            )
            lines.append(f"**排序分**: {ranking_score_for(score_resp):.1f}")
            core_scores = getattr(score_resp, "core_keyword_scores", {})
            core_minimum = getattr(score_resp, "core_keyword_min_score", None)
            if core_scores:
                strong_match = max(core_scores.values())
                if isinstance(core_minimum, (int, float)):
                    lines.append(
                        f"**核心词强匹配**: {strong_match:.1f} / {float(core_minimum):.1f}"
                    )
            qualification_reason = getattr(score_resp, "qualification_reason", "")
            if qualification_reason:
                lines.append(f"**资格依据**: {markdown_text(qualification_reason)}")
        else:
            lines.append(
                f"**评分**: {score_resp.total_score:.1f} / {score_resp.passing_score:.1f} {status_icon}"
            )
        zotero_adjustment = getattr(score_resp, "zotero_ranking_adjustment", 0.0) or 0.0
        if zotero_adjustment:
            lines.append(
                f"**Zotero 排序调整**: {zotero_adjustment:+.1f}；"
                f"**排序分**: {ranking_score_for(score_resp):.1f}"
            )
        lines.append("")

        if show_details:
            detail_lines = []

            if fmt == "table":
                # 表格格式
                rows = []
                for kw, score in score_resp.keyword_scores.items():
                    weight = keywords_dict.get(kw, 0)
                    weighted = score * weight
                    rows.append(
                        (kw, f"{weight:.1f}", f"{score:.1f}/{max_score_label}", f"{weighted:.1f}")
                    )
                for kw, score in getattr(score_resp, "negative_keyword_scores", {}).items():
                    weight = getattr(score_resp, "negative_keyword_weights", {}).get(kw, 0)
                    rows.append(
                        (f"不关注：{kw}", f"-{weight:.2f}", f"{score:.1f}/{max_score_label}", f"-{score * weight:.1f}")
                    )

                preference_bonus = getattr(score_resp, "author_preference_bonus", score_resp.author_bonus)
                if preference_bonus > 0:
                    experts = ", ".join(score_resp.expert_authors_found)
                    author_label = "作者排序偏好" if uses_core_relevance_v2(score_resp) else "作者加分"
                    rows.append((author_label, "-", f"+{preference_bonus:.1f}", f"专家: {experts}"))

                if rows:
                    detail_lines.extend(self.format_helper.format_as_table(
                        rows,
                        ["关键词", "权重", "相关度", "得分"]
                    ))
            else:
                # 列表格式
                for kw, score in score_resp.keyword_scores.items():
                    weight = keywords_dict.get(kw, 0)
                    weighted = score * weight
                    detail_lines.append(
                        f"- **{markdown_text(kw, multiline=False)}** "
                        f"(权重{weight:.1f}): {score:.1f}/{max_score_label} → {weighted:.1f}"
                    )
                for kw, score in getattr(score_resp, "negative_keyword_scores", {}).items():
                    weight = getattr(score_resp, "negative_keyword_weights", {}).get(kw, 0)
                    detail_lines.append(
                        f"- **不关注：{markdown_text(kw, multiline=False)}** "
                        f"(扣分权重{weight:.2f}): {score:.1f}/{max_score_label} → -{score * weight:.1f}"
                    )

                preference_bonus = getattr(score_resp, "author_preference_bonus", score_resp.author_bonus)
                if preference_bonus > 0:
                    experts = ", ".join(
                        markdown_text(expert, multiline=False)
                        for expert in score_resp.expert_authors_found
                    )
                    author_label = "作者排序偏好" if uses_core_relevance_v2(score_resp) else "作者加分"
                    detail_lines.append(
                        f"- **{author_label}**: +{preference_bonus:.1f}（专家: {experts}）"
                    )

                detail_lines.append("")

            if show_reasoning and score_resp.reasoning:
                detail_lines.append(f"**评分理由**: {markdown_text(score_resp.reasoning)}")
                detail_lines.append("")

            # 应用折叠
            if self.should_collapsible(config):
                default_open = self.get_collapsible_default_open(config)
                lines.extend(self.format_helper.wrap_collapsible(detail_lines, label, default_open))
            else:
                lines.extend(detail_lines)

        return lines


class ExtractedKeywordsRenderer(BaseModuleRenderer):
    """提取的关键词渲染器"""

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        if not self.is_enabled(config):
            return []

        score_resp = data.get('score_response')
        keywords = []

        if score_resp and hasattr(score_resp, 'extracted_keywords'):
            keywords = score_resp.extracted_keywords
        elif 'extracted_keywords' in data:
            keywords = data.get('extracted_keywords', [])

        if not keywords:
            return []

        label = self.get_label(config)
        fmt = self.get_format(config)
        lines = []

        if fmt == "inline":
            lines.append(
                f"**{markdown_text(label, multiline=False)}**: "
                f"{', '.join(markdown_text(keyword, multiline=False) for keyword in keywords)}"
            )
            lines.append("")
        else:
            lines.append(f"**{markdown_text(label, multiline=False)}**:")
            content_lines = self.apply_format(keywords, config)
            lines.extend(content_lines)

        return lines


class DeepAnalysisRenderer(BaseModuleRenderer):
    """
    深度分析渲染器

    根据deep_analysis_template.json中的模块配置渲染深度分析内容。
    """

    def __init__(self, format_helper: FormatHelper, deep_template: Dict[str, Any]):
        """
        初始化深度分析渲染器。

        参数:
            format_helper: 格式化工具
            deep_template: 深度分析模板配置
        """
        super().__init__(format_helper)
        self.deep_template = deep_template

    def render(self, data: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
        """
        渲染深度分析内容。

        参数:
            data: 包含 analysis 字段的数据
            config: 渲染配置（可选覆盖模板配置）

        返回:
            List[str]: 渲染后的Markdown行列表
        """
        analysis = data.get('analysis', {})
        if not analysis:
            return []

        # 获取模块配置并按order排序
        modules = self.deep_template.get('modules', [])
        enabled_modules = sorted(
            [m for m in modules if m.get('enabled', True)],
            key=lambda x: x.get('order', 999)
        )

        module_lines = []
        for module in enabled_modules:
            module_id = module.get('id')
            module_lines.extend(self._render_module(module_id, analysis, module))

        # A PDF fallback may deliberately suppress a full-text TL;DR. Avoid
        # emitting an empty "deep analysis" heading when no other module has
        # content to render.
        if not module_lines:
            return []

        section_title = self.deep_template.get('layout', {}).get('section_title', '深度分析')
        source_label = analysis_source_label(analysis)
        if source_label:
            section_title = f"{section_title}（{source_label}）"
        lines = [f"**{markdown_text(section_title, multiline=False)}**:", ""]
        lines.extend(module_lines)

        return lines

    def _render_module(
        self,
        module_id: str,
        analysis: Dict[str, Any],
        config: Dict[str, Any]
    ) -> List[str]:
        """
        渲染单个深度分析模块。

        参数:
            module_id: 模块ID
            analysis: 分析数据
            config: 模块配置

        返回:
            List[str]: 渲染后的行列表
        """
        if module_id == FULL_TEXT_TLDR_FIELD and not is_pdf_grounded_analysis(analysis):
            # ``full_text_tldr`` is a provenance-sensitive field. A model may
            # still emit it despite an abstract fallback, but it must never be
            # presented as a conclusion based on the full paper.
            return []

        content = analysis.get(module_id)
        if not content:
            return []

        label = config.get('label', config.get('name', module_id))
        fmt = config.get('format', 'plain')
        is_collapsible = config.get('collapsible', False)
        lines = []

        # 根据格式渲染（如果是collapsible，内容不加标签，避免重复）
        if fmt == "heading":
            level = config.get('heading_level', 4)
            lines.extend(self.format_helper.format_as_heading(str(content), level))
        elif fmt == "quote":
            if isinstance(content, str):
                if not is_collapsible:
                    lines.append(f"**{markdown_text(label, multiline=False)}**:")
                    lines.append("")
                lines.extend(self.format_helper.format_as_quote(content))
            else:
                if is_collapsible:
                    lines.append(markdown_text(content))
                else:
                    lines.append(
                        f"**{markdown_text(label, multiline=False)}**: {markdown_text(content)}"
                    )
                lines.append("")
        elif fmt == "admonition":
            # 如果是collapsible，不传label给admonition
            admonition_type = config.get('admonition_type', 'note')
            admonition_label = "" if is_collapsible else label
            if isinstance(content, str):
                lines.extend(self.format_helper.format_as_admonition(content, admonition_label, admonition_type))
            elif isinstance(content, list):
                lines.extend(
                    self.format_helper.format_as_admonition(
                        "\n".join(str(item) for item in content),
                        admonition_label,
                        admonition_type,
                    )
                )
        elif fmt == "list":
            if isinstance(content, list):
                if not is_collapsible:
                    lines.append(f"**{markdown_text(label, multiline=False)}**:")
                list_style = config.get('list_style', 'bullet')
                lines.extend(self.format_helper.format_as_list(content, list_style))
            else:
                if is_collapsible:
                    lines.append(markdown_text(content))
                else:
                    lines.append(
                        f"**{markdown_text(label, multiline=False)}**: {markdown_text(content)}"
                    )
                lines.append("")
        elif fmt == "inline":
            if isinstance(content, list):
                if is_collapsible:
                    lines.append(', '.join(markdown_text(c, multiline=False) for c in content))
                else:
                    lines.append(
                        f"**{markdown_text(label, multiline=False)}**: "
                        f"{', '.join(markdown_text(c, multiline=False) for c in content)}"
                    )
            else:
                if is_collapsible:
                    lines.append(markdown_text(content))
                else:
                    lines.append(
                        f"**{markdown_text(label, multiline=False)}**: {markdown_text(content)}"
                    )
            lines.append("")
        elif fmt == "qa":
            # 问答格式（用于custom_questions）
            if isinstance(content, dict):
                if not is_collapsible:
                    lines.append(f"**{markdown_text(label, multiline=False)}**:")
                for q, a in content.items():
                    lines.append(
                        f"- **{markdown_text(q, multiline=False)}**: {markdown_text(a)}"
                    )
                lines.append("")
        else:  # plain
            lines.append(
                f"**{markdown_text(label, multiline=False)}**: {markdown_text(content)}"
            )
            lines.append("")

        # 应用折叠
        if config.get('collapsible', False):
            default_open = config.get('collapsible_default_open', False)
            lines = self.format_helper.wrap_collapsible(lines, label, default_open)

        return lines


class ModuleRendererFactory:
    """
    模块渲染器工厂

    根据模块ID创建对应的渲染器实例。
    """

    def __init__(self, format_helper: FormatHelper, deep_template: Optional[Dict[str, Any]] = None):
        """
        初始化工厂。

        参数:
            format_helper: 格式化工具
            deep_template: 深度分析模板（可选）
        """
        self.format_helper = format_helper
        self.deep_template = deep_template or {}

        # 注册基本报告渲染器
        self._renderers = {
            "metadata": MetadataRenderer(format_helper),
            "abstract_original": AbstractOriginalRenderer(format_helper),
            "abstract_cn": AbstractCnRenderer(format_helper),
            "tldr_semantic_scholar": TldrSemanticScholarRenderer(format_helper),
            "tldr_ai": TldrAiRenderer(format_helper),
            "scoring": ScoringRenderer(format_helper),
            "extracted_keywords": ExtractedKeywordsRenderer(format_helper),
            "deep_analysis": DeepAnalysisRenderer(format_helper, self.deep_template),
            "keyword_trends": TrendRenderer(format_helper),
        }

    def get_renderer(self, module_id: str) -> Optional[BaseModuleRenderer]:
        """
        获取模块渲染器。

        参数:
            module_id: 模块ID

        返回:
            BaseModuleRenderer: 渲染器实例，不存在则返回None
        """
        return self._renderers.get(module_id)

    def render_modules(
        self,
        data: Dict[str, Any],
        modules: List[Dict[str, Any]]
    ) -> List[str]:
        """
        按配置渲染所有模块。

        参数:
            data: 论文数据
            modules: 模块配置列表

        返回:
            List[str]: 渲染后的所有行
        """
        lines = []

        # 按order排序已启用的模块
        enabled_modules = sorted(
            [m for m in modules if m.get('enabled', True)],
            key=lambda x: x.get('order', 999)
        )

        for module in enabled_modules:
            module_id = module.get('id')
            renderer = self.get_renderer(module_id)
            if renderer:
                module_lines = renderer.render(data, module)
                lines.extend(module_lines)

        return lines
