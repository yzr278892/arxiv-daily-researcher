"""Shared HTML report v1/v2 rendering and lossless bidirectional conversion.

All three HTML report families (daily/supplement, research trend, keyword trend)
support two templates:

- ``v1``: Legacy stylesheet and markup kept intact for backwards compatibility.
- ``v2``: Adaptive 4-theme template (``light`` / ``dark`` / ``blue`` /
  ``blue-dark``) with icon meta chips, three-card summary header, three-row
  paper cards, unified TL;DR blocks, icon-decorated disclosure sections,
  structured token usage card, and palette-colored keyword heatmaps.

Existing archived HTML reports can be converted idempotently between ``v1`` and
``v2`` without losing paper fields, score details, deep analysis, trend cards,
keyword categories, or token summaries.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


# Keyword palette shared with KeywordTrendReporter (15 distinct colors).
KEYWORD_COLOR_PALETTE: Tuple[str, ...] = (
    "#3b82f6",  # blue
    "#22c55e",  # green
    "#f59e0b",  # amber
    "#ef4444",  # red
    "#8b5cf6",  # purple
    "#ec4899",  # pink
    "#06b6d4",  # cyan
    "#f97316",  # orange
    "#14b8a6",  # teal
    "#6366f1",  # indigo
    "#84cc16",  # lime
    "#f43f5e",  # rose
    "#0ea5e9",  # sky
    "#7c3aed",  # violet
    "#10b981",  # emerald
)

# Bright warm/lime hues where dark text reads more cleanly on light themes.
from utils.html_report_styles import (
    DEFAULT_HTML_REPORT_TEMPLATE_VERSION,
    HTML_REPORT_TEMPLATE_VERSIONS,
    normalize_template_version,
    DEFAULT_KATEX_HEAD_HTML,
    V1_KEYWORD_TREND_CSS,
    _ICO_CALENDAR,
    _ICO_CLOCK,
    _ICO_CPU,
    _ICO_SLIDERS,
    _ICO_SORT,
    _LIGHT_INK_COLORS,
    _templates_dir,
    load_report_css_text,
)


def _h(value: object) -> str:
    if value is None:
        return ""
    return html.escape(str(value))


def _hex_to_rgb(hex_color: str) -> str:
    text = str(hex_color or "").strip().lstrip("#")
    if len(text) == 6:
        try:
            return f"{int(text[0:2], 16)},{int(text[2:4], 16)},{int(text[4:6], 16)}"
        except ValueError:
            pass
    return "59,130,246"


def _rgb_to_hex(rgb_text: str) -> str:
    parts = [p.strip() for p in str(rgb_text or "").split(",")]
    if len(parts) == 3:
        try:
            r, g, b = (max(0, min(255, int(float(p)))) for p in parts)
            return f"#{r:02x}{g:02x}{b:02x}"
        except ValueError:
            pass
    return KEYWORD_COLOR_PALETTE[0]


def _fold_kind_for_summary(summary_text: str) -> str:
    s = str(summary_text or "").strip()
    if s == "摘要翻译":
        return "lang"
    if s == "评分详情":
        return "score"
    if s == "关键词":
        return "tag"
    if s.startswith("深度分析"):
        return "spark"
    return "doc"


def parse_revision_compact(revision_full: str) -> Optional[Dict[str, str]]:
    """Extract compact ``(prev_version, pushed_at)`` from a V1 revision label.

    Returns ``None`` for legacy redundant labels like ``v1`` or ``↻ 重试``.
    """
    text = str(revision_full or "").strip()
    if not text:
        return None
    if re.fullmatch(r"v\d+", text, re.IGNORECASE) or text in {"↻ 重试", "重试"}:
        return None
    match = re.search(
        r"上一版本\s*(v\d+)(?:\s*于\s*([0-9]{4}-[0-9]{2}-[0-9]{2}(?:\s+[0-9]{2}:[0-9]{2}(?::[0-9]{2})?)?))?",
        text,
    )
    if match:
        return {
            "prev_version": match.group(1),
            "pushed_at": (match.group(2) or "").strip(),
        }
    # Fallback for revision label without previous-version details
    compact = re.sub(r"^[🔁↻\s]+", "", text).strip()
    if compact:
        return {"prev_version": compact, "pushed_at": ""}
    return None


def _strip_tags(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", str(fragment or ""))).strip()


def _parse_int(value: object, default: int = 0) -> int:
    text = re.sub(r"[^\d-]", "", str(value or ""))
    try:
        return int(text) if text else default
    except ValueError:
        return default


def _parse_float(value: object, default: float = 0.0) -> float:
    match = re.search(r"-?\d+(?:\.\d+)?", str(value or ""))
    if not match:
        return default
    try:
        return float(match.group(0))
    except ValueError:
        return default


# ==================== Token Card Rendering & Parsing ====================


def render_token_usage_v2(token_usage: Dict[str, Any]) -> str:
    """Render the structured V2 Token Usage card (with optional per-model table)."""
    total = int(token_usage.get("total", 0) or 0)
    tp = int(token_usage.get("prompt", 0) or 0)
    tcp = int(token_usage.get("cached_prompt", 0) or 0)
    tc = int(token_usage.get("completion", 0) or 0)
    has_cached = bool(token_usage.get("has_cached", True))

    denom = max(tp + tcp + tc, total, 1)
    p_pct = tp / denom * 100.0
    c_pct = tcp / denom * 100.0
    o_pct = tc / denom * 100.0
    input_total = tp + tcp
    cache_pill = ""
    if tcp > 0 and input_total > 0:
        cache_rate = tcp / input_total * 100.0
        cache_pill = f'<span class="nr-pill brand">缓存 {cache_rate:.1f}%</span>'

    bar_segments = [f'<span class="nr-token-seg-p" style="width:{p_pct:.2f}%;"></span>']
    if tcp > 0:
        bar_segments.append(f'<span class="nr-token-seg-c" style="width:{c_pct:.2f}%;"></span>')
    if tc > 0:
        bar_segments.append(f'<span class="nr-token-seg-o" style="width:{o_pct:.2f}%;"></span>')

    by_model = token_usage.get("by_model") or []
    model_table_html = ""
    if by_model:
        rows_html = []
        for row in by_model:
            rows_html.append(
                "<tr>"
                f"<td>{_h(row['model'])}</td>"
                f'<td class="num">{int(row["prompt"]):,}</td>'
                f'<td class="num">{int(row.get("cached_prompt", 0)):,}</td>'
                f'<td class="num">{int(row["completion"]):,}</td>'
                f'<td class="num"><strong>{int(row["total"]):,}</strong></td>'
                "</tr>"
            )
        model_table_html = (
            '<div class="nr-token-model-wrap">'
            '<table class="nr-score-table tabular">'
            '<thead><tr><th>模型</th><th class="num">普通输入</th>'
            '<th class="num">缓存输入</th><th class="num">输出</th>'
            '<th class="num">合计</th></tr></thead>'
            f'<tbody>{"".join(rows_html)}</tbody></table></div>'
        )

    cached_attr = "1" if has_cached else "0"
    return (
        f'<div class="nr-token-card tabular" data-has-cached="{cached_attr}" '
        f'data-total="{total}" data-prompt="{tp}" data-cached="{tcp}" data-completion="{tc}">'
        '<div class="nr-token-head">'
        f'<span class="nr-token-title">{_ICO_CPU}<span>Token 消耗</span></span>'
        '<div class="nr-token-total">'
        f"<strong>{total:,}</strong><span>tokens</span>{cache_pill}"
        "</div></div>"
        f'<div class="nr-token-bar" aria-hidden="true">{"".join(bar_segments)}</div>'
        '<div class="nr-token-metrics">'
        '<div class="nr-token-metric"><span class="nr-token-metric-label">'
        '<i class="nr-token-dot" style="background:var(--r-brand);"></i>普通输入</span>'
        f"<strong>{tp:,}</strong></div>"
        '<div class="nr-token-metric"><span class="nr-token-metric-label">'
        '<i class="nr-token-dot" style="background:var(--r-blue);"></i>缓存输入</span>'
        f"<strong>{tcp:,}</strong></div>"
        '<div class="nr-token-metric"><span class="nr-token-metric-label">'
        '<i class="nr-token-dot" style="background:var(--r-amber);"></i>输出</span>'
        f"<strong>{tc:,}</strong></div>"
        "</div>"
        f"{model_table_html}"
        "</div>"
    )


def render_token_usage_v1_daily(token_usage: Dict[str, Any]) -> str:
    total = int(token_usage.get("total", 0) or 0)
    tp = int(token_usage.get("prompt", 0) or 0)
    tcp = int(token_usage.get("cached_prompt", 0) or 0)
    tc = int(token_usage.get("completion", 0) or 0)
    has_cached = bool(token_usage.get("has_cached", True))
    if has_cached or tcp > 0:
        detail = f"（普通输入 {tp:,} / 缓存输入 {tcp:,} / 输出 {tc:,}）"
    else:
        detail = f"（输入 {tp:,} / 输出 {tc:,}）"
    return (
        '<p class="meta" style="margin-top:24px;border-top:1px solid #e5e7eb;padding-top:12px;">'
        f"Token 消耗: <strong>{total:,}</strong> tokens{detail}</p>"
    )


def render_token_usage_v1_trend(token_usage: Dict[str, Any]) -> str:
    total = int(token_usage.get("total", 0) or 0)
    tp = int(token_usage.get("prompt", 0) or 0)
    tcp = int(token_usage.get("cached_prompt", 0) or 0)
    tc = int(token_usage.get("completion", 0) or 0)
    has_cached = bool(token_usage.get("has_cached", True))
    by_model = token_usage.get("by_model") or []

    model_table = ""
    if by_model:
        rows = []
        for u in by_model:
            if has_cached or tcp > 0:
                rows.append(
                    f"<tr><td style='padding:4px 8px;color:#6b7280;'>{_h(u['model'])}</td>"
                    f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{int(u['prompt']):,}</td>"
                    f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{int(u.get('cached_prompt', 0)):,}</td>"
                    f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{int(u['completion']):,}</td>"
                    f"<td style='padding:4px 8px;text-align:right;font-weight:600;color:#374151;'>{int(u['total']):,}</td></tr>"
                )
            else:
                rows.append(
                    f"<tr><td style='padding:4px 8px;color:#6b7280;'>{_h(u['model'])}</td>"
                    f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{int(u['prompt']):,}</td>"
                    f"<td style='padding:4px 8px;text-align:right;color:#6b7280;'>{int(u['completion']):,}</td>"
                    f"<td style='padding:4px 8px;text-align:right;font-weight:600;color:#374151;'>{int(u['total']):,}</td></tr>"
                )
        if has_cached or tcp > 0:
            header = (
                "<tr><th style='padding:4px 8px;text-align:left;color:#6b7280;border-bottom:1px solid #e5e7eb;'>模型</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>普通输入</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>缓存输入</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>输出</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>合计</th></tr>"
            )
        else:
            header = (
                "<tr><th style='padding:4px 8px;text-align:left;color:#6b7280;border-bottom:1px solid #e5e7eb;'>模型</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>输入</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>输出</th>"
                "<th style='padding:4px 8px;text-align:right;color:#6b7280;border-bottom:1px solid #e5e7eb;'>合计</th></tr>"
            )
        model_table = (
            f"<table style='font-size:12px;border-collapse:collapse;margin-top:4px;'>"
            f"{header}{''.join(rows)}</table>"
        )

    if has_cached or tcp > 0:
        detail = f"（普通输入 {tp:,} / 缓存输入 {tcp:,} / 输出 {tc:,}）"
    else:
        detail = f"（输入 {tp:,} / 输出 {tc:,}）"
    return (
        '<p style="font-size:13px;color:#9ca3af;margin-top:24px;border-top:1px solid #e5e7eb;padding-top:12px;">'
        f'Token 消耗: <strong style="color:#6b7280;">{total:,}</strong> tokens{detail}</p>'
        f"{model_table}"
    )


# ==================== Score Details / Keywords / Deep Analysis Helpers ====================


def _render_score_details_v2(
    rows: Sequence[Dict[str, Any]],
    reasoning_html: str = "",
) -> str:
    body_rows: List[str] = []
    for row in rows:
        label = _h(row.get("label", ""))
        weight = _h(row.get("weight", ""))
        rel_text = _h(row.get("relevance", ""))
        score_text = _h(row.get("score", ""))
        kind = row.get("kind", "pos")
        pct = max(0.0, min(100.0, float(row.get("pct", 0.0))))

        if kind == "bonus":
            body_rows.append(
                '<tr class="is-bonus">'
                f"<td>{label}</td>"
                f'<td class="num">{weight}</td>'
                f'<td class="num">{rel_text}</td>'
                f'<td class="num"><strong>{score_text}</strong></td>'
                "</tr>"
            )
        elif kind == "neg":
            score_num = _parse_float(row.get("score", "0"))
            row_cls = "is-neg" if score_num < 0 else "is-neg-zero"
            bar = (
                f'<span class="nr-score-bar-track">'
                f'<i class="nr-score-bar-fill neg" style="width:{pct:.0f}%"></i></span>'
            )
            body_rows.append(
                f'<tr class="{row_cls}">'
                f"<td>{label}</td>"
                f'<td class="num">{weight}</td>'
                f'<td class="num">{bar}{rel_text}</td>'
                f'<td class="num"><strong>{score_text}</strong></td>'
                "</tr>"
            )
        else:
            bar = (
                f'<span class="nr-score-bar-track">'
                f'<i class="nr-score-bar-fill" style="width:{pct:.0f}%"></i></span>'
            )
            body_rows.append(
                "<tr>"
                f"<td>{label}</td>"
                f'<td class="num">{weight}</td>'
                f'<td class="num">{bar}{rel_text}</td>'
                f'<td class="num"><strong>{score_text}</strong></td>'
                "</tr>"
            )

    parts = [
        '<table class="nr-score-table tabular">'
        '<thead><tr><th>关键词</th><th class="num">权重</th>'
        '<th class="num">相关度</th><th class="num">得分</th></tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody></table>'
    ]
    if reasoning_html:
        parts.append(f'<p class="nr-reasoning"><strong>评分理由:</strong> {reasoning_html}</p>')
    return "".join(parts)


def _render_score_details_v1(
    rows: Sequence[Dict[str, Any]],
    reasoning_html: str = "",
) -> str:
    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.85em;">',
        '<tr style="border-bottom:2px solid var(--color-border);">'
        '<th style="text-align:left;padding:4px 8px;">关键词</th>'
        '<th style="text-align:center;padding:4px 8px;">权重</th>'
        '<th style="text-align:center;padding:4px 8px;">相关度</th>'
        '<th style="text-align:center;padding:4px 8px;">得分</th></tr>',
    ]
    for row in rows:
        parts.append(
            '<tr style="border-bottom:1px solid var(--color-border);">'
            f'<td style="padding:4px 8px;">{_h(row.get("label", ""))}</td>'
            f'<td style="text-align:center;padding:4px 8px;">{_h(row.get("weight", ""))}</td>'
            f'<td style="text-align:center;padding:4px 8px;">{_h(row.get("relevance", ""))}</td>'
            f'<td style="text-align:center;padding:4px 8px;">{_h(row.get("score", ""))}</td></tr>'
        )
    parts.append("</table>")
    if reasoning_html:
        parts.append(f'<p style="margin-top:8px;"><strong>评分理由:</strong> {reasoning_html}</p>')
    return "".join(parts)


def _render_deep_items_v2(items: Sequence[Dict[str, Any]]) -> str:
    blocks = ['<div class="nr-deep-grid">']
    for item in items:
        label = _h(item.get("label", ""))
        body_html = item.get("body_html", "")
        blocks.append(
            '<div class="nr-deep-item">'
            f'<div class="nr-deep-label">{label}</div>'
            f"{body_html}"
            "</div>"
        )
    blocks.append("</div>")
    return "".join(blocks)


def _render_deep_items_v1(items: Sequence[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    for item in items:
        label = _h(item.get("label", ""))
        body_html = str(item.get("body_html", "")).strip()
        if body_html.startswith("<ul>"):
            blocks.append(f"<p><strong>{label}:</strong></p>{body_html}")
        elif body_html.startswith("<p>") and body_html.endswith("</p>") and body_html.count("<p>") == 1:
            inner = body_html[3:-4]
            blocks.append(f"<p><strong>{label}:</strong> {inner}</p>")
        else:
            blocks.append(f"<p><strong>{label}:</strong> {body_html}</p>")
    return "".join(blocks)


# ==================== Daily Report Renderer (V2 & V1) ====================


def render_daily_report_html(model: Dict[str, Any], template_version: str = "v2") -> str:
    """Render a daily (or supplement) report model into ``v2`` or ``v1`` HTML."""
    version = normalize_template_version(template_version)
    css = load_report_css_text(version, report_kind="daily")
    katex_head = model.get("katex_head_html") or DEFAULT_KATEX_HEAD_HTML

    if version == "v1":
        return _render_daily_v1(model, css, katex_head)
    return _render_daily_v2(model, css, katex_head)


def _render_daily_v2(model: Dict[str, Any], css: str, katex_head: str) -> str:
    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN" data-report-template="v2" data-report-kind="daily" data-theme="light"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', 'Research Report'))}</title>",
        f'<style id="adr-report-style">{css}</style>',
        katex_head,
        "</head><body>",
    ]

    # Header & meta chips
    generated_at = str(model.get("generated_at") or "").strip()
    policy_label_text = str(model.get("policy_label_text") or "").strip()
    policy_chip_label = str(model.get("policy_chip_label") or "").strip()
    policy_value = str(model.get("policy_value") or "").strip()

    meta_chips: List[str] = []
    if generated_at:
        meta_chips.append(
            f'<span class="nr-meta-chip" data-generated="{_h(generated_at)}">{_ICO_CLOCK}<span>{_h(generated_at)}</span></span>'
        )
    if policy_chip_label and policy_value:
        meta_chips.append(
            f'<span class="nr-meta-chip is-accent" data-policy-raw="{_h(policy_label_text)}">'
            f'{_ICO_SLIDERS}<span class="nr-meta-chip-label">{_h(policy_chip_label)}</span>'
            f"<strong>{_h(policy_value)}</strong></span>"
        )
    elif policy_label_text:
        meta_chips.append(
            f'<span class="nr-meta-chip is-accent" data-policy-raw="{_h(policy_label_text)}">'
            f"{_ICO_SLIDERS}<strong>{_h(policy_label_text)}</strong></span>"
        )

    parts.append('<div class="nr-head-plain">')
    parts.append(f"<h1>{_h(model.get('h1', 'arXiv Research Report'))}</h1>")
    if meta_chips:
        parts.append(f'<div class="nr-head-meta tabular">{"".join(meta_chips)}</div>')
    parts.append("</div>")

    if model.get("qualified_only_note"):
        parts.append(f'<p class="meta">{_h(model["qualified_only_note"])}</p>')

    # Three-card summary header
    stats = model.get("stats") or {}
    total = int(stats.get("total", 0) or 0)
    qualified = int(stats.get("qualified", 0) or 0)
    analyzed = stats.get("analyzed")
    pct_num = (qualified / total * 100.0) if total > 0 else 0.0
    pass_rate = str(stats.get("pass_rate") or f"{pct_num:.0f}%")
    bar_width = max(0.0, min(100.0, _parse_float(pass_rate, pct_num)))

    parts.append('<div class="nr-tri-grid tabular">')
    parts.append(
        '<div class="nr-tri-card is-accent">'
        '<div class="nr-tri-label">Qualified / Total</div>'
        f'<div class="nr-tri-val">{qualified} <small>/ {total}</small></div>'
        "</div>"
    )
    parts.append(
        '<div class="nr-tri-card">'
        '<div class="nr-tri-label">Pass Rate</div>'
        f'<div class="nr-tri-val">{_h(pass_rate)}</div>'
        f'<div class="nr-tri-bar" aria-hidden="true"><i style="width:{bar_width:.1f}%;"></i></div>'
        "</div>"
    )
    if analyzed is not None:
        parts.append(
            '<div class="nr-tri-card" data-has-analyzed="1">'
            '<div class="nr-tri-label">Deep Analyzed</div>'
            f'<div class="nr-tri-val">{int(analyzed)} <small>/ {qualified}</small></div>'
            "</div>"
        )
    else:
        unqualified = max(0, total - qualified)
        parts.append(
            '<div class="nr-tri-card" data-has-analyzed="0">'
            '<div class="nr-tri-label">Unqualified</div>'
            f'<div class="nr-tri-val">{unqualified} <small>/ {total}</small></div>'
            "</div>"
        )
    parts.append("</div>")

    parts.append(f"<h2>{_h(model.get('papers_heading') or 'Papers')}</h2>")
    if model.get("empty_qualified_note"):
        parts.append(f'<p class="meta">{_h(model["empty_qualified_note"])}</p>')

    for card in model.get("cards") or []:
        cls = "pass" if card.get("passed") else "fail"
        badge_text = "PASS" if card.get("passed") else "FAIL"
        index = str(card.get("index") or "")
        title = str(card.get("title") or "")
        title_display = f"{index}. {title}" if index else title
        url = str(card.get("url") or "").strip()

        parts.append(f'<div class="card {cls}">')

        # Row 1: Title (+ space for WebUI injected controls on right)
        if url:
            title_html = (
                f'<a href="{_h(url)}" target="_blank" rel="noopener noreferrer">'
                f"{_h(title_display)}</a>"
            )
        else:
            title_html = _h(title_display)
        parts.append(f'<div class="card-head"><div class="card-title">{title_html}</div></div>')

        # Row 2: Authors · Published · Version · Revision single capsule (no icon)
        meta_items: List[str] = []
        authors = str(card.get("authors") or "").strip()
        published = str(card.get("published") or "").strip()
        ver = str(card.get("version") or "").strip()
        if authors:
            meta_items.append(f'<span data-meta-field="Authors"><strong>Authors:</strong> {_h(authors)}</span>')
        if published:
            meta_items.append(
                f'<span class="tabular" data-meta-field="Published"><strong>Published:</strong> {_h(published)}</span>'
            )
        if ver:
            meta_items.append(
                f'<span class="tabular" data-meta-field="Version"><strong>Version:</strong> {_h(ver)}</span>'
            )
        for extra_label, extra_html in card.get("extra_fields") or []:
            meta_items.append(
                f'<span data-meta-field="{_h(extra_label)}"><strong>{_h(extra_label)}:</strong> {extra_html}</span>'
            )
        revision_full = str(card.get("revision_full") or "").strip()
        compact = card.get("revision_compact") or parse_revision_compact(revision_full)
        if compact:
            prev_v = str(compact.get("prev_version") or "").strip()
            pushed_at = str(compact.get("pushed_at") or "").strip()
            inner = f"<strong>{_h(prev_v)}</strong>"
            if pushed_at:
                inner += f"<span>{_h(pushed_at)}</span>"
            meta_items.append(
                '<span class="nr-revision-pill tabular" '
                f'data-revision-full="{_h(revision_full)}">{inner}</span>'
            )
        if meta_items:
            parts.append(f'<div class="nr-meta-row">{"".join(meta_items)}</div>')

        # Row 3: Rounded PASS/FAIL & score capsules
        pills: List[str] = [f'<span class="badge {cls}">{badge_text}</span>']
        score = card.get("score") or {}
        strategy = score.get("strategy")
        score_attrs: List[str] = []
        if strategy == "v2":
            rel = str(score.get("relevance", ""))
            thr = str(score.get("threshold", ""))
            rnk = str(score.get("ranking", ""))
            strong = str(score.get("strong", ""))
            strong_min = str(score.get("strong_min", ""))
            score_attrs = [
                'data-score-strategy="v2"',
                f'data-relevance="{_h(rel)}"',
                f'data-threshold="{_h(thr)}"',
                f'data-ranking="{_h(rnk)}"',
            ]
            if strong and strong_min:
                score_attrs.append(f'data-strong="{_h(strong)}"')
                score_attrs.append(f'data-strong-min="{_h(strong_min)}"')
            core_cls = "brand" if card.get("passed") else "fail-score"
            pills.append(f'<span class="nr-pill {core_cls} tabular">Core {_h(rel)} / {_h(thr)}</span>')
            if rnk:
                pills.append(f'<span class="nr-pill muted tabular">Ranking {_h(rnk)}</span>')
            if strong and strong_min:
                pills.append(
                    f'<span class="nr-pill muted tabular">Strong {_h(strong)} / {_h(strong_min)}</span>'
                )
        elif strategy == "v1":
            tot = str(score.get("total", ""))
            pas = str(score.get("passing", ""))
            score_attrs = [
                'data-score-strategy="v1"',
                f'data-total-score="{_h(tot)}"',
                f'data-passing-score="{_h(pas)}"',
            ]
            score_cls = "brand" if card.get("passed") else "fail-score"
            pills.append(f'<span class="nr-pill {score_cls} tabular">Score {_h(tot)} / {_h(pas)}</span>')

        zotero = card.get("zotero_adjustment")
        if zotero and zotero.get("adjustment"):
            adj = str(zotero["adjustment"])
            z_rnk = str(zotero.get("ranking") or score.get("ranking") or "")
            tooltip = (
                f"Zotero ranking adjustment: {adj} | Ranking: {z_rnk}"
                if z_rnk
                else f"Zotero ranking adjustment: {adj}"
            )
            score_attrs.append(f'data-zotero-adj="{_h(adj)}"')
            if z_rnk:
                score_attrs.append(f'data-zotero-ranking="{_h(z_rnk)}"')
            pills.append(
                f'<span class="nr-pill amber tabular" title="{_h(tooltip)}">Zotero {_h(adj)}</span>'
            )

        attr_str = (" " + " ".join(score_attrs)) if score_attrs else ""
        parts.append(f'<div class="nr-score-row"{attr_str}>{"".join(pills)}</div>')

        # TL;DR cards (unified style for PASS & FAIL)
        for tldr in card.get("tldrs") or []:
            t_cls = "is-ss" if tldr.get("kind") == "ss" else "is-llm"
            t_label = str(tldr.get("label") or "TL;DR").rstrip(":：")
            t_body = str(tldr.get("body_html") or "")
            parts.append(
                f'<div class="tldr {t_cls}">'
                f'<div class="nr-tldr-head">{_h(t_label)}</div>'
                f'<div class="nr-tldr-body">{t_body}</div>'
                "</div>"
            )

        # Collapsible <details> stack
        details_list = card.get("details") or []
        if details_list:
            parts.append('<div class="nr-details-stack">')
            for det in details_list:
                summary = str(det.get("summary") or "")
                fold_kind = det.get("kind") or _fold_kind_for_summary(summary)
                open_attr = " open" if det.get("open") else ""
                if det.get("score_rows"):
                    inner_html = _render_score_details_v2(
                        det["score_rows"], str(det.get("reasoning_html") or "")
                    )
                elif det.get("keywords"):
                    chips = "".join(
                        f'<span class="nr-kw-chip">{_h(kw)}</span>' for kw in det["keywords"]
                    )
                    inner_html = f'<div class="nr-kw-chips">{chips}</div>'
                elif det.get("deep_items"):
                    inner_html = _render_deep_items_v2(det["deep_items"])
                else:
                    inner_html = str(det.get("body_html") or "")
                parts.append(
                    f'<details class="nr-fold" data-fold="{_h(fold_kind)}"{open_attr}>'
                    f"<summary>{_h(summary)}</summary>"
                    f'<div class="analysis-content">{inner_html}</div></details>'
                )
            parts.append("</div>")

        parts.append("</div>")  # card

    if model.get("token_usage"):
        parts.append(render_token_usage_v2(model["token_usage"]))

    parts.append("</body></html>")
    return "\n".join(parts)


def _render_daily_v1(model: Dict[str, Any], css: str, katex_head: str) -> str:
    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', 'Research Report'))}</title>",
        f"<style>{css}</style>",
        katex_head,
        "</head><body>",
        f"<h1>{_h(model.get('h1', 'arXiv Research Report'))}</h1>",
    ]

    generated_at = str(model.get("generated_at") or "").strip()
    policy_label = str(model.get("policy_label_text") or "").strip()
    if generated_at and policy_label:
        parts.append(f'<p class="meta">Generated: {_h(generated_at)} | {_h(policy_label)}</p>')
    elif generated_at:
        parts.append(f'<p class="meta">Generated: {_h(generated_at)}</p>')
    elif policy_label:
        parts.append(f'<p class="meta">{_h(policy_label)}</p>')

    if model.get("qualified_only_note"):
        parts.append(f'<p class="meta">{_h(model["qualified_only_note"])}</p>')

    stats = model.get("stats") or {}
    total = int(stats.get("total", 0) or 0)
    qualified = int(stats.get("qualified", 0) or 0)
    analyzed = stats.get("analyzed")
    pct_num = (qualified / total * 100.0) if total > 0 else 0.0
    pass_rate = str(stats.get("pass_rate") or f"{pct_num:.0f}%")

    parts.append('<div class="stats-bar stats-bar-daily">')
    parts.append(f'<div class="stat"><div class="num">{total}</div><div class="label">Total</div></div>')
    parts.append(
        f'<div class="stat stat-qualified"><div class="num">{qualified}</div><div class="label">Qualified</div></div>'
    )
    if analyzed is not None:
        parts.append(
            f'<div class="stat"><div class="num">{int(analyzed)}</div><div class="label">Analyzed</div></div>'
        )
    parts.append(
        f'<div class="stat stat-pass-rate"><div class="num">{_h(pass_rate)}</div><div class="label">Pass Rate</div></div>'
    )
    parts.append("</div>")

    parts.append(f"<h2>{_h(model.get('papers_heading') or 'Papers')}</h2>")
    if model.get("empty_qualified_note"):
        parts.append(f'<p class="meta">{_h(model["empty_qualified_note"])}</p>')

    for card in model.get("cards") or []:
        cls = "pass" if card.get("passed") else "fail"
        badge_text = "PASS" if card.get("passed") else "FAIL"
        index = str(card.get("index") or "")
        title = str(card.get("title") or "")
        title_display = f"{index}. {title}" if index else title
        url = str(card.get("url") or "").strip()
        revision_full = str(card.get("revision_full") or "").strip()
        status_html = f' <span class="revision-label">{_h(revision_full)}</span>' if revision_full else ""

        parts.append(f'<div class="card {cls}">')
        if url:
            parts.append(
                f'<div class="card-title"><a href="{_h(url)}" target="_blank" '
                f'rel="noopener noreferrer">{_h(title_display)}</a>{status_html}'
            )
        else:
            parts.append(f'<div class="card-title">{_h(title_display)}{status_html}')
        parts.append(f'<span class="badge {cls}">{badge_text}</span></div>')

        score = card.get("score") or {}
        if score.get("strategy") == "v2":
            strong_text = ""
            if score.get("strong") and score.get("strong_min"):
                strong_text = (
                    f" | Strong core match: {_h(score['strong'])} / {_h(score['strong_min'])}"
                )
            rnk_text = f" | Ranking: {_h(score['ranking'])}" if score.get("ranking") else ""
            parts.append(
                '<div class="field"><span class="field-label">Core relevance:</span> '
                f'<span class="score">{_h(score.get("relevance", ""))}</span> / {_h(score.get("threshold", ""))}'
                f"{rnk_text}{strong_text}</div>"
            )
        elif score.get("strategy") == "v1":
            parts.append(
                '<div class="field"><span class="field-label">Score:</span> '
                f'<span class="score">{_h(score.get("total", ""))}</span> / {_h(score.get("passing", ""))}</div>'
            )

        zotero = card.get("zotero_adjustment")
        if zotero and zotero.get("adjustment"):
            z_rnk = str(zotero.get("ranking") or score.get("ranking") or "")
            rnk_part = f" | Ranking: {_h(z_rnk)}" if z_rnk else ""
            parts.append(
                '<div class="field"><span class="field-label">Zotero ranking adjustment:</span> '
                f"{_h(zotero['adjustment'])}{rnk_part}</div>"
            )

        if card.get("authors"):
            parts.append(
                f'<div class="field"><span class="field-label">Authors:</span> {_h(card["authors"])}</div>'
            )
        if card.get("published"):
            parts.append(
                f'<div class="field"><span class="field-label">Published:</span> {_h(card["published"])}</div>'
            )
        if card.get("version"):
            parts.append(
                f'<div class="field"><span class="field-label">Version:</span> {_h(card["version"])}</div>'
            )
        for extra_label, extra_html in card.get("extra_fields") or []:
            parts.append(
                f'<div class="field"><span class="field-label">{_h(extra_label)}:</span> {extra_html}</div>'
            )

        # In V1, Semantic Scholar 原文 collapsible appears right after translated SS TL;DR
        details_list = list(card.get("details") or [])
        ss_original_detail = None
        remaining_details: List[Dict[str, Any]] = []
        for det in details_list:
            if det.get("summary") == "Semantic Scholar 原文" and ss_original_detail is None:
                ss_original_detail = det
            else:
                remaining_details.append(det)

        for tldr in card.get("tldrs") or []:
            label = str(tldr.get("label") or "TL;DR").rstrip(":：")
            body_html = str(tldr.get("body_html") or "")
            parts.append(f'<div class="tldr"><strong>{_h(label)}:</strong> {body_html}</div>')
            if tldr.get("kind") == "ss" and ss_original_detail is not None:
                parts.append(
                    f'<details><summary>{_h(ss_original_detail["summary"])}</summary>'
                    f'<div class="analysis-content">{ss_original_detail.get("body_html", "")}</div></details>'
                )
                ss_original_detail = None

        if ss_original_detail is not None:
            remaining_details.insert(0, ss_original_detail)

        for det in remaining_details:
            summary = str(det.get("summary") or "")
            open_attr = " open" if det.get("open") else ""
            if det.get("score_rows"):
                inner_html = _render_score_details_v1(
                    det["score_rows"], str(det.get("reasoning_html") or "")
                )
            elif det.get("keywords"):
                inner_html = f"<p>{_h(', '.join(det['keywords']))}</p>"
            elif det.get("deep_items"):
                inner_html = _render_deep_items_v1(det["deep_items"])
            else:
                inner_html = str(det.get("body_html") or "")
            parts.append(
                f"<details{open_attr}><summary>{_h(summary)}</summary>"
                f'<div class="analysis-content">{inner_html}</div></details>'
            )

        parts.append("</div>")

    if model.get("token_usage"):
        parts.append(render_token_usage_v1_daily(model["token_usage"]))

    parts.append("</body></html>")
    return "\n".join(parts)


# ==================== Research Trend Report Renderer (V2 & V1) ====================


def render_trend_report_html(model: Dict[str, Any], template_version: str = "v2") -> str:
    version = normalize_template_version(template_version)
    css = load_report_css_text(version, report_kind="trend")
    if version == "v1":
        return _render_trend_v1(model, css)
    return _render_trend_v2(model, css)


def _render_trend_v2(model: Dict[str, Any], css: str) -> str:
    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN" data-report-template="v2" data-report-kind="trend" data-theme="light"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', '研究趋势报告'))}</title>",
        f'<style id="adr-report-style">{css}</style>',
        "</head><body>",
    ]

    timestamp = str(model.get("timestamp") or "").strip()
    date_range = str(model.get("date_range") or "").strip()
    sort_label = str(model.get("sort_label") or "").strip()
    keywords = [str(k).strip() for k in (model.get("keywords") or []) if str(k).strip()]

    meta_chips: List[str] = []
    if timestamp:
        meta_chips.append(
            f'<span class="nr-meta-chip" data-meta="timestamp" data-generated="{_h(timestamp)}">{_ICO_CLOCK}<span>{_h(timestamp)}</span></span>'
        )
    if date_range:
        meta_chips.append(
            f'<span class="nr-meta-chip is-accent" data-meta="date_range">{_ICO_CALENDAR}<strong>{_h(date_range)}</strong></span>'
        )
    if sort_label:
        meta_chips.append(
            f'<span class="nr-meta-chip" data-meta="sort">{_ICO_SORT}<span>{_h(sort_label)}</span></span>'
        )

    parts.append('<div class="nr-head-plain">')
    parts.append(f"<h1>{_h(model.get('h1', '研究趋势报告'))}</h1>")
    if meta_chips:
        parts.append(f'<div class="nr-head-meta tabular">{"".join(meta_chips)}</div>')
    parts.append("</div>")

    issues = model.get("issues")
    if issues and (issues.get("items") or issues.get("intro")):
        items_html = "".join(f"<li>{_h(item)}</li>" for item in (issues.get("items") or []))
        parts.append('<section class="nr-issue-banner" role="note">')
        parts.append(f"<h3>{_h(issues.get('heading') or '任务未完成')}</h3>")
        if issues.get("intro"):
            parts.append(f"<p>{_h(issues['intro'])}</p>")
        if items_html:
            parts.append(f"<ul>{items_html}</ul>")
        parts.append("</section>")

    stats = model.get("stats") or {}
    total_papers = int(stats.get("total_papers", len(model.get("papers") or [])))
    kw_count = int(stats.get("keyword_count", len(keywords)))
    dim_count = int(stats.get("dimension_count", len((model.get("trend_section") or {}).get("cards") or [])))
    kw_sub = " · ".join(keywords) if keywords else ""

    parts.append('<div class="nr-tri-grid tabular">')
    parts.append(
        '<div class="nr-tri-card is-accent">'
        '<div class="nr-tri-label">论文总数</div>'
        f'<div class="nr-tri-val">{total_papers}</div>'
        "</div>"
    )
    parts.append(
        '<div class="nr-tri-card">'
        '<div class="nr-tri-label">搜索关键词</div>'
        f'<div class="nr-tri-val">{kw_count}</div>'
        + (f'<div class="nr-tri-sub" title="{_h(kw_sub)}">{_h(kw_sub)}</div>' if kw_sub else "")
        + "</div>"
    )
    parts.append(
        '<div class="nr-tri-card">'
        '<div class="nr-tri-label">分析维度</div>'
        f'<div class="nr-tri-val">{dim_count}</div>'
        "</div>"
    )
    parts.append("</div>")

    def _render_trend_analysis_block() -> str:
        section = model.get("trend_section") or {}
        cards = section.get("cards") or []
        if not cards:
            return ""
        heading = str(section.get("heading") or "研究趋势分析")
        mdl = str(section.get("model") or "").strip()
        badge = f'<span class="nr-model-badge" style="margin-left:auto;">{_h(mdl)}</span>' if mdl else ""
        chunks = [f'<div class="trend-section"><h2><span>{_h(heading)}</span>{badge}</h2>']
        for item in cards:
            chunks.append(
                '<div class="nr-trend-card">'
                f"<h3>{_h(item.get('title', ''))}</h3>"
                f'<div class="analysis-content">{item.get("body_html", "")}</div>'
                "</div>"
            )
        chunks.append("</div>")
        return "\n".join(chunks)

    def _render_papers_block() -> str:
        chunks = [f"<h2>{_h(model.get('papers_heading') or '论文列表')}</h2>"]
        for paper in model.get("papers") or []:
            idx = str(paper.get("index") or "")
            title = str(paper.get("title") or "")
            title_display = f"{idx}. {title}" if idx else title
            url = str(paper.get("url") or "").strip()
            title_html = (
                f'<a href="{_h(url)}" target="_blank" rel="noopener noreferrer">{_h(title_display)}</a>'
                if url
                else _h(title_display)
            )
            meta_items: List[str] = []
            if paper.get("authors"):
                meta_items.append(f'<span data-meta-field="作者"><strong>作者:</strong> {_h(paper["authors"])}</span>')
            if paper.get("date"):
                meta_items.append(
                    f'<span class="tabular" data-meta-field="日期"><strong>日期:</strong> {_h(paper["date"])}</span>'
                )
            if paper.get("categories"):
                meta_items.append(
                    f'<span data-meta-field="分类"><strong>分类:</strong> {_h(paper["categories"])}</span>'
                )
            card_parts = [
                '<div class="card pass">',
                f'<div class="card-head"><div class="card-title">{title_html}</div></div>',
            ]
            if meta_items:
                card_parts.append(f'<div class="nr-meta-row">{"".join(meta_items)}</div>')
            ai_summary = paper.get("ai_summary")
            if ai_summary and ai_summary.get("body_html"):
                mdl = str(ai_summary.get("model") or "").strip()
                badge = f'<span class="nr-model-badge">{_h(mdl)}</span>' if mdl else ""
                card_parts.append(
                    '<div class="tldr is-llm">'
                    f'<div class="nr-tldr-head"><span>AI 摘要</span>{badge}</div>'
                    f'<div class="nr-tldr-body">{ai_summary["body_html"]}</div>'
                    "</div>"
                )
            if paper.get("abstract_html"):
                card_parts.append(
                    '<div class="nr-details-stack">'
                    '<details class="nr-fold" data-fold="doc"><summary>Abstract</summary>'
                    f'<div class="analysis-content">{paper["abstract_html"]}</div></details>'
                    "</div>"
                )
            card_parts.append("</div>")
            chunks.append("\n".join(card_parts))
        return "\n".join(chunks)

    if model.get("analysis_position") == "beginning":
        block = _render_trend_analysis_block()
        if block:
            parts.append(block)
        parts.append(_render_papers_block())
    else:
        parts.append(_render_papers_block())
        block = _render_trend_analysis_block()
        if block:
            parts.append(block)

    if model.get("token_usage"):
        parts.append(render_token_usage_v2(model["token_usage"]))

    footer_text = str(model.get("footer_text") or "").strip()
    if footer_text:
        parts.append(f'<p class="nr-footer-meta">{_h(footer_text)}</p>')

    parts.append("</body></html>")
    return "\n".join(parts)


def _render_trend_v1(model: Dict[str, Any], css: str) -> str:
    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', '研究趋势报告'))}</title>",
        f"<style>{css}</style>",
        "</head><body>",
        f"<h1>{_h(model.get('h1', '研究趋势报告'))}</h1>",
    ]
    meta_parts: List[str] = []
    if model.get("timestamp"):
        meta_parts.append(f"生成时间: {model['timestamp']}")
    if model.get("date_range"):
        meta_parts.append(f"时间范围: {model['date_range']}")
    if model.get("sort_label"):
        meta_parts.append(f"排序: {model['sort_label']}")
    if meta_parts:
        parts.append(f'<p class="meta">{_h(" | ".join(meta_parts))}</p>')

    issues = model.get("issues")
    if issues and (issues.get("items") or issues.get("intro")):
        parts.append(
            f'<section class="task-issues" role="note"><h2>{_h(issues.get("heading") or "任务未完成")}</h2>'
        )
        if issues.get("intro"):
            parts.append(f"<p>{_h(issues['intro'])}</p>")
        if issues.get("items"):
            parts.append("<ul>" + "".join(f"<li>{_h(i)}</li>" for i in issues["items"]) + "</ul>")
        parts.append("</section>")

    stats = model.get("stats") or {}
    parts.append('<div class="stats-bar">')
    parts.append(
        f'<div class="stat"><div class="num">{int(stats.get("total_papers", len(model.get("papers") or [])))}</div>'
        '<div class="label">论文总数</div></div>'
    )
    parts.append(
        f'<div class="stat"><div class="num">{int(stats.get("keyword_count", len(model.get("keywords") or [])))}</div>'
        '<div class="label">搜索关键词</div></div>'
    )
    parts.append(
        f'<div class="stat"><div class="num">{int(stats.get("dimension_count", len((model.get("trend_section") or {}).get("cards") or [])))}</div>'
        '<div class="label">分析维度</div></div>'
    )
    parts.append("</div>")

    def _render_trend_analysis_block() -> str:
        section = model.get("trend_section") or {}
        cards = section.get("cards") or []
        if not cards:
            return ""
        heading = str(section.get("heading") or "研究趋势分析")
        mdl = str(section.get("model") or "").strip()
        badge = f'<span class="model-badge">{_h(mdl)}</span>' if mdl else ""
        chunks = [f'<div class="trend-section"><div class="trend-section-header"><h2>{_h(heading)}</h2>{badge}</div>']
        for item in cards:
            chunks.append(
                f'<div class="trend-card"><h3 class="trend-card-title">{_h(item.get("title", ""))}</h3>'
                f'<div class="analysis-content">{item.get("body_html", "")}</div></div>'
            )
        chunks.append("</div>")
        return "".join(chunks)

    def _render_papers_block() -> str:
        chunks = [f"<h2>{_h(model.get('papers_heading') or '论文列表')}</h2>"]
        for paper in model.get("papers") or []:
            idx = str(paper.get("index") or "")
            title = str(paper.get("title") or "")
            title_display = f"{idx}. {title}" if idx else title
            url = str(paper.get("url") or "").strip()
            card = ['<div class="card pass">']
            if url:
                card.append(
                    f'<div class="card-title"><a href="{_h(url)}" target="_blank" '
                    f'rel="noopener noreferrer">{_h(title_display)}</a></div>'
                )
            else:
                card.append(f'<div class="card-title">{_h(title_display)}</div>')
            if paper.get("authors"):
                card.append(f'<div class="field"><span class="field-label">作者:</span> {_h(paper["authors"])}</div>')
            if paper.get("date"):
                card.append(f'<div class="field"><span class="field-label">日期:</span> {_h(paper["date"])}</div>')
            if paper.get("categories"):
                card.append(f'<div class="field"><span class="field-label">分类:</span> {_h(paper["categories"])}</div>')
            ai_summary = paper.get("ai_summary")
            if ai_summary and ai_summary.get("body_html"):
                mdl = str(ai_summary.get("model") or "").strip()
                badge = f'<span class="model-badge">{_h(mdl)}</span>' if mdl else ""
                card.append(
                    f'<div class="tldr"><div class="tldr-meta"><strong>AI 摘要</strong>{badge}</div>'
                    f'<div class="tldr-body">{ai_summary["body_html"]}</div></div>'
                )
            if paper.get("abstract_html"):
                card.append(
                    f'<details><summary>Abstract</summary><div class="analysis-content">{paper["abstract_html"]}</div></details>'
                )
            card.append("</div>")
            chunks.append("".join(card))
        return "\n".join(chunks)

    if model.get("analysis_position") == "beginning":
        block = _render_trend_analysis_block()
        if block:
            parts.append(block)
        parts.append(_render_papers_block())
    else:
        parts.append(_render_papers_block())
        block = _render_trend_analysis_block()
        if block:
            parts.append(block)

    if model.get("token_usage"):
        parts.append(render_token_usage_v1_trend(model["token_usage"]))

    footer_text = str(model.get("footer_text") or "").strip()
    if footer_text:
        parts.append(f'<p class="meta" style="margin-top:40px;text-align:center;">{_h(footer_text)}</p>')

    parts.append("</body></html>")
    return "\n".join(parts)


# ==================== Keyword Trend Report Renderer (V2 & V1) ====================


def render_keyword_trend_report_html(model: Dict[str, Any], template_version: str = "v2") -> str:
    version = normalize_template_version(template_version)
    css = load_report_css_text(version, report_kind="keyword_trend")
    if version == "v1":
        return _render_keyword_trend_v1(model, css)
    return _render_keyword_trend_v2(model, css)


def _render_keyword_trend_v2(model: Dict[str, Any], css: str) -> str:
    keywords = list(model.get("keywords") or [])
    kw_count = int(model.get("keyword_count", len(keywords)))
    top1_count = int(model.get("top1_count", keywords[0]["count"] if keywords else 0))
    total_papers = int(model.get("total_papers", sum(int(k.get("count", 0)) for k in keywords)))
    top1_pct = (top1_count / total_papers * 100.0) if total_papers > 0 else 0.0
    max_count = max((int(k.get("count", 0)) for k in keywords), default=1) or 1

    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN" data-report-template="v2" data-report-kind="keyword_trend" data-theme="light"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', '关键词趋势分析报告'))}</title>",
        f'<style id="adr-report-style">{css}</style>',
        "</head><body>",
    ]

    report_date = str(model.get("report_date") or "").strip()
    period_text = str(model.get("period_text") or "").strip()
    meta_chips: List[str] = []
    if report_date:
        meta_chips.append(
            f'<span class="nr-meta-chip" data-meta="report_date">{_ICO_CLOCK}<span>{_h(report_date)}</span></span>'
        )
    if period_text:
        meta_chips.append(
            f'<span class="nr-meta-chip is-accent" data-meta="period">{_ICO_CALENDAR}<strong>{_h(period_text)}</strong></span>'
        )

    parts.append('<div class="nr-head-plain">')
    parts.append(f"<h1>{_h(model.get('h1') or '关键词趋势分析报告')}</h1>")
    if meta_chips:
        parts.append(f'<div class="nr-head-meta tabular">{"".join(meta_chips)}</div>')
    parts.append("</div>")

    # Three-card summary header
    parts.append('<div class="nr-tri-grid tabular">')
    parts.append(
        '<div class="nr-tri-card">'
        '<div class="nr-tri-label">关键词</div>'
        f'<div class="nr-tri-val">{kw_count}</div>'
        "</div>"
    )
    if keywords:
        parts.append(
            '<div class="nr-tri-card is-accent">'
            '<div class="nr-tri-label">Top 1 论文数</div>'
            f'<div class="nr-tri-val">{top1_count} <small>{top1_pct:.1f}%</small></div>'
            f'<div class="nr-tri-bar" aria-hidden="true"><i style="width:{min(100.0, top1_pct):.1f}%;"></i></div>'
            "</div>"
        )
        parts.append(
            '<div class="nr-tri-card">'
            '<div class="nr-tri-label">总论文数</div>'
            f'<div class="nr-tri-val">{total_papers}</div>'
            "</div>"
        )
    parts.append("</div>")

    # Multi-color palette horizontal ranking bars
    if keywords:
        parts.append(f"<h2>{_h(model.get('ranking_heading') or '热门关键词排名')}</h2>")
        parts.append('<div class="nr-trend-card"><div class="nr-kw-bar-list">')
        for idx, item in enumerate(keywords, 1):
            rank = int(item.get("rank") or idx)
            color = str(item.get("color") or KEYWORD_COLOR_PALETTE[(idx - 1) % len(KEYWORD_COLOR_PALETTE)])
            kw = str(item.get("keyword") or "")
            count = int(item.get("count", 0))
            category = str(item.get("category") or "-")
            pct = count / max_count * 100.0 if max_count > 0 else 0.0
            parts.append(
                f'<div class="nr-kw-bar-row" data-rank="{rank}" data-color="{_h(color)}" '
                f'data-keyword="{_h(kw)}" data-count="{count}" data-category="{_h(category)}">'
                '<div class="nr-kw-bar-meta">'
                f'<span class="nr-color-dot" style="background:{_h(color)};"></span>'
                f'<span class="nr-kw-rank tabular">{rank}</span>'
                f'<span class="nr-kw-name" title="{_h(kw)}">{_h(kw)}</span>'
                "</div>"
                '<div class="nr-kw-track">'
                f'<div class="nr-kw-fill" style="width:{pct:.1f}%;background:{_h(color)};"></div>'
                "</div>"
                f'<span class="nr-kw-count tabular">{count}</span>'
                "</div>"
            )
        parts.append("</div></div>")

    # Multi-color palette weekly heatmap matrix
    periods = list(model.get("periods") or [])
    trend_rows = list(model.get("trend_rows") or [])
    if periods and trend_rows:
        parts.append(f"<h2>{_h(model.get('trend_heading') or '关键词趋势变化')}</h2>")
        parts.append('<div class="nr-trend-card nr-heat-card"><table class="nr-heat-table tabular">')
        ths = "".join(f"<th>{_h(p)}</th>" for p in periods)
        parts.append(f"<thead><tr><th>关键词</th>{ths}</tr></thead><tbody>")
        for idx, row in enumerate(trend_rows):
            color = str(row.get("color") or KEYWORD_COLOR_PALETTE[idx % len(KEYWORD_COLOR_PALETTE)])
            rgb = _hex_to_rgb(color)
            kw = str(row.get("keyword") or "")
            counts = [int(c) for c in (row.get("counts") or [])]
            max_p = max(counts) if counts else 0
            light_ink_cls = " is-light-ink" if color.lower() in _LIGHT_INK_COLORS else ""
            cells: List[str] = []
            for count in counts:
                if max_p > 0 and count > 0:
                    alpha = min(count / max_p * 0.76 + 0.14, 0.88)
                    border_alpha = min(alpha + 0.12, 0.95)
                    level_cls = " is-high" if alpha >= 0.62 else (" is-mid" if alpha >= 0.45 else "")
                    cells.append(
                        f'<td><span class="nr-heat-tile is-filled{level_cls}{light_ink_cls}" '
                        f'style="--tile-rgb:{rgb};--tile-alpha:{alpha:.2f};--tile-border:{border_alpha:.2f};">'
                        f"{count}</span></td>"
                    )
                else:
                    cells.append(f'<td><span class="nr-heat-tile">{count}</span></td>')
            parts.append(
                f'<tr data-color="{_h(color)}">'
                f'<td><span class="nr-color-dot" style="background:{_h(color)};margin-right:8px;vertical-align:middle;"></span>'
                f"<strong>{_h(kw)}</strong></td>"
                f'{"".join(cells)}</tr>'
            )
        parts.append("</tbody></table></div>")

    footer_text = str(model.get("footer_text") or "").strip()
    if footer_text:
        parts.append(f'<p class="nr-footer-meta">{_h(footer_text)}</p>')

    parts.append("</body></html>")
    return "\n".join(parts)


def _render_keyword_trend_v1(model: Dict[str, Any], css: str) -> str:
    keywords = list(model.get("keywords") or [])
    kw_count = int(model.get("keyword_count", len(keywords)))
    top1_count = int(model.get("top1_count", keywords[0]["count"] if keywords else 0))
    total_papers = int(model.get("total_papers", sum(int(k.get("count", 0)) for k in keywords)))
    max_count = max((int(k.get("count", 0)) for k in keywords), default=1) or 1

    parts: List[str] = [
        "<!DOCTYPE html>",
        '<html lang="zh-CN"><head>',
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f"<title>{_h(model.get('title_tag', '关键词趋势分析报告'))}</title>",
        f"<style>{css}</style>",
        "</head><body>",
        f"<h1>{_h(model.get('h1') or '关键词趋势分析报告')}</h1>",
    ]
    meta_bits: List[str] = []
    if model.get("report_date"):
        meta_bits.append(f"生成日期: {model['report_date']}")
    if model.get("period_text"):
        meta_bits.append(f"统计周期: {model['period_text']}")
    meta_bits.append(f"关键词数量: {kw_count} 个")
    parts.append(f'<p class="meta">{_h(" | ".join(meta_bits))}</p>')

    parts.append('<div class="stats-bar">')
    parts.append(f'<div class="stat"><div class="num">{kw_count}</div><div class="label">关键词</div></div>')
    if keywords:
        parts.append(
            f'<div class="stat"><div class="num">{top1_count}</div><div class="label">Top 1 论文数</div></div>'
        )
        parts.append(
            f'<div class="stat"><div class="num">{total_papers}</div><div class="label">总论文数</div></div>'
        )
    parts.append("</div>")

    if keywords:
        parts.append(f"<h2>{_h(model.get('ranking_heading') or '热门关键词排名')}</h2>")
        parts.append('<div class="bar-chart">')
        for idx, item in enumerate(keywords, 1):
            color = str(item.get("color") or KEYWORD_COLOR_PALETTE[(idx - 1) % len(KEYWORD_COLOR_PALETTE)])
            count = int(item.get("count", 0))
            pct = count / max_count * 100.0 if max_count > 0 else 0.0
            parts.append('<div class="bar-row">')
            parts.append(
                f'<div class="bar-label"><span class="color-dot" style="background:{_h(color)};"></span>'
                f'<span class="bar-num">{idx}</span></div>'
            )
            parts.append(
                f'<div class="bar-track"><div class="bar-fill" style="width:{pct:.1f}%;background:{_h(color)};"></div></div>'
            )
            parts.append(f'<div class="bar-count">{count}</div>')
            parts.append("</div>")
        parts.append("</div>")

        parts.append(f"<h3>{_h(model.get('legend_heading') or '图例说明')}</h3>")
        parts.append('<table class="legend-table">')
        parts.append("<thead><tr><th>#</th><th>颜色</th><th>关键词</th><th>论文数</th><th>类别</th></tr></thead><tbody>")
        for idx, item in enumerate(keywords, 1):
            color = str(item.get("color") or KEYWORD_COLOR_PALETTE[(idx - 1) % len(KEYWORD_COLOR_PALETTE)])
            category = str(item.get("category") or "-")
            parts.append(
                f"<tr><td>{idx}</td>"
                f'<td><span class="color-badge" style="background:{_h(color)};"></span></td>'
                f"<td>{_h(item.get('keyword', ''))}</td>"
                f"<td>{int(item.get('count', 0))}</td>"
                f"<td>{_h(category)}</td></tr>"
            )
        parts.append("</tbody></table>")

    periods = list(model.get("periods") or [])
    trend_rows = list(model.get("trend_rows") or [])
    if periods and trend_rows:
        parts.append(f"<h2>{_h(model.get('trend_heading') or '关键词趋势变化')}</h2>")
        ths = "".join(f"<th>{_h(p)}</th>" for p in periods)
        table_parts = [f'<div style="overflow-x:auto;"><table class="trend-table"><thead><tr><th>关键词</th>{ths}</tr></thead><tbody>']
        for idx, row in enumerate(trend_rows):
            color = str(row.get("color") or KEYWORD_COLOR_PALETTE[idx % len(KEYWORD_COLOR_PALETTE)])
            rgb = _hex_to_rgb(color)
            counts = [int(c) for c in (row.get("counts") or [])]
            max_p = max(counts) if counts else 0
            row_html = f'<tr><td><span class="color-dot" style="background:{_h(color)};"></span> {_h(row.get("keyword", ""))}</td>'
            for count in counts:
                if max_p > 0 and count > 0:
                    alpha = min(count / max_p * 0.8 + 0.1, 0.9)
                    row_html += f'<td style="background:rgba({rgb},{alpha:.2f});">{count}</td>'
                else:
                    row_html += f"<td>{count}</td>"
            row_html += "</tr>"
            table_parts.append(row_html)
        table_parts.append("</tbody></table></div>")
        parts.append("\n".join(table_parts))

    footer_text = str(model.get("footer_text") or "").strip()
    if footer_text:
        parts.append(f'<p class="meta" style="margin-top:40px;text-align:center;">{_h(footer_text)}</p>')

    parts.append("</body></html>")
    return "\n".join(parts)


# ==================== Detection & Lossless Parsing ====================


def _report_root_tag(html_text: str) -> str:
    match = re.match(
        r"\ufeff?\s*(?:(?:<!doctype\s+html\b[^>]*>|<!--.*?-->)\s*)*(<html\b[^>]*>)",
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    return match.group(1) if match else ""


def detect_report_template_version(html_text: str) -> Optional[str]:
    """Detect whether an HTML report uses v2 or v1 template."""
    text = str(html_text or "")
    root = _report_root_tag(text)
    version = _attr_value(root, "data-report-template").lower()
    if version in HTML_REPORT_TEMPLATE_VERSIONS:
        return version
    if root and "<body" in text.lower():
        if re.search(r'<style id="adr-report-style">', text, re.IGNORECASE):
            return "v2"
        return "v1"
    return None


def detect_report_kind(html_text: str, path: Optional[Path] = None) -> Optional[str]:
    """Identify the report family from its markup. The path is accepted for compatibility."""
    text = str(html_text or "")
    root = _report_root_tag(text)
    if not root:
        return None

    kind = _attr_value(root, "data-report-kind").lower()
    version = _attr_value(root, "data-report-template").lower()
    if kind in {"daily", "trend", "keyword_trend"} and version in HTML_REPORT_TEMPLATE_VERSIONS:
        return kind

    body = re.sub(
        r"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1>",
        "",
        _extract_body_inner(text),
        flags=re.IGNORECASE | re.DOTALL,
    )
    summaries = _extract_balanced_blocks(
        body, re.compile(r'<div class="(?:stats-bar|nr-tri-grid)(?: [^"]*)?">', re.IGNORECASE)
    )
    labels = set()
    if summaries:
        labels = {
            _strip_tags(label)
            for label in re.findall(
                r'<div class="(?:label|nr-tri-label)">(.*?)</div>',
                summaries[0][2],
                re.IGNORECASE | re.DOTALL,
            )
        }

    if {"Total", "Qualified", "Pass Rate"} <= labels or {"Qualified / Total", "Pass Rate"} <= labels:
        return "daily"
    if {"论文总数", "搜索关键词", "分析维度"} <= labels:
        return "trend"

    heading = re.search(r"<h1>(.*?)</h1>", body, re.IGNORECASE | re.DOTALL)
    title = _strip_tags(heading.group(1)) if heading else ""
    if title == "关键词趋势分析报告" and (
        "关键词" in labels or re.search(r'<table class="(?:legend-table|trend-table)">', body, re.IGNORECASE)
    ):
        return "keyword_trend"
    if title.startswith("研究趋势报告") and re.search(r'<div class="trend-section">', body, re.IGNORECASE):
        return "trend"
    if title.lower().endswith(("research report", "supplement report)")) and re.search(
        r'<div class="card (?:pass|fail)">\s*<div class="card-title">', body, re.IGNORECASE
    ):
        return "daily"
    return None


def _extract_balanced_blocks(text: str, open_pattern: re.Pattern[str], tag_name: str = "div") -> List[Tuple[int, int, str]]:
    """Extract balanced ``<tag_name ...>...</tag_name>`` spans matching ``open_pattern``."""
    token_re = re.compile(rf"</?{tag_name}\b[^>]*>", re.IGNORECASE)
    results: List[Tuple[int, int, str]] = []
    cursor = 0
    for match in open_pattern.finditer(text):
        if match.start() < cursor:
            continue
        depth = 0
        end = None
        for tok in token_re.finditer(text, match.start()):
            if tok.group(0).startswith("</"):
                depth -= 1
                if depth == 0:
                    end = tok.end()
                    break
            else:
                depth += 1
        if end is None:
            continue
        results.append((match.start(), end, text[match.start() : end]))
        cursor = end
    return results


def _extract_body_inner(html_text: str) -> str:
    match = re.search(r"<body\b[^>]*>(.*?)</body>", html_text, re.IGNORECASE | re.DOTALL)
    return match.group(1) if match else html_text


def _extract_title_tag(html_text: str) -> str:
    match = re.search(r"<title>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
    return html.unescape(match.group(1)).strip() if match else ""


def _extract_katex_head(html_text: str) -> str:
    # Never copy arbitrary <script> or <link> tags from archived HTML into
    # converted reports; always emit the pinned, SRI-verified KaTeX head tags.
    del html_text
    return DEFAULT_KATEX_HEAD_HTML


def _parse_token_usage_from_html(body: str) -> Optional[Dict[str, Any]]:
    # V2 token card
    v2_cards = _extract_balanced_blocks(
        body, re.compile(r'<div\b[^>]*\bclass="[^"]*\bnr-token-card\b[^"]*"[^>]*>', re.IGNORECASE), "div"
    )
    if v2_cards:
        block = v2_cards[-1][2]
        open_tag = block[: block.find(">") + 1]
        total = _parse_int(_attr_value(open_tag, "data-total"))
        prompt = _parse_int(_attr_value(open_tag, "data-prompt"))
        cached = _parse_int(_attr_value(open_tag, "data-cached"))
        completion = _parse_int(_attr_value(open_tag, "data-completion"))
        has_cached = _attr_value(open_tag, "data-has-cached") != "0"
        by_model = _parse_token_model_table(block)
        return {
            "total": total,
            "prompt": prompt,
            "cached_prompt": cached,
            "completion": completion,
            "has_cached": has_cached,
            "by_model": by_model,
        }

    # V1 token paragraph (+ optional model table right after)
    m = re.search(
        r"<p\b[^>]*>\s*Token 消耗:\s*<strong[^>]*>([\d,]+)</strong>\s*tokens（(.*?)）\s*</p>(.*)",
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if not m:
        return None
    total = _parse_int(m.group(1))
    detail = _strip_tags(m.group(2))
    rest = m.group(3)

    m3 = re.search(r"普通输入\s*([\d,]+)\s*/\s*缓存输入\s*([\d,]+)\s*/\s*输出\s*([\d,]+)", detail)
    m2 = re.search(r"输入\s*([\d,]+)\s*/\s*输出\s*([\d,]+)", detail)
    if m3:
        prompt, cached, completion = _parse_int(m3.group(1)), _parse_int(m3.group(2)), _parse_int(m3.group(3))
        has_cached = True
    elif m2:
        prompt, cached, completion = _parse_int(m2.group(1)), 0, _parse_int(m2.group(2))
        has_cached = False
    else:
        prompt, cached, completion, has_cached = 0, 0, 0, True

    by_model = _parse_token_model_table(rest)
    return {
        "total": total,
        "prompt": prompt,
        "cached_prompt": cached,
        "completion": completion,
        "has_cached": has_cached,
        "by_model": by_model,
    }


def _parse_token_model_table(fragment: str) -> List[Dict[str, Any]]:
    tbl = re.search(r"<table\b[^>]*>(.*?)</table>", fragment, re.IGNORECASE | re.DOTALL)
    if not tbl:
        return []
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", tbl.group(1), re.IGNORECASE | re.DOTALL)
    parsed: List[Dict[str, Any]] = []
    for row_html in rows:
        cells = [_strip_tags(c) for c in re.findall(r"<td\b[^>]*>(.*?)</td>", row_html, re.IGNORECASE | re.DOTALL)]
        if len(cells) == 5:
            parsed.append(
                {
                    "model": cells[0],
                    "prompt": _parse_int(cells[1]),
                    "cached_prompt": _parse_int(cells[2]),
                    "completion": _parse_int(cells[3]),
                    "total": _parse_int(cells[4]),
                }
            )
        elif len(cells) == 4:
            parsed.append(
                {
                    "model": cells[0],
                    "prompt": _parse_int(cells[1]),
                    "cached_prompt": 0,
                    "completion": _parse_int(cells[2]),
                    "total": _parse_int(cells[3]),
                }
            )
    return parsed


def _attr_value(tag_html: str, attr_name: str) -> str:
    match = re.search(
        rf'\b{re.escape(attr_name)}=(?:"([^"]*)"|\'([^\']*)\')',
        tag_html,
        re.IGNORECASE,
    )
    if not match:
        return ""
    return html.unescape(match.group(1) if match.group(1) is not None else match.group(2))


def _parse_score_details_html(content_html: str) -> Tuple[List[Dict[str, Any]], str]:
    tbl = re.search(r"<table\b[^>]*>(.*?)</table>", content_html, re.IGNORECASE | re.DOTALL)
    if not tbl:
        return [], ""
    rows_out: List[Dict[str, Any]] = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", tbl.group(1), re.IGNORECASE | re.DOTALL):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.IGNORECASE | re.DOTALL)
        if len(cells) != 4:
            continue
        label = _strip_tags(cells[0])
        weight = _strip_tags(cells[1])
        rel = _strip_tags(cells[2])
        score = _strip_tags(cells[3])

        kind = "pos"
        pct = 0.0
        if label.startswith("不关注：") or weight.startswith("-"):
            kind = "neg"
        elif weight == "-" or rel.startswith("+") or "作者" in label:
            kind = "bonus"

        rel_match = re.search(r"([\d.]+)\s*/\s*([\d.]+)", rel)
        if rel_match:
            denom = float(rel_match.group(2)) or 10.0
            pct = max(0.0, min(100.0, float(rel_match.group(1)) / denom * 100.0))

        rows_out.append(
            {
                "label": label,
                "weight": weight,
                "relevance": rel,
                "score": score,
                "kind": kind,
                "pct": pct,
            }
        )

    reasoning = ""
    rm = re.search(r"<p\b[^>]*>\s*<strong>\s*评分理由[:：]\s*</strong>\s*(.*?)</p>", content_html, re.IGNORECASE | re.DOTALL)
    if rm:
        reasoning = rm.group(1).strip()
    return rows_out, reasoning


def _parse_deep_analysis_html(content_html: str) -> List[Dict[str, Any]]:
    # V2 structured grid
    v2_items = _extract_balanced_blocks(
        content_html,
        re.compile(r'<div\b[^>]*\bclass="[^"]*\bnr-deep-item\b[^"]*"[^>]*>', re.IGNORECASE),
        "div",
    )
    if v2_items:
        parsed: List[Dict[str, Any]] = []
        for _, _, block in v2_items:
            lm = re.search(r'<div\b[^>]*\bclass="nr-deep-label"[^>]*>(.*?)</div>(.*)</div>\s*$', block, re.IGNORECASE | re.DOTALL)
            if lm:
                parsed.append({"label": _strip_tags(lm.group(1)), "body_html": lm.group(2).strip()})
        if parsed:
            return parsed

    # V1 flat paragraphs + lists
    items: List[Dict[str, Any]] = []
    pattern = re.compile(
        r"<p>\s*<strong>([^<]+?)(?::|：)</strong>\s*(.*?)</p>(\s*<ul>.*?</ul>)?",
        re.IGNORECASE | re.DOTALL,
    )
    pos = 0
    for m in pattern.finditer(content_html):
        if content_html[pos : m.start()].strip():
            # Unexpected non-matching structure; fall back to preserving raw body_html
            return []
        label = html.unescape(m.group(1)).strip()
        p_val = m.group(2).strip()
        ul_val = (m.group(3) or "").strip()
        if ul_val and not p_val:
            body_html = ul_val
        elif ul_val:
            body_html = f"<p>{p_val}</p>{ul_val}"
        else:
            body_html = f"<p>{p_val}</p>"
        items.append({"label": label, "body_html": body_html})
        pos = m.end()
    if items and not content_html[pos:].strip():
        return items
    return []


def _parse_details_blocks(card_html: str) -> List[Dict[str, Any]]:
    details_out: List[Dict[str, Any]] = []
    pattern = re.compile(
        r"<details(?P<attrs>[^>]*)>\s*<summary>(?P<summary>.*?)</summary>\s*"
        r'<div\b[^>]*\bclass="[^"]*\banalysis-content\b[^"]*"[^>]*>(?P<content>.*?)</div>\s*</details>',
        re.IGNORECASE | re.DOTALL,
    )
    for m in pattern.finditer(card_html):
        attrs = m.group("attrs") or ""
        summary = _strip_tags(m.group("summary"))
        content = m.group("content").strip()
        is_open = bool(re.search(r"\bopen\b", attrs, re.IGNORECASE))
        fold_kind = _attr_value(attrs, "data-fold") or _fold_kind_for_summary(summary)
        entry: Dict[str, Any] = {
            "summary": summary,
            "open": is_open,
            "kind": fold_kind,
            "body_html": content,
        }
        if summary == "评分详情":
            rows, reasoning = _parse_score_details_html(content)
            if rows:
                entry["score_rows"] = rows
                entry["reasoning_html"] = reasoning
        elif summary == "关键词":
            chips = re.findall(r'<span\b[^>]*\bclass="nr-kw-chip"[^>]*>(.*?)</span>', content, re.IGNORECASE | re.DOTALL)
            if chips:
                kws = [_strip_tags(c) for c in chips if _strip_tags(c)]
            else:
                kws = [item.strip() for item in _strip_tags(content).split(",") if item.strip()]
            if kws:
                entry["keywords"] = kws
        elif summary.startswith("深度分析"):
            deep_items = _parse_deep_analysis_html(content)
            if deep_items:
                entry["deep_items"] = deep_items
        details_out.append(entry)
    return details_out


def _parse_policy_meta(policy_text: str) -> Tuple[str, str]:
    text = str(policy_text or "").strip()
    m_core = re.match(r"Core relevance threshold:\s*(.+)$", text, re.IGNORECASE)
    if m_core:
        return "Core threshold", m_core.group(1).strip()
    m_pass = re.match(r"Passing score:\s*(.+)$", text, re.IGNORECASE)
    if m_pass:
        return "Passing score", m_pass.group(1).strip()
    return "", ""


def parse_daily_report_html(html_text: str) -> Optional[Dict[str, Any]]:
    """Parse either V1 or V2 daily/supplement HTML report into a canonical model."""
    body = _extract_body_inner(html_text)
    h1_m = re.search(r"<h1>(.*?)</h1>", body, re.IGNORECASE | re.DOTALL)
    if not h1_m:
        return None
    h1 = _strip_tags(h1_m.group(1))
    version = detect_report_template_version(html_text) or "v1"

    generated_at = ""
    policy_label_text = ""
    policy_chip_label = ""
    policy_value = ""
    qualified_only_note = ""
    empty_qualified_note = ""

    if version == "v2":
        chips = re.findall(r'<span\b[^>]*\bclass="[^"]*\bnr-meta-chip\b[^"]*"[^>]*>.*?</span>', body, re.IGNORECASE | re.DOTALL)
        for chip in chips:
            raw_policy = _attr_value(chip, "data-policy-raw")
            if raw_policy:
                policy_label_text = raw_policy
                policy_chip_label, policy_value = _parse_policy_meta(raw_policy)
                if not policy_chip_label:
                    lbl_m = re.search(r'<span class="nr-meta-chip-label">(.*?)</span>\s*<strong>(.*?)</strong>', chip, re.S)
                    if lbl_m:
                        policy_chip_label = _strip_tags(lbl_m.group(1))
                        policy_value = _strip_tags(lbl_m.group(2))
            elif not generated_at:
                generated_at = _strip_tags(chip)
    else:
        meta_m = re.search(r'<p class="meta">(.*?)</p>', body, re.IGNORECASE | re.DOTALL)
        if meta_m:
            meta_text = _strip_tags(meta_m.group(1))
            gm = re.search(r"Generated:\s*([^|]+)", meta_text)
            if gm:
                generated_at = gm.group(1).strip()
            parts_split = [p.strip() for p in meta_text.split("|")]
            if len(parts_split) >= 2:
                policy_label_text = parts_split[1]
                policy_chip_label, policy_value = _parse_policy_meta(policy_label_text)

    for mp in re.findall(r'<p class="meta">(.*?)</p>', body, re.IGNORECASE | re.DOTALL):
        mt = _strip_tags(mp)
        if mt.startswith("Showing qualified papers only:"):
            qualified_only_note = mt
        elif mt.startswith("No papers met the passing score."):
            empty_qualified_note = mt

    # Stats
    stats: Dict[str, Any] = {"total": 0, "qualified": 0, "analyzed": None, "pass_rate": "0%"}
    if version == "v2":
        tri_cards = _extract_balanced_blocks(
            body, re.compile(r'<div\b[^>]*\bclass="[^"]*\bnr-tri-card\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        for _, _, cblock in tri_cards:
            lbl_m = re.search(r'<div class="nr-tri-label">(.*?)</div>', cblock, re.S)
            val_m = re.search(r'<div class="nr-tri-val">(.*?)</div>', cblock, re.S)
            if not (lbl_m and val_m):
                continue
            lbl = _strip_tags(lbl_m.group(1))
            val = _strip_tags(val_m.group(1))
            if "Qualified" in lbl:
                m_qt = re.search(r"(\d+)\s*/\s*(\d+)", val)
                if m_qt:
                    stats["qualified"] = int(m_qt.group(1))
                    stats["total"] = int(m_qt.group(2))
            elif "Pass Rate" in lbl:
                stats["pass_rate"] = val.strip()
            elif "Analyzed" in lbl:
                m_an = re.search(r"(\d+)", val)
                if m_an:
                    stats["analyzed"] = int(m_an.group(1))
    else:
        for num_raw, lbl_raw in re.findall(
            r'<div class="stat[^"]*">\s*<div class="num">(.*?)</div>\s*<div class="label">(.*?)</div>\s*</div>',
            body,
            re.IGNORECASE | re.DOTALL,
        ):
            lbl = _strip_tags(lbl_raw)
            num = _strip_tags(num_raw)
            if lbl == "Total":
                stats["total"] = _parse_int(num)
            elif lbl == "Qualified":
                stats["qualified"] = _parse_int(num)
            elif lbl == "Analyzed":
                stats["analyzed"] = _parse_int(num)
            elif lbl == "Pass Rate":
                stats["pass_rate"] = num

    h2_m = re.search(r"<h2>(.*?)</h2>", body, re.IGNORECASE | re.DOTALL)
    papers_heading = _strip_tags(h2_m.group(1)) if h2_m else "Papers"

    # Paper cards
    card_blocks = _extract_balanced_blocks(
        body, re.compile(r'<div\b[^>]*\bclass="[^"]*\bcard\s+(?:pass|fail)\b[^"]*"[^>]*>', re.IGNORECASE), "div"
    )
    cards: List[Dict[str, Any]] = []
    for _, _, chunk in card_blocks:
        open_tag = chunk[: chunk.find(">") + 1]
        passed = bool(re.search(r'\bpass\b', open_tag))

        # Title + URL + optional V1 revision-label
        title_blocks = _extract_balanced_blocks(
            chunk, re.compile(r'<div\b[^>]*\bclass="[^"]*\bcard-title\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        url = ""
        title_raw = ""
        revision_full = ""
        if title_blocks:
            tblock = title_blocks[0][2]
            rev_m = re.search(r'<span class="revision-label">(.*?)</span>', tblock, re.IGNORECASE | re.DOTALL)
            if rev_m:
                revision_full = _strip_tags(rev_m.group(1))
            a_m = re.search(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', tblock, re.IGNORECASE | re.DOTALL)
            if a_m:
                url = html.unescape(a_m.group(1)).strip()
                title_raw = _strip_tags(a_m.group(2))
            else:
                cleaned = re.sub(r'<span class="(?:revision-label|badge[^"]*)">.*?</span>', "", tblock, flags=re.S)
                title_raw = _strip_tags(cleaned)

        idx = ""
        title = title_raw
        idx_m = re.match(r"^(\d+)\.\s*(.*)$", title_raw)
        if idx_m:
            idx, title = idx_m.group(1), idx_m.group(2).strip()

        authors = ""
        published = ""
        ver = ""
        extra_fields: List[Tuple[str, str]] = []
        score: Dict[str, Any] = {}
        zotero_adj: Optional[Dict[str, str]] = None

        if version == "v2":
            # Row 2 meta items
            meta_blocks = _extract_balanced_blocks(
                chunk, re.compile(r'<div\b[^>]*\bclass="[^"]*\bnr-meta-row\b[^"]*"[^>]*>', re.IGNORECASE), "div"
            )
            if meta_blocks:
                mrow = meta_blocks[0][2]
                for fm in re.finditer(
                    r'<span\b[^>]*\bdata-meta-field="([^"]+)"[^>]*>.*?</strong>\s*(.*?)</span>',
                    mrow,
                    re.IGNORECASE | re.DOTALL,
                ):
                    flabel = html.unescape(fm.group(1)).strip()
                    fval_html = fm.group(2).strip()
                    fval = _strip_tags(fval_html)
                    if flabel == "Authors":
                        authors = fval
                    elif flabel == "Published":
                        published = fval
                    elif flabel == "Version":
                        ver = fval
                    else:
                        extra_fields.append((flabel, fval_html))
                rev_pill_m = re.search(
                    r'<span\b[^>]*\bclass="[^"]*\bnr-revision-pill\b[^"]*"[^>]*>', mrow, re.IGNORECASE
                )
                if rev_pill_m:
                    revision_full = _attr_value(rev_pill_m.group(0), "data-revision-full") or _attr_value(
                        rev_pill_m.group(0), "title"
                    )

            # Row 3 score row
            score_row_m = re.search(
                r'<div\b[^>]*\bclass="[^"]*\bnr-score-row\b[^"]*"[^>]*>', chunk, re.IGNORECASE
            )
            if score_row_m:
                stag = score_row_m.group(0)
                strat = _attr_value(stag, "data-score-strategy")
                if strat == "v2":
                    score = {
                        "strategy": "v2",
                        "relevance": _attr_value(stag, "data-relevance"),
                        "threshold": _attr_value(stag, "data-threshold"),
                        "ranking": _attr_value(stag, "data-ranking"),
                        "strong": _attr_value(stag, "data-strong"),
                        "strong_min": _attr_value(stag, "data-strong-min"),
                    }
                elif strat == "v1":
                    score = {
                        "strategy": "v1",
                        "total": _attr_value(stag, "data-total-score"),
                        "passing": _attr_value(stag, "data-passing-score"),
                    }
                z_adj = _attr_value(stag, "data-zotero-adj")
                if z_adj:
                    zotero_adj = {
                        "adjustment": z_adj,
                        "ranking": _attr_value(stag, "data-zotero-ranking") or score.get("ranking", ""),
                    }
        else:
            # V1 .field rows
            for fm in re.finditer(
                r'<div class="field"><span class="field-label">([^<]+):</span>\s*(.*?)</div>',
                chunk,
                re.IGNORECASE | re.DOTALL,
            ):
                flabel = html.unescape(fm.group(1)).strip()
                fval_html = fm.group(2).strip()
                fval = _strip_tags(fval_html)
                if flabel == "Core relevance":
                    cm = re.search(r"([\d.]+)\s*/\s*([\d.]+)", fval)
                    rm = re.search(r"Ranking:\s*([+-]?[\d.]+)", fval)
                    sm = re.search(r"Strong core match:\s*([\d.]+)\s*/\s*([\d.]+)", fval)
                    score = {
                        "strategy": "v2",
                        "relevance": cm.group(1) if cm else "",
                        "threshold": cm.group(2) if cm else "",
                        "ranking": rm.group(1) if rm else "",
                        "strong": sm.group(1) if sm else "",
                        "strong_min": sm.group(2) if sm else "",
                    }
                elif flabel == "Score":
                    sm = re.search(r"([+-]?[\d.]+)\s*/\s*([+-]?[\d.]+)", fval)
                    score = {
                        "strategy": "v1",
                        "total": sm.group(1) if sm else "",
                        "passing": sm.group(2) if sm else "",
                    }
                elif flabel == "Zotero ranking adjustment":
                    am = re.search(r"([+-]?[\d.]+)", fval)
                    rm = re.search(r"Ranking:\s*([+-]?[\d.]+)", fval)
                    if am:
                        zotero_adj = {
                            "adjustment": am.group(1),
                            "ranking": rm.group(1) if rm else "",
                        }
                elif flabel == "Authors":
                    authors = fval
                elif flabel == "Published":
                    published = fval
                elif flabel == "Version":
                    ver = fval
                else:
                    extra_fields.append((flabel, fval_html))

        # TL;DR blocks
        tldrs: List[Dict[str, str]] = []
        tldr_blocks = _extract_balanced_blocks(
            chunk, re.compile(r'<div\b[^>]*\bclass="[^"]*\btldr\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        for _, _, tblock in tldr_blocks:
            v2_m = re.search(
                r'<div class="nr-tldr-head">(.*?)</div>\s*<div class="nr-tldr-body">(.*?)</div>\s*</div>\s*$',
                tblock,
                re.IGNORECASE | re.DOTALL,
            )
            if v2_m:
                t_label = _strip_tags(v2_m.group(1)).rstrip(":：")
                t_body = v2_m.group(2).strip()
            else:
                v1_m = re.search(
                    r"<div[^>]*>\s*<strong>(.*?)</strong>\s*(.*?)</div>\s*$",
                    tblock,
                    re.IGNORECASE | re.DOTALL,
                )
                if not v1_m:
                    continue
                t_label = _strip_tags(v1_m.group(1)).rstrip(":：")
                t_body = v1_m.group(2).strip()
            t_kind = "ss" if "semantic scholar" in t_label.lower() else "llm"
            tldrs.append({"kind": t_kind, "label": t_label, "body_html": t_body})

        details = _parse_details_blocks(chunk)
        cards.append(
            {
                "passed": passed,
                "index": idx,
                "title": title,
                "url": url,
                "revision_full": revision_full,
                "revision_compact": parse_revision_compact(revision_full),
                "score": score,
                "zotero_adjustment": zotero_adj,
                "authors": authors,
                "published": published,
                "version": ver,
                "extra_fields": extra_fields,
                "tldrs": tldrs,
                "details": details,
            }
        )

    return {
        "title_tag": _extract_title_tag(html_text),
        "h1": h1,
        "generated_at": generated_at,
        "policy_label_text": policy_label_text,
        "policy_chip_label": policy_chip_label,
        "policy_value": policy_value,
        "qualified_only_note": qualified_only_note,
        "empty_qualified_note": empty_qualified_note,
        "stats": stats,
        "papers_heading": papers_heading,
        "cards": cards,
        "token_usage": _parse_token_usage_from_html(body),
        "katex_head_html": _extract_katex_head(html_text),
    }


def parse_trend_report_html(html_text: str) -> Optional[Dict[str, Any]]:
    """Parse either V1 or V2 research trend HTML report into a canonical model."""
    body = _extract_body_inner(html_text)
    h1_m = re.search(r"<h1>(.*?)</h1>", body, re.IGNORECASE | re.DOTALL)
    if not h1_m:
        return None
    h1 = _strip_tags(h1_m.group(1))
    version = detect_report_template_version(html_text) or "v1"

    keywords: List[str] = []
    kw_m = re.search(r"—\s*(.+)$", h1)
    if kw_m:
        keywords = [k.strip() for k in kw_m.group(1).split(",") if k.strip()]

    timestamp = ""
    date_range = ""
    sort_label = ""
    if version == "v2":
        for chip in re.findall(r'<span\b[^>]*\bclass="[^"]*\bnr-meta-chip\b[^"]*"[^>]*>.*?</span>', body, re.IGNORECASE | re.DOTALL):
            kind = _attr_value(chip, "data-meta")
            val = _strip_tags(chip)
            if kind == "timestamp":
                timestamp = val
            elif kind == "date_range":
                date_range = val
            elif kind == "sort":
                sort_label = val
    else:
        meta_m = re.search(r'<p class="meta">(.*?)</p>', body, re.IGNORECASE | re.DOTALL)
        if meta_m:
            mt = _strip_tags(meta_m.group(1))
            tm = re.search(r"生成时间:\s*([^|]+)", mt)
            dm = re.search(r"时间范围:\s*([^|]+)", mt)
            sm = re.search(r"排序:\s*([^|]+)", mt)
            timestamp = tm.group(1).strip() if tm else ""
            date_range = dm.group(1).strip() if dm else ""
            sort_label = sm.group(1).strip() if sm else ""

    # Task issues banner
    issues: Optional[Dict[str, Any]] = None
    iss_m = re.search(
        r'<section\b[^>]*\bclass="[^"]*\b(?:task-issues|nr-issue-banner)\b[^"]*"[^>]*>(.*?)</section>',
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if iss_m:
        ib = iss_m.group(1)
        ih_m = re.search(r"<h[23]>(.*?)</h[23]>", ib, re.S)
        ip_m = re.search(r"<p>(.*?)</p>", ib, re.S)
        items = [_strip_tags(li) for li in re.findall(r"<li>(.*?)</li>", ib, re.S)]
        issues = {
            "heading": _strip_tags(ih_m.group(1)) if ih_m else "任务未完成",
            "intro": _strip_tags(ip_m.group(1)) if ip_m else "",
            "items": items,
        }

    # Section ordering
    trend_blocks = _extract_balanced_blocks(
        body, re.compile(r'<div\b[^>]*\bclass="[^"]*\btrend-section\b[^"]*"[^>]*>', re.IGNORECASE), "div"
    )
    papers_h2_m = re.search(r"<h2>\s*(论文列表[^<]*)\s*</h2>", body, re.IGNORECASE)
    papers_heading = _strip_tags(papers_h2_m.group(1)) if papers_h2_m else "论文列表"
    analysis_position = "end"
    if trend_blocks and papers_h2_m and trend_blocks[0][0] < papers_h2_m.start():
        analysis_position = "beginning"

    # Parse trend analysis section
    trend_section: Dict[str, Any] = {"heading": "研究趋势分析", "model": "", "cards": []}
    if trend_blocks:
        tsec = trend_blocks[0][2]
        mdl_m = re.search(r'<span\b[^>]*\bclass="[^"]*\b(?:model-badge|nr-model-badge)\b[^"]*"[^>]*>(.*?)</span>', tsec, re.S)
        if mdl_m:
            trend_section["model"] = _strip_tags(mdl_m.group(1))
        th2_m = re.search(r"<h2>(.*?)</h2>", tsec, re.S)
        if th2_m:
            h2_inner = re.sub(r'<span\b[^>]*\bclass="[^"]*\bnr-model-badge\b[^"]*"[^>]*>.*?</span>', "", th2_m.group(1), flags=re.S)
            trend_section["heading"] = _strip_tags(h2_inner) or "研究趋势分析"
        tcards = _extract_balanced_blocks(
            tsec, re.compile(r'<div\b[^>]*\bclass="[^"]*\b(?:trend-card|nr-trend-card)\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        for _, _, tc in tcards:
            ct_m = re.search(r"<h3[^>]*>(.*?)</h3>", tc, re.S)
            ac_blocks = _extract_balanced_blocks(
                tc, re.compile(r'<div\b[^>]*\bclass="[^"]*\banalysis-content\b[^"]*"[^>]*>', re.IGNORECASE), "div"
            )
            ac_inner = ""
            if ac_blocks:
                ac_html = ac_blocks[0][2]
                ac_inner = ac_html[ac_html.find(">") + 1 : ac_html.rfind("</div>")].strip()
            trend_section["cards"].append(
                {"title": _strip_tags(ct_m.group(1)) if ct_m else "", "body_html": ac_inner}
            )

    # Papers (match exact CSS class token "card", never "trend-card" / "nr-tri-card" / "nr-token-card")
    card_blocks = _extract_balanced_blocks(
        body,
        re.compile(r'<div\b[^>]*\bclass="(?:[^"]*\s)?card(?:\s[^"]*)?"[^>]*>', re.IGNORECASE),
        "div",
    )
    papers: List[Dict[str, Any]] = []
    for _, _, chunk in card_blocks:
        tblocks = _extract_balanced_blocks(
            chunk, re.compile(r'<div\b[^>]*\bclass="[^"]*\bcard-title\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        url = ""
        title_raw = ""
        if tblocks:
            tb = tblocks[0][2]
            a_m = re.search(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', tb, re.S)
            if a_m:
                url = html.unescape(a_m.group(1)).strip()
                title_raw = _strip_tags(a_m.group(2))
            else:
                title_raw = _strip_tags(tb)
        idx = ""
        title = title_raw
        idx_m = re.match(r"^(\d+)\.\s*(.*)$", title_raw)
        if idx_m:
            idx, title = idx_m.group(1), idx_m.group(2).strip()

        authors = ""
        pub_date = ""
        categories = ""
        if version == "v2":
            for fm in re.finditer(
                r'<span\b[^>]*\bdata-meta-field="([^"]+)"[^>]*>.*?</strong>\s*(.*?)</span>',
                chunk,
                re.IGNORECASE | re.DOTALL,
            ):
                lbl = html.unescape(fm.group(1)).strip()
                val = _strip_tags(fm.group(2))
                if lbl == "作者":
                    authors = val
                elif lbl == "日期":
                    pub_date = val
                elif lbl == "分类":
                    categories = val
        else:
            for fm in re.finditer(
                r'<div class="field"><span class="field-label">([^<]+):</span>\s*(.*?)</div>',
                chunk,
                re.IGNORECASE | re.DOTALL,
            ):
                lbl = html.unescape(fm.group(1)).strip()
                val = _strip_tags(fm.group(2))
                if lbl == "作者":
                    authors = val
                elif lbl == "日期":
                    pub_date = val
                elif lbl == "分类":
                    categories = val

        ai_summary: Optional[Dict[str, str]] = None
        tldr_blocks = _extract_balanced_blocks(
            chunk, re.compile(r'<div\b[^>]*\bclass="[^"]*\btldr\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        )
        if tldr_blocks:
            tb = tldr_blocks[0][2]
            mdl_m = re.search(r'<span\b[^>]*\bclass="[^"]*\b(?:model-badge|nr-model-badge)\b[^"]*"[^>]*>(.*?)</span>', tb, re.S)
            body_m = re.search(r'<div\b[^>]*\bclass="(?:tldr-body|nr-tldr-body)"[^>]*>(.*?)</div>', tb, re.S)
            if body_m:
                ai_summary = {
                    "model": _strip_tags(mdl_m.group(1)) if mdl_m else "",
                    "body_html": body_m.group(1).strip(),
                }

        abstract_html = ""
        det_m = re.search(
            r'<details[^>]*>\s*<summary>\s*Abstract\s*</summary>\s*'
            r'<div\b[^>]*\bclass="[^"]*\banalysis-content\b[^"]*"[^>]*>(.*?)</div>\s*</details>',
            chunk,
            re.IGNORECASE | re.DOTALL,
        )
        if det_m:
            abstract_html = det_m.group(1).strip()

        papers.append(
            {
                "index": idx,
                "url": url,
                "title": title,
                "authors": authors,
                "date": pub_date,
                "categories": categories,
                "ai_summary": ai_summary,
                "abstract_html": abstract_html,
            }
        )

    # Stats
    stats = {
        "total_papers": len(papers),
        "keyword_count": len(keywords),
        "dimension_count": len(trend_section["cards"]),
    }
    if version == "v1":
        for num_raw, lbl_raw in re.findall(
            r'<div class="stat[^"]*">\s*<div class="num">(.*?)</div>\s*<div class="label">(.*?)</div>\s*</div>',
            body,
            re.IGNORECASE | re.DOTALL,
        ):
            lbl = _strip_tags(lbl_raw)
            if lbl == "论文总数":
                stats["total_papers"] = _parse_int(num_raw)
            elif lbl == "搜索关键词":
                stats["keyword_count"] = _parse_int(num_raw)
            elif lbl == "分析维度":
                stats["dimension_count"] = _parse_int(num_raw)
    else:
        for _, _, cblock in _extract_balanced_blocks(
            body, re.compile(r'<div\b[^>]*\bclass="[^"]*\bnr-tri-card\b[^"]*"[^>]*>', re.IGNORECASE), "div"
        ):
            lbl_m = re.search(r'<div class="nr-tri-label">(.*?)</div>', cblock, re.S)
            val_m = re.search(r'<div class="nr-tri-val">(.*?)</div>', cblock, re.S)
            if not (lbl_m and val_m):
                continue
            lbl = _strip_tags(lbl_m.group(1))
            if lbl == "论文总数":
                stats["total_papers"] = _parse_int(val_m.group(1))
            elif lbl == "搜索关键词":
                stats["keyword_count"] = _parse_int(val_m.group(1))
            elif lbl == "分析维度":
                stats["dimension_count"] = _parse_int(val_m.group(1))

    footer_text = ""
    fm = re.search(
        r'<p\b[^>]*\bclass="[^"]*\b(?:nr-footer-meta|meta)\b[^"]*"[^>]*>(由 ArXiv Daily Researcher[^<]*)</p>',
        body,
        re.IGNORECASE,
    )
    if fm:
        footer_text = _strip_tags(fm.group(1))

    return {
        "title_tag": _extract_title_tag(html_text),
        "h1": h1,
        "timestamp": timestamp,
        "date_range": date_range,
        "sort_label": sort_label,
        "keywords": keywords,
        "issues": issues,
        "stats": stats,
        "analysis_position": analysis_position,
        "papers_heading": papers_heading,
        "papers": papers,
        "trend_section": trend_section,
        "token_usage": _parse_token_usage_from_html(body),
        "footer_text": footer_text,
    }


def parse_keyword_trend_report_html(html_text: str) -> Optional[Dict[str, Any]]:
    """Parse either V1 or V2 keyword trend HTML report into a canonical model."""
    body = _extract_body_inner(html_text)
    h1_m = re.search(r"<h1>(.*?)</h1>", body, re.IGNORECASE | re.DOTALL)
    if not h1_m:
        return None
    h1 = _strip_tags(h1_m.group(1))
    version = detect_report_template_version(html_text) or "v1"

    report_date = ""
    period_text = ""
    if version == "v2":
        for chip in re.findall(r'<span\b[^>]*\bclass="[^"]*\bnr-meta-chip\b[^"]*"[^>]*>.*?</span>', body, re.IGNORECASE | re.DOTALL):
            kind = _attr_value(chip, "data-meta")
            val = _strip_tags(chip)
            if kind == "report_date":
                report_date = val
            elif kind == "period":
                period_text = val
    else:
        meta_m = re.search(r'<p class="meta">(.*?)</p>', body, re.IGNORECASE | re.DOTALL)
        if meta_m:
            mt = _strip_tags(meta_m.group(1))
            dm = re.search(r"生成日期:\s*([^|]+)", mt)
            pm = re.search(r"统计周期:\s*([^|]+)", mt)
            report_date = dm.group(1).strip() if dm else ""
            period_text = pm.group(1).strip() if pm else ""

    keywords: List[Dict[str, Any]] = []
    if version == "v2":
        for m in re.finditer(r'<div\b[^>]*\bclass="nr-kw-bar-row"[^>]*>', body, re.IGNORECASE):
            tag = m.group(0)
            keywords.append(
                {
                    "rank": _parse_int(_attr_value(tag, "data-rank"), len(keywords) + 1),
                    "color": _attr_value(tag, "data-color") or KEYWORD_COLOR_PALETTE[len(keywords) % len(KEYWORD_COLOR_PALETTE)],
                    "keyword": _attr_value(tag, "data-keyword"),
                    "count": _parse_int(_attr_value(tag, "data-count")),
                    "category": _attr_value(tag, "data-category") or "-",
                }
            )
    else:
        lt_m = re.search(r'<table class="legend-table">(.*?)</table>', body, re.IGNORECASE | re.DOTALL)
        if lt_m:
            tbody_m = re.search(r"<tbody>(.*?)</tbody>", lt_m.group(1), re.IGNORECASE | re.DOTALL)
            tbody = tbody_m.group(1) if tbody_m else lt_m.group(1)
            for tr in re.findall(r"<tr>(.*?)</tr>", tbody, re.IGNORECASE | re.DOTALL):
                tds = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.IGNORECASE | re.DOTALL)
                if len(tds) < 4:
                    continue
                cm = re.search(r"background:\s*([^;\"']+)", tds[1], re.IGNORECASE)
                color = cm.group(1).strip() if cm else KEYWORD_COLOR_PALETTE[len(keywords) % len(KEYWORD_COLOR_PALETTE)]
                keywords.append(
                    {
                        "rank": _parse_int(_strip_tags(tds[0]), len(keywords) + 1),
                        "color": color,
                        "keyword": _strip_tags(tds[2]),
                        "count": _parse_int(_strip_tags(tds[3])),
                        "category": _strip_tags(tds[4]) if len(tds) >= 5 else "-",
                    }
                )

    # Trend heatmap table
    periods: List[str] = []
    trend_rows: List[Dict[str, Any]] = []
    ht_m = re.search(
        r'<table\b[^>]*\bclass="[^"]*\b(?:trend-table|nr-heat-table)\b[^"]*"[^>]*>(.*?)</table>',
        body,
        re.IGNORECASE | re.DOTALL,
    )
    if ht_m:
        ht = ht_m.group(1)
        thead_m = re.search(r"<thead>(.*?)</thead>", ht, re.IGNORECASE | re.DOTALL)
        if thead_m:
            ths = [_strip_tags(th) for th in re.findall(r"<th[^>]*>(.*?)</th>", thead_m.group(1), re.S)]
            periods = ths[1:] if len(ths) > 1 else []
        tbody_m = re.search(r"<tbody>(.*?)</tbody>", ht, re.IGNORECASE | re.DOTALL)
        tbody = tbody_m.group(1) if tbody_m else ""
        for tr_m in re.finditer(r"<tr([^>]*)>(.*?)</tr>", tbody, re.IGNORECASE | re.DOTALL):
            tr_attrs = tr_m.group(1) or ""
            tds = re.findall(r"<td[^>]*>(.*?)</td>", tr_m.group(2), re.IGNORECASE | re.DOTALL)
            if not tds:
                continue
            color = _attr_value(tr_attrs, "data-color")
            if not color:
                cm = re.search(r"background:\s*([^;\"']+)", tds[0], re.IGNORECASE)
                color = cm.group(1).strip() if cm else KEYWORD_COLOR_PALETTE[len(trend_rows) % len(KEYWORD_COLOR_PALETTE)]
            kw = _strip_tags(tds[0])
            counts = [_parse_int(_strip_tags(c)) for c in tds[1:]]
            trend_rows.append({"color": color, "keyword": kw, "counts": counts})

    kw_count = len(keywords)
    top1_count = keywords[0]["count"] if keywords else 0
    total_papers = sum(int(k.get("count", 0)) for k in keywords)
    if version == "v1":
        for num_raw, lbl_raw in re.findall(
            r'<div class="stat[^"]*">\s*<div class="num">(.*?)</div>\s*<div class="label">(.*?)</div>\s*</div>',
            body,
            re.IGNORECASE | re.DOTALL,
        ):
            lbl = _strip_tags(lbl_raw)
            if lbl == "关键词":
                kw_count = _parse_int(num_raw)
            elif lbl == "Top 1 论文数":
                top1_count = _parse_int(num_raw)
            elif lbl == "总论文数":
                total_papers = _parse_int(num_raw)

    footer_text = ""
    fm = re.search(
        r'<p\b[^>]*\bclass="[^"]*\b(?:nr-footer-meta|meta)\b[^"]*"[^>]*>(由 ArXiv Daily Researcher[^<]*)</p>',
        body,
        re.IGNORECASE,
    )
    if fm:
        footer_text = _strip_tags(fm.group(1))

    return {
        "title_tag": _extract_title_tag(html_text),
        "h1": h1,
        "report_date": report_date,
        "period_text": period_text,
        "keyword_count": kw_count,
        "top1_count": top1_count,
        "total_papers": total_papers,
        "ranking_heading": "热门关键词排名",
        "legend_heading": "图例说明",
        "trend_heading": "关键词趋势变化",
        "keywords": keywords,
        "periods": periods,
        "trend_rows": trend_rows,
        "footer_text": footer_text,
    }


def convert_report_html(
    html_text: str,
    target_version: str,
    *,
    path: Optional[Path] = None,
) -> Tuple[str, bool, Optional[str]]:
    """Convert one archived HTML report to ``target_version`` (``v1`` or ``v2``).

    Returns ``(updated_html, changed, report_kind)``.  Unsupported or non-report
    HTML files are left untouched with ``changed = False`` and
    ``report_kind = None``.
    """
    target = normalize_template_version(target_version)
    kind = detect_report_kind(html_text, path=path)
    if kind is None:
        return html_text, False, None

    if detect_report_template_version(html_text) == target:
        return html_text, False, kind

    if kind == "daily":
        model = parse_daily_report_html(html_text)
        if model is None:
            return html_text, False, None
        rendered = render_daily_report_html(model, target)
    elif kind == "trend":
        model = parse_trend_report_html(html_text)
        if model is None:
            return html_text, False, None
        rendered = render_trend_report_html(model, target)
    elif kind == "keyword_trend":
        model = parse_keyword_trend_report_html(html_text)
        if model is None:
            return html_text, False, None
        rendered = render_keyword_trend_report_html(model, target)
    else:
        return html_text, False, None

    return rendered, rendered != html_text, kind
