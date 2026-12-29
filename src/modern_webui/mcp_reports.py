"""Find and read logical reports from the configured report archive."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import re
import shlex
import sqlite3
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Set
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from html.parser import HTMLParser
from itertools import chain, product
from pathlib import Path, PurePath
from stat import S_ISREG
from sys import getsizeof
from threading import Lock
from typing import Any

from jsonschema import Draft202012Validator
from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline

from utils.daily_research_store import DailyResearchStore
from utils.safe_markdown import LATEX_MATH_SPAN
from utils.supplement_report_migration import safe_report_source

from . import backend, report_archive
from .mcp_common import MAX_RESULT_BYTES, McpError, decode_cursor, encode_cursor, result_json, spec as _spec
from .mcp_report_index import ReportBodyIndex, open_index, trigram_query

_KINDS = ("daily", "supplement", "trend", "keyword_trend")
_FORMATS = ("markdown", "html", "manifest")
_SOURCE_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,127}$"
_DAY_PATTERN = r"^\d{4}-\d{2}-\d{2}$"
_ID_PATTERN = r"^r-[a-f0-9]{64}$"
_DATE = re.compile(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
_TIMESTAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2})[T _](\d{2})[:-](\d{2})[:-](\d{2})(?:_(\d{1,6}))?"
)
_MADE_AT = re.compile(r"(?:生成时间|生成日期|generated(?:\s+(?:at|on))?)\s*[:：]?\s*" + _TIMESTAMP.pattern, re.IGNORECASE)
_MARKED_SUPPLEMENT = re.compile(r"Supplement(?:[\s_-]+Report)?|补充报告", flags=re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+(?:[-_][^\W_]+)*", flags=re.UNICODE)
_HAS_CJK = re.compile(r"[\u2e80-\u9fff\uac00-\ud7ff\uf900-\ufaff\U00020000-\U0002fa1f]")

_HEADER_BYTES = 24 * 1024
_MAX_ARTIFACT_BYTES = 12 * 1024 * 1024
_SEARCH_BYTES_PER_PAGE = 96 * 1024 * 1024
_SEARCH_REPORTS_PER_PAGE = 3000
_METADATA_CACHE_LIMIT = 12_000
_CONTENT_CACHE_LIMIT = 256
_CONTENT_CACHE_BYTES = 64 * 1024 * 1024
_CATALOG_VIEW_LIMIT = 4
_RANKING_CACHE_LIMIT = 4
_SUPPLEMENT_CACHE_BYTES = 32 * 1024 * 1024
_EXTENSION_CASES = {
    fmt: tuple("".join(case) for case in product(*[
        (char.lower(), char.upper()) if char.isalpha() else (char,) for char in suffix
    ]))
    for fmt, suffix in report_archive.EXTENSIONS.items()
}


def _enum(*items: str) -> dict:
    return {"type": "string", "enum": list(items)}


def _array(items: dict, limit: int, *, required: bool = True) -> dict:
    return {"type": "array", "minItems": 1 if required else 0, "maxItems": limit, "uniqueItems": True, "items": items}


_LIMIT = {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}
_CURSOR = {"type": "string", "minLength": 1, "maxLength": 4096}
_WORDS = {"type": "string", "minLength": 1, "maxLength": 160, "pattern": r"\S"}
_SOURCE = {"type": "string", "pattern": _SOURCE_PATTERN}
_DAY = {"type": "string", "pattern": _DAY_PATTERN, "format": "date"}
_QUERY_TEXT = {"type": "string", "minLength": 1, "maxLength": 500, "pattern": r"\S"}
_TERMS_ARGS = {
    "query": {**_QUERY_TEXT, "description": "输入关键词；用双引号包住精确词组。"},
    "keywords": _array(_WORDS, 20),
    "phrases": _array(_WORDS, 20),
    "exclude": {**_array(_WORDS, 20), "description": "排除包含任一指定词或词组的报告。"},
    "match": _enum("all", "any"),
}
_TITLE_OR_BODY_QUERY = {
    "type": "object", "properties": _TERMS_ARGS, "additionalProperties": False,
    "anyOf": [{"required": [key]} for key in ("query", "keywords", "phrases", "exclude")],
}
_LIST_ARGS = {
    "kind": _enum(*_KINDS),
    "kinds": _array(_enum(*_KINDS), len(_KINDS)),
    "source": _SOURCE,
    "sources": _array(_SOURCE, 30),
    "run_id": {"type": "string", "minLength": 1, "maxLength": 256},
    "date_range": {
        "type": "object", "properties": {"from": _DAY, "to_exclusive": _DAY},
        "minProperties": 1, "additionalProperties": False,
    },
    "sort": _enum("date_desc", "date_asc", "title_asc", "relevance"),
    "limit": _LIMIT,
    "cursor": _CURSOR,
    **_TERMS_ARGS,
    "field": _enum("all", "title", "body"),
    "title": _TITLE_OR_BODY_QUERY,
    "body": _TITLE_OR_BODY_QUERY,
}
_READ_ARGS = {
    "report_id": {"type": "string", "pattern": _ID_PATTERN},
    "view": {**_enum("text", "markdown", "html_source", "manifest"), "default": "text"},
    "max_chars": {"type": "integer", "minimum": 1, "maximum": 16000, "default": 8000},
    "limit": _LIMIT,
    "cursor": _CURSOR,
}
TOOLS = [
    _spec(
        "list_reports", "检索归档报告", "按类型、来源、日期查询归档；支持标题和正文搜索、排序与分页。",
        "reports:read", _LIST_ARGS, group="reports",
    ),
    _spec(
        "search_reports", "高级搜索归档报告", "在标题、正文或两者中组合关键词、精确词组、全部或任一匹配与排除条件，并结合日期、来源和类型筛选。",
        "reports:read", _LIST_ARGS, group="reports",
    ),
    _spec(
        "read_report", "读取报告内容", "使用归档返回的报告编号分段读取 Markdown、可见文本、HTML 源文或分页论文清单。",
        "reports:read", _READ_ARGS, ("report_id",), group="reports",
    ),
]
_VALIDATORS = {tool["name"]: Draft202012Validator(tool["input_schema"]) for tool in TOOLS}


@dataclass
class _LogicalReport:
    report_id: str
    kind: str
    relative: tuple[str, ...]
    artifacts: dict[str, report_archive.Artifact]
    trend_metadata: report_archive.Artifact | None = None

    def signature(self) -> tuple:
        return tuple(sorted(self.artifacts.items())), self.trend_metadata


_METADATA_CACHE: OrderedDict[tuple, dict | None] = OrderedDict()
_CONTENT_CACHE: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()
_CONTENT_CACHE_WEIGHT = 0
_CACHE_LOCK = Lock()


def _archive_root() -> Path:
    # Take the configured root's lexical path so no symlink component is lost
    # before the descriptor-based walk.
    return backend.configured_reports_dir(follow_symlinks=False).absolute()


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def _stat_key(artifact: report_archive.Artifact | None):
    return (artifact.parts, artifact.stamp) if artifact else None


def _archive_generation(root_stamp: tuple[int, int], reports: dict) -> str:
    digest = hashlib.sha256(repr(root_stamp).encode())
    for report in sorted(reports.values(), key=lambda row: row.report_id):
        revision = [
            report.report_id,
            [(fmt, _stat_key(artifact)) for fmt, artifact in sorted(report.artifacts.items())],
            _stat_key(report.trend_metadata),
        ]
        digest.update(repr(revision).encode())
    return digest.hexdigest()


class _ArchiveCache:
    def __init__(self):
        self.lock = Lock()
        self.inventory: report_archive.Inventory | None = None
        self.reports: dict[str, _LogicalReport] = {}
        self.generation = "empty"
        self.catalog: _ArchiveCatalog | None = None


@lru_cache(maxsize=4)
def _archive_cache(root: Path) -> _ArchiveCache:
    return _ArchiveCache()


def _indexed_archive(root: Path, fd: int, *, refresh: bool = False) -> tuple[dict[str, _LogicalReport], str]:
    cached = _archive_cache(root)
    with cached.lock:
        inventory = report_archive.index_for(root).inventory(fd, refresh=refresh)
        if inventory.same_files(cached.inventory):
            return cached.reports, cached.generation
        reports = {}
        for kind, base, fmt in report_archive.LAYOUT:
            for artifact in inventory.artifacts(base):
                filename = Path(artifact.parts[-1])
                sidecar = report_archive.trend_sidecar(kind, fmt, filename.name)
                stem = filename.name[:-len("_metadata.json")] if sidecar else filename.stem
                relative = (*artifact.parts[len(base):-1], stem)
                report_id = "r-" + _stable_hash((kind, *relative))
                report = reports.setdefault(report_id, _LogicalReport(report_id, kind, relative, {}))
                if sidecar:
                    report.trend_metadata = artifact
                elif fmt not in report.artifacts or artifact.parts < report.artifacts[fmt].parts:
                    report.artifacts[fmt] = artifact
        cached.generation = _archive_generation(inventory.root_stamp, reports)
        cached.inventory = inventory
        cached.reports = reports
        return reports, cached.generation


def _current_report(root: Path, fd: int, report_id: str) -> _LogicalReport | None:
    # Report IDs are opaque hashes. Bootstrap the lookup from the inventory
    # when an ID has not been seen in this process.
    report = _archive_cache(root).reports.get(report_id)
    if report is None:
        archive, _ = _indexed_archive(root, fd)
        report = archive.get(report_id)
        if report is None:
            return None

    relative, stem = report.relative[:-1], report.relative[-1]
    current = _LogicalReport(report_id, report.kind, report.relative, {})
    for kind, base, fmt in report_archive.LAYOUT:
        if kind != report.kind:
            continue
        folder = (*base, *relative)
        try:
            with report_archive.directory_fd(fd, folder) as directory:
                # A known canonical file is the common case. Also resolve
                # legacy extension casing and siblings added since listing.
                known = report.artifacts.get(fmt)
                names = [stem + report_archive.EXTENSIONS[fmt]]
                if known and known.parts[-1] not in names:
                    names.insert(0, known.parts[-1])
                for name in (*names, *(stem + suffix for suffix in _EXTENSION_CASES[fmt])):
                    if artifact := report_archive.artifact_at(directory, (*folder, name)):
                        current.artifacts[fmt] = artifact
                        break
                if kind == "trend" and fmt == "markdown":
                    current.trend_metadata = report_archive.artifact_at(
                        directory, (*folder, f"{stem}_metadata.json"),
                    )
        except (FileNotFoundError, NotADirectoryError):
            continue
    return current if current.artifacts or current.trend_metadata else None


def _revision_error() -> McpError:
    return McpError("STALE_CURSOR", "归档已更新，请从第一页重新读取。", True)


@contextmanager
def _open_report_artifact(root: int, artifact: report_archive.Artifact):
    try:
        with report_archive.open_artifact(root, artifact.parts, artifact.stamp) as stream:
            yield stream
    except (FileNotFoundError, NotADirectoryError, report_archive.ArtifactChanged):
        raise _revision_error() from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise _revision_error() from None
        raise McpError("ARCHIVE_UNAVAILABLE", "报告文件暂时无法读取。", True) from None


def _read_bytes(root: int, artifact: report_archive.Artifact, limit: int, *, prefix: bool = False) -> bytes:
    if not prefix and artifact.size > limit:
        raise McpError("REPORT_TOO_LARGE", "报告文件超过读取上限。", max_bytes=limit)
    with _open_report_artifact(root, artifact) as stream:
        data = stream.read(limit if prefix else limit + 1)
    if not prefix and len(data) > limit:
        raise McpError("REPORT_TOO_LARGE", "报告文件超过读取上限。", max_bytes=limit)
    return data


def _content_weight(value: str | dict) -> int:
    # Python strings may use several bytes per character. Walk the parsed JSON
    # containers as well, stopping once the value exceeds the cache capacity.
    weight = 0
    pending = [iter((value,))]
    while pending and weight <= _CONTENT_CACHE_BYTES:
        try:
            item = next(pending[-1])
        except StopIteration:
            pending.pop()
            continue
        weight += getsizeof(item)
        if isinstance(item, dict):
            pending.append(chain(item, item.values()))
        elif isinstance(item, list):
            pending.append(iter(item))
    return weight


def _report_content(root: int, artifact: report_archive.Artifact, view: str, load: Callable[[], Any]) -> Any:
    global _CONTENT_CACHE_WEIGHT
    key = artifact, view
    with _CACHE_LOCK:
        cached = _CONTENT_CACHE.get(key)
        if cached is not None:
            _CONTENT_CACHE.move_to_end(key)
    if cached is not None:
        # Retain the descriptor-based access and revision check on every read.
        with _open_report_artifact(root, artifact):
            return cached[0]

    value = load()
    weight = _content_weight(value)
    if weight <= _CONTENT_CACHE_BYTES:
        with _CACHE_LOCK:
            if key not in _CONTENT_CACHE:
                _CONTENT_CACHE[key] = value, weight
                _CONTENT_CACHE_WEIGHT += weight
                while len(_CONTENT_CACHE) > _CONTENT_CACHE_LIMIT or _CONTENT_CACHE_WEIGHT > _CONTENT_CACHE_BYTES:
                    _, (_, removed_weight) = _CONTENT_CACHE.popitem(last=False)
                    _CONTENT_CACHE_WEIGHT -= removed_weight
    return value


def _preserve_markdown_math(state: StateInline, silent: bool) -> bool:
    match = LATEX_MATH_SPAN.match(state.src, state.pos, state.posMax)
    if match is None:
        return False
    if not silent:
        state.push("text", "", 0).content = match[0]
    state.pos = match.end()
    return True


_REPORT_MARKDOWN = MarkdownIt("commonmark").enable(("table", "strikethrough"))
_REPORT_MARKDOWN.inline.ruler.before("escape", "report_math", _preserve_markdown_math)
# Render only to the text projector below. The destination is never emitted.
_REPORT_MARKDOWN.validateLink = lambda _url: True
_SPACE = re.compile(r"\s+")
_MARKDOWN_FIRST_HEADING = re.compile(r"^ {0,3}#(?:[ \t]|$)")


def _inline_text(value: str) -> str:
    if "$" not in value and "\\(" not in value and "\\[" not in value:
        return " ".join(value.split())
    parts = []
    end = 0
    for match in LATEX_MATH_SPAN.finditer(value):
        parts.extend((_SPACE.sub(" ", value[end:match.start()]), match[0]))
        end = match.end()
    parts.append(_SPACE.sub(" ", value[end:]))
    return "".join(parts).strip()


class _VisibleHTML(HTMLParser):
    _BLOCK = frozenset({
        "article", "aside", "blockquote", "br", "caption", "dd", "details", "div", "dl", "dt",
        "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr",
        "li", "main", "p", "pre", "section", "summary", "table", "tr", "ul", "ol",
    })
    _HIDE = frozenset({"script", "style", "template", "svg", "noscript", "iframe", "object"})
    _VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})

    def __init__(self, *, include_heading: bool, project_body: bool):
        super().__init__(convert_charrefs=True)
        self.include_heading = include_heading
        self.project_body = project_body
        self.blocks: list[str] = []
        self.parts: list[str] = []
        self.heading: list[str] = []
        self.title: list[str] = []
        self.hidden: tuple[str, int] | None = None
        self.in_head = False
        self.preformatted = False
        self.capture: str | None = None

    def _flush(self) -> None:
        value = "".join(self.parts)
        self.parts.clear()
        line = value.rstrip("\n") if self.preformatted else _inline_text(value)
        if line:
            self.blocks.append(line)

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            if tag == self.hidden[0]:
                self.hidden = (tag, self.hidden[1] + 1)
            return
        attr = dict(attrs)
        if tag in self._HIDE or ("hidden" in attr and tag not in self._VOID):
            self.hidden = (tag, 1)
            return
        if tag == "head":
            self.in_head = True
        elif tag == "title" and not self.title:
            self.capture = tag
        elif tag == "h1" and not self.heading:
            self.capture = tag
        if not self.project_body or self.in_head or "hidden" in attr:
            return
        if tag in self._BLOCK and not self.preformatted:
            self._flush()
        if tag == "pre":
            self.preformatted = True
        if tag in {"td", "th"}:
            self.parts.append(" ")
        elif tag == "img" and attr.get("alt"):
            self.handle_data(attr["alt"])

    def handle_endtag(self, tag):
        if self.hidden:
            hidden, depth = self.hidden
            if tag == hidden:
                self.hidden = (hidden, depth - 1) if depth > 1 else None
            return
        if self.capture == tag:
            self.capture = None
        if tag == "head":
            self.in_head = False
        if self.project_body and not self.in_head and (tag == "pre" or (tag in self._BLOCK and not self.preformatted)):
            self._flush()
        if tag == "pre":
            self.preformatted = False

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_data(self, text):
        if self.hidden:
            return
        if self.capture == "title":
            self.title.append(text)
            return
        if self.capture == "h1":
            self.heading.append(text)
            if not self.include_heading:
                return
        if self.project_body and not self.in_head:
            self.parts.append(text)

    def report_title(self) -> str:
        return _plain("".join(self.heading or self.title), 500)

    def body(self) -> str:
        self._flush()
        return "\n".join(self.blocks)


def _visible_report(value: str, fmt: str, *, include_heading: bool, project_body: bool = True) -> _VisibleHTML:
    parser = _VisibleHTML(include_heading=include_heading, project_body=project_body)
    parser.feed(_REPORT_MARKDOWN.render(value) if fmt == "markdown" else value)
    parser.close()
    return parser


def _plain(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value[: limit * 4].split())[:limit]
    # JSON input can represent unpaired surrogates even in a UTF-8 file.
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _text_header(value: str, fmt: str, *, need_timestamp: bool) -> tuple[str, str | None]:
    if fmt == "markdown" and not need_timestamp:
        # Generated reports open with a single-line title. Parsing its inline
        # markup is enough when the filename or manifest already gives a date.
        first_line = value.partition("\n")[0]
        heading = _MARKDOWN_FIRST_HEADING.match(first_line)
        if heading and "[" not in first_line and first_line[heading.end():].strip(" #\t"):
            value = first_line
    report = _visible_report(value, fmt, include_heading=False, project_body=need_timestamp)
    timestamp = _match_timestamp(_MADE_AT.search(report.body())) if need_timestamp else None
    return report.report_title(), timestamp


def _valid_date(value: Any) -> str | None:
    if not isinstance(value, str) or not re.fullmatch(_DAY_PATTERN, value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _best_timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def _match_timestamp(match: re.Match | None) -> str | None:
    if match is None:
        return None
    day, hours, minutes, seconds, micros = match.groups()
    fraction = f".{micros}" if micros else ""
    return _best_timestamp(f"{day}T{hours}:{minutes}:{seconds}{fraction}")


def _read_metadata_object(text: str, wanted: set[str]) -> dict:
    """Read top-level report metadata ahead of the potentially large paper array."""
    decoder = json.JSONDecoder()
    offset = len(text) - len(text.lstrip())
    if text[offset:offset + 1] != "{":
        return {}
    offset += 1
    result = {}
    while offset < len(text) and not wanted <= result.keys():
        try:
            key, end = decoder.raw_decode(text, offset + len(text[offset:]) - len(text[offset:].lstrip()))
            tail = text[end:].lstrip()
            if not isinstance(key, str) or not tail.startswith(":") or key == "papers":
                break
            position = len(text) - len(tail) + 1
            position += len(text[position:]) - len(text[position:].lstrip())
            value, end = decoder.raw_decode(text, position)
        except (ValueError, RecursionError):
            break
        if key in wanted:
            result[key] = value
        tail = text[end:].lstrip()
        if not tail.startswith(","):
            break
        offset = len(text) - len(tail) + 1
    return result


def _manifest_header(root: int, report: _LogicalReport) -> dict:
    manifest = report.artifacts.get("manifest")
    if manifest is None:
        return {}
    raw = _read_bytes(root, manifest, _HEADER_BYTES, prefix=True)
    meta = _read_metadata_object(raw.decode("utf-8-sig", errors="replace"), {"mode", "report", "schema_version"})
    if isinstance(meta.get("schema_version"), str) and isinstance(meta.get("report"), dict):
        return meta
    if manifest.size <= _MAX_ARTIFACT_BYTES:
        # A large report header or reordered keys can defeat the fast prefix
        # read. The fallback uses the same size and schema checks as the view.
        try:
            return _decode_manifest(raw) if manifest.size <= _HEADER_BYTES else _manifest(root, manifest)
        except McpError as exc:
            if exc.code != "REPORT_FORMAT_INVALID":
                raise
    return {}


def _trend_header(root: int, report: _LogicalReport) -> dict:
    if report.trend_metadata is None:
        return {}
    text = _read_bytes(root, report.trend_metadata, _HEADER_BYTES, prefix=True).decode("utf-8-sig", errors="replace")
    return _read_metadata_object(text, {"keywords", "keyword", "date_from", "date_to", "generated_at", "run_id", "total_papers"})


def _marked_supplement(report: _LogicalReport, known_supplements: Set[str]) -> bool:
    return bool(known_supplements) and any(
        "/".join(artifact.parts).casefold() in known_supplements for artifact in report.artifacts.values()
    )


def _metadata(root: int, report: _LogicalReport, known_supplements: Set[str]) -> dict | None:
    marked_in_ledger = _marked_supplement(report, known_supplements)
    key = (report.report_id, report.signature(), marked_in_ledger)
    with _CACHE_LOCK:
        if key in _METADATA_CACHE:
            _METADATA_CACHE.move_to_end(key)
            return _METADATA_CACHE[key]
    result = _build_metadata(root, report, marked_in_ledger)
    with _CACHE_LOCK:
        _METADATA_CACHE[key] = result
        if len(_METADATA_CACHE) > _METADATA_CACHE_LIMIT:
            _METADATA_CACHE.popitem(last=False)
    return result


def _build_metadata(root: int, report: _LogicalReport, marked_in_ledger: bool) -> dict | None:
    kind = report.kind
    doc = _manifest_header(root, report)
    if not doc and report.artifacts.keys() == {"manifest"}:
        return None
    details = doc.get("report", {})
    trend = _trend_header(root, report)
    mode = doc.get("mode")
    source = {"trend": "arxiv", "keyword_trend": "keyword_trend"}.get(kind)
    stem = report.relative[-1]
    if kind in {"daily", "supplement"}:
        inferred = backend._source_from_artifact_relative(PurePath(*report.relative))
        if inferred == "supplement":
            inferred = "arxiv"
        source = safe_report_source(details.get("source"), fallback=inferred)
    if kind == "daily" and (
        marked_in_ledger or mode in ("supplement", "supplement_run") or _MARKED_SUPPLEMENT.search(stem)
    ):
        kind = "supplement"

    title = _plain(details.get("title"), 500)
    generated_at = (
        _best_timestamp(details.get("timestamp"))
        or _best_timestamp(trend.get("generated_at"))
        or _match_timestamp(_TIMESTAMP.search(stem))
    )
    # Check both formats for older supplement headings. HTML and Markdown
    # siblings can carry different templates, and only one may have survived.
    for fmt in ("markdown", "html"):
        artifact = report.artifacts.get(fmt)
        if artifact is None:
            continue
        header = _read_bytes(root, artifact, _HEADER_BYTES, prefix=True).decode("utf-8-sig", errors="replace")
        heading, header_date = _text_header(header, fmt, need_timestamp=generated_at is None)
        title = title or heading
        generated_at = generated_at or header_date
        if kind == "daily" and _MARKED_SUPPLEMENT.search(heading):
            kind = "supplement"
        if title and kind != "daily":
            break

    if kind == "trend":
        keyword = trend.get("keywords", trend.get("keyword", ""))
        if isinstance(keyword, list):
            keyword = ", ".join(_plain(value, 180) for value in keyword[:20])
        title = title or (f"研究趋势报告 — {_plain(keyword, 300)}" if keyword else "")
    report_date = _valid_date(details.get("date"))
    if not report_date and generated_at:
        report_date = generated_at[:10]
    if not report_date and kind != "trend":
        matched = _DATE.search(stem)
        report_date = _valid_date(matched.group(0)) if matched else None
    basis = "report" if report_date else "unknown"
    if report_date is None:
        newest = max(
            artifact.stamp[2] for artifact in (*report.artifacts.values(), report.trend_metadata or next(iter(report.artifacts.values())))
        )
        try:
            report_date = datetime.fromtimestamp(newest / 1_000_000_000).date().isoformat()
            basis = "archive"
        except (OverflowError, OSError, ValueError):
            pass

    if kind == "daily":
        mode = "backfill" if mode in ("backfill", "backfill_run") else "daily_research"
    elif kind in {"trend", "keyword_trend", "supplement"}:
        mode = {"trend": "trend_research", "keyword_trend": "keyword_trend", "supplement": "supplement"}[kind]
    label = backend._report_label(Path(f"{stem}.html"), kind)
    run_id = _plain(details.get("run_id") or trend.get("run_id"), 256) or None
    row = {
        "report_id": report.report_id, "uri": f"arxiv-researcher://reports/{report.report_id}",
        "kind": kind, "mode": mode, "title": title or label[:500], "source": source,
        "report_date": report_date, "date_basis": basis, "generated_at": generated_at,
        "run_id": run_id, "formats": [fmt for fmt in _FORMATS if fmt in report.artifacts],
    }
    if kind == "trend":
        # The trend's publication range is separate from its archive date.
        stem_dates = _DATE.findall(stem)
        range_from = _valid_date(trend.get("date_from")) or (stem_dates[0] if stem_dates else None)
        range_to = _valid_date(trend.get("date_to")) or (stem_dates[1] if len(stem_dates) > 1 else None)
        count = trend.get("total_papers")
        row["trend_metadata"] = {
            "date_from": _valid_date(range_from), "date_to": _valid_date(range_to),
            "total_papers": count if type(count) is int and count >= 0 else None,
        }
    return row


def _load_known_supplements(db: sqlite3.Connection) -> frozenset[str]:
    try:
        rows = db.execute(
            "SELECT report_paths_json FROM daily_runs WHERE run_kind = 'supplement' LIMIT 20000"
        )
    except sqlite3.OperationalError as exc:
        if str(exc) in ("no such table: daily_runs", "no such column: run_kind",
                        "no such column: report_paths_json"):
            return frozenset()
        raise
    known = set()
    for (value,) in rows:
        try:
            paths = json.loads(value or "{}")
        except (TypeError, ValueError, RecursionError):
            continue
        if isinstance(paths, dict):
            known.update(
                reference.casefold() for item in paths.values()
                if isinstance(item, str) and (reference := DailyResearchStore.normalize_report_reference(item))
            )
    return frozenset(known)


class _SupplementCache:
    """Keep one ledger connection for a comparable SQLite data_version."""

    def __init__(self):
        self._lock = Lock()
        self._identity: tuple[Path, int, int] | None = None
        self._connection: sqlite3.Connection | None = None
        self._version: int | None = None
        self._known: frozenset[str] = frozenset()

    def _reset(self) -> None:
        if self._connection is not None:
            self._connection.close()
        self._connection = self._identity = self._version = None
        self._known = frozenset()

    def read(self, path: Path) -> frozenset[str]:
        with self._lock:
            try:
                metadata = path.stat()
                if not S_ISREG(metadata.st_mode):
                    self._reset()
                    return self._known
                identity = path, metadata.st_dev, metadata.st_ino
                db = self._connection
                if db is None or identity != self._identity:
                    self._reset()
                    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.25,
                                         check_same_thread=False, isolation_level=None)
                    self._connection, self._identity = db, identity
                version = db.execute("PRAGMA data_version").fetchone()[0]
                if version == self._version:
                    return self._known
                known = _load_known_supplements(db)
                after = db.execute("PRAGMA data_version").fetchone()[0]
                # A concurrent commit can land during the scan. Only cache
                # snapshots tied to an unchanged version, with no open transaction.
                weight = getsizeof(known) + sum(map(getsizeof, known))
                if version == after and weight <= _SUPPLEMENT_CACHE_BYTES:
                    self._version, self._known = version, known
                else:
                    self._version, self._known = None, frozenset()
                return known
            except (OSError, ValueError, sqlite3.Error):
                self._reset()
                return self._known


_SUPPLEMENTS = _SupplementCache()


def _known_supplements() -> frozenset[str]:
    """Use the existing ledger where present; keep file-only archives usable."""
    try:
        return _SUPPLEMENTS.read(backend.configured_db_path())
    except (OSError, ValueError):
        return frozenset()


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _terms(params: dict) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], str]:
    words = [_normalize(value) for value in params.get("keywords", ())]
    phrases = [_normalize(value) for value in params.get("phrases", ())]
    exclude = [_normalize(value) for value in params.get("exclude", ())]
    query = params.get("query")
    if query:
        try:
            # Quotes preserve exact phrases. A shell lexer splits text only.
            parts = shlex.split(query)
        except ValueError:
            raise McpError("INVALID_ARGUMENT", "请成对使用引号包围搜索词组。") from None
        for part in parts:
            normalized = _normalize(part)
            if " " in normalized:
                phrases.append(normalized)
            elif normalized:
                words.append(normalized)
    return tuple(dict.fromkeys(words)), tuple(dict.fromkeys(phrases)), tuple(dict.fromkeys(exclude)), params.get("match", "all")


def _term_pattern(term: str) -> re.Pattern:
    if _HAS_CJK.search(term):
        return re.compile(re.escape(term))
    left = r"(?<![^\W_])" if term[0].isalnum() else ""
    right = r"(?![^\W_])" if term[-1].isalnum() else ""
    return re.compile(left + re.escape(term) + right)


@dataclass(frozen=True)
class _Condition:
    positive: tuple[re.Pattern, ...]
    negative: tuple[re.Pattern, ...]
    require_all: bool
    literals: tuple[str, ...]

    def score(self, *parts: str) -> int | None:
        if any(pattern.search(part) for pattern in self.negative for part in parts):
            return None
        if not self.positive:
            return 0
        score = 0
        matched = 0
        for pattern in self.positive:
            group_score = max((len(parts) - index for index, part in enumerate(parts) if pattern.search(part)), default=0)
            if group_score:
                matched += 1
                score += group_score
            elif self.require_all:
                return None
        return score if matched else None


def _condition(params: dict) -> _Condition | None:
    words, phrases, exclude, match = _terms(params)
    if not (words or phrases or exclude):
        return None
    terms = tuple(dict.fromkeys((*words, *phrases)))
    return _Condition(
        tuple(map(_term_pattern, terms)), tuple(map(_term_pattern, exclude)), match == "all", (*terms, *exclude),
    )


def _decode_manifest(raw: bytes) -> dict:
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError, UnicodeError):
        raise McpError("REPORT_FORMAT_INVALID", "报告清单损坏或格式不受支持。") from None
    if (
        not isinstance(doc, dict) or not isinstance(doc.get("schema_version"), str)
        or not isinstance(doc.get("report"), dict) or not isinstance(doc.get("papers"), list)
    ):
        raise McpError("REPORT_FORMAT_INVALID", "报告清单损坏或格式不受支持。")
    return doc


def _manifest(root: int, artifact: report_archive.Artifact) -> dict:
    return _report_content(root, artifact, "manifest",
                           lambda: _decode_manifest(_read_bytes(root, artifact, _MAX_ARTIFACT_BYTES)))


def _bounded_strings(value: Any, limit: int = 50) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value[:limit] if (text := _plain(item, 240))]


def _manifest_body(document: dict) -> str:
    details = document["report"]
    parts = [_plain(details.get("source_display"), 200)]
    keywords = details.get("keywords")
    if isinstance(keywords, list):
        parts.extend(_plain(item.get("name"), 500) for item in keywords[:100] if isinstance(item, dict))
    for paper in document["papers"]:
        if isinstance(paper, dict):
            parts.extend(_plain(paper.get(key), 5000) for key in ("title", "paper_id", "abstract", "tldr"))
            for key in ("authors", "keywords", "matched_keywords"):
                parts.extend(_bounded_strings(paper.get(key)))
    return "\n".join(value for value in parts if value)


def _preferred_artifact(report: _LogicalReport, view: str) -> tuple[str, report_archive.Artifact] | tuple[None, None]:
    if view == "text":
        for fmt in _FORMATS:
            artifact = report.artifacts.get(fmt)
            if artifact is not None and artifact.size <= _MAX_ARTIFACT_BYTES:
                return fmt, artifact
        return None, None
    fmt = "html" if view == "html_source" else view
    return (fmt, report.artifacts[fmt]) if fmt in report.artifacts else (None, None)


def _raw_report(root: int, artifact: report_archive.Artifact) -> str:
    return _report_content(root, artifact, "raw", lambda: (
        _read_bytes(root, artifact, _MAX_ARTIFACT_BYTES).decode("utf-8-sig", errors="replace")
    ))


def _report_text(root: int, fmt: str, artifact: report_archive.Artifact, *, search: bool = False) -> str:
    def project() -> str:
        if fmt == "manifest":
            value = _manifest_body(_manifest(root, artifact))
        else:
            value = _visible_report(_raw_report(root, artifact), fmt, include_heading=not search).body()
        return _normalize(value) if search else value

    return _report_content(root, artifact, "search" if search else "text", project)


def _search_body(root: int, report: _LogicalReport) -> tuple[str, int, bool]:
    fmt, artifact = _preferred_artifact(report, "text")
    if artifact is None:
        return "", 0, bool(report.artifacts)
    return _report_text(root, fmt, artifact, search=True), artifact.size, False


def _body_revision(fmt: str, artifact: report_archive.Artifact) -> str:
    return _stable_hash((fmt, artifact.parts, artifact.stamp))


def _body_revisions(reports: Iterable[_LogicalReport]) -> Iterable[tuple[str, str]]:
    for report in reports:
        fmt, artifact = _preferred_artifact(report, "text")
        if artifact is not None:
            yield report.report_id, _body_revision(fmt, artifact)


def _indexed_search_body(root: int, report: _LogicalReport, index: ReportBodyIndex | None,
                         query: str | None) -> tuple[str, int, bool]:
    if index is not None:
        fmt, artifact = _preferred_artifact(report, "text")
        if artifact is None:
            return "", 0, bool(report.artifacts)
        revision = _body_revision(fmt, artifact)
        cached = index.read(report.report_id, revision, query)
        if cached is not None:
            with _open_report_artifact(root, artifact):
                (body,) = cached
                return ("", 0, True) if body is None else (body, artifact.size, False)
    try:
        body, size, unsearched = _search_body(root, report)
    except McpError as exc:
        if exc.code != "REPORT_FORMAT_INVALID":
            raise
        body, size, unsearched = "", 0, True
    if index is not None:
        index.write(report.report_id, revision, None if unsearched else body)
    return body, size, unsearched


def _report_index_state() -> Path:
    return backend.configured_data_dir() / "run"


def _search_index(root: int, catalog: _ArchiveCatalog):
    observed = os.fstat(root)
    archive = _stable_hash((observed.st_dev, observed.st_ino, unicodedata.unidata_version))
    return open_index(_report_index_state(), archive, catalog.generation, _body_revisions(catalog.reports.values()))


def _query_window(value: dict) -> tuple[str | None, str | None]:
    start = _valid_date(value.get("from"))
    stop = _valid_date(value.get("to_exclusive"))
    if ("from" in value and start is None) or ("to_exclusive" in value and stop is None) or (start and stop and stop <= start):
        raise McpError("INVALID_ARGUMENT", "请使用有效的日期范围，起日须早于不含的止日。")
    return start, stop


def _page_cursor(args: dict, actor: dict, purpose: str, generation: str) -> tuple[int, dict]:
    signature = _stable_hash({key: value for key, value in args.items() if key != "cursor"})
    context = {"actor": actor["token_id"], "query": signature, "generation": generation}
    if "cursor" not in args:
        return 0, context
    token = decode_cursor(args["cursor"], purpose)
    if any(token.get(key) != value for key, value in context.items()) or type(token.get("offset")) is not int or token["offset"] < 0:
        raise _revision_error()
    return token["offset"], context


def _next_cursor(offset: int, total: int, context: dict, purpose: str) -> str | None:
    return encode_cursor({**context, "offset": offset}, purpose) if offset < total else None


def _json_size(value: Any) -> int:
    return len(result_json(value).encode("utf-8"))


def _page_bytes_left(data: dict) -> int:
    return MAX_RESULT_BYTES - _json_size({"ok": True, "data": data})


def _append_page_item(items: list, item: dict, available: int) -> int:
    cost = _json_size(item) + bool(items)
    if cost > available:
        return 0
    items.append(item)
    return cost


@dataclass(frozen=True, slots=True)
class _ReportRanking:
    matches: list[tuple[int, dict, int]]
    scanned: int
    skipped_unreadable: int
    artifacts_by_directory: dict[report_archive.Parts, list[report_archive.Artifact]]

    def verify_revisions(self, root: int) -> None:
        try:
            for parts, artifacts in self.artifacts_by_directory.items():
                with report_archive.directory_fd(root, parts) as directory:
                    for artifact in artifacts:
                        if report_archive.artifact_at(directory, artifact.parts) != artifact:
                            raise report_archive.ArtifactChanged
        except (FileNotFoundError, NotADirectoryError):
            raise report_archive.ArtifactChanged from None


class _ArchiveCatalog:
    def __init__(self, reports: dict[str, _LogicalReport], generation: str, known: Set[str],
                 previous: _ArchiveCatalog | None = None):
        self.reports = reports
        self.generation = generation
        self.known = frozenset(known)
        self.revision = _stable_hash([generation, sorted(known)])
        self.lock = Lock()
        # One metadata row per logical report in the bounded archive inventory.
        self._metadata: dict[str, dict | None] = {}
        self._views: OrderedDict[tuple, list[tuple[_LogicalReport, dict]]] = OrderedDict()
        self._rankings: OrderedDict[tuple[str, str], _ReportRanking] = OrderedDict()
        if previous is not None:
            same_supplements = self.known == previous.known
            with previous.lock:
                for report_id, row in previous._metadata.items():
                    report = reports.get(report_id)
                    if report is None or report != previous.reports[report_id]:
                        continue
                    if not same_supplements and (
                        _marked_supplement(report, self.known) != _marked_supplement(report, previous.known)
                    ):
                        continue
                    self._metadata[report_id] = row

    def rows(self, root: int, args: dict, order: str) -> list[tuple[_LogicalReport, dict]]:
        kinds = set(args.get("kinds", ()))
        sources = set(args.get("sources", ()))
        if "kind" in args:
            kinds.add(args["kind"])
        if "source" in args:
            sources.add(args["source"])
        start, stop = _query_window(args.get("date_range", {}))
        run_id = args.get("run_id")
        sort = "date_desc" if order == "relevance" else order
        key = frozenset(kinds), frozenset(sources), start, stop, run_id, sort
        with self.lock:
            cached = self._views.get(key)
            if cached is not None:
                self._views.move_to_end(key)
                return cached
            rows = []
            for report in self.reports.values():
                if kinds and report.kind not in kinds and not (report.kind == "daily" and "supplement" in kinds):
                    continue
                if report.report_id not in self._metadata:
                    self._metadata[report.report_id] = _metadata(root, report, self.known)
                row = self._metadata[report.report_id]
                if row is None or (kinds and row["kind"] not in kinds) or (sources and row["source"] not in sources):
                    continue
                if run_id is not None and row["run_id"] != run_id:
                    continue
                day = row["report_date"]
                if (start and (day is None or day < start)) or (stop and (day is None or day >= stop)):
                    continue
                rows.append((report, row))
            _sort_rows(rows, sort)
            self._views[key] = rows
            if len(self._views) > _CATALOG_VIEW_LIMIT:
                self._views.popitem(last=False)
            return rows

    def ranking(self, key: tuple[str, str]) -> _ReportRanking | None:
        with self.lock:
            ranking = self._rankings.get(key)
            if ranking is not None:
                self._rankings.move_to_end(key)
            return ranking

    def remember_ranking(self, key: tuple[str, str], ranking: _ReportRanking) -> None:
        with self.lock:
            self._rankings[key] = ranking
            self._rankings.move_to_end(key)
            if len(self._rankings) > _RANKING_CACHE_LIMIT:
                self._rankings.popitem(last=False)


def _archive_catalog(root: Path, reports: dict[str, _LogicalReport], generation: str, known: Set[str]) -> _ArchiveCatalog:
    cache = _archive_cache(root)
    with cache.lock:
        current = cache.catalog
        if current is not None and current.generation == generation and current.known == known:
            return current
        catalog = _ArchiveCatalog(reports, generation, known, current)
        if cache.generation == generation:
            cache.catalog = catalog
        return catalog


def _sort_rows(rows: list, order: str) -> None:
    if order == "title_asc":
        rows.sort(key=lambda pair: (_normalize(pair[1]["title"]), pair[1]["report_id"]))
        return
    rows.sort(key=lambda pair: (
        pair[1]["report_date"] or "", pair[1]["generated_at"] or "", pair[1]["report_id"],
    ), reverse=order != "date_asc")


def _list_page(data: dict, candidates: Iterable[tuple[int, dict]], next_offset: int, total: int,
               context: dict, purpose: str) -> dict:
    data["items"] = []
    data["next_cursor"] = _next_cursor(max(0, total - 1), total, context, purpose)
    available = _page_bytes_left(data)
    for offset, row in candidates:
        cost = _append_page_item(data["items"], row, available)
        if not cost:
            next_offset = offset
            break
        available -= cost
    data["next_cursor"] = _next_cursor(next_offset, total, context, purpose)
    return data


def _relevance_page(ranking: _ReportRanking, timezone_name: str, offset: int, limit: int,
                    context: dict, purpose: str) -> dict:
    matches = ranking.matches
    candidates = ((index, {**row, "relevance": score})
                  for index, (score, row, _) in enumerate(matches[offset:offset + limit], offset))
    data = {"timezone": timezone_name, "scanned": ranking.scanned, "skipped_unreadable": ranking.skipped_unreadable}
    return _list_page(data, candidates, offset + limit, len(matches), context, purpose)


def _list(root: int, catalog: _ArchiveCatalog, name: str, args: dict, actor: dict) -> dict:
    purpose = f"reports/{name}"
    offset, context = _page_cursor(args, actor, purpose, catalog.revision)
    general = _condition(args)
    title_filter, body_filter = _condition(args.get("title", {})), _condition(args.get("body", {}))
    has_search = any((general, title_filter, body_filter))
    if name == "search_reports" and not has_search:
        raise McpError("INVALID_ARGUMENT", "请输入关键词、词组或排除条件。")
    if args.get("sort") == "relevance" and not has_search:
        raise McpError("INVALID_ARGUMENT", "按相关性排序时请选择搜索条件。")

    order = args.get("sort", "date_desc")
    limit = int(args.get("limit", 20))
    timezone_name = os.environ.get("TZ") or datetime.now().astimezone().tzname() or "UTC"
    field = args.get("field", "all")
    require_body = body_filter is not None or (general is not None and field != "title")
    ranking_key = name, context["query"]
    if order == "relevance" and "cursor" in args and (ranking := catalog.ranking(ranking_key)) is not None:
        ranking.verify_revisions(root)
        page = _relevance_page(ranking, timezone_name, offset, limit, context, purpose)
        if require_body:
            # Check readability of the returned bodies before serving cached scores.
            for row in page["items"]:
                _, artifact = _preferred_artifact(catalog.reports[row["report_id"]], "text")
                if artifact is not None:
                    with _open_report_artifact(root, artifact):
                        pass
        return page

    rows = catalog.rows(root, args, order)
    if not has_search:
        candidates = ((index, row) for index, (_, row) in enumerate(rows[offset:offset + limit], offset))
        return _list_page({"timezone": timezone_name, "total": len(rows)}, candidates,
                          offset + limit, len(rows), context, purpose)

    consumed, examined, omitted = 0, 0, 0
    matched = []
    at = 0 if order == "relevance" else offset
    index_context = _search_index(root, catalog) if require_body and at < len(rows) else nullcontext()
    query = trigram_query(
        term for condition in (body_filter, general if field != "title" else None)
        if condition is not None for term in condition.literals
    )
    with index_context as index:
        while at < len(rows):
            if order != "relevance" and (examined >= _SEARCH_REPORTS_PER_PAGE or consumed >= _SEARCH_BYTES_PER_PAGE):
                break
            report, row = rows[at]
            examined += 1
            at += 1
            title = _normalize(row["title"])
            title_score = title_filter.score(title) if title_filter else 0
            if title_score is None:
                continue
            body = ""
            if require_body:
                body, size, unsearched = _indexed_search_body(root, report, index, query)
                consumed += size
                if unsearched:
                    omitted += 1
            body_score = body_filter.score(body) if body_filter else 0
            parts = (title, body) if field == "all" else (title,) if field == "title" else (body,)
            general_score = general.score(*parts) if general else 0
            if body_score is not None and general_score is not None:
                matched.append((title_score * 2 + body_score + general_score, row, at - 1))
            if order != "relevance" and len(matched) >= limit:
                break
    if order == "relevance":
        # Python's stable sort keeps newest-date order for equal scores.
        matched.sort(key=lambda pair: pair[0], reverse=True)
        # Every report in this search window can affect the ranking after an edit.
        artifacts_by_directory = {}
        for report, _ in rows:
            for artifact in chain(report.artifacts.values(), (report.trend_metadata,)):
                if artifact is not None:
                    artifacts_by_directory.setdefault(artifact.parts[:-1], []).append(artifact)
        ranking = _ReportRanking(matched, examined, omitted, artifacts_by_directory)
        if "cursor" in args:
            ranking.verify_revisions(root)
        catalog.remember_ranking(ranking_key, ranking)
        return _relevance_page(ranking, timezone_name, offset, limit, context, purpose)
    data = {"timezone": timezone_name, "scanned": examined, "skipped_unreadable": omitted}
    candidates = ((index, row) for _, row, index in matched)
    return _list_page(data, candidates, at, len(rows), context, purpose)


def _clean_number(value: Any, *, integer: bool = False) -> int | float | None:
    if type(value) is int and abs(value) <= 2**53 - 1:
        return value
    if not integer and type(value) is float and math.isfinite(value):
        return value
    return None


def _paper_view(data: dict) -> dict:
    paper = {
        key: _plain(data.get(key), length) or None
        for key, length in {
            "paper_id": 256, "title": 600, "source": 128, "url": 1500, "doi": 256,
            "arxiv_id": 256, "tldr": 1500, "abstract": 4000,
        }.items()
    }
    for key in ("authors", "matched_keywords", "keywords"):
        paper[key] = _bounded_strings(data.get(key))
    for key in ("qualified", "has_deep_analysis"):
        raw = data.get(key)
        paper[key] = raw if type(raw) is bool else None
    paper["published_date"] = _valid_date(data.get("published_date"))
    paper["score"] = _clean_number(data.get("score"))
    return paper


def _manifest_page(document: dict, response: dict, offset: int, limit: int) -> tuple[dict, int]:
    papers = document["papers"]
    details = document["report"]
    stats = document.get("stats")
    tokens = document.get("tokens")
    raw_weights = details.get("keywords")
    weights = [
        {"name": name, "weight": weight}
        for item in (raw_weights[:100] if isinstance(raw_weights, list) else ())
        if isinstance(item, dict) and (name := _plain(item.get("name"), 500))
        and (weight := _clean_number(item.get("weight"))) is not None
    ]
    page = {
        "schema_version": _plain(document["schema_version"], 80),
        "stats": {
            key: number for key in ("fetched", "passed", "deep_analyzed", "pass_rate")
            if isinstance(stats, dict) and (number := _clean_number(stats.get(key), integer=key != "pass_rate")) is not None
        },
        "passing_score": _clean_number(details.get("passing_score")),
        "keyword_weights": [],
        "keyword_weights_truncated": True,
        "tokens": {
            key: number for key in ("total", "prompt", "completion")
            if (number := _clean_number(tokens.get(key), integer=True)) is not None
        } if isinstance(tokens, dict) else None,
        "papers": [], "formats": response["report"]["formats"],
    }
    available = _page_bytes_left({**response, "manifest": page})
    index = next((i for i in range(offset, len(papers)) if isinstance(papers[i], dict)), len(papers))
    if index < len(papers):
        # Every page with papers must advance. Keep the first record's scalar
        # fields and trim its lists only when the record alone needs more room.
        first = _paper_view(papers[index])
        cost = _json_size(first)
        for key in ("keywords", "matched_keywords", "authors"):
            values = first[key]
            while values and cost > available:
                cost -= _json_size(values.pop()) + bool(values)
        page["papers"].append(first)
        available -= cost

    for weight in weights:
        cost = _append_page_item(page["keyword_weights"], weight, available)
        if not cost:
            break
        available -= cost
    else:
        del page["keyword_weights_truncated"]

    for index in range(index + 1, len(papers)):
        if not isinstance(papers[index], dict):
            continue
        if len(page["papers"]) >= limit:
            return page, index
        cost = _append_page_item(page["papers"], _paper_view(papers[index]), available)
        if not cost:
            return page, index
        available -= cost
    return page, len(papers)


def _read(root: int, report: _LogicalReport | None, args: dict, actor: dict, known: Set[str]) -> dict:
    view = args.get("view", "text")
    if ("limit" in args and view != "manifest") or ("max_chars" in args and view == "manifest"):
        raise McpError("INVALID_ARGUMENT", "正文使用 max_chars，结构化清单使用 limit。")
    row = _metadata(root, report, known) if report is not None else None
    if row is None:
        if "cursor" in args:
            raise _revision_error()
        raise McpError("REPORT_NOT_FOUND", "归档报告不存在，请从列表获取有效编号。")
    revision = "report-" + hashlib.sha256(repr(report.signature()).encode()).hexdigest()
    purpose = "reports/read"
    offset, context = _page_cursor(args, actor, purpose, revision)
    fmt, artifact = _preferred_artifact(report, view)
    if artifact is None:
        if view == "text" and report.artifacts:
            raise McpError("REPORT_TOO_LARGE", "报告文件超过读取上限。", max_bytes=_MAX_ARTIFACT_BYTES, available_formats=row["formats"])
        raise McpError("FORMAT_UNAVAILABLE", "此报告没有请求的格式。", available_formats=row["formats"])
    result = {"report": row, "view": view, "content_revision": revision}
    if view == "manifest":
        document = _manifest(root, artifact)
        total = len(document["papers"])
        # Reserve the largest cursor this report revision can return.
        result["next_cursor"] = _next_cursor(max(0, total - 1), total, context, purpose)
        result["manifest"], next_offset = _manifest_page(document, result, offset, int(args.get("limit", 20)))
    else:
        text = _report_text(root, fmt, artifact) if view == "text" else _raw_report(root, artifact)
        next_offset, total = offset + int(args.get("max_chars", 8000)), len(text)
        result["text"] = text[offset:next_offset]
    result["next_cursor"] = _next_cursor(next_offset, total, context, purpose)
    return result


def call(name: str, args: dict, actor: dict) -> dict:
    if "reports:read" not in actor.get("scopes", ()):
        raise McpError("FORBIDDEN", "当前令牌没有报告读取权限。")
    validator = _VALIDATORS.get(name)
    if validator is None or not validator.is_valid(args):
        raise McpError("INVALID_ARGUMENT", "报告工具参数无效，请查看工具参数。")
    try:
        root = _archive_root()
        with report_archive.directory_fd(None, root.parts[1:]) as fd:
            known = _known_supplements()
            if name == "read_report":
                return _read(fd, _current_report(root, fd, args["report_id"]), args, actor, known)
            # An in-place edit can change filter membership or ordering without
            # touching the parent directory. Validate even previously excluded
            # reports on continuation, while reusing unchanged projections.
            archive, generation = _indexed_archive(root, fd, refresh="cursor" in args)
            catalog = _archive_catalog(root, archive, generation, known)
            try:
                return _list(fd, catalog, name, args, actor)
            except report_archive.ArtifactChanged:
                _indexed_archive(root, fd, refresh=True)
                raise _revision_error() from None
            except McpError as exc:
                if exc.code != "STALE_CURSOR" or "cursor" in args:
                    raise
            # In-place external edits between validations can invalidate a
            # first-page body read. Reconcile once before retrying.
            archive, generation = _indexed_archive(root, fd, refresh=True)
            return _list(fd, _archive_catalog(root, archive, generation, known), name, args, actor)
    except report_archive.ArchiveTooLarge:
        raise McpError("ARCHIVE_TOO_LARGE", "归档文件数量超出本次扫描上限。") from None
    except FileNotFoundError:
        if "cursor" in args:
            raise _revision_error() from None
        if name == "read_report":
            raise McpError("REPORT_NOT_FOUND", "归档报告不存在。") from None
        return _list(-1, _ArchiveCatalog({}, "empty", set()), name, args, actor)
    except (OSError, ValueError):
        raise McpError("ARCHIVE_UNAVAILABLE", "报告归档暂时无法读取。", True) from None
