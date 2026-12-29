"""Versioned, bounded reads for the interactive log viewer."""

from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
import os
from pathlib import Path
import re
from threading import Lock
from typing import BinaryIO, Iterator
from uuid import uuid4


BLOCK_SIZE = 256 * 1024
MAX_ROWS = 160
_SNAPSHOT_LIMIT = 16
_BREAKS = re.compile(rb"\r\n|[\r\n]")
# Match the whitespace and traceback rules used by the browser worker.
_WHITESPACE = "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_TRACEBACK_HEADER = re.compile(rf"(?:\+[{_WHITESPACE}]+Exception Group )?Traceback \(most recent call last\):")
_TRACEBACK_CONTINUATION = re.compile(r"^(?:[\w.]+(?::|\Z)|During handling of the above exception,|The above exception was the direct cause)", re.ASCII)
_UPPERCASE_HEADER = re.compile(r"^[A-Z]+(?::|\Z)")


class LogChangedError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class _Snapshot:
    version: str
    key: tuple[Path, int, int, int, int, int]
    total: int
    checkpoint_rows: tuple[int, ...]
    checkpoint_offsets: tuple[int, ...]
    digests: tuple[bytes, ...]

    @property
    def size(self) -> int:
        return self.key[3]


_snapshots: OrderedDict[str, _Snapshot] = OrderedDict()
_snapshot_lock = Lock()


