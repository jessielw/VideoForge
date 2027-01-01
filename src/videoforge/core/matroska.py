"""Reading one track's blocks from a Matroska file through its Cues, without reading the file through.

mkvextract reads a whole remux to pull out a subtitle track a few hundred KB long. mkvmerge writes a cue
point for every subtitle block (CueClusterPosition, and CueRelativePosition since 2013), so a sparse track's
blocks can be read where they are: a 80 GB UHD remux's forced track is a couple of MB of reads.

Only what the subtitle preview needs is parsed: the SeekHead, Info (TimestampScale), Tracks (number, codec,
language, name, ContentCompression) and Cues. A track with no cue points has no index to follow: `NoCues`.
"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import threading
import zlib

EBML = 0x1A45DFA3
SEGMENT = 0x18538067
SEEKHEAD, SEEK, SEEK_ID, SEEK_POSITION = 0x114D9B74, 0x4DBB, 0x53AB, 0x53AC
INFO, TIMESTAMP_SCALE = 0x1549A966, 0x2AD7B1
TRACKS, TRACK_ENTRY, TRACK_NUMBER, CODEC_ID, CODEC_PRIVATE = 0x1654AE6B, 0xAE, 0xD7, 0x86, 0x63A2
LANGUAGE, LANGUAGE_BCP47, NAME = 0x22B59C, 0x22B59D, 0x536E
CONTENT_ENCODINGS, CONTENT_COMPRESSION, COMP_ALGO, COMP_SETTINGS = 0x6D80, 0x5034, 0x4254, 0x4255
CUES, CUE_POINT, CUE_TIME, CUE_TRACK_POSITIONS = 0x1C53BB6B, 0xBB, 0xB3, 0xB7
CUE_TRACK, CUE_CLUSTER, CUE_RELATIVE = 0xF7, 0xF1, 0xF0
CLUSTER, CLUSTER_TIMESTAMP, SIMPLE_BLOCK, BLOCK_GROUP, BLOCK = 0x1F43B675, 0xE7, 0xA3, 0xA0, 0xA1
BLOCK_DURATION = 0x9B

# A Matroska file's extensions (what mkvextract and mkvpropedit take)
EXTENSIONS = (".mkv", ".mka", ".mks", ".mk3d", ".webm")

ZLIB, HEADER_STRIPPING = 0, 3
_BLOCK_READ = 16 * 1024  # one read takes most subtitle blocks whole
# Blocks read at once, each on its own handle: a cue point costs a seek or two, and on a network share the
# seek's latency is the cost (a 1,300-caption track: 13 s one at a time over SMB).
READERS = 8


class MatroskaError(ValueError):
    """Not a Matroska file this reader can follow."""


class NoCues(MatroskaError):
    """The track has no cue points: its blocks can only be found by reading the file through."""


def _vint(buf: bytes, i: int, marker: bool) -> tuple[int, int, bool]:
    """An EBML variable-size integer at buf[i]: (value, next index, all ones). An element id keeps its
    length marker; a size drops it, and all ones is "unknown size"."""
    if i >= len(buf):
        raise MatroskaError("truncated element")
    first = buf[i]
    length = 1
    mask = 0x80
    while length <= 8 and not first & mask:
        mask >>= 1
        length += 1
    if length > 8 or i + length > len(buf):
        raise MatroskaError("bad element header")
    value = first if marker else first & (mask - 1)
    for k in range(1, length):
        value = (value << 8) | buf[i + k]
    return value, i + length, not marker and value == (1 << (7 * length)) - 1


def _header(buf: bytes, i: int) -> tuple[int, int | None, int]:
    """(id, size or None when unknown, data start)."""
    eid, i, _ = _vint(buf, i, True)
    size, i, unknown = _vint(buf, i, False)
    return eid, None if unknown else size, i


def _children(buf: bytes) -> Iterator[tuple[int, bytes]]:
    i = 0
    while i < len(buf):
        eid, size, i = _header(buf, i)
        if size is None:
            raise MatroskaError("unknown size inside a master element")
        yield eid, buf[i : i + size]
        i += size


def _uint(b: bytes) -> int:
    return int.from_bytes(b, "big")


@dataclass(frozen=True, slots=True)
class MkvTrack:
    number: int  # TrackNumber (mkvmerge's track id + 1)
    codec: str
    language: str  # the ISO 639-2 Language element ("eng"), as gMKVExtract names its files
    language_ietf: str  # LanguageIETF when written ("en-US"), else ""
    name: str
    compression: tuple[int, bytes] | None  # (ContentCompAlgo, ContentCompSettings)
    codec_private: bytes = b""  # an ASS track's header, a VobSub track's .idx header


@dataclass(frozen=True, slots=True)
class CueRef:
    time: int  # in TimestampScale units: the block's own timestamp
    cluster: int  # the cluster's position in the segment's data
    relative: int | None  # the block's position in the cluster's data; None in files before 2013


@dataclass(frozen=True, slots=True)
class Block:
    timestamp_ns: int
    data: bytes  # decompressed
    duration_ns: int | None = None  # a BlockGroup's BlockDuration (text subtitles have one)


class MatroskaFile:
    """A Matroska file opened for its index: tracks and cue points read, blocks read on request."""

    def __init__(self, path: Path):
        self.path = path
        self.bytes_read = 0
        self._lock = threading.Lock()
        self._local = threading.local()  # a handle per reading thread
        self._handles: list = []
        try:
            self._open()
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> MatroskaFile:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            for f in self._handles:
                f.close()
            self._handles.clear()

    def _read(self, pos: int, n: int) -> bytes:
        f = getattr(self._local, "f", None)
        if f is None:
            f = self._local.f = open(self.path, "rb")
            with self._lock:
                self._handles.append(f)
        f.seek(pos)
        data = f.read(n)
        with self._lock:
            self.bytes_read += len(data)
        return data

    def _element(self, pos: int) -> tuple[int, int | None, int]:
        """The element header at pos: (id, size, data position)."""
        head = self._read(pos, 12)
        eid, size, j = _header(head, 0)
        return eid, size, pos + j

    def _open(self) -> None:
        eid, size, data = self._element(0)
        if eid != EBML or size is None:
            raise MatroskaError("not a Matroska file")
        eid, _, self._segment = self._element(data + size)
        if eid != SEGMENT:
            raise MatroskaError("no Segment after the EBML header")
        found: dict[int, bytes] = {}
        heads: list[bytes] = []
        # The level-1 elements up to the first Cluster (SeekHead, Info, Tracks; Cues when written up front),
        # then whatever the SeekHeads point to past the clusters (Cues, usually at the end).
        pos = self._segment
        while True:
            try:
                eid, size, data = self._element(pos)
            except MatroskaError:
                break  # end of file
            if eid == CLUSTER or size is None:
                break
            if eid == SEEKHEAD:
                heads.append(self._read(data, size))
            elif eid in (INFO, TRACKS, CUES):
                found.setdefault(eid, self._read(data, size))
            pos = data + size
        seen_heads: set[int] = set()
        while heads:
            for eid, seek in _children(heads.pop()):
                if eid != SEEK:
                    continue
                fields = dict(_children(seek))
                target, where = _uint(fields.get(SEEK_ID, b"")), fields.get(SEEK_POSITION)
                if where is None or target in found:
                    continue
                at = self._segment + _uint(where)
                if target == SEEKHEAD and at not in seen_heads:
                    seen_heads.add(at)
                    e, s, d = self._element(at)
                    if e == SEEKHEAD and s is not None:
                        heads.append(self._read(d, s))
                elif target in (INFO, TRACKS, CUES):
                    e, s, d = self._element(at)
                    if e == target and s is not None:
                        found[target] = self._read(d, s)
        if TRACKS not in found:
            raise MatroskaError("no Tracks element")
        self.timestamp_scale = 1_000_000
        for eid, value in _children(found.get(INFO, b"")):
            if eid == TIMESTAMP_SCALE:
                self.timestamp_scale = _uint(value)
        self.tracks = [_track(entry) for eid, entry in _children(found[TRACKS]) if eid == TRACK_ENTRY]
        self._cues = found.get(CUES, b"")

    def track(self, number: int) -> MkvTrack:
        for t in self.tracks:
            if t.number == number:
                return t
        raise MatroskaError(f"no track {number}")

    def cues(self, number: int) -> list[CueRef]:
        """The track's cue points in file order, each block once."""
        refs: dict[tuple[int, int | None, int], CueRef] = {}
        for eid, point in _children(self._cues):
            if eid != CUE_POINT:
                continue
            time = None
            for cid, value in _children(point):
                if cid == CUE_TIME:
                    time = _uint(value)
                elif cid == CUE_TRACK_POSITIONS:
                    fields = dict(_children(value))
                    if _uint(fields.get(CUE_TRACK, b"")) != number or CUE_CLUSTER not in fields or time is None:
                        continue
                    rel = fields.get(CUE_RELATIVE)
                    ref = CueRef(time, _uint(fields[CUE_CLUSTER]), None if rel is None else _uint(rel))
                    refs.setdefault((ref.cluster, ref.relative, ref.time), ref)
        return sorted(refs.values(), key=lambda r: (r.cluster, r.relative or 0, r.time))

    def blocks(self, number: int) -> list[Block]:
        """Every block of the track, found through the Cues, in timestamp order."""
        track = self.track(number)
        refs = self.cues(number)
        if not refs:
            raise NoCues(f"track {number} has no cue points")
        # A cue without a relative position (files before 2013) means scanning its cluster, once per cluster.
        jobs: list[tuple[int, int | None]] = [(ref.cluster, ref.relative) for ref in refs if ref.relative is not None]
        jobs += [(cluster, None) for cluster in dict.fromkeys(r.cluster for r in refs if r.relative is None)]

        def fetch(job: tuple[int, int | None]) -> list[tuple[int, int, bytes, int | None]]:
            cluster, relative = job
            if relative is None:
                return self._scan_cluster(self._segment + cluster, number)
            return [self._block_at(self._segment + cluster, relative, number)]

        # Each block once, by where it is: a cluster scanned and a cue into it find the same block, while
        # blocks sharing a timestamp (ASS lines that start together) are each their own.
        out: dict[int, tuple[int, bytes, int | None]] = {}
        with ThreadPoolExecutor(max_workers=min(READERS, len(jobs)), thread_name_prefix="mkv-read") as pool:
            for found in pool.map(fetch, jobs):
                for pos, ts, raw, duration in found:
                    out.setdefault(pos, (ts, raw, duration))
        scale = self.timestamp_scale
        return [
            Block(ts * scale, _decode(track, raw), None if duration is None else duration * scale)
            for _, (ts, raw, duration) in sorted(out.items(), key=lambda kv: (kv[1][0], kv[0]))
        ]

    def frame_sizes(self, number: int) -> list[int]:
        """The bytes of each of the track's frames, in display order: every cluster's block headers are read, so this
        is for short files."""
        found: list[tuple[int, int]] = []
        pos, end = self._segment, self.path.stat().st_size
        while pos < end:
            eid, size, data = self._element(pos)
            if size is None:
                raise MatroskaError("element of unknown size")
            if eid == CLUSTER:
                found += self._cluster_sizes(data, data + size, number)
            pos = data + size
        return [size for _, size in sorted(found)]

    def _cluster_sizes(self, pos: int, end: int, number: int) -> list[tuple[int, int]]:
        """(timestamp, bytes) of a cluster's frames of the track."""
        found, cluster_ts = [], 0
        while pos < end:
            eid, size, data = self._element(pos)
            if size is None:
                raise MatroskaError("element of unknown size in a cluster")
            if eid == CLUSTER_TIMESTAMP:
                cluster_ts = _uint(self._read(data, size))
            at, length = data, size
            if eid == BLOCK_GROUP:
                inner = data
                while inner < data + size:
                    bid, length_, body = self._element(inner)
                    if length_ is None:
                        raise MatroskaError("block of unknown size")
                    if bid == BLOCK:
                        at, length = body, length_
                        break
                    inner = body + length_
            if eid in (SIMPLE_BLOCK, BLOCK_GROUP):
                head = self._read(at, 12)
                tn, j, _ = _vint(head, 0, False)
                if tn == number:
                    found.append((cluster_ts + int.from_bytes(head[j : j + 2], "big", signed=True), length - j - 3))
            pos = data + size
        return found

    def _cluster_data(self, pos: int) -> tuple[int, int | None]:
        eid, size, data = self._element(pos)
        if eid != CLUSTER:
            raise MatroskaError(f"no Cluster at {pos}")
        return data, size

    def _block_at(self, cluster: int, relative: int, number: int) -> tuple[int, int, bytes, int | None]:
        """(the block's position in the file, its timestamp, its frame, its duration)."""
        data, _ = self._cluster_data(cluster)
        pos = data + relative
        buf = self._read(pos, _BLOCK_READ)
        eid, size, j = _header(buf, 0)
        if size is None:
            raise MatroskaError("block of unknown size")
        if j + size > len(buf):
            buf += self._read(pos + len(buf), j + size - len(buf))
        if eid not in (SIMPLE_BLOCK, BLOCK_GROUP):
            raise MatroskaError(f"cue points at element {eid:#x}, not a block")
        body, duration = _block_body(eid, buf[j : j + size])
        tn, rel_ts, raw = _block_parts(body)
        if tn != number:
            raise MatroskaError(f"cue for track {number} points at a block of track {tn}")
        # The cluster's timestamp is its first child, by convention and in every mkvmerge file.
        head = self._read(data, 16)
        eid, size, j = _header(head, 0)
        if eid != CLUSTER_TIMESTAMP or size is None:
            raise MatroskaError("cluster without a leading timestamp")
        return pos, _uint(head[j : j + size]) + rel_ts, raw, duration

    def _scan_cluster(self, cluster: int, number: int) -> list[tuple[int, int, bytes, int | None]]:
        """A cluster's blocks of the track, read child by child (a cue point without a relative position)."""
        data, size = self._cluster_data(cluster)
        if size is None:
            raise MatroskaError("cluster of unknown size")
        end = data + size
        pos = data
        cluster_ts = 0
        found = []
        while pos < end:
            eid, csize, cdata = self._element(pos)
            if csize is None:
                raise MatroskaError("element of unknown size in a cluster")
            if eid == CLUSTER_TIMESTAMP:
                cluster_ts = _uint(self._read(cdata, csize))
            elif eid in (SIMPLE_BLOCK, BLOCK_GROUP):
                head = self._read(cdata, min(csize, 16))
                inner = head
                if eid == BLOCK_GROUP:
                    bid, _, bj = _header(head, 0)
                    inner = head[bj:] if bid == BLOCK else b""
                if inner:
                    tn, _, _ = _vint(inner, 0, False)
                    if tn == number:
                        body, duration = _block_body(eid, self._read(cdata, csize))
                        _, rel_ts, raw = _block_parts(body)
                        found.append((pos, cluster_ts + rel_ts, raw, duration))
            pos = cdata + csize
        return found


