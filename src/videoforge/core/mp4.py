"""An MP4 track's edit list, read from the file: MediaInfo and ffprobe give a track's start, not the edit behind it."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import struct


def _boxes(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """The (type, payload) of each box in data."""
    pos = 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        head = 8
        if size == 1:
            (size,) = struct.unpack_from(">Q", data, pos + 8)
            head = 16
        end = pos + size if size else len(data)
        if end < pos + head or end > len(data):
            raise ValueError(f"MP4 box {kind!r} doesn't fit")
        yield kind, data[pos + head : end]
        pos = end


def _child(data: bytes, *path: bytes) -> bytes | None:
    for kind in path:
        found = next((payload for k, payload in _boxes(data) if k == kind), None)
        if found is None:
            return None
        data = found
    return data


def _moov(path: Path) -> bytes | None:
    with path.open("rb") as f:
        while len(head := f.read(8)) == 8:
            size, kind = struct.unpack(">I4s", head)
            used = 8
            if size == 1:
                (size,) = struct.unpack(">Q", f.read(8))
                used = 16
            if kind == b"moov":
                return f.read(size - used if size else -1)
            if size < used:  # 0: it runs to the end of the file
                return None
            f.seek(size - used, 1)
    return None


def _after_dates(box: bytes) -> int:
    """The number after the creation and modification times: mvhd's and mdhd's timescale, tkhd's track ID."""
    return struct.unpack_from(">I", box, 20 if box[0] == 1 else 12)[0]


def _late_edit(trak: bytes, movie_scale: int) -> tuple[int, ...]:
    elst, mdhd = _child(trak, b"edts", b"elst"), _child(trak, b"mdia", b"mdhd")
    if elst is None or mdhd is None:
        return ()
    entry = ">Qqi" if elst[0] == 1 else ">Iii"
    (count,) = struct.unpack_from(">I", elst, 4)
    edits = [struct.unpack_from(entry, elst, 8 + i * struct.calcsize(entry)) for i in range(count)]
    played = [(duration, start) for duration, start, _ in edits if start >= 0]
    if len(played) != 1 or len(edits) < 2 or edits[-1][1] < 0:
        return ()
    duration, start = played[0]
    return duration, movie_scale, start, _after_dates(mdhd)


def late_edits(path: Path) -> dict[int, tuple[int, ...]]:
    """By track ID, what a track plays when an empty edit starts it late: (duration, its timescale, start in the
    media, its timescale). A duration of 0 is the rest of the media. Left out: a track that starts at 0, one whose
    edits play several parts, and every track of a file that can't be read."""
    try:
        moov = _moov(path)
        if moov is None or (mvhd := _child(moov, b"mvhd")) is None:
            return {}
        found = {}
        for kind, trak in _boxes(moov):
            if kind == b"trak" and (tkhd := _child(trak, b"tkhd")) is not None:
                if edit := _late_edit(trak, _after_dates(mvhd)):
                    found[_after_dates(tkhd)] = edit
        return found
    except (OSError, ValueError, IndexError, struct.error):
        return {}
