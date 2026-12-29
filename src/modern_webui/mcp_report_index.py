"""Local, disposable index of normalized report bodies for MCP search."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from contextlib import ExitStack, closing, contextmanager
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from threading import Lock

from utils.paper_search_index import candidate_expression

from .report_archive import directory_fd

_INDEX_DIRECTORY = ".mcp-report-search"
# Bump the filename version whenever the schema or body projection changes.
_INDEX_NAME = "bodies-v1"
_FILE_CREATION_LOCK = Lock()
_TRIGRAM_TABLE = """
CREATE VIRTUAL TABLE IF NOT EXISTS report_body_trigrams USING fts5(
    body, content='', detail=none, tokenize='trigram case_sensitive 1'
);
"""
_SCHEMA = """
CREATE TABLE IF NOT EXISTS report_bodies (
    id INTEGER PRIMARY KEY,
    archive TEXT NOT NULL,
    report_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    body TEXT,
    indexed INTEGER NOT NULL,
    UNIQUE (archive, report_id)
);
CREATE TABLE IF NOT EXISTS index_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    archive TEXT NOT NULL,
    generation TEXT NOT NULL
);
"""
_TRIGRAM_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS index_body AFTER INSERT ON report_bodies
WHEN new.indexed BEGIN
    INSERT INTO report_body_trigrams(rowid, body) VALUES (new.id, new.body);
END;
CREATE TRIGGER IF NOT EXISTS remove_body AFTER DELETE ON report_bodies
WHEN old.indexed BEGIN
    INSERT INTO report_body_trigrams(report_body_trigrams, rowid, body)
        VALUES ('delete', old.id, old.body);
END;
"""
_BODY_LOOKUP = "FROM report_bodies WHERE archive = ? AND report_id = ? AND revision = ?"


@lru_cache(maxsize=1)
def _supports_trigram() -> bool:
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            db.executescript(_TRIGRAM_TABLE)
        except sqlite3.OperationalError:
            return False
    return True


def trigram_query(terms: Iterable[str]) -> str | None:
    # Any body match must contain the candidate trigrams for at least one
    # literal. Check the body directly if any literal has no safe expression.
    expressions = {}
    for term in terms:
        expression = candidate_expression(term)
        if expression is None:
            return None
        try:
            expression.encode("utf-8")
        except UnicodeEncodeError:
            return None
        expressions[expression] = None
    return " OR ".join(f"({expression})" for expression in expressions) or None


@contextmanager
def _connect(directory: Path, trigram: bool):
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{_INDEX_NAME}{'-trigram' if trigram else ''}.sqlite3"
    with directory_fd(None, directory.absolute().parts[1:]) as state:
        try:
            os.mkdir(_INDEX_DIRECTORY, 0o700, dir_fd=state)
        except FileExistsError:
            pass
        with directory_fd(state, (_INDEX_DIRECTORY,)) as private:
            user = os.geteuid()
            observed = os.fstat(private)
            if observed.st_uid != user or observed.st_mode & 0o077:
                raise PermissionError
            # SQLite owns the file locks. Closing another descriptor to an
            # existing database can release this process's SQLite locks.
            with _FILE_CREATION_LOCK:
                try:
                    observed = os.stat(filename, dir_fd=private, follow_symlinks=False)
                except FileNotFoundError:
                    handle = os.open(filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=private)
                    try:
                        observed = os.fstat(handle)
                    finally:
                        os.close(handle)
            if (
                not S_ISREG(observed.st_mode) or observed.st_nlink != 1
                or observed.st_uid != user or observed.st_mode & 0o077
            ):
                raise PermissionError
            # Keep SQLite and its journal under the checked private directory.
            path = Path(f"/proc/self/fd/{private}") / filename
            with closing(sqlite3.connect(path, timeout=0.25)) as db:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("PRAGMA temp_store = FILE")
                if db.execute("PRAGMA user_version").fetchone() == (0,):
                    schema = _SCHEMA + (_TRIGRAM_TABLE + _TRIGRAM_TRIGGERS if trigram else "")
                    db.executescript("BEGIN;\n" + schema + "\nPRAGMA user_version = 1; COMMIT;")
                yield db


