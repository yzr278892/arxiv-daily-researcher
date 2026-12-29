"""Derived trigram candidates for the ledger's literal text search."""

import logging
import sqlite3
import threading
import time


logger = logging.getLogger(__name__)

_MIGRATION = "paper_search_trigram_v1"
_BATCH_ROWS = 512
_WORK_SECONDS = 1.0
_MAX_CANDIDATES = 4096
_OBJECTS = (
    "paper_search_trigrams", "paper_search_documents", "idx_paper_search_pending",
    "paper_search_progress", "paper_search_insert", "paper_search_update", "paper_search_delete",
)

# Use the same expressions in the ledger indexes and their queries.
PAPER_ACTIVITY_SQL = "COALESCE({table}completed_at, {table}last_seen_at, {table}first_seen_at, '')"
PAPER_PUBLISHED_SQL = "CASE WHEN json_valid({table}paper_json) THEN json_extract({table}paper_json, '$.published_date') END"

# A stale index entry can only add candidates. Include all pending documents
# to cover commits made since the last index batch, even by an older worker.
_CANDIDATE_SEARCH_IDS_SQL = """
        SELECT rowid AS search_id FROM paper_search_trigrams
        WHERE paper_search_trigrams MATCH ?
        UNION
        SELECT search_id FROM paper_search_documents WHERE pending = 1
"""

CANDIDATE_VARIANTS_SQL = f"""
    SELECT d.source, d.paper_id FROM ({_CANDIDATE_SEARCH_IDS_SQL}) candidates
    JOIN paper_search_documents d USING (search_id)
"""

CANDIDATE_ENTITIES_SQL = f"""
    SELECT dp.entity_id FROM ({_CANDIDATE_SEARCH_IDS_SQL}) candidates
    JOIN paper_search_documents d USING (search_id)
    JOIN daily_papers dp ON dp.source = d.source AND dp.paper_id = d.paper_id
"""