def _block_body(eid: int, body: bytes) -> tuple[bytes, int | None]:
    """A SimpleBlock's body, or a BlockGroup's Block and BlockDuration (in TimestampScale units)."""
    if eid == SIMPLE_BLOCK:
        return body, None
    fields = dict(_children(body))
    duration = fields.get(BLOCK_DURATION)
    return fields.get(BLOCK, b""), None if duration is None else _uint(duration)


def _block_parts(body: bytes) -> tuple[int, int, bytes]:
    """A Block / SimpleBlock body: (track number, timestamp relative to the cluster, frame)."""
    tn, j, _ = _vint(body, 0, False)
    rel_ts = int.from_bytes(body[j : j + 2], "big", signed=True)
    if body[j + 2] & 0x06:
        raise MatroskaError("laced block (not expected in a subtitle track)")
    return tn, rel_ts, body[j + 3 :]


def _decode(track: MkvTrack, raw: bytes) -> bytes:
    if track.compression is None:
        return raw
    algo, settings = track.compression
    if algo == ZLIB:
        return zlib.decompress(raw)
    if algo == HEADER_STRIPPING:
        return settings + raw
    raise MatroskaError(f"compression {algo} isn't supported")


def _track(entry: bytes) -> MkvTrack:
    number, codec, language, bcp47, name, private = 0, "", "eng", "", "", b""
    compression = None
    for eid, value in _children(entry):
        if eid == TRACK_NUMBER:
            number = _uint(value)
        elif eid == CODEC_ID:
            codec = value.decode("ascii", "replace")
        elif eid == CODEC_PRIVATE:
            private = value
        elif eid == LANGUAGE:
            language = value.decode("ascii", "replace")
        elif eid == LANGUAGE_BCP47:
            bcp47 = value.decode("ascii", "replace")
        elif eid == NAME:
            name = value.decode("utf-8", "replace")
        elif eid == CONTENT_ENCODINGS:
            for _, encoding in _children(value):
                for cid, part in _children(encoding):
                    if cid == CONTENT_COMPRESSION:
                        fields = dict(_children(part))
                        compression = (_uint(fields.get(COMP_ALGO, b"")), fields.get(COMP_SETTINGS, b""))
    return MkvTrack(number, codec, language, bcp47, name, compression, private)
