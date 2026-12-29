"""Standalone archived report HTML preparation and bounded LRU caching."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
import re
import sys
import threading

from . import backend, report_archive


_REPORT_MATH_DELIMITERS = re.compile(r"\\[\[(]|\$\$|\$[^\s$<][^$\n<]{0,4096}\$")
_REPORT_KATEX_STYLESHEET = re.compile(r"(?:^|/)katex(?:\.min)?\.css(?:[?#].*)?$", re.IGNORECASE)
_REPORT_KATEX_ASSETS = "/assets/vendor/katex/0.19.1/"
_REPORT_VIEW_CACHE_MAX_BYTES = 16 * 1024 * 1024
_REPORT_VIEW_CACHE_MAX_ENTRIES = 4


@dataclass(frozen=True, slots=True)
class _StandaloneReportDocument:
    html: str
    asset_position: int
    has_math: bool


_REPORT_VIEW_CACHE: OrderedDict[tuple[Path, report_archive.Revision], _StandaloneReportDocument] = OrderedDict()
_REPORT_VIEW_CACHE_LOCK = threading.Lock()


class _StandaloneReportMarkup(HTMLParser):
    """Locate the head and legacy directives while preserving the report source."""

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=False)
        self.html = html
        self.asset_position = 0
        self.before_head = True
        self.removals: list[tuple[int, int]] = []
        self.line_offsets = [0, *(line.end() for line in re.finditer("\n", html))]
        self.feed(html)
        self.close()

    def _offset(self) -> int:
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def handle_decl(self, decl: str) -> None:
        if self.before_head and decl.lower().startswith("doctype"):
            self.asset_position = self._offset() + len(decl) + 3

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        start = self._offset()
        end = start + len(self.get_starttag_text() or "")
        if self.before_head and tag in {"html", "head"}:
            self.asset_position = end
        self.before_head = self.before_head and tag == "html"
        if tag not in {"base", "meta", "link"}:
            return
        attributes = dict(reversed(attrs))
        # The response owns navigation/referrer policy and the KaTeX version.
        if tag == "base" or (
            tag == "meta" and ("http-equiv" in attributes or (attributes.get("name") or "").lower() == "referrer")
        ) or (
            tag == "link" and _REPORT_KATEX_STYLESHEET.search(attributes.get("href") or "")
        ):
            self.removals.append((start, end))

    handle_startendtag = handle_starttag

    def document(self) -> _StandaloneReportDocument:
        parts = []
        last = 0
        asset_position = self.asset_position
        for start, end in sorted(self.removals):
            parts.append(self.html[last:start])
            last = end
            if start < self.asset_position:
                asset_position -= min(end, self.asset_position) - start
        parts.append(self.html[last:])
        html = "".join(parts)
        return _StandaloneReportDocument(html, asset_position, bool(_REPORT_MATH_DELIMITERS.search(html)))


def _standalone_report_document(path: Path, *, parser_cls=_StandaloneReportMarkup) -> _StandaloneReportDocument:
    try:
        with report_archive.directory_fd(None, path.parts[1:-1]) as folder:
            artifact = report_archive.artifact_at(folder, (path.name,))
            if artifact is None:
                raise backend.ModernWebUIError("报告文件不存在。")
            key = (path, artifact.stamp)
            with report_archive.open_artifact(folder, artifact.parts, artifact.stamp) as report:
                with _REPORT_VIEW_CACHE_LOCK:
                    cached = _REPORT_VIEW_CACHE.get(key)
                    if cached is not None:
                        _REPORT_VIEW_CACHE.move_to_end(key)
                        return cached
                html = report.read().decode("utf-8-sig", errors="replace")
    except report_archive.ArtifactChanged as exc:
        raise backend.ModernWebUIError("报告文件正在更新，请刷新后重试。") from exc
    except OSError as exc:
        raise backend.ModernWebUIError("报告文件暂时无法读取。") from exc

    document = parser_cls(html).document()
    if sys.getsizeof(document.html) <= _REPORT_VIEW_CACHE_MAX_BYTES:
        with _REPORT_VIEW_CACHE_LOCK:
            _REPORT_VIEW_CACHE[key] = document
            _REPORT_VIEW_CACHE.move_to_end(key)
            while (
                len(_REPORT_VIEW_CACHE) > _REPORT_VIEW_CACHE_MAX_ENTRIES
                or sum(sys.getsizeof(entry.html) for entry in _REPORT_VIEW_CACHE.values()) > _REPORT_VIEW_CACHE_MAX_BYTES
            ):
                _REPORT_VIEW_CACHE.popitem(last=False)
    return document


def _standalone_report_body(token: str, nonce: str, *, parser_cls=_StandaloneReportMarkup) -> str:
    path, _ = backend.report_file(token)
    document = _standalone_report_document(path, parser_cls=parser_cls)
    if not document.has_math:
        return document.html
    math_assets = (
        f'<link rel="stylesheet" href="{_REPORT_KATEX_ASSETS}katex.min.css" crossorigin="anonymous">'
        f'<script defer nonce="{nonce}" src="{_REPORT_KATEX_ASSETS}katex.min.js"></script>'
        f'<script defer nonce="{nonce}" src="{_REPORT_KATEX_ASSETS}contrib/auto-render.min.js"></script>'
        f'<script defer nonce="{nonce}" src="/assets/report-preview-math.js"></script>'
    )
    position = document.asset_position
    return document.html[:position] + math_assets + document.html[position:]