def candidate_expression(query: str) -> str | None:
    """Choose quoted trigrams that every literal match must contain."""
    if len(query) < 3 or "\x00" in query:
        return None
    last = len(query) - 3
    starts = (0, last // 3, 2 * last // 3, last)
    grams = dict.fromkeys(query[start : start + 3] for start in starts)
    # detail=none stores document IDs only. Individual trigrams separated
    # by AND use those IDs without requiring token position data.
    return " AND ".join('"' + gram.replace('"', '""') + '"' for gram in grams)


class PaperSearchIndex:
    """Incrementally maintain a disposable index in the shared ledger."""

    def __init__(self):
        self._local = threading.local()

    @staticmethod
    def _schema_exists(conn: sqlite3.Connection) -> bool:
        placeholders = ",".join("?" for _ in _OBJECTS)
        objects_exist = conn.execute(
            f"""
            SELECT COUNT(*) = ? AND EXISTS (
                SELECT 1 FROM schema_migrations WHERE migration = ?
            )
            FROM sqlite_schema WHERE name IN ({placeholders})
            """,
            (len(_OBJECTS), _MIGRATION, *_OBJECTS),
        ).fetchone()[0]
        return bool(objects_exist and conn.execute(
            "SELECT 1 FROM paper_search_progress WHERE id = 1"
        ).fetchone())

    @staticmethod
    def _create_trigrams(conn: sqlite3.Connection) -> None:
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE paper_search_trigrams USING fts5("
                "paper_json, score_json, tokenize=trigram, detail=none, "
                "content='', contentless_delete=1)"
            )
        except sqlite3.OperationalError as exc:
            if "unrecognized option" not in str(exc).lower() or "contentless_delete" not in str(exc):
                raise
            # FTS5 builds before SQLite 3.43 can use a regular content table.
            conn.execute(
                "CREATE VIRTUAL TABLE paper_search_trigrams USING fts5("
                "paper_json, score_json, tokenize=trigram, detail=none, columnsize=0)"
            )

    @classmethod
    def _install_schema(cls, conn: sqlite3.Connection) -> None:
        for trigger in ("paper_search_insert", "paper_search_update", "paper_search_delete"):
            conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
        # Clear an incomplete derived schema before it can hide ledger rows.
        for table in ("paper_search_trigrams", "paper_search_documents", "paper_search_progress"):
            conn.execute(f"DROP TABLE IF EXISTS {table}")
        cls._create_trigrams(conn)
        conn.execute("""
            CREATE TABLE paper_search_documents (
                search_id INTEGER PRIMARY KEY,
                source TEXT NOT NULL,
                paper_id TEXT NOT NULL,
                pending INTEGER NOT NULL DEFAULT 1,
                UNIQUE(source, paper_id)
            )
        """)
        conn.execute("""
            CREATE INDEX idx_paper_search_pending ON paper_search_documents(search_id)
            WHERE pending = 1
        """)
        conn.execute("""
            CREATE TABLE paper_search_progress (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                last_source TEXT,
                last_paper_id TEXT,
                complete INTEGER NOT NULL DEFAULT 0
            )
        """)
        conn.execute("INSERT INTO paper_search_progress (id) VALUES (1)")

        # Use the real identity instead of daily_papers.rowid, which can be
        # reused on deletion or change when an external tool vacuums the DB.
        # These triggers use ordinary SQLite only, including on older writers
        # whose SQLite build cannot open the optional virtual table.
        mark_new = """
            INSERT INTO paper_search_documents(source, paper_id) VALUES (NEW.source, NEW.paper_id)
            ON CONFLICT(source, paper_id) DO UPDATE SET pending = 1 WHERE pending = 0;
        """
        mark_old = """
            UPDATE paper_search_documents SET pending = 1
            WHERE source = OLD.source AND paper_id = OLD.paper_id AND pending = 0;
        """
        conn.execute(f"""
            CREATE TRIGGER paper_search_insert AFTER INSERT ON daily_papers BEGIN
                {mark_new}
            END
        """)
        conn.execute(f"""
            CREATE TRIGGER paper_search_update
            AFTER UPDATE OF source, paper_id, paper_json, score_json ON daily_papers
            WHEN OLD.source IS NOT NEW.source OR OLD.paper_id IS NOT NEW.paper_id
                OR OLD.paper_json IS NOT NEW.paper_json OR OLD.score_json IS NOT NEW.score_json
            BEGIN
                {mark_old}
                {mark_new}
            END
        """)
        conn.execute(f"""
            CREATE TRIGGER paper_search_delete AFTER DELETE ON daily_papers BEGIN
                {mark_old}
            END
        """)
        conn.execute(
            """INSERT OR REPLACE INTO schema_migrations(migration, applied_at)
               VALUES (?, datetime('now'))""",
            (_MIGRATION,),
        )

    def backfill_complete(self, conn: sqlite3.Connection) -> bool:
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        if getattr(self._local, "schema", None) != (conn, version, True):
            return False
        row = conn.execute("SELECT complete FROM paper_search_progress WHERE id = 1").fetchone()
        return bool(row and row[0])

    def can_narrow(self, conn: sqlite3.Connection, expression: str) -> bool:
        return self.backfill_complete(conn) and self._selective(conn, expression)

    @classmethod
    def can_read_candidates(cls, conn: sqlite3.Connection, expression: str) -> bool:
        """Check the optional index within the caller's existing read snapshot."""
        try:
            if not cls._schema_exists(conn):
                return False
            row = conn.execute("SELECT complete FROM paper_search_progress WHERE id = 1").fetchone()
            return bool(row and row[0]) and cls._selective(conn, expression)
        except sqlite3.OperationalError as exc:
            # Legacy ledgers and older SQLite builds can use the exact scan.
            message = str(exc).lower()
            if any(part in message for part in (
                "no such table: schema_migrations", "no such module", "no such tokenizer",
                "unrecognized option",
            )):
                return False
            raise

    @staticmethod
    def _selective(conn: sqlite3.Connection, expression: str) -> bool:
        # The index helps when it avoids most ledger reads. For a common
        # substring, avoid joining and materializing thousands of candidates.
        broad = conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM paper_search_trigrams WHERE paper_search_trigrams MATCH ?
                LIMIT 1 OFFSET ?
            ) OR EXISTS (
                SELECT 1 FROM paper_search_documents WHERE pending = 1
                LIMIT 1 OFFSET ?
            )
        """, (expression, _MAX_CANDIDATES, _MAX_CANDIDATES)).fetchone()[0]
        return not broad

    @staticmethod
    def _work_remains(conn: sqlite3.Connection) -> bool:
        row = conn.execute("""
            SELECT NOT complete OR EXISTS (
                SELECT 1 FROM paper_search_documents WHERE pending = 1
            )
            FROM paper_search_progress WHERE id = 1
        """).fetchone()
        return bool(row and row[0])

    @staticmethod
    def _backfill_keys(conn: sqlite3.Connection) -> None:
        last_source, last_paper_id, complete = conn.execute(
            "SELECT last_source, last_paper_id, complete FROM paper_search_progress WHERE id = 1"
        ).fetchone()
        if complete:
            return
        where = "" if last_source is None else "WHERE (source, paper_id) > (?, ?)"
        params = () if last_source is None else (last_source, last_paper_id)
        rows = conn.execute(
            f"""SELECT source, paper_id FROM daily_papers {where}
                ORDER BY source, paper_id LIMIT ?""",
            (*params, _BATCH_ROWS),
        ).fetchall()
        conn.executemany(
            "INSERT OR IGNORE INTO paper_search_documents(source, paper_id) VALUES (?, ?)",
            rows,
        )
        if rows:
            last_source, last_paper_id = rows[-1]
        conn.execute(
            """UPDATE paper_search_progress SET last_source = ?, last_paper_id = ?, complete = ?
               WHERE id = 1""",
            (last_source, last_paper_id, len(rows) < _BATCH_ROWS),
        )

    @classmethod
    def _index_batch(cls, conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            cls._backfill_keys(conn)
            pending = [row[0] for row in conn.execute(
                "SELECT search_id FROM paper_search_documents WHERE pending = 1 ORDER BY search_id LIMIT ?",
                (_BATCH_ROWS,),
            )]
            if not pending:
                return
            placeholders = ",".join("?" for _ in pending)
            where = f"search_id IN ({placeholders})"
            conn.execute(f"DELETE FROM paper_search_trigrams WHERE rowid IN ({placeholders})", pending)
            conn.execute(f"""
                INSERT INTO paper_search_trigrams(rowid, paper_json, score_json)
                SELECT d.search_id, dp.paper_json, dp.score_json
                FROM paper_search_documents d
                JOIN daily_papers dp ON dp.source = d.source AND dp.paper_id = d.paper_id
                WHERE {where}
            """, pending)
            conn.execute(f"""
                DELETE FROM paper_search_documents WHERE {where} AND NOT EXISTS (
                    SELECT 1 FROM daily_papers dp
                    WHERE dp.source = paper_search_documents.source
                      AND dp.paper_id = paper_search_documents.paper_id
                )
            """, pending)
            conn.execute(f"UPDATE paper_search_documents SET pending = 0 WHERE {where}", pending)

    def prepare(self, conn: sqlite3.Connection) -> bool:
        """Advance a bounded amount of index work without waiting on writers."""
        if conn.in_transaction:
            return False
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        checked = getattr(self._local, "schema", None)
        ready = checked[2] if checked is not None and checked[:2] == (conn, version) else None
        if ready is False:
            return False
        if ready:
            try:
                if not self._work_remains(conn):
                    return True
            except sqlite3.OperationalError:
                # Another connection can change the schema after the version
                # check. Revalidate on the next request.
                self._local.schema = None
                return False

        original_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute("PRAGMA busy_timeout = 0")
        try:
            if not ready:
                if not self._schema_exists(conn):
                    with conn:
                        conn.execute("BEGIN IMMEDIATE")
                        if not self._schema_exists(conn):
                            self._install_schema(conn)
                # Preparing a MATCH checks the module and tokenizer, including
                # when a backup was made by a more capable SQLite build.
                conn.execute(
                    "SELECT rowid FROM paper_search_trigrams "
                    "WHERE paper_search_trigrams MATCH ? LIMIT 0",
                    ('"fts"',),
                )
                version = conn.execute("PRAGMA schema_version").fetchone()[0]
                self._local.schema = (conn, version, True)
                ready = True
            deadline = time.monotonic() + _WORK_SECONDS
            while self._work_remains(conn) and time.monotonic() < deadline:
                self._index_batch(conn)
        except sqlite3.OperationalError as exc:
            message = str(exc).lower()
            if any(part in message for part in ("no such module", "no such tokenizer", "unrecognized option")):
                self._local.schema = (conn, version, False)
            logger.debug("论文检索索引暂时不可用 (%s)", getattr(exc, "sqlite_errorname", "SQLITE_ERROR"))
            # A locked batch leaves its pending keys intact. If the
            # previously checked schema is already usable, search through it.
            code = getattr(exc, "sqlite_errorcode", 0) & 0xff
            return bool(ready and code in (
                sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
            ))
        finally:
            conn.execute(f"PRAGMA busy_timeout = {original_timeout}")
        return True
