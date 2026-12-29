"""Process-local inventory of regular files in the report archive."""

from __future__ import annotations

import errno
import os
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from threading import Lock

HTML_ROOTS = (
    ("daily", ("daily_research", "html")),
    ("trend", ("trend_research", "html")),
    ("keyword_trend", ("keyword_trend", "html")),
    ("supplement", ("other_reports", "supplement", "html")),
)
EXTENSIONS = {"markdown": ".md", "html": ".html", "manifest": ".json"}
LAYOUT = tuple(
    (kind, (*base[:-1], fmt), fmt)
    for kind, base in HTML_ROOTS
    for fmt in EXTENSIONS
    if fmt != "manifest" or kind in {"daily", "supplement"}
)
WEB_LAYOUT = tuple(
    (kind, base, fmt) for kind, base, fmt in LAYOUT
    if fmt == "html" or (kind == "trend" and fmt == "markdown")
)
VALIDATION_SECONDS = 30.0
TIMESTAMP_GRACE_NS = 1_000_000_000
MAX_DEPTH = 12
_MAX_ENTRIES = 150_000
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
Revision = tuple[int, int, int, int, int]
Parts = tuple[str, ...]


class ArchiveTooLarge(Exception):
    pass


class ArtifactChanged(OSError):
    pass


def file_revision(observed: os.stat_result) -> Revision:
    return (
        observed.st_dev, observed.st_ino, observed.st_mtime_ns,
        observed.st_ctime_ns, observed.st_size,
    )


@dataclass(frozen=True, slots=True)
class Artifact:
    parts: Parts
    observed: os.stat_result = field(compare=False, repr=False)
    stamp: Revision = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "stamp", file_revision(self.observed))

    @property
    def size(self) -> int:
        return self.observed.st_size


@dataclass(frozen=True, slots=True)
class _Directory:
    revision: Revision
    checked_at: float
    children: frozenset[str]
    files: dict[str, Artifact]
    entry_count: int


@dataclass(frozen=True, slots=True)
class Inventory:
    root_stamp: tuple[int, int]
    directories: dict[Parts, _Directory]

    def artifacts(self, base: Parts):
        for folder, directory in self.directories.items():
            if folder[:len(base)] == base:
                yield from directory.files.values()

    def same_files(self, previous: Inventory | None) -> bool:
        return (
            previous is not None and self.root_stamp == previous.root_stamp
            and self.directories.keys() == previous.directories.keys()
            and all(
                directory.files is previous.directories[parts].files
                for parts, directory in self.directories.items()
            )
        )


def safe_component(part: str) -> bool:
    if not part or part.startswith(".") or any(char in part for char in "/\\\x00"):
        return False
    return all(unicodedata.category(char) not in {"Cc", "Cs"} for char in part)


@contextmanager
def directory_fd(parent: int | None, parts: Parts):
    fd = os.open("/", _DIR_FLAGS) if parent is None else os.dup(parent)
    try:
        for part in parts:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular_file(observed: os.stat_result) -> bool:
    return S_ISREG(observed.st_mode) and observed.st_nlink == 1


