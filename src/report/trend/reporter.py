"""
研究趋势报告生成器

生成 Markdown + HTML 格式的研究趋势报告。
与每日报告不同：
- 无评分系统
- 按时间排序展示论文
- 包含 LLM 趋势分析板块（可配置位置：开头或末尾）
- 报告存储于 trend_research/{markdown|html}/{keyword_slug}/{date_range}_{request}_{run}.{ext}
"""

import html
import hashlib
import json
import logging
import os
import re
import tempfile
import unicodedata
from datetime import datetime, date
from pathlib import Path
from typing import List, Dict, Any, Optional
from uuid import uuid4

from config import settings
from utils.safe_markdown import markdown_link, markdown_table_cell, markdown_text
from utils.safe_url import safe_http_url
from utils.trend_request import validate_trend_dates, validate_trend_keywords
from utils.llm_model_identity import model_cache_identity

logger = logging.getLogger(__name__)


def _keyword_slug(keywords: List[str]) -> str:
    """Keep a bounded readable prefix and a hash of the complete keywords."""
    normalized = validate_trend_keywords(keywords)
    digest = hashlib.sha256(
        json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    text = unicodedata.normalize("NFKC", "_".join(normalized)).casefold()
    text = re.sub(r"[^\w-]+", "-", text, flags=re.UNICODE).strip("-_")
    # Bound filesystem component bytes, rather than Python characters: a
    # valid Chinese keyword can otherwise exceed NAME_MAX well below 500 chars.
    prefix = text.encode("utf-8")[:80].decode("utf-8", errors="ignore").rstrip("-_")
    return f"{prefix or 'research'}-{digest}"


def _report_path(root: Path, *parts: str) -> Path:
    """Reject an existing directory or filename symlink escaping the root."""
    path = root.joinpath(*parts)
    try:
        path.resolve().relative_to(root.resolve())
    except (ValueError, OSError, RuntimeError) as exc:
        raise ValueError("趋势报告路径必须位于配置的报告目录内") from exc
    return path


class TrendReporter:
    """
    研究趋势报告生成器。

    职责:
    - 按时间顺序渲染每篇论文（无评分）
    - 在配置位置插入趋势分析板块
    - 输出 Markdown + HTML
    - 保存到 keyword/date_range 子目录
    """

    def __init__(self):
        self.css = settings.load_report_css("html_report.css")

    @staticmethod
    def _write_text_atomic(filepath: Path, content: str) -> None:
        """Expose a complete artifact only after its temporary file is durable."""
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=filepath.parent,
                prefix=f".{filepath.name}.", suffix=".tmp", delete=False,
            ) as handle:
                temporary_path = Path(handle.name)
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, filepath)
        except Exception:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("无法清理趋势报告临时文件: %s", temporary_path)
            raise

    def render(
        self,
        papers: list,
        tldrs: Dict[str, str],
        trend_analysis: Dict[str, str],
        keywords: List[str],
        date_from: date,
        date_to: date,
        sort_order: str = "ascending",
        token_usage: Optional[Dict[str, Any]] = None,
        issues: Optional[List[str]] = None,
        *,
        categories: Optional[List[str]] = None,
        max_results: Optional[int] = None,
    ) -> Dict[str, Path]:
        """
        生成报告文件。

        参数:
            papers: PaperMetadata 列表（已排序）
            tldrs: {paper_id: tldr} 字典
            trend_analysis: {skill_name: 分析结果 Markdown}
            keywords: 搜索关键词
            date_from: 搜索起始日期
            date_to: 搜索截至日期
            sort_order: 排序方向
            categories: 实际检索的 arXiv 分类
            max_results: 实际检索的论文数量上限

        返回:
            Dict[str, Path]: 报告文件路径 {"markdown": path, "html": path, "metadata": path}
        """
        keywords = validate_trend_keywords(keywords)
        validate_trend_dates(date_from, date_to)
        # 创建报告目录（markdown 和 html 分开存放）
        slug = _keyword_slug(keywords)
        date_range_str = f"{date_from}_{date_to}"
        generated_at = datetime.now()
        run_id = uuid4().hex
        request = {
            "keywords": keywords,
            "date_from": str(date_from),
            "date_to": str(date_to),
            "categories": list(categories or []),
            "sort_order": sort_order,
            "max_results": max_results if max_results is not None else settings.RESEARCH_MAX_RESULTS,
            "generate_tldr": settings.RESEARCH_GENERATE_TLDR,
            "analysis_skills": ["comprehensive_analysis"],
            # A custom prompt can contain private research notes. Keep its
            # identity, never its text, in the portable report metadata.
            "analysis_prompt_fingerprint": hashlib.sha256(
                (getattr(settings, "RESEARCH_ANALYSIS_PROMPT", "") or "").strip().encode("utf-8")
            ).hexdigest(),
            "output_formats": list(settings.RESEARCH_OUTPUT_FORMATS),
            "report_position": settings.RESEARCH_REPORT_POSITION,
            "model_identity": {
                "cheap": model_cache_identity(settings.CHEAP_LLM, settings.CHEAP_LLM.temperature),
                "smart": model_cache_identity(settings.SMART_LLM, settings.SMART_LLM.temperature),
            },
        }
        request_fingerprint = hashlib.sha256(
            json.dumps(request, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        stem = (
            f"{date_range_str}_{request_fingerprint[:16]}_{run_id}_"
            f"{generated_at:%Y-%m-%d_%H-%M-%S_%f}"
        )
        root = Path(settings.RESEARCH_REPORTS_DIR)
        md_dir = _report_path(root, "markdown", slug)
        html_dir = _report_path(root, "html", slug)
        md_dir.mkdir(parents=True, exist_ok=True)
        html_dir.mkdir(parents=True, exist_ok=True)

        report_paths = {}

        # 生成 Markdown 报告
        if "markdown" in settings.RESEARCH_OUTPUT_FORMATS:
            md_path = _report_path(root, "markdown", slug, f"{stem}.md")
            self._generate_markdown(
                md_path,
                papers,
                tldrs,
                trend_analysis,
                keywords,
                date_from,
                date_to,
                sort_order,
                token_usage,
                issues,
            )
            report_paths["markdown"] = md_path
            logger.info(f"Markdown 报告已生成: {md_path}")

        # 生成 HTML 报告
        if "html" in settings.RESEARCH_OUTPUT_FORMATS:
            html_path = _report_path(root, "html", slug, f"{stem}.html")
            self._generate_html(
                html_path,
                papers,
                tldrs,
                trend_analysis,
                keywords,
                date_from,
                date_to,
                sort_order,
                token_usage,
                issues,
            )
            report_paths["html"] = html_path
            logger.info(f"HTML 报告已生成: {html_path}")

        # 生成元数据快照（存放在 markdown 目录旁）
        meta_path = _report_path(root, "markdown", slug, f"{stem}_metadata.json")
        self._save_metadata(
            meta_path,
            request,
            len(papers),
            generated_at=generated_at,
            run_id=run_id,
            request_fingerprint=request_fingerprint,
        )
        report_paths["metadata"] = meta_path

        return report_paths

    # ==================== Markdown 报告 ====================

    def _generate_markdown(
        self,
        filepath: Path,
        papers: list,
        tldrs: Dict[str, str],
        trend_analysis: Dict[str, str],
        keywords: List[str],
        date_from: date,
        date_to: date,
        sort_order: str,
        token_usage: Optional[Dict[str, Any]] = None,
        issues: Optional[List[str]] = None,
    ):
        """生成 Markdown 格式报告"""
        lines = []
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        keywords_str = ", ".join(markdown_text(keyword, multiline=False) for keyword in keywords)
        date_range = f"{date_from} ~ {date_to}"

        # 标题
        lines.append(f"# 研究趋势报告 — {keywords_str}")
        lines.append("")
        lines.append(f"> 生成时间: {timestamp}")
        lines.append(f"> 搜索关键词: {keywords_str}")
        lines.append(f"> 时间范围: {date_range}")
        lines.append(f"> 论文数量: {len(papers)} 篇")
        lines.append(f"> 排序方式: {'旧→新' if sort_order == 'ascending' else '新→旧'}")
        if issues:
            lines.append("> 状态：未完成。以下内容仅包含已取得的结果，请处理问题后按相同参数重新运行。")
            for issue in issues:
                lines.append(f"> - {markdown_text(issue, multiline=False)}")
        lines.append("")
        lines.append("---")
        lines.append("")

        # 趋势分析（如果放在开头）
        if settings.RESEARCH_REPORT_POSITION == "beginning" and trend_analysis:
            lines.extend(
                self._render_trend_analysis_md(trend_analysis, keywords, date_range, len(papers))
            )

        # 论文列表
        lines.append(f"## 论文列表 ({len(papers)} 篇)")
        lines.append("")

        for idx, paper in enumerate(papers, 1):
            lines.extend(self._render_paper_md(paper, idx, tldrs))

        # 趋势分析（如果放在末尾，默认）
        if settings.RESEARCH_REPORT_POSITION != "beginning" and trend_analysis:
            lines.extend(
                self._render_trend_analysis_md(trend_analysis, keywords, date_range, len(papers))
            )

        # Token 消耗统计（如果启用）
        if settings.TOKEN_TRACKING_ENABLED and token_usage and token_usage.get("has_data"):
            total = token_usage.get("total", 0)
            tp = token_usage.get("total_prompt", 0)
            tcp = token_usage.get("total_cached_prompt", 0)
            tc = token_usage.get("total_completion", 0)
            lines.append("## Token 消耗统计")
            lines.append("")
            lines.append(
                f"- **总计**: {total:,} tokens（普通输入 {tp:,} / "
                f"缓存输入 {tcp:,} / 输出 {tc:,}）"
            )
            by_model = token_usage.get("by_model", {})
            if len(by_model) > 1:
                lines.append("")
                lines.append("| 模型 | 普通输入 | 缓存输入 | 输出 | 合计 |")
                lines.append("|------|----------|----------|------|------|")
                for model, usage in by_model.items():
                    lines.append(
                        f"| {markdown_table_cell(model)} | {usage['prompt']:,} | "
                        f"{usage.get('cached_prompt', 0):,} | "
                        f"{usage['completion']:,} | {usage['total']:,} |"
                    )
            lines.append("")

        # 页脚
        lines.append("---")
        lines.append(f"*本报告由 ArXiv Daily Researcher 研究趋势模式生成 | {timestamp}*")
        lines.append("")

        self._write_text_atomic(filepath, "\n".join(lines))

    def _render_paper_md(self, paper, idx: int, tldrs: Dict[str, str]) -> List[str]:
        """渲染单篇论文 Markdown"""
        lines = []
        pub_date = paper.published_date.strftime("%Y-%m-%d") if paper.published_date else "N/A"
        authors = ", ".join(paper.authors[:5])
        if len(paper.authors) > 5:
            authors += f" 等 {len(paper.authors)} 位作者"
        categories = ", ".join(paper.categories) if paper.categories else ""

        # 标题
        lines.append(f"### {idx}. {markdown_text(paper.title, multiline=False)}")
        lines.append("")

        # 元数据
        lines.append(f"**作者**: {markdown_text(authors, multiline=False)}")
        lines.append(f"**发布日期**: {pub_date}")
        if categories:
            lines.append(f"**分类**: {markdown_text(categories, multiline=False)}")
        link_url = safe_http_url(paper.url, prefer_https=True)
        link = markdown_link(link_url, link_url)
        if link:
            lines.append(f"**链接**: {link}")
        lines.append("")

        # TLDR
        tldr = tldrs.get(paper.paper_id, "")
        if tldr:
            lines.append(
                f"> **AI 摘要** *(by {markdown_text(settings.CHEAP_LLM.model_name, multiline=False)})*"
            )
            lines.append(">")
            for tl in markdown_text(tldr).split("\n"):
                if tl.strip():
                    lines.append(f"> {tl}")
            lines.append("")

        # 原文摘要（折叠）
        if paper.abstract:
            lines.append("<details>")
            lines.append("<summary>Abstract</summary>")
            lines.append("")
            for al in markdown_text(paper.abstract).split("\n"):
                lines.append(f"> {al}")
            lines.append("")
            lines.append("</details>")
            lines.append("")

        lines.append("---")
        lines.append("")
        return lines

    def _render_trend_analysis_md(
        self,
        trend_analysis: Dict[str, str],
        keywords: List[str],
        date_range: str,
        total_papers: int,
    ) -> List[str]:
        """渲染趋势分析板块 Markdown"""
        lines = []
        lines.append("## 研究趋势分析")
        lines.append("")
        lines.append(
            f"基于 {total_papers} 篇论文对 \""
            f"{', '.join(markdown_text(keyword, multiline=False) for keyword in keywords)}\" "
            "领域的研究趋势进行分析。  \n"
            f"分析模型: `{markdown_text(settings.SMART_LLM.model_name, multiline=False)}`"
        )
        lines.append("")

        # 技能名称到中文标题的映射
        skill_titles = {
            "comprehensive_analysis": "综合趋势分析",
            "temporal_evolution": "一、技术发展时间线",
            "hot_topics": "二、热点话题聚类",
            "key_authors": "三、核心研究者分析",
            "research_gaps": "四、研究空白与机会识别",
            "methodology_trends": "五、方法论趋势分析",
        }

        for skill_name, content in trend_analysis.items():
            title = skill_titles.get(skill_name, markdown_text(skill_name, multiline=False))
            lines.append(f"### {markdown_text(title, multiline=False)}")
            lines.append("")
            lines.append(markdown_text(content))
            lines.append("")

        lines.append("---")
        lines.append("")
        return lines

    # ==================== HTML 报告 ====================

    def _generate_html(
        self,
        filepath: Path,
        papers: list,
        tldrs: Dict[str, str],
        trend_analysis: Dict[str, str],
        keywords: List[str],
        date_from: date,
        date_to: date,
        sort_order: str,
        token_usage: Optional[Dict[str, Any]] = None,
        issues: Optional[List[str]] = None,
    ):
        """生成 HTML 格式报告"""
        h = html.escape
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        keywords_str = ", ".join(keywords)
        date_range = f"{date_from} ~ {date_to}"

        parts = []
        parts.append("<!DOCTYPE html>")
        parts.append('<html lang="zh-CN"><head>')
        parts.append('<meta charset="UTF-8">')
        parts.append('<meta name="viewport" content="width=device-width,initial-scale=1">')
        parts.append(f"<title>研究趋势报告 — {h(keywords_str)}</title>")
        parts.append(f"<style>{self.css}</style>")
        parts.append("</head><body>")

        # 标题
        parts.append(f"<h1>研究趋势报告 — {h(keywords_str)}</h1>")
        parts.append(
            f'<p class="meta">生成时间: {h(timestamp)} | 时间范围: {h(date_range)} | '
            f'排序: {"旧→新" if sort_order == "ascending" else "新→旧"}</p>'
        )
        if issues:
            parts.append('<section class="task-issues" role="note"><h2>任务未完成</h2>')
            parts.append('<p>以下内容仅包含已取得的结果，请处理问题后按相同参数重新运行。</p><ul>')
            parts.extend(f"<li>{h(issue)}</li>" for issue in issues)
            parts.append("</ul></section>")

        # 统计栏
        parts.append('<div class="stats-bar">')
        parts.append(
            f'<div class="stat"><div class="num">{len(papers)}</div>'
            f'<div class="label">论文总数</div></div>'
        )
        parts.append(
            f'<div class="stat"><div class="num">{len(keywords)}</div>'
            f'<div class="label">搜索关键词</div></div>'
        )
        parts.append(
            f'<div class="stat"><div class="num">{len(trend_analysis)}</div>'
            f'<div class="label">分析维度</div></div>'
        )
        parts.append("</div>")

        # 趋势分析（开头位置）
        if settings.RESEARCH_REPORT_POSITION == "beginning" and trend_analysis:
            parts.append(self._render_trend_analysis_html(trend_analysis, keywords_str))

        # 论文列表
        parts.append("<h2>论文列表</h2>")
        for idx, paper in enumerate(papers, 1):
            parts.append(self._render_paper_html(paper, idx, tldrs))

        # 趋势分析（末尾位置，默认）
        if settings.RESEARCH_REPORT_POSITION != "beginning" and trend_analysis:
            parts.append(self._render_trend_analysis_html(trend_analysis, keywords_str))

        # Token 消耗统计
        if settings.TOKEN_TRACKING_ENABLED and token_usage and token_usage.get("has_data"):
            total = token_usage.get("total", 0)
            tp = token_usage.get("total_prompt", 0)
            tcp = token_usage.get("total_cached_prompt", 0)
            tc = token_usage.get("total_completion", 0)
            by_model = token_usage.get("by_model", {})
            model_rows = ""
            if len(by_model) > 1:
                for mdl, u in by_model.items():
                    model_rows += (
                        f"<tr><td style='padding:4px 8px;color:#6b7280;'>{h(mdl)}</td>"
                        f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{u['prompt']:,}</td>"
                        f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{u.get('cached_prompt', 0):,}</td>"
                        f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{u['completion']:,}</td>"
                        f"<td style='padding:4px 8px;text-align:right;font-weight:600;color:#374151;'>{u['total']:,}</td></tr>"
                    )
            token_table = (
                (
                    f"<table style='font-size:12px;border-collapse:collapse;margin-top:4px;'>"
                    f"<tr><th style='padding:4px 8px;text-align:left;color:#6b7280;border-bottom:1px solid #e5e7eb;'>模型</th>"
                    f"<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>普通输入</th>"
                    f"<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>缓存输入</th>"
                    f"<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>输出</th>"
                    f"<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>合计</th></tr>"
                    f"{model_rows}</table>"
                )
                if len(by_model) > 1
                else ""
            )
            parts.append(
                f'<p style="font-size:13px;color:#9ca3af;margin-top:24px;border-top:1px solid #e5e7eb;padding-top:12px;">'
                f'Token 消耗: <strong style="color:#6b7280;">{total:,}</strong> tokens'
                f"（普通输入 {tp:,} / 缓存输入 {tcp:,} / 输出 {tc:,}）</p>"
                f"{token_table}"
            )

        # 页脚
        parts.append(
            f'<p class="meta" style="margin-top:40px;text-align:center;">'
            f"由 ArXiv Daily Researcher 研究趋势模式生成 | {h(timestamp)}</p>"
        )
        parts.append("</body></html>")
        html_content = "\n".join(parts)
        if settings.html_report_template_version() == "v2":
            from utils.html_report_templates import convert_report_html

            html_content, _, _ = convert_report_html(
                html_content, "v2", path=filepath
            )

        self._write_text_atomic(filepath, html_content)

    def _render_paper_html(self, paper, idx: int, tldrs: Dict[str, str]) -> str:
        """渲染单篇论文 HTML 卡片"""
        h = html.escape
        pub_date = paper.published_date.strftime("%Y-%m-%d") if paper.published_date else "N/A"
        authors = ", ".join(paper.authors[:5])
        if len(paper.authors) > 5:
            authors += f" 等 {len(paper.authors)} 位作者"
        categories = ", ".join(paper.categories) if paper.categories else ""

        card = f'<div class="card pass">'
        # 标题
        url = safe_http_url(paper.url, prefer_https=True)
        title_html = f"{idx}. {h(paper.title)}"
        if url:
            card += (
                f'<div class="card-title"><a href="{h(url)}" target="_blank" '
                f'rel="noopener noreferrer">{title_html}</a></div>'
            )
        else:
            card += f'<div class="card-title">{title_html}</div>'
        # 元数据
        card += f'<div class="field"><span class="field-label">作者:</span> {h(authors)}</div>'
        card += f'<div class="field"><span class="field-label">日期:</span> {h(pub_date)}</div>'
        if categories:
            card += (
                f'<div class="field"><span class="field-label">分类:</span> {h(categories)}</div>'
            )

        # TLDR
        tldr = tldrs.get(paper.paper_id, "")
        if tldr:
            model_name = settings.CHEAP_LLM.model_name
            card += (
                f'<div class="tldr">'
                f'<div class="tldr-meta"><strong>AI 摘要</strong>'
                f'<span class="model-badge">{h(model_name)}</span></div>'
                f'<div class="tldr-body">{h(tldr)}</div>'
                f"</div>"
            )

        # 摘要折叠
        if paper.abstract:
            card += f"<details><summary>Abstract</summary>"
            card += f'<div class="analysis-content"><p>{h(paper.abstract)}</p></div></details>'

        card += "</div>"
        return card

    def _render_trend_analysis_html(self, trend_analysis: Dict[str, str], keywords_str: str) -> str:
        """渲染趋势分析 HTML 板块"""
        h = html.escape
        skill_titles = {
            "comprehensive_analysis": "综合趋势分析",
            "temporal_evolution": "技术发展时间线",
            "hot_topics": "热点话题聚类",
            "key_authors": "核心研究者分析",
            "research_gaps": "研究空白与机会识别",
            "methodology_trends": "方法论趋势分析",
        }

        model_name = settings.SMART_LLM.model_name
        parts = (
            f'<div class="trend-section">'
            f'<div class="trend-section-header">'
            f"<h2>研究趋势分析</h2>"
            f'<span class="model-badge">{h(model_name)}</span>'
            f"</div>"
        )
        for skill_name, content in trend_analysis.items():
            title = skill_titles.get(skill_name, skill_name)
            content_html = self._markdown_to_html_simple(content)
            parts += (
                f'<div class="trend-card">'
                f'<h3 class="trend-card-title">{h(title)}</h3>'
                f'<div class="analysis-content">{content_html}</div>'
                f"</div>"
            )
        parts += "</div>"
        return parts

    @staticmethod
    def _markdown_to_html_simple(md_text: str) -> str:
        """简单的 Markdown → HTML 转换（用于趋势分析内容）"""
        import re

        h = html.escape

        lines = md_text.split("\n")
        html_lines = []
        list_type = None  # None, "ul", or "ol"
        in_table = False

        for line in lines:
            stripped = line.strip()

            # 表格处理
            if stripped.startswith("|") and "|" in stripped[1:]:
                if not in_table:
                    html_lines.append(
                        "<table style='width:100%;border-collapse:collapse;margin:8px 0;font-size:0.9em;'>"
                    )
                    in_table = True
                # 跳过分隔行
                if re.match(r"^\|[\s\-:|]+\|$", stripped):
                    continue
                cells = [c.strip() for c in stripped.split("|")[1:-1]]
                tag = "th" if not any(c for c in cells if not c.startswith("**")) else "td"
                row = (
                    "<tr>"
                    + "".join(
                        f"<{tag} style='padding:6px 8px;border:1px solid #e0e0e0;'>{h(c.strip('*'))}</{tag}>"
                        for c in cells
                    )
                    + "</tr>"
                )
                html_lines.append(row)
                continue
            elif in_table:
                html_lines.append("</table>")
                in_table = False

            # 标题
            if stripped.startswith("####"):
                html_lines.append(f"<h5>{h(stripped[4:].strip())}</h5>")
            elif stripped.startswith("###"):
                html_lines.append(f"<h4>{h(stripped[3:].strip())}</h4>")
            elif stripped.startswith("##"):
                html_lines.append(f"<h3>{h(stripped[2:].strip())}</h3>")
            elif stripped.startswith("- ") or stripped.startswith("* "):
                if list_type != "ul":
                    if list_type == "ol":
                        html_lines.append("</ol>")
                    html_lines.append("<ul>")
                    list_type = "ul"
                content = stripped[2:]
                # 粗体
                content = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", h(content))
                html_lines.append(f"<li>{content}</li>")
            elif re.match(r"^\d+\.\s", stripped):
                if list_type != "ol":
                    if list_type == "ul":
                        html_lines.append("</ul>")
                    html_lines.append("<ol>")
                    list_type = "ol"
                content = re.sub(r"^\d+\.\s", "", stripped)
                content = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", h(content))
                html_lines.append(f"<li>{content}</li>")
            else:
                if list_type is not None:
                    html_lines.append(f"</{list_type}>")
                    list_type = None
                if stripped:
                    content = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", h(stripped))
                    html_lines.append(f"<p>{content}</p>")

        if list_type is not None:
            html_lines.append(f"</{list_type}>")
        if in_table:
            html_lines.append("</table>")

        return "\n".join(html_lines)

    # ==================== 元数据 ====================

    def _save_metadata(
        self,
        filepath: Path,
        request: Dict[str, Any],
        total_papers: int,
        *,
        generated_at: datetime,
        run_id: str,
        request_fingerprint: str,
    ):
        """保存搜索参数快照"""
        metadata = {
            **request,
            "generated_at": generated_at.isoformat(),
            "run_id": run_id,
            "request_fingerprint": request_fingerprint,
            "total_papers": total_papers,
            "llm_config": {
                "tldr_model": settings.CHEAP_LLM.model_name,
                "analysis_model": settings.SMART_LLM.model_name,
            },
        }
        self._write_text_atomic(filepath, json.dumps(metadata, ensure_ascii=False, indent=2))