def _snapshot_key(path: Path, file: BinaryIO) -> tuple[Path, int, int, int, int, int]:
    stat = os.fstat(file.fileno())
    return (path, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _index_file(file: BinaryIO, key: tuple[Path, int, int, int, int, int]) -> _Snapshot:
    size = key[3]
    digests = []
    checkpoint_rows = [0]
    checkpoint_offsets = [0]
    row = offset = start = 0
    pending_cr = False
    while offset < size:
        length = min(size - offset, BLOCK_SIZE)
        raw = file.read(length)
        if len(raw) != length:
            raise LogChangedError
        digests.append(sha256(raw).digest())

        # Keep CRLF together when the boundary falls between the two bytes.
        skip = int(pending_cr and raw.startswith(b"\n"))
        if pending_cr:
            row += 1
            start = offset + skip
        pending_cr = offset + length < size and raw.endswith(b"\r")
        block = raw[skip:length - int(pending_cr)]
        row += block.count(b"\r") + block.count(b"\n") - block.count(b"\r\n")
        last_break = max(block.rfind(b"\r"), block.rfind(b"\n"))
        if last_break >= 0:
            start = offset + skip + last_break + 1
        if row > checkpoint_rows[-1]:
            checkpoint_rows.append(row)
            checkpoint_offsets.append(start)
        offset += length

    total = row + int(start < size)
    if size == 3 and raw == b"\xef\xbb\xbf":
        total = 0
    return _Snapshot(uuid4().hex, key, total, tuple(checkpoint_rows), tuple(checkpoint_offsets), tuple(digests))


def _get_snapshot(path: Path, file: BinaryIO, version: str) -> _Snapshot:
    key = _snapshot_key(path, file)
    with _snapshot_lock:
        if version:
            snapshot = _snapshots.get(version)
            if snapshot is None or snapshot.key[:3] != key[:3] or (key != snapshot.key and key[3] <= snapshot.size):
                raise LogChangedError
        else:
            snapshot = next((entry for entry in reversed(_snapshots.values()) if entry.key == key), None)
        if snapshot is not None:
            _snapshots.move_to_end(snapshot.version)
            return snapshot

    snapshot = _index_file(file, key)
    current = _snapshot_key(path, file)
    if current != key and current[3] <= snapshot.size:
        raise LogChangedError
    with _snapshot_lock:
        existing = next((entry for entry in reversed(_snapshots.values()) if entry.key == key), None)
        if existing is not None:
            _snapshots.move_to_end(existing.version)
            return existing
        _snapshots[snapshot.version] = snapshot
        if len(_snapshots) > _SNAPSHOT_LIMIT:
            _snapshots.popitem(last=False)
    return snapshot


class _LogReader:
    def __init__(self, file: BinaryIO, snapshot: _Snapshot):
        self.file = file
        self.snapshot = snapshot
        self._last_block = -1
        self._data = b""

    def block(self, number: int) -> bytes:
        if number != self._last_block:
            offset = number * BLOCK_SIZE
            self.file.seek(offset)
            data = self.file.read(min(BLOCK_SIZE, self.snapshot.size - offset))
            # Appends can continue while browsing. Verify each block that we
            # serve so a rewrite or copy-truncate cannot mix two revisions.
            if sha256(data).digest() != self.snapshot.digests[number]:
                raise LogChangedError
            self._last_block = number
            self._data = data
        return self._data

    def read(self, start: int, end: int) -> bytes:
        blocks = []
        while start < end:
            number, offset = divmod(start, BLOCK_SIZE)
            data = self.block(number)
            length = min(len(data) - offset, end - start)
            blocks.append(data[offset:offset + length])
            start += length
        return b"".join(blocks)

    def spans(self, checkpoint: int) -> Iterator[tuple[int, int]]:
        """Yield complete record spans from the offset of a known row."""
        start = offset = self.snapshot.checkpoint_offsets[checkpoint]
        pending_cr = False
        while offset < self.snapshot.size:
            number, skip = divmod(offset, BLOCK_SIZE)
            block = self.block(number)[skip:]
            if pending_cr:
                include_lf = int(block.startswith(b"\n"))
                yield start, offset + include_lf
                block = block[include_lf:]
                offset += include_lf
                start = offset
            pending_cr = offset + len(block) < self.snapshot.size and block.endswith(b"\r")
            for match in _BREAKS.finditer(block, 0, len(block) - int(pending_cr)):
                end = offset + match.end()
                yield start, end
                start = end
            offset += len(block)
        if start < self.snapshot.size:
            yield start, self.snapshot.size

    def preceding_lines(self, end: int) -> Iterator[str]:
        parts = []
        while end > 0:
            number, stop = divmod(end - 1, BLOCK_SIZE)
            *lines, suffix = _BREAKS.split(self.block(number)[:stop + 1])
            parts.append(suffix)
            if lines:
                # A CRLF split between blocks can yield an extra empty line.
                # Empty lines leave the traceback state alone.
                yield b"".join(reversed(parts)).decode("utf-8", errors="replace")
                for line in reversed(lines[1:]):
                    yield line.decode("utf-8", errors="replace")
                parts = [lines[0]]
            end = number * BLOCK_SIZE
        if parts:
            yield b"".join(reversed(parts)).decode("utf-8-sig", errors="replace")


def read_block(path: Path, version: str, number: int) -> bytes:
    with path.open("rb") as file:
        snapshot = _get_snapshot(path, file, version)
        if not 0 <= number < len(snapshot.digests):
            raise ValueError
        return _LogReader(file, snapshot).block(number)


def read_traceback_before(path: Path, version: str, index: int) -> bool:
    with path.open("rb") as file:
        snapshot = _get_snapshot(path, file, version)
        if not 0 <= index < snapshot.total:
            raise ValueError
        reader = _LogReader(file, snapshot)
        checkpoint = bisect_right(snapshot.checkpoint_rows, index) - 1
        skip = index - snapshot.checkpoint_rows[checkpoint]
        if skip:
            _, offset = next(islice(reader.spans(checkpoint), skip - 1, None))
        else:
            offset = snapshot.checkpoint_offsets[checkpoint]
        for line in reader.preceding_lines(offset):
            stripped = line.strip(_WHITESPACE)
            if not stripped:
                continue
            if _TRACEBACK_HEADER.fullmatch(stripped):
                return True
            if line[0] in _WHITESPACE or (
                _TRACEBACK_CONTINUATION.match(line) and not _UPPERCASE_HEADER.match(line)
            ):
                continue
            return False
        return False


def _selected_spans(reader: _LogReader, indexes: range | list[int]) -> Iterator[tuple[int, int, int]]:
    snapshot = reader.snapshot
    checkpoint = -1
    for index in indexes:
        if not 0 <= index < snapshot.total:
            raise ValueError
        nearest = bisect_right(snapshot.checkpoint_rows, index) - 1
        if nearest != checkpoint:
            checkpoint = nearest
            spans = enumerate(reader.spans(checkpoint), snapshot.checkpoint_rows[checkpoint])
        for row, (start, end) in spans:
            if row == index:
                yield row, start, end
                break
        else:
            raise LogChangedError


def read_rows(path: Path, version: str, selected: list[int] | None) -> dict:
    with path.open("rb") as file:
        snapshot = _get_snapshot(path, file, version)
        reader = _LogReader(file, snapshot)
        indexes = range(max(0, snapshot.total - MAX_ROWS), snapshot.total) if selected is None else selected
        spans = _selected_spans(reader, indexes)
        records = reversed(list(spans)) if selected is None else spans
        rows: list[list] = []
        bytes_left = BLOCK_SIZE
        for index, start, end in records:
            length = end - start
            if length > BLOCK_SIZE:
                # A single long record uses the same bounded byte reads as a
                # full-file search, so the row response can still be capped.
                rows.append([index, None, start, end])
            elif length <= bytes_left:
                text = reader.read(start, end).decode("utf-8" if start else "utf-8-sig", errors="replace")
                rows.append([index, text])
                bytes_left -= length
            else:
                break
        if selected is None:
            rows.reverse()
        return {
            "version": snapshot.version,
            "total": snapshot.total,
            "size": snapshot.size,
            "block_size": BLOCK_SIZE,
            "row_limit": MAX_ROWS,
            "rows": rows,
        }
