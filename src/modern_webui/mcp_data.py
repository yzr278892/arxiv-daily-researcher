"""Scoped access to paper records, research statistics and exact-paper rescoring."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager, nullcontext, closing
from datetime import date, datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any
import uuid

from utils.daily_research_store import DailyResearchStore, PaperRevisionConflict, _finite_paper_score
from utils.paper_search_index import (
    CANDIDATE_VARIANTS_SQL, PAPER_ACTIVITY_SQL, PAPER_PUBLISHED_SQL, PaperSearchIndex, candidate_expression,
)
from utils.run_lock import DatabaseRestoreBusyError, database_restore_activity_gate
from utils.safe_url import safe_configured_http_url
from utils.webui_trigger import (
    PAPER_RESCORE_MODE,
    build_trigger_payload,
    enqueue_rescore_payload,
    enqueue_trigger_once,
    read_paper_rescore_status,
    sanitize_task_error_summary,
    trigger_enqueue_guard,
)

from . import backend
from .mcp_common import (
    DEFAULT_PAGE_CHARS,
    MAX_PAGE_CHARS,
    MAX_RESULT_BYTES,
    TEXT_PAGE_PROPERTIES,
    McpError,
    decode_cursor,
    encode_cursor,
    page_position,
    result_size,
    spec,
    stale_page_cursor,
    text_page,
)


_SOURCE = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"}
_PAPER_ID = {"type": "string", "minLength": 1, "maxLength": 512}
_IDENTITY = {"source": _SOURCE, "paper_id": _PAPER_ID}
_REVISION = {"type": "string", "pattern": r"^[a-f0-9]{64}$"}
_REQUEST_ID = {"type": "string", "minLength": 32, "maxLength": 36}
_DATE = {"type": "string", "format": "date"}
_MAX_PAGE_SIZE = 50
_MAX_OFFSET = 100_000
_PAGE = {
    "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_PAGE_SIZE, "default": 20},
    "offset": {"type": "integer", "minimum": 0, "maximum": _MAX_OFFSET, "default": 0},
    "cursor": TEXT_PAGE_PROPERTIES["cursor"],
}
_PAPER_FILTERS = {
    **_IDENTITY,
    "query": {"type": "string", "maxLength": 300},
    "date_from": {**_DATE, "description": "Earliest publication date, inclusive."},
    "date_to": {**_DATE, "description": "Latest publication date, inclusive."},
    "min_score": {"type": "number"},
    "liked_only": {"type": "boolean"},
}
_PAPER_SECTION_BYTES = {"score": 20_000, "analysis": 28_000}
_PAPER_VIEWS = ("details", "metadata", *_PAPER_SECTION_BYTES)
_EDIT_PROPERTIES = {
    "title": {"type": "string", "minLength": 1, "maxLength": 500},
    "abstract": {"type": "string", "maxLength": 24_000},
    "authors": {
        "type": "array", "maxItems": 40,
        "items": {"type": "string", "minLength": 1, "maxLength": 160},
    },
    "categories": {
        "type": "array", "maxItems": 25,
        "items": {"type": "string", "minLength": 1, "maxLength": 80},
    },
    "journal": {"type": ["string", "null"], "maxLength": 250},
    "published_date": {"type": "string", "maxLength": 40},
    "preference": {"type": "string", "enum": ["like", "dislike", "none"]},
}

_DATASETS = {
    "papers": {
        "scope": "papers:read",
        "description": "Paper titles, identities, scores and reader preferences.",
        "fields": (
            "source", "paper_id", "canonical_id", "version", "entity_id", "revision", "title",
            "authors", "categories", "published_date", "completed_at", "scored_at", "metadata_updated_at",
            "preference", "total_score", "strategy_id", "is_qualified",
        ),
        "filters": tuple(_PAPER_FILTERS),
    },
    "runs": {
        "scope": "stats:read",
        "description": "Daily research, backfill and other recorded runs by start date.",
        "table": "daily_runs",
        "fields": ("run_id", "run_kind", "status", "started_at", "completed_at", "total_papers"),
        "filters": ("run_id", "run_kind", "status", "date_from", "date_to"),
        "sort": ("started_at", "run_id"),
        "fallbacks": {"run_kind": "'daily'"},
    },
    "deliveries": {
        "scope": "papers:read",
        "description": "Archived report deliveries by delivery date and exact source paper.",
        "table": "paper_deliveries",
        "fields": ("delivery_id", "run_id", "source", "paper_id", "canonical_id", "version",
                   "report_at", "delivered_at", "has_report"),
        "filters": ("run_id", "source", "paper_id", "date_from", "date_to"),
        "sort": ("delivered_at", "run_id", "source", "paper_id"),
        "fallbacks": {"delivery_id": "rowid", "canonical_id": "paper_id", "version": "0"},
    },
    "model_usage": {
        "scope": "stats:read",
        "description": "Per-run and per-model token totals by recording date.",
        "table": "run_token_usage",
        "fields": ("run_id", "mode", "model", "prompt_tokens", "cached_prompt_tokens",
                   "completion_tokens", "total_tokens", "recorded_at"),
        "filters": ("run_id", "mode", "model", "date_from", "date_to"),
        "sort": ("recorded_at", "run_id", "model"),
        "fallbacks": {"cached_prompt_tokens": "0", "mode": "'daily_research'"},
    },
}
_DATASET_FILTERS = {
    **_PAPER_FILTERS,
    **{key: {"type": "string", "minLength": 1, "maxLength": 160}
       for key in ("run_id", "run_kind", "status", "mode", "model")},
}
_AGGREGATES = {
    "runs": {
        "groups": ("day", "run_kind", "status"),
        "counts": {"run_count": "COUNT(*)"},
        "totals": ("total_papers",),
    },
    "deliveries": {
        "groups": ("day", "source"),
        "counts": {"delivery_count": "COUNT(*)"},
        "totals": (),
    },
    "model_usage": {
        "groups": ("day", "model", "mode"),
        "counts": {"run_count": "COUNT(DISTINCT run_id)"},
        "totals": ("prompt_tokens", "cached_prompt_tokens", "completion_tokens", "total_tokens"),
    },
}

TOOLS = [
    spec("search_papers", "Search paper records",
         "Search the local history by text, source, exact paper ID, publication date, score or preference. "
         "Each result includes an exact source and paper ID, plus the revision used for edits. "
         "Continue with next_cursor and the same filters and limit.",
         "papers:read", {**_PAPER_FILTERS, **_PAGE}, group="papers"),
    spec("get_paper", "Read an exact paper",
         "Read metadata and related versions for an exact paper. If section_status reports a paged score or analysis, "
         "select that view. Use metadata to read complete bibliographic fields, including truncated fields. "
         "Join the JSON text chunks in cursor order and repeat the other arguments with each cursor.",
         "papers:read", {
             **_IDENTITY, "view": {"type": "string", "enum": list(_PAPER_VIEWS), "default": "details"},
             **TEXT_PAGE_PROPERTIES,
         }, _IDENTITY, group="papers"),
    spec("list_datasets", "List queryable datasets",
         "List local SQLite datasets available to this token, with fields, filters and supported summaries.",
         "papers:read|stats:read", group="database"),
    spec("query_dataset", "Query a local dataset",
         "Read filtered records or summarize runs, deliveries or model usage using the dataset's grouping fields. "
         "For records, pass next_cursor as cursor with the same dataset, filters and limit and omit offset. "
         "Use next_offset to continue grouped summaries.",
         "papers:read|stats:read", {
             "dataset": {"type": "string", "enum": list(_DATASETS)},
             "filters": {"type": "object", "properties": _DATASET_FILTERS, "additionalProperties": False},
             "mode": {"type": "string", "enum": ["rows", "aggregate"], "default": "rows"},
             "group_by": {"type": "array", "uniqueItems": True, "maxItems": 3,
                          "items": {"type": "string", "enum": sorted({group for value in _AGGREGATES.values()
                                                                    for group in value["groups"]})}},
             **_PAGE,
         }, ("dataset",), group="database"),
    spec("update_paper", "Edit an exact paper",
         "Update permitted bibliographic fields or reader preference for an exact paper. "
         "Use its current revision from get_paper. The response lists the fields changed and the new revision.",
         "data:write", {
             **_IDENTITY,
             "expected_revision": _REVISION,
             "changes": {"type": "object", "minProperties": 1, "properties": _EDIT_PROPERTIES,
                         "additionalProperties": False},
         }, (*_IDENTITY, "expected_revision", "changes"), write=True, group="papers"),
    spec("set_paper_preference", "Change favorites",
         "Set or clear the reading preference for an exact paper. Use its current revision from get_paper.",
         "papers:preference", {**_IDENTITY, "expected_revision": _REVISION, "preference": _EDIT_PROPERTIES["preference"]},
         (*_IDENTITY, "expected_revision", "preference"), write=True, group="papers"),
    spec("rescore_paper", "Queue paper rescoring",
         "Queue fresh model scoring for an exact paper using current scoring settings. "
         "Repeat the same idempotency_key and arguments to recover a submitted request. "
         "Use a new key and retry_of to retry an unsuccessful request. Poll get_rescore_status.",
         "papers:rescore", {
             **_IDENTITY, "expected_revision": _REVISION, "retry_of": _REQUEST_ID,
             "idempotency_key": {**_REQUEST_ID, "description": "Client-generated UUID for one submission."},
         },
         _IDENTITY, write=True, group="papers", open_world=True),
    spec("get_rescore_status", "Read paper rescore status",
         "Check a queued rescore request. Successful responses include the score committed to SQLite.",
         "papers:rescore", {"request_id": _REQUEST_ID}, ("request_id",), group="papers"),
]
_TOOL_SCOPES = {tool["name"]: tool["scope"] for tool in TOOLS}
_RETRYABLE_STATES = frozenset({"failed", "interrupted", "rejected", "skipped_busy", "result_unavailable"})


def _require_scope(actor: dict, scope: str) -> None:
    if not set(scope.split("|")).intersection(actor.get("scopes", ())):
        raise McpError("INSUFFICIENT_SCOPE", "当前令牌缺少此数据的访问权限。")


def _paths() -> tuple[Path, Path, Path]:
    flat = backend.flat_config()
    return backend.configured_db_path(flat), backend.configured_data_dir(flat), backend.DEFAULT_DATA_DIR


@contextmanager
def _read_database(path: Path):
    try:
        path.stat()
    except FileNotFoundError:
        yield None
        return
    with DailyResearchStore.read_only_connection(path) as conn:
        conn.create_function("finite_paper_score", 1, _finite_paper_score, deterministic=True)
        yield conn


@contextmanager
def _database_write_activity(data_dir: Path, *, exclusive: bool = False):
    with ExitStack() as stack:
        try:
            stack.enter_context(database_restore_activity_gate(exclusive=exclusive, nonblocking=True, data_dir=data_dir))
        except (BlockingIOError, DatabaseRestoreBusyError) as exc:
            raise McpError("DATABASE_BUSY", "数据库正被运行任务使用，请稍后重试。", retryable=True) from exc
        yield


def _invalid(field: str) -> McpError:
    return McpError("INVALID_ARGUMENT", "参数格式不正确，请按工具定义调整输入。", field=field)


def _not_found() -> McpError:
    return McpError("PAPER_NOT_FOUND", "未找到指定来源和标识的论文版本。")


def _conflict(revision: str) -> McpError:
    return McpError("REVISION_CONFLICT", "论文记录已更新，请重新读取后重试。", current_revision=revision)


def _text(value: Any, field: str, maximum: int, *, empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise _invalid(field)
    cleaned = value.strip()
    if not empty and not cleaned:
        raise _invalid(field)
    return cleaned


def _source(value: Any) -> str:
    source = _text(value, "source", 64).lower()
    if not re.fullmatch(_SOURCE["pattern"], source):
        raise _invalid("source")
    return source


def _paper_id(value: Any) -> str:
    paper_id = _text(value, "paper_id", 512)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in paper_id):
        raise _invalid("paper_id")
    return paper_id


def _identity(args: dict) -> tuple[str, str]:
    return _source(args.get("source")), _paper_id(args.get("paper_id"))


def _revision(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(_REVISION["pattern"], value):
        raise _invalid("expected_revision")
    return value


def _request_id(value: Any, field: str = "request_id") -> str:
    try:
        return uuid.UUID(_text(value, field, 36)).hex
    except ValueError as exc:
        raise _invalid(field) from exc


def _page(args: dict) -> tuple[int, int]:
    limit, offset = args.get("limit", 20), args.get("offset", 0)
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
        raise _invalid("limit")
    if type(offset) is not int or not 0 <= offset <= _MAX_OFFSET:
        raise _invalid("offset")
    return limit, offset


def _date_range(filters: dict) -> tuple[str | None, str | None]:
    days = []
    for field in ("date_from", "date_to"):
        if field not in filters:
            days.append(None)
            continue
        value = _text(filters[field], field, 10)
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError as exc:
            raise _invalid(field) from exc
        days.append(value)
    start, end = days
    if start is not None and end is not None and start > end:
        raise _invalid("date_to")
    return start, end


def _table_columns(conn: sqlite3.Connection, table: str) -> dict[str, sqlite3.Row]:
    # The identifier comes from the fixed dataset definitions or the paper table.
    return {row["name"]: row for row in conn.execute(f"PRAGMA table_info({table})")}


def _timestamp_conditions(column: str, start: str | None, end: str | None) -> tuple[list[str], list[str]]:
    # ISO timestamps and legacy date-only values share the same sortable day prefix.
    conditions, params = [], []
    if start is not None:
        conditions.append(f"{column} >= ?")
        params.append(start)
    if end is not None:
        day = date.fromisoformat(end)
        # The lexical successor of the final supported date has no datetime value.
        exclusive_end = "9999-12-32" if day == date.max else (day + timedelta(days=1)).isoformat()
        conditions.append(f"{column} < ?")
        params.append(exclusive_end)
    return conditions, params


def _bounded_text(value: Any, max_bytes: int) -> str | None:
    if not isinstance(value, str):
        return None
    return value.encode("utf-8", errors="ignore")[:max_bytes].decode("utf-8", errors="ignore")


def _strings(value: Any, count: int, max_bytes: int = 160) -> list[str]:
    if not isinstance(value, list):
        return []
    strings = [_bounded_text(item, max_bytes) for item in value[:count] if isinstance(item, str)]
    return list(dict.fromkeys(item for item in strings if item))


def _decode_json_object(raw: str) -> dict | None:
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
            return value
    except (ValueError, RecursionError):
        pass
    return None


def _json_object(raw: Any, max_bytes: int = 80_000) -> dict:
    if not isinstance(raw, str) or len(raw.encode("utf-8", errors="ignore")) > max_bytes:
        return {}
    return _decode_json_object(raw) or {}


def _paper_summary(row: sqlite3.Row, *, compact: bool = True) -> dict:
    values = dict(row)
    metadata = _json_object(values.get("paper_json"), max_bytes=512_000)
    score = _json_object(values.get("score_json"))
    total = _finite_paper_score(score.get("total_score"))
    return {
        "source": values["source"], "paper_id": values["paper_id"],
        "canonical_id": values.get("canonical_id") or values["paper_id"],
        "version": values.get("version") or 0, "entity_id": values.get("entity_id"),
        "revision": DailyResearchStore.paper_revision(values),
        "title": _bounded_text(metadata.get("title"), 500 if compact else 2_000) or values["paper_id"],
        "authors": _strings(metadata.get("authors"), 6 if compact else 80),
        "categories": _strings(metadata.get("categories"), 6 if compact else 40, 80),
        "published_date": _bounded_text(metadata.get("published_date"), 40),
        "completed_at": values.get("completed_at"), "scored_at": values.get("scored_at"),
        "metadata_updated_at": values.get("metadata_updated_at"), "preference": values.get("preference"),
        "total_score": total,
        "strategy_id": _bounded_text(score.get("strategy_id"), 100),
        "is_qualified": score["is_qualified"] if type(score.get("is_qualified")) is bool else None,
    }


def _paged(rows: list, limit: int, offset: int, *, available: bool) -> dict:
    return {
        "available": available,
        "items": rows[:limit],
        "limit": limit, "offset": offset,
        "next_offset": offset + limit if len(rows) > limit and offset + limit <= _MAX_OFFSET else None,
    }


def _row_page_cursor(filters: dict, args: dict, actor: dict, purpose: str, limit: int) -> tuple[dict, dict]:
    query = json.dumps([filters, limit], sort_keys=True)
    context = {"actor": actor.get("token_id", ""), "query": hashlib.sha256(query.encode()).hexdigest()}
    if "cursor" not in args:
        return context, {}
    if "offset" in args:
        raise _invalid("offset")
    cursor = decode_cursor(_text(args["cursor"], "cursor", _PAGE["cursor"]["maxLength"]), purpose)
    if any(cursor.get(key) != value for key, value in context.items()):
        raise stale_page_cursor()
    return context, cursor


def _row_position(cursor: dict, position_types: tuple) -> list:
    if not cursor:
        return []
    position = cursor.get("at")
    if (not isinstance(position, list) or len(position) != len(position_types)
            or any(not isinstance(part, expected) for part, expected in zip(position, position_types))):
        raise stale_page_cursor()
    return position


def _paper_seek_after(paper_time: str, source: str, paper_id: str, position: list) -> tuple[str, tuple]:
    if not position:
        return "", ()
    time, last_source, last_id = position
    return (f"AND {paper_time} <= ? AND ({paper_time} < ? OR ({source}, {paper_id}) > (?, ?))",
            (time, time, last_source, last_id))


def _search_papers(conn: sqlite3.Connection | None, filters: dict, args: dict, actor: dict, purpose: str) -> dict:
    limit, offset = _page(args)
    context, cursor = _row_page_cursor(filters, args, actor, purpose, limit)
    position = _row_position(cursor, (str, str, str))
    start, end = _date_range(filters)
    conditions, params = _timestamp_conditions(
        PAPER_PUBLISHED_SQL.format(table="dp."),
        start, end,
    )
    for field, validate in (("source", _source), ("paper_id", _paper_id)):
        if field in filters:
            conditions.append(f"dp.{field} = ?")
            params.append(validate(filters[field]))
    query = _text(filters.get("query", ""), "query", 300, empty=True)
    if query:
        pattern = DailyResearchStore._like_pattern(query)
        conditions.append("(dp.paper_id LIKE ? ESCAPE '\\' OR dp.paper_json LIKE ? ESCAPE '\\' OR dp.score_json LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern, pattern])
    if "min_score" in filters:
        minimum = filters["min_score"]
        if type(minimum) not in (int, float) or not -1e100 <= minimum <= 1e100:
            raise _invalid("min_score")
        conditions.append("""
            CASE WHEN json_valid(dp.score_json) THEN
                CASE WHEN json_type(dp.score_json, '$.total_score') IN ('integer', 'real', 'text')
                     THEN finite_paper_score(json_extract(dp.score_json, '$.total_score')) END
            END >= ?
        """)
        params.append(float(minimum))
    liked_only = filters.get("liked_only", False)
    if type(liked_only) is not bool:
        raise _invalid("liked_only")
    columns = _table_columns(conn, "daily_papers") if conn is not None else {}
    if not columns:
        return {**_paged([], limit, offset, available=False), "next_cursor": None}
    preferences, join = DailyResearchStore.paper_preference_projection(conn)
    if liked_only:
        if not join:
            return {**_paged([], limit, offset, available=True), "next_cursor": None}
        conditions.append("pp.preference = 'like'")

    where = "WHERE " + " AND ".join(conditions) if conditions else ""
    candidate_cte = ""
    paper_rows = "daily_papers dp"
    candidate_params = ()
    if query:
        expression = candidate_expression(query)
        if expression is not None and PaperSearchIndex.can_read_candidates(conn, expression):
            # Scan only the primary-key index for IDs. The trigram index covers
            # the two JSON columns, and the exact LIKE predicates verify matches.
            candidate_cte = f"""candidates AS (
                {CANDIDATE_VARIANTS_SQL}
                UNION
                SELECT source, paper_id FROM daily_papers WHERE paper_id LIKE ? ESCAPE '\\'
            ),"""
            paper_rows = ("candidates CROSS JOIN daily_papers dp "
                          "ON dp.source = candidates.source AND dp.paper_id = candidates.paper_id")
            candidate_params = (expression, pattern)
    paper_time = PAPER_ACTIVITY_SQL.format(table="dp.")
    group = "dp.source, dp.paper_id"
    if "entity_id" in columns:
        group = "dp.entity_id, CASE WHEN dp.entity_id IS NULL THEN dp.source END, " \
                "CASE WHEN dp.entity_id IS NULL THEN dp.paper_id END"
    fields = ("source", "paper_id", "canonical_id", "version", "entity_id", "paper_json", "score_json",
              "completed_at", "scored_at", "metadata_updated_at")
    projection = ", ".join(f"dp.{field}" for field in fields if field in columns)
    if not conditions:
        # Let SQLite stop at the requested page using the activity index.
        # Resolve the newest variant of each entity using its ordered index.
        representative = "1"
        if "entity_id" in columns:
            variant_time = PAPER_ACTIVITY_SQL.format(table="variant.")
            representative = f"""(dp.entity_id IS NULL OR (dp.source, dp.paper_id) = (
                SELECT variant.source, variant.paper_id FROM daily_papers variant
                WHERE variant.entity_id = dp.entity_id
                ORDER BY {variant_time} DESC, variant.source, variant.paper_id LIMIT 1
            ))"""
        seek, seek_params = _paper_seek_after(paper_time, "dp.source", "dp.paper_id", position)
        page_sql = f"""WITH page AS (
            SELECT dp.source, dp.paper_id, {paper_time} AS paper_time FROM daily_papers dp
            WHERE {representative} {seek}
            ORDER BY {paper_time} DESC, dp.source, dp.paper_id LIMIT ? OFFSET ?
        )"""
    else:
        seek, seek_params = _paper_seek_after("paper_time", "source", "paper_id", position)
        page_sql = f"""WITH {candidate_cte} matched AS (
            SELECT dp.source, dp.paper_id, {paper_time} AS paper_time,
                ROW_NUMBER() OVER (PARTITION BY {group}
                    ORDER BY {paper_time} DESC, dp.source, dp.paper_id) AS representative
            FROM {paper_rows} {join if liked_only else ''} {where}
        ), page AS (
            SELECT source, paper_id, paper_time FROM matched WHERE representative = 1 {seek}
            ORDER BY paper_time DESC, source, paper_id LIMIT ? OFFSET ?
        )"""
    rows = conn.execute(
        f"""{page_sql}
        SELECT page.paper_time, {projection}, {preferences} FROM page
        JOIN daily_papers dp ON dp.source = page.source AND dp.paper_id = page.paper_id
        {join} ORDER BY page.paper_time DESC, page.source, page.paper_id
        """,
        (*candidate_params, *params, *seek_params, limit + 1, offset),
    ).fetchall()
    page = _paged([_paper_summary(row) for row in rows], limit, offset, available=True)
    page["next_cursor"] = None
    if position:
        page["next_offset"] = None
    if len(rows) > limit:
        last = rows[limit - 1]
        page["next_cursor"] = encode_cursor({**context, "at": [last["paper_time"], last["source"], last["paper_id"]]}, purpose)
    return page


def _paper_section(values: dict, view: str, args: dict, actor: dict) -> dict:
    max_chars = args.get("max_chars", DEFAULT_PAGE_CHARS)
    if type(max_chars) is not int or not 1 <= max_chars <= MAX_PAGE_CHARS:
        raise _invalid("max_chars")
    if "cursor" in args and (not isinstance(args["cursor"], str) or not 1 <= len(args["cursor"]) <= 4096):
        raise _invalid("cursor")
    raw = values.get("paper_json" if view == "metadata" else f"{view}_json")
    text = raw if isinstance(raw, str) else ""
    status = "available"
    if raw is None or raw == "":
        status = "missing"
    elif view == "metadata":
        metadata = _decode_json_object(text)
        if metadata is None:
            status, text = "invalid", ""
        else:
            fields = {field: metadata[field] for field in (*_EDIT_PROPERTIES, "doi")
                      if field != "preference" and field in metadata}
            fields["abstract_cn"] = values.get("abstract_cn")
            text = json.dumps(fields, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    elif "cursor" not in args and (not isinstance(raw, str) or _decode_json_object(raw) is None):
        status, text = "invalid", ""
    revision = DailyResearchStore.paper_revision(values)
    content_revision = hashlib.sha256(text.encode("utf-8")).hexdigest()
    purpose = "papers/section"
    position = page_position(args, actor, purpose, f"{revision}:{content_revision}")
    return text_page({
        "source": values["source"], "paper_id": values["paper_id"], "view": view,
        "revision": revision, "content_revision": content_revision,
        "content_type": "application/json", "status": status,
    }, text, max_chars, position, purpose)


def _get_paper(conn: sqlite3.Connection | None, source: str, paper_id: str, args: dict, actor: dict) -> dict:
    view = args.get("view", "details")
    if view not in _PAPER_VIEWS:
        raise _invalid("view")
    if view == "details" and ({"cursor", "max_chars"} & args.keys()):
        raise _invalid("view")
    row = (DailyResearchStore.select_exact_paper(conn, source, paper_id)
           if conn is not None and _table_columns(conn, "daily_papers") else None)
    if row is None:
        if "cursor" in args:
            raise stale_page_cursor()
        raise _not_found()
    values = dict(row)
    if view != "details":
        return _paper_section(values, view, args, actor)
    paper = _paper_summary(row, compact=False)
    metadata = _json_object(values.get("paper_json"), max_bytes=512_000)
    variants = []
    if paper["entity_id"]:
        variants = [dict(variant) for variant in conn.execute(
            "SELECT source, paper_id, canonical_id, version FROM daily_papers "
            "WHERE entity_id = ? AND NOT (source = ? AND paper_id = ?) "
            "ORDER BY source, paper_id LIMIT 25",
            (paper["entity_id"], source, paper_id),
        )]
    result = {
        **paper,
        "abstract": _bounded_text(metadata.get("abstract"), 24_000),
        "abstract_cn": _bounded_text(values.get("abstract_cn"), 16_000),
        "journal": _bounded_text(metadata.get("journal"), 800),
        "doi": _bounded_text(metadata.get("doi"), 512),
        "url": safe_configured_http_url(_bounded_text(metadata.get("url"), 2_000)) or None,
        "pdf_url": safe_configured_http_url(_bounded_text(metadata.get("pdf_url"), 2_000)) or None,
        "variants": variants,
    }
    full_fields = {**metadata, "abstract_cn": values.get("abstract_cn")}
    truncated = [field for field in ("title", "abstract", "abstract_cn", "authors", "categories",
                                     "published_date", "journal", "doi")
                 if full_fields.get(field) and full_fields[field] != result[field]]
    if truncated:
        result["truncated_fields"] = truncated
    section_status = {}
    for section, maximum in _PAPER_SECTION_BYTES.items():
        raw = values.get(f"{section}_json")
        result[section] = {}
        if raw is None or raw == "":
            continue
        if isinstance(raw, str) and len(raw.encode("utf-8")) > maximum:
            section_status[section] = "paged"
        elif not isinstance(raw, str) or (document := _decode_json_object(raw)) is None:
            section_status[section] = "invalid"
        else:
            result[section] = document
    if section_status:
        result["section_status"] = section_status
    if result_size(result) <= MAX_RESULT_BYTES:
        return result
    for section in ("analysis", "score"):
        if result[section]:
            result[section] = {}
            section_status[section] = "paged"
            result["section_status"] = section_status
            if result_size(result) <= MAX_RESULT_BYTES:
                return result
    omitted = result["omitted_fields"] = []
    for field in ("variants", "abstract_cn", "abstract", "authors", "categories"):
        if result[field]:
            result[field] = [] if isinstance(result[field], list) else None
            omitted.append(field)
            if field != "variants" and field not in truncated:
                truncated.append(field)
                result["truncated_fields"] = truncated
            if result_size(result) <= MAX_RESULT_BYTES:
                break
    return result


def _dataset_description(key: str, dataset: dict) -> dict:
    info = {"name": key, **{field: dataset[field] for field in ("description", "fields", "filters")}}
    if summary := _AGGREGATES.get(key):
        info["aggregation"] = {
            "group_by": summary["groups"], "metrics": (*summary["counts"], *summary["totals"]),
        }
    return info


def _dataset_seek(order: list[str], position: list, nullable: set[str]) -> list[tuple[str, tuple]]:
    if not position:
        return [("", ())]
    if not nullable:
        columns, placeholders = ", ".join(order), ", ".join("?" for _ in order)
        return [(f"({columns}) < ({placeholders})", tuple(position))]

    # A row-value comparison can't seek past NULLs. Use disjoint index ranges
    # based on the first differing column and keep DESC's NULLs-last ordering.
    ranges = []
    equal_prefix = []
    for index, (column, value) in enumerate(zip(order, position)):
        prefix_values = tuple(position[:index])
        if value is not None:
            ranges.append((" AND ".join([*equal_prefix, f"{column} < ?"]), (*prefix_values, value)))
            if column in nullable:
                ranges.append((" AND ".join([*equal_prefix, f"{column} IS NULL"]), prefix_values))
        equal_prefix.append(f"{column} IS ?")
    return ranges


def _position_digest(position: list) -> str:
    return hashlib.sha256(json.dumps(position, separators=(",", ":")).encode()).hexdigest()


def _dataset_row_position(conn: sqlite3.Connection, table: str, order: list[str], cursor: dict) -> list:
    if "key_digest" not in cursor:
        value_types = (str, int, float, type(None))
        return _row_position(cursor, (value_types,) * (len(order) - 1) + (int,))
    row_id, = _row_position(cursor, (int,))
    row = conn.execute(f"SELECT {', '.join(order)} FROM {table} WHERE rowid = ?", (row_id,)).fetchone()
    if row is None or _position_digest(list(row)) != cursor["key_digest"]:
        raise stale_page_cursor()
    return list(row)


def _query_dataset(conn: sqlite3.Connection | None, key: str, filters: dict, args: dict, actor: dict,
                   *, summary: dict | None, group_by: list[str]) -> dict:
    limit, offset = _page(args)
    dataset = _DATASETS[key]
    order_fields = dataset["sort"]
    purpose = f"datasets/{key}"
    if summary is None:
        context, cursor = _row_page_cursor(filters, args, actor, purpose, limit)
    elif "cursor" in args:
        raise _invalid("cursor")
    start, end = _date_range(filters)
    table = dataset["table"]
    fields = dataset["fields"]
    columns = _table_columns(conn, table) if conn is not None else {}
    if not columns:
        page = _paged([], limit, offset, available=False)
        if summary is None:
            page["next_cursor"] = None
        return page
    expressions = {field: field if field in columns else dataset["fallbacks"].get(field, "NULL")
                   for field in fields}
    if "has_report" in fields:
        expressions["has_report"] = "CASE WHEN report_path IS NULL OR report_path = '' THEN 0 ELSE 1 END" \
            if "report_path" in columns else "0"
    date_column = expressions[order_fields[0]]
    conditions, params = _timestamp_conditions(date_column, start, end)
    for field, value in filters.items():
        if field in {"date_from", "date_to"}:
            continue
        validate = {"source": _source, "paper_id": _paper_id}.get(field)
        normalized = validate(value) if validate else _text(value, field, 160)
        conditions.append(f"{expressions[field]} = ?")
        params.append(normalized)
    where = " AND ".join(conditions) if conditions else "1"
    if summary is not None:
        dimensions = {**expressions, "day": f"substr({date_column}, 1, 10)"}
        outputs = {field: dimensions[field] for field in group_by}
        outputs.update(summary["counts"])
        outputs.update({field: f"COALESCE(SUM({expressions[field]}), 0)" for field in summary["totals"]})
        projection = ", ".join(f"{expression} AS {field}" for field, expression in outputs.items())
        group = "GROUP BY " + ", ".join(dimensions[field] for field in group_by) if group_by else ""
        sort = "ORDER BY " + ", ".join(group_by) if group_by else ""
        rows = [dict(row) for row in conn.execute(
            f"SELECT {projection} FROM {table} WHERE {where} {group} {sort} LIMIT ? OFFSET ?",
            (*params, limit + 1, offset),
        )]
        return _paged(rows, limit, offset, available=True)

    # The legacy sort fields can tie. SQLite's rowid is unique even in older
    # ledgers without the current primary keys or a delivery_id column.
    position_fields = (*order_fields, "cursor_rowid")
    order = [*(expressions[field] for field in order_fields), "rowid"]
    position = _dataset_row_position(conn, table, order, cursor)
    nullable = {expressions[field] for field in order_fields if field not in columns or not columns[field]["notnull"]}
    projection = ", ".join(f"{expressions[field]} AS {field}" for field in fields)
    select = f"SELECT {projection}, rowid AS cursor_rowid FROM {table} WHERE {where}"
    selects, parameters = [], []
    for seek, seek_params in _dataset_seek(order, position, nullable):
        selects.append(f"{select} AND {seek}" if seek else select)
        parameters.extend((*params, *seek_params))
    query = " UNION ALL ".join(selects)
    sort = ", ".join(f"{field} DESC" for field in position_fields)
    rows = [dict(row) for row in conn.execute(
        f"{query} ORDER BY {sort} LIMIT ? OFFSET ?", (*parameters, limit + 1, offset),
    )]
    page = _paged(rows, limit, offset, available=True)
    page["next_cursor"] = None
    if position:
        page["next_offset"] = None
    if len(rows) > limit:
        last = rows[limit - 1]
        keys = [last[field] for field in position_fields]
        next_cursor = encode_cursor({**context, "at": keys}, purpose)
        if len(next_cursor) > _PAGE["cursor"]["maxLength"]:
            # An unusually long stored ID can exceed the cursor size limit.
            # Verify its sort keys when resolving the shorter rowid reference.
            next_cursor = encode_cursor({**context, "at": [keys[-1]], "key_digest": _position_digest(keys)}, purpose)
        page["next_cursor"] = next_cursor
    for row in rows:
        del row["cursor_rowid"]
        if "has_report" in row:
            row["has_report"] = bool(row["has_report"])
    return page


def _changes(raw: Any) -> dict:
    if not isinstance(raw, dict) or not raw or set(raw) - _EDIT_PROPERTIES.keys():
        raise _invalid("changes")
    changes = {}
    for field, value in raw.items():
        rule = _EDIT_PROPERTIES[field]
        if field in {"authors", "categories"}:
            if not isinstance(value, list) or len(value) > rule["maxItems"]:
                raise _invalid(field)
            cleaned = [_text(item, field, rule["items"]["maxLength"]) for item in value]
            changes[field] = DailyResearchStore._dedupe_display_strings(cleaned)
        elif field == "preference":
            if value not in rule["enum"]:
                raise _invalid(field)
            changes[field] = value
        elif field == "journal" and value is None:
            changes[field] = None
        elif field == "published_date":
            day = _text(value, field, 40)
            try:
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T.+)?", day):
                    raise ValueError
                changes[field] = datetime.fromisoformat(day).isoformat()
            except ValueError as exc:
                raise _invalid(field) from exc
        else:
            changes[field] = _text(value, field, rule["maxLength"], empty=field in {"abstract", "journal"})
    return changes


def _update_paper(db_path: Path, data_dir: Path, args: dict, actor: dict) -> dict:
    source, paper_id = _identity(args)
    expected = _revision(args.get("expected_revision"))
    changes = _changes(args.get("changes"))
    authorize = actor.get("recheck")
    # Metadata edits can invalidate a worker's scoring or analysis input.
    # Favorites use the same shared activity gate as the WebUI.
    with _database_write_activity(data_dir, exclusive=changes.keys() != {"preference"}):
        if not db_path.is_file():
            raise _not_found()
        if authorize is not None:
            authorize()
        try:
            with closing(DailyResearchStore(db_path)) as store:
                result = store.update_exact_paper(
                    source, paper_id, changes, expected_revision=expected, authorize=authorize,
                )
        except PaperRevisionConflict as exc:
            raise _conflict(exc.current_revision) from exc
        except LookupError as exc:
            raise _not_found() from exc
        except ValueError as exc:
            raise McpError("INVALID_PAPER_RECORD", "已保存的论文记录无法更新。") from exc
    for difference in result["changes"].values():
        for bound in ("before", "after"):
            value = difference[bound]
            if isinstance(value, str):
                shortened = _bounded_text(value, 8_000)
            elif isinstance(value, list):
                shortened = _strings(value, 40, 500)
            else:
                continue
            if shortened != value:
                difference[bound] = shortened
                difference[f"{bound}_truncated"] = True
    return result


def _rescore_records(db_path: Path, queue_dir: Path, request_id: str, *,
                     include_fingerprint: bool = False) -> tuple[dict | None, dict | None]:
    # The worker commits the SQLite result before publishing its success receipt.
    receipt_error = None
    try:
        receipt = read_paper_rescore_status(queue_dir, request_id)
    except OSError as exc:
        receipt_error = exc
        receipt = None
    with _read_database(db_path) as conn:
        result = DailyResearchStore.select_rescore_result(
            conn, request_id, include_request_fingerprint=include_fingerprint,
        ) if conn is not None else None
    if result is None and receipt_error is not None:
        raise receipt_error
    return result, receipt


def _rescore_status(db_path: Path, queue_dir: Path, request_id: str) -> dict:
    result, receipt = _rescore_records(db_path, queue_dir, request_id)
    if result is not None:
        return {"state": "succeeded", "retryable": False, **result}
    if receipt is None:
        raise McpError("REQUEST_NOT_FOUND", "未找到此论文重评任务。")
    return _rescore_receipt(receipt)


def _rescore_receipt(receipt: dict) -> dict:
    state = receipt["state"]
    if state == "succeeded":
        state = "result_unavailable"
    issue = sanitize_task_error_summary(receipt.get("error_summary")) or None
    if state == "result_unavailable":
        issue = "当前数据库缺少该任务的评分结果，可以重新提交。"
    identity = receipt.get("args", {})
    return {
        "request_id": receipt["request_id"], "state": state, "retryable": state in _RETRYABLE_STATES,
        "source": identity.get("source"), "paper_id": identity.get("paper_id"),
        "created_at": receipt.get("created_at"), "started_at": receipt.get("started_at"),
        "updated_at": receipt.get("updated_at"), "retry_of": receipt.get("retry_of"), "issue": issue,
    }


def _replay_rescore(db_path: Path, queue_dir: Path, request_id: str, fingerprint: str) -> dict | None:
    result, receipt = _rescore_records(db_path, queue_dir, request_id, include_fingerprint=True)
    existing = result if result is not None else receipt
    if existing is None:
        return None
    if existing.get("request_fingerprint") != fingerprint:
        raise McpError("IDEMPOTENCY_CONFLICT", "该重评请求键已用于其他参数，请为新请求使用新的键。")
    if result is not None:
        result.pop("request_fingerprint", None)
        return {"state": "succeeded", "retryable": False, **result, "created": False}
    return {**_rescore_receipt(receipt), "created": False}


def _enqueue_rescore(db_path: Path, data_dir: Path, queue_dir: Path, args: dict, actor: dict) -> dict:
    source, paper_id = _identity(args)
    expected = _revision(args["expected_revision"]) if "expected_revision" in args else None
    retry_of = _request_id(args["retry_of"], "retry_of") if "retry_of" in args else None
    request_id = fingerprint = None
    authorize = actor.get("recheck")
    if "idempotency_key" in args:
        key = _request_id(args["idempotency_key"], "idempotency_key")
        namespace_name = json.dumps(["arxiv-daily-researcher/rescore", actor["username"], key])
        request_id = uuid.uuid5(uuid.NAMESPACE_URL, namespace_name).hex
        fingerprint = hashlib.sha256(json.dumps([source, paper_id, expected, retry_of]).encode()).hexdigest()
    guard = trigger_enqueue_guard(queue_dir, PAPER_RESCORE_MODE) if request_id else nullcontext()
    with _database_write_activity(data_dir), guard:
        if request_id:
            if authorize is not None:
                authorize()
            replay = _replay_rescore(db_path, queue_dir, request_id, fingerprint)
            if replay is not None:
                return replay
        if retry_of is not None:
            previous = _rescore_status(db_path, queue_dir, retry_of)
            if (previous["source"], previous["paper_id"]) != (source, paper_id) or not previous["retryable"]:
                raise McpError("REQUEST_NOT_RETRYABLE", "请选择同一论文的未成功重评任务。")
        with _read_database(db_path) as conn:
            if conn is None or not _table_columns(conn, "daily_papers"):
                raise _not_found()
            row = DailyResearchStore.select_exact_paper(conn, source, paper_id)
            if row is None:
                raise _not_found()
            current = DailyResearchStore.paper_revision(row)
            if expected is not None and expected != current:
                raise _conflict(current)
            worker_args = {
                "source": source, "paper_id": paper_id,
                "expected_revision": DailyResearchStore.paper_rescore_revision(row),
            }
        if request_id:
            payload = build_trigger_payload(PAPER_RESCORE_MODE, retry_of=retry_of, **worker_args)
            payload.update(request_id=request_id, request_fingerprint=fingerprint)
            if authorize is not None:
                authorize()
            path = enqueue_rescore_payload(queue_dir, payload)
            created = True
        else:
            path, created = enqueue_trigger_once(
                queue_dir, PAPER_RESCORE_MODE, retry_of=retry_of, authorize=authorize, **worker_args,
            )
    request_id = path.stem.rsplit("_", 1)[-1]
    state = "queued" if created or path.suffix == ".json" else "running"
    return {"request_id": request_id, "state": state, "source": source, "paper_id": paper_id,
            "revision": current, "created": created}


def call(name: str, args: dict, actor: dict) -> dict:
    if name not in _TOOL_SCOPES:
        raise McpError("UNKNOWN_TOOL", "工具不存在，请刷新工具列表。")
    _require_scope(actor, _TOOL_SCOPES[name])
    if name == "list_datasets":
        return {"datasets": [
            _dataset_description(key, dataset)
            for key, dataset in _DATASETS.items() if dataset["scope"] in actor["scopes"]
        ]}
    if name == "query_dataset":
        key = args.get("dataset")
        if not isinstance(key, str) or key not in _DATASETS:
            raise _invalid("dataset")
        dataset = _DATASETS[key]
        _require_scope(actor, dataset["scope"])
        filters = args.get("filters", {})
        if not isinstance(filters, dict) or set(filters) - set(dataset["filters"]):
            raise _invalid("filters")
        mode = args.get("mode", "rows")
        group_by = args.get("group_by", [])
        if mode not in ("rows", "aggregate") or (mode == "rows" and "group_by" in args):
            raise _invalid("mode")
        summary = _AGGREGATES.get(key) if mode == "aggregate" else None
        if mode == "aggregate" and summary is None:
            raise _invalid("mode")
        if not isinstance(group_by, list) or any(
            field not in (summary["groups"] if summary else ()) for field in group_by
        ) or len(set(group_by)) != len(group_by):
            raise _invalid("group_by")
        with _read_database(_paths()[0]) as conn:
            if key == "papers":
                page = _search_papers(conn, filters, args, actor, "datasets/papers")
            else:
                page = _query_dataset(conn, key, filters, args, actor, summary=summary, group_by=group_by)
        if summary is not None:
            page.update(mode=mode, group_by=group_by)
        return {"dataset": key, **page}
    db_path, data_dir, queue_dir = _paths()
    if name == "update_paper":
        return _update_paper(db_path, data_dir, args, actor)
    if name == "set_paper_preference":
        return _update_paper(db_path, data_dir, {**args, "changes": {"preference": args.get("preference")}}, actor)
    if name == "rescore_paper":
        return _enqueue_rescore(db_path, data_dir, queue_dir, args, actor)
    if name == "get_rescore_status":
        return _rescore_status(db_path, queue_dir, _request_id(args.get("request_id")))
    with _read_database(db_path) as conn:
        if name == "get_paper":
            return _get_paper(conn, *_identity(args), args, actor)
        filters = {key: value for key, value in args.items() if key in _PAPER_FILTERS}
        return _search_papers(conn, filters, args, actor, "papers/search")