class ReportBodyIndex:
    def __init__(self, db: sqlite3.Connection, archive: str, generation: str, trigram: bool):
        self.db = db
        self.archive = archive
        self.generation = generation
        self.trigram = trigram

    def reconcile(self, revisions: Iterable[tuple[str, str]]) -> None:
        state = self.db.execute("SELECT archive, generation FROM index_state WHERE id = 1").fetchone()
        if state == (self.archive, self.generation):
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            state = self.db.execute("SELECT archive, generation FROM index_state WHERE id = 1").fetchone()
            if state == (self.archive, self.generation):
                return
            if state is not None and state[0] == self.archive:
                self.db.execute("CREATE TEMP TABLE live_reports (report_id TEXT PRIMARY KEY, revision TEXT)")
                self.db.executemany("INSERT INTO live_reports VALUES (?, ?)", revisions)
                self.db.execute(
                    """
                    DELETE FROM report_bodies
                    WHERE archive <> ? OR NOT EXISTS (
                        SELECT 1 FROM live_reports
                        WHERE live_reports.report_id = report_bodies.report_id
                            AND live_reports.revision = report_bodies.revision
                    )
                    """,
                    (self.archive,),
                )
                self.db.execute("DROP TABLE live_reports")
            else:
                self.db.execute("DELETE FROM report_bodies")
            self.db.execute(
                "INSERT INTO index_state VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET archive = excluded.archive, generation = excluded.generation",
                (self.archive, self.generation),
            )

    def read(self, report_id: str, revision: str, query: str | None) -> tuple[str | None] | None:
        args = (self.archive, report_id, revision)
        if query and self.trigram:
            try:
                # Check the trigram posting and text revision in the same SQLite
                # snapshot. An unrelated concurrent insert cannot affect a hit.
                return self.db.execute(
                    """
                    SELECT CASE WHEN indexed AND NOT EXISTS (
                        SELECT 1 FROM report_body_trigrams
                        WHERE rowid = report_bodies.id AND report_body_trigrams MATCH ?
                    ) THEN '' ELSE body END
                    """ + _BODY_LOOKUP,
                    (query, *args),
                ).fetchone()
            except sqlite3.Error:
                self.trigram = False
        try:
            return self.db.execute("SELECT body " + _BODY_LOOKUP, args).fetchone()
        except sqlite3.Error:
            return None

    def write(self, report_id: str, revision: str, body: str | None) -> None:
        indexed = self.trigram and bool(body) and "\x00" not in body
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if self.db.execute("SELECT archive, generation FROM index_state WHERE id = 1").fetchone() != (
                    self.archive, self.generation,
                ):
                    return
                self.db.execute(
                    "DELETE FROM report_bodies WHERE archive = ? AND report_id = ? AND revision <> ?",
                    (self.archive, report_id, revision),
                )
                self.db.execute(
                    """
                    INSERT INTO report_bodies (archive, report_id, revision, body, indexed)
                    VALUES (?, ?, ?, ?, ?) ON CONFLICT(archive, report_id) DO NOTHING
                    """,
                    (self.archive, report_id, revision, body, indexed),
                )
        except sqlite3.Error:
            # This data is derived. Search can use the projected body directly.
            return


@contextmanager
def open_index(directory: Path, archive: str, generation: str,
               revisions: Iterable[tuple[str, str]]):
    with ExitStack() as stack:
        try:
            trigram = _supports_trigram()
            db = stack.enter_context(_connect(directory, trigram))
            index = ReportBodyIndex(db, archive, generation, trigram)
            index.reconcile(revisions)
        except (OSError, sqlite3.Error):
            index = None
        yield index