def artifact_at(folder: int, parts: Parts) -> Artifact | None:
    try:
        observed = os.stat(parts[-1], dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return Artifact(parts, observed) if _regular_file(observed) else None


@contextmanager
def open_artifact(root: int, parts: Parts, stamp: Revision | None = None):
    with directory_fd(root, parts[:-1]) as folder:
        fd = os.open(parts[-1], _FILE_FLAGS, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        observed = os.fstat(fd)
        if not _regular_file(observed) or (stamp is not None and file_revision(observed) != stamp):
            raise ArtifactChanged
        yield stream
        if stamp is not None and file_revision(os.fstat(fd)) != stamp:
            raise ArtifactChanged


def trend_sidecar(kind: str, fmt: str, name: str) -> bool:
    return kind == "trend" and fmt == "markdown" and name.endswith("_metadata.json")


def _recent(revision: Revision) -> bool:
    return time.time_ns() - max(revision[2:4]) < TIMESTAMP_GRACE_NS


def _directory_revision(fd: int) -> Revision:
    return file_revision(os.fstat(fd))


def _refresh_directory(
    fd: int, parts: Parts, kind: str, fmt: str, previous: _Directory | None, *, refresh: bool,
) -> _Directory:
    revision = _directory_revision(fd)
    now = time.monotonic()
    changed = previous is None or previous.revision != revision
    validate = refresh or previous is None or now - previous.checked_at >= VALIDATION_SECONDS
    # Two mutations within a filesystem clock tick can have the same stamp.
    # Recheck names in that interval and retain unmodified artifact stats.
    list_entries = changed or _recent(revision)
    if not list_entries and not validate:
        return previous
    old_files = previous.files if previous and previous.revision[:2] == revision[:2] else {}
    if list_entries:
        files = {}
        children = []
        entry_count = 0
        with os.scandir(fd) as entries:
            for entry in entries:
                entry_count += 1
                if entry_count > _MAX_ENTRIES:
                    raise ArchiveTooLarge
                if not safe_component(entry.name):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    children.append(entry.name)
                    continue
                if not entry.name.lower().endswith(EXTENSIONS[fmt]) and not trend_sidecar(kind, fmt, entry.name):
                    continue
                old = old_files.get(entry.name)
                if (
                    not validate and old and entry.inode() == old.observed.st_ino
                    and entry.is_file(follow_symlinks=False)
                ):
                    files[entry.name] = old
                elif artifact := artifact_at(fd, (*parts, entry.name)):
                    files[entry.name] = artifact
    else:
        children = previous.children
        entry_count = previous.entry_count
        files = {
            name: current for name in old_files
            if (current := artifact_at(fd, (*parts, name))) is not None
        }

    checked_at = now if validate else previous.checked_at
    children = frozenset(children)
    if previous and previous.files == files:
        files = previous.files
    if (
        previous and previous.revision == revision and previous.checked_at == checked_at
        and previous.children == children and previous.entry_count == entry_count
        and previous.files is files
    ):
        return previous
    return _Directory(revision, checked_at, children, files, entry_count)


class ArchiveIndex:
    def __init__(self):
        self._lock = Lock()
        self._directories: dict[Parts, _Directory] = {}
        self._root_stamp: tuple[int, int] | None = None

    def inventory(self, root: int, layout=LAYOUT, *, refresh=False, include_source=lambda _name: True) -> Inventory:
        observed = os.fstat(root)
        root_stamp = observed.st_dev, observed.st_ino
        current = {}
        missing = set()
        entry_count = 0
        # One filesystem refresh per root. Lookup of already indexed report
        # IDs and the reads of their artifacts do not need this lock.
        with self._lock:
            if self._root_stamp != root_stamp:
                self._directories = {}
                self._root_stamp = root_stamp
            for kind, base, fmt in layout:
                pending = [()]
                while pending:
                    relative = pending.pop()
                    parts = (*base, *relative)
                    try:
                        with directory_fd(root, parts) as fd:
                            directory = _refresh_directory(
                                fd, parts, kind, fmt, self._directories.get(parts), refresh=refresh,
                            )
                    except (NotADirectoryError, FileNotFoundError):
                        missing.add(parts)
                        continue
                    except OSError as exc:
                        if exc.errno not in {errno.EACCES, errno.ELOOP}:
                            raise
                        missing.add(parts)
                        continue
                    entry_count += directory.entry_count
                    if entry_count > _MAX_ENTRIES:
                        raise ArchiveTooLarge
                    current[parts] = self._directories[parts] = directory
                    if kind != "keyword_trend" and len(relative) < MAX_DEPTH:
                        pending.extend(
                            (*relative, name) for name in directory.children
                            if relative or kind not in {"daily", "supplement"} or include_source(name)
                        )
            # Keep cached branches for the other caller and prune deleted ones.
            for parts in tuple(self._directories):
                if parts in current:
                    continue
                if parts in missing:
                    del self._directories[parts]
                    continue
                for size in range(len(parts) - 1, 0, -1):
                    parent = current.get(parts[:size])
                    if parts[:size] in missing or (parent is not None and parts[size] not in parent.children):
                        del self._directories[parts]
                        break
        return Inventory(root_stamp, current)


@lru_cache(maxsize=4)
def index_for(root: Path) -> ArchiveIndex:
    return ArchiveIndex()
