"""Shared visual tokens, SVG icons, KaTeX head tags, and CSS loaders for HTML reports."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

HTML_REPORT_TEMPLATE_VERSIONS = ("v1", "v2")
DEFAULT_HTML_REPORT_TEMPLATE_VERSION = "v2"


def normalize_template_version(version: object) -> str:
    """Validate and normalize a report template version (``v1`` or ``v2``)."""
    text = str(version or "").strip().lower()
    if text in HTML_REPORT_TEMPLATE_VERSIONS:
        return text
    raise ValueError(f"不支持的 HTML 报告模板版本: {version!r}（仅支持 v1 或 v2）")

_LIGHT_INK_COLORS = frozenset({"#f59e0b", "#84cc16", "#eab308", "#facc15"})

_ICO_CLOCK = (
    '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>'
)
_ICO_SLIDERS = (
    '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M4 7h16M4 17h16"/>'
    '<circle cx="15" cy="7" r="2.2" fill="var(--r-surface)"/>'
    '<circle cx="9" cy="17" r="2.2" fill="var(--r-surface)"/></svg>'
)
_ICO_CALENDAR = (
    '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="3" y="4" width="18" height="17" rx="2"/><path d="M8 2v4M16 2v4M3 10h18"/></svg>'
)
_ICO_SORT = (
    '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M7 4v16M3 16l4 4 4-4M14 7h7M14 12h5M14 17h3"/></svg>'
)
_ICO_CPU = (
    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/>'
    '<path d="M9 1v3M15 1v3M9 20v3M15 20v3M20 9h3M20 14h3M1 9h3M1 14h3"/></svg>'
)

DEFAULT_KATEX_HEAD_HTML = (
    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.19.1/dist/katex.min.css" '
    'integrity="sha384-WwGtaC6ywCHxA5cstpj/3+xIZvTez8dq2IcBQaXRkenHZ7FVVq1ZROtURwfbtTlG" '
    'crossorigin="anonymous">\n'
    '<script defer src="https://cdn.jsdelivr.net/npm/katex@0.19.1/dist/katex.min.js" '
    'integrity="sha384-a1WQdjRj162i159OYq041X6I4K8NenkrI09LlPmiHg0YOb7CR+wJOraXwK9abpnE" '
    'crossorigin="anonymous"></script>\n'
    '<script defer '
    'src="https://cdn.jsdelivr.net/npm/katex@0.19.1/dist/contrib/auto-render.min.js" '
    'integrity="sha384-bjyGPfbij8/NDKJhSGZNP/khQVgtHUE5exjm4Ydllo42FwIgYsdLO2lXGmRBf5Mz" '
    'crossorigin="anonymous" '
    'onload="renderMathInElement(document.body, {'
    "delimiters: [{left:'$$',right:'$$',display:true},{left:'$',right:'$',display:false}]"
    '})"></script>'
)

V1_KEYWORD_TREND_CSS = """
:root {
    --bg: #0f172a;
    --surface: #1e293b;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --accent: #38bdf8;
}
* { box-sizing: border-box; }
body {
    max-width: 1100px; margin: 0 auto; padding: 24px;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
    font-size: 14px; color: var(--text); background: var(--bg);
}
h1 { font-size: 1.8rem; color: var(--accent); margin-bottom: 4px; }
h2 {
    font-size: 1.3rem; color: var(--accent); margin: 28px 0 12px;
    border-bottom: 1px solid var(--border); padding-bottom: 6px;
}
h3 { font-size: 1.05rem; color: var(--muted); margin: 20px 0 8px; }
.meta { color: var(--muted); font-size: 0.85rem; margin: 4px 0 20px; }

/* 统计栏 */
.stats-bar { display: flex; gap: 16px; flex-wrap: wrap; margin: 16px 0 24px; }
.stat {
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 8px; padding: 12px 20px; text-align: center; min-width: 100px;
}
.stat .num { font-size: 1.8rem; font-weight: 700; color: var(--accent); }
.stat .label { font-size: 0.78rem; color: var(--muted); margin-top: 2px; }

/* 水平柱状图 */
.bar-chart { margin: 12px 0 20px; }
.bar-row { display: flex; align-items: center; gap: 8px; margin: 6px 0; }
.bar-label { display: flex; align-items: center; gap: 6px; min-width: 46px; }
.bar-num { font-weight: 600; font-size: 0.9rem; color: var(--muted); }
.color-dot {
    display: inline-block; width: 12px; height: 12px;
    border-radius: 50%; flex-shrink: 0;
}
.bar-track {
    flex: 1; background: var(--border); border-radius: 4px;
    height: 22px; overflow: hidden;
}
.bar-fill { height: 100%; border-radius: 4px; min-width: 2px; }
.bar-count { min-width: 40px; text-align: right; font-size: 0.9rem; color: var(--muted); }

/* 图例表格 */
.legend-table { width: 100%; border-collapse: collapse; font-size: 0.9rem; margin: 8px 0 20px; }
.legend-table th {
    background: var(--surface); padding: 8px 12px;
    text-align: left; border-bottom: 2px solid var(--border);
}
.legend-table td { padding: 7px 12px; border-bottom: 1px solid var(--border); }
.legend-table tr:hover td { background: var(--surface); }
.color-badge {
    display: inline-block; width: 20px; height: 14px;
    border-radius: 3px; vertical-align: middle;
}

/* 趋势热图表格 */
.trend-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; margin: 8px 0; }
.trend-table th {
    background: var(--surface); padding: 7px 10px;
    text-align: center; border-bottom: 2px solid var(--border);
    font-size: 0.8rem; white-space: nowrap;
}
.trend-table th:first-child { text-align: left; }
.trend-table td {
    padding: 6px 10px; border-bottom: 1px solid var(--border);
    text-align: center;
}
.trend-table td:first-child { text-align: left; min-width: 150px; white-space: nowrap; }
"""


def _templates_dir() -> Path:
    try:
        from config import settings

        return Path(settings.REPORT_TEMPLATES_DIR)
    except Exception:
        return Path(__file__).resolve().parents[2] / "configs" / "templates" / "reports"


def load_report_css_text(template_version: str, *, report_kind: str = "daily") -> str:
    """Load the stylesheet text for ``v1`` or ``v2`` reports."""
    version = normalize_template_version(template_version)
    if version == "v1" and report_kind == "keyword_trend":
        return V1_KEYWORD_TREND_CSS
    filename = "html_report_v2.css" if version == "v2" else "html_report.css"
    css_path = _templates_dir() / filename
    if css_path.is_file():
        return css_path.read_text(encoding="utf-8")
    try:
        from config import settings

        return settings.load_report_css(filename)
    except Exception:
        return ""
