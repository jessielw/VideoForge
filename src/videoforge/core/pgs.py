"""PGS (Blu-ray image subtitles): a track's display sets, its captions as images, and a .sup of it.

A display set is the segments shown at one time: a Presentation Composition (PCS) placing objects, a Window
(WDS), Palette (PDS) and Object (ODS, run-length bitmaps) definitions, and an END. In Matroska each block is
one display set without the "PG" headers a .sup puts on each segment; a .sup is the same segments with them.

A caption is a display set that shows something (its PCS places objects); one that places none clears the
screen. Objects and palettes carry over between display sets until the next epoch start, so a caption keeps
what it needs (the objects' RLE data and the palette) to be drawn on request. Pure Python and Pillow: the
server process doesn't import numpy (ARCHITECTURE.md, Memory).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import io
from pathlib import Path
import struct

from videoforge.core import matroska

PDS, ODS, PCS, WDS, END = 0x14, 0x15, 0x16, 0x17, 0x80
EPOCH_START = 0x80
CODEC = "S_HDMV/PGS"
_FORCED = 0x40
_CROPPED = 0x80


class PgsError(ValueError):
    """Not a PGS stream this reader can follow."""


@dataclass(frozen=True, slots=True)
class DisplaySet:
    pts: int  # 90 kHz ticks
    data: bytes  # its segments, each type (1) + size (2) + payload, no "PG" headers

    @property
    def ms(self) -> float:
        return self.pts / 90


@dataclass(frozen=True, slots=True)
class Placed:
    """One object of a caption: where it goes and its bitmap."""

    x: int
    y: int
    width: int
    height: int
    rle: bytes
    forced: bool
    crop: tuple[int, int, int, int] | None  # x, y, width, height within the object


@dataclass(frozen=True, slots=True)
class Caption:
    start_ms: float
    end_ms: float | None  # the next display set's start; None for the track's last
    objects: tuple[Placed, ...]
    palette: tuple[tuple[int, int, int, int, int], ...]  # (index, Y, Cr, Cb, alpha)
    video_width: int
    video_height: int

    @property
    def forced(self) -> bool:
        return any(o.forced for o in self.objects)

    @property
    def box(self) -> tuple[int, int, int, int]:
        """The objects' bounding box on the video: (x, y, width, height)."""
        x0 = min(o.x for o in self.objects)
        y0 = min(o.y for o in self.objects)
        x1 = max(o.x + _shown(o)[2] for o in self.objects)
        y1 = max(o.y + _shown(o)[3] for o in self.objects)
        return x0, y0, x1 - x0, y1 - y0


def segments(data: bytes) -> Iterator[tuple[int, bytes]]:
    i = 0
    while i + 3 <= len(data):
        kind = data[i]
        size = int.from_bytes(data[i + 1 : i + 3], "big")
        yield kind, data[i + 3 : i + 3 + size]
        i += 3 + size


def from_matroska(blocks: list[matroska.Block]) -> list[DisplaySet]:
    # mkvextract's PTS: the block's timestamp in 90 kHz ticks
    return [DisplaySet(b.timestamp_ns * 9 // 100_000, b.data) for b in blocks]


def read_sup(data: bytes) -> list[DisplaySet]:
    """A .sup's display sets: segments grouped up to each END."""
    sets: list[DisplaySet] = []
    current = bytearray()
    pts = None
    i = 0
    while i + 13 <= len(data):
        if data[i : i + 2] != b"PG":
            raise PgsError(f"no segment header at byte {i}")
        seg_pts = int.from_bytes(data[i + 2 : i + 6], "big")
        kind = data[i + 10]
        size = int.from_bytes(data[i + 11 : i + 13], "big")
        if pts is None:
            pts = seg_pts
        current += data[i + 10 : i + 13 + size]
        i += 13 + size
        if kind == END:
            sets.append(DisplaySet(pts, bytes(current)))
            current = bytearray()
            pts = None
    if current and pts is not None:
        sets.append(DisplaySet(pts, bytes(current)))
    return sets


def write_sup(sets: list[DisplaySet]) -> bytes:
    """The display sets as a .sup, as mkvextract writes it (DTS 0)."""
    out = bytearray()
    for ds in sets:
        pts = struct.pack(">II", ds.pts & 0xFFFFFFFF, 0)
        for kind, payload in segments(ds.data):
            out += b"PG" + pts + bytes((kind,)) + len(payload).to_bytes(2, "big") + payload
    return bytes(out)


def _seg(kind: int, payload: bytes) -> bytes:
    return bytes((kind,)) + len(payload).to_bytes(2, "big") + payload


def _ods(oid: int, o: Placed) -> bytes:
    """An object's ODS segments: the RLE split to fit, the first with its length and size."""
    rle = o.rle
    first, rest = rle[:65524], rle[65524:]
    parts = [first, *(rest[i : i + 65531] for i in range(0, len(rest), 65531))]
    out = []
    for i, part in enumerate(parts):
        flags = (0x80 if i == 0 else 0) | (0x40 if i == len(parts) - 1 else 0)
        head = struct.pack(">HBB", oid, 0, flags)
        if i == 0:
            head += (len(rle) + 4).to_bytes(3, "big") + struct.pack(">HH", o.width, o.height)
        out.append(_seg(ODS, head + part))
    return b"".join(out)


def forced_sets(caps: list[Caption]) -> list[DisplaySet]:
    """The forced captions as display sets of their own, for an OCR tool: each an epoch start with its forced
    objects, its palette and one window around them, then one that clears it at its end. A caption can't be
    cut out of the track as it is: it may use objects and a palette an earlier display set defined."""
    sets = []
    number = 0
    for c in caps:
        objects = tuple(o for o in c.objects if o.forced)
        if not objects:
            continue
        x, y, w, h = Caption(c.start_ms, c.end_ms, objects, c.palette, c.video_width, c.video_height).box
        window = _seg(WDS, struct.pack(">BBHHHH", 1, 0, x, y, w, h))
        placed = bytearray()
        for oid, o in enumerate(objects):
            placed += struct.pack(">HBBHH", oid, 0, _FORCED | (_CROPPED if o.crop else 0), o.x, o.y)
            if o.crop:
                placed += struct.pack(">HHHH", *o.crop)
        head = struct.pack(">HHB", c.video_width, c.video_height, 0x10)
        pcs = head + struct.pack(">HBBBB", number, EPOCH_START, 0, 0, len(objects)) + placed
        palette = struct.pack(">BB", 0, 0) + b"".join(bytes(entry) for entry in c.palette)
        ods = b"".join(_ods(oid, o) for oid, o in enumerate(objects))
        data = _seg(PCS, pcs) + window + _seg(PDS, palette) + ods + _seg(END, b"")
        sets.append(DisplaySet(round(c.start_ms * 90), data))
        number = (number + 1) & 0xFFFF
        if c.end_ms is not None:
            clear = _seg(PCS, head + struct.pack(">HBBBB", number, 0, 0, 0, 0)) + window + _seg(END, b"")
            sets.append(DisplaySet(round(c.end_ms * 90), clear))
            number = (number + 1) & 0xFFFF
    return sets


def captions(sets: list[DisplaySet]) -> list[Caption]:
    """The display sets that show something, each with what it needs to be drawn."""
    palettes: dict[int, dict[int, tuple[int, int, int, int, int]]] = {}
    objects: dict[int, tuple[int, int, bytes]] = {}  # id -> width, height, RLE
    pending: dict[int, list] = {}
    shown: list[tuple[float, tuple[Placed, ...], tuple, int, int]] = []
    starts: list[float] = []
    for ds in sets:
        comp = None
        for kind, d in segments(ds.data):
            if kind == PCS and len(d) >= 11:
                width, height, _rate, _number, state, _update, palette_id, count = struct.unpack(">HHBHBBBB", d[:11])
                if state & EPOCH_START:
                    palettes.clear()
                    objects.clear()
                placed = []
                k = 11
                for _ in range(count):
                    oid, _window, flags, x, y = struct.unpack(">HBBHH", d[k : k + 8])
                    k += 8
                    crop = None
                    if flags & _CROPPED:
                        crop = struct.unpack(">HHHH", d[k : k + 8])
                        k += 8
                    placed.append((oid, x, y, bool(flags & _FORCED), crop))
                comp = (width, height, palette_id, placed)
            elif kind == PDS and len(d) >= 2:
                entries = palettes.setdefault(d[0], {})
                for k in range(2, len(d) - 4, 5):
                    entries[d[k]] = (d[k], d[k + 1], d[k + 2], d[k + 3], d[k + 4])
            elif kind == ODS and len(d) >= 4:
                oid, _version, sequence = struct.unpack(">HBB", d[:4])
                if sequence & 0x80:  # first in sequence: data length (3), width, height, then RLE
                    if len(d) < 11:
                        continue
                    w, h = struct.unpack(">HH", d[7:11])
                    pending[oid] = [w, h, bytearray(d[11:])]
                elif oid in pending:
                    pending[oid][2] += d[4:]
                if sequence & 0x40 and oid in pending:
                    w, h, rle = pending.pop(oid)
                    objects[oid] = (w, h, bytes(rle))
        if comp is None:
            continue
        starts.append(ds.ms)
        width, height, palette_id, placed = comp
        parts = []
        for oid, x, y, forced, crop in placed:
            if oid in objects:
                w, h, rle = objects[oid]
                parts.append(Placed(x, y, w, h, rle, forced, crop))
        if parts:
            palette = tuple(sorted(palettes.get(palette_id, {}).values()))
            shown.append((ds.ms, tuple(parts), palette, width, height))
    out = []
    for start, parts, palette, width, height in shown:
        later = next((s for s in starts if s > start), None)
        out.append(Caption(start, later, parts, palette, width, height))
    return out


def _shown(o: Placed) -> tuple[int, int, int, int]:
    """The part of the object on screen, within the object: (x, y, width, height)."""
    if o.crop is None:
        return 0, 0, o.width, o.height
    cx, cy, cw, ch = o.crop
    cx, cy = min(cx, o.width), min(cy, o.height)
    return cx, cy, min(cw, o.width - cx), min(ch, o.height - cy)


def rle_decode(rle: bytes, width: int, height: int) -> bytes:
    """A PGS bitmap's palette indexes, row by row (width x height bytes)."""
    out = bytearray(width * height)
    p = row = i = 0
    n = len(rle)
    while i < n and row < height:
        b = rle[i]
        i += 1
        if b:
            if p < len(out):
                out[p] = b
            p += 1
            continue
        if i >= n:
            break
        c = rle[i]
        i += 1
        if c == 0:  # end of line
            row += 1
            p = row * width
            continue
        flag = c >> 6
        if flag == 0:
            length, color = c & 0x3F, 0
        elif flag == 1:
            length, color = ((c & 0x3F) << 8) | rle[i], 0
            i += 1
        elif flag == 2:
            length, color = c & 0x3F, rle[i]
            i += 1
        else:
            length, color = ((c & 0x3F) << 8) | rle[i], rle[i + 1]
            i += 2
        end = min(p + length, (row + 1) * width, len(out))
        if color and end > p:
            out[p:end] = bytes((color,)) * (end - p)
        p += length
    return bytes(out)


def rgba_palette(entries: tuple[tuple[int, int, int, int, int], ...], hd: bool) -> bytes:
    """256 RGBA entries from the PDS's Y'CrCb (BT.709 for HD, BT.601 below 720 lines), unset ones clear."""
    lut = bytearray(256 * 4)
    for index, y, cr, cb, alpha in entries:
        luma, u, v = 1.164 * (y - 16), cb - 128, cr - 128
        if hd:
            rgb = (luma + 1.793 * v, luma - 0.213 * u - 0.533 * v, luma + 2.112 * u)
        else:
            rgb = (luma + 1.596 * v, luma - 0.392 * u - 0.813 * v, luma + 2.017 * u)
        lut[index * 4 : index * 4 + 4] = bytes([*(max(0, min(255, round(c))) for c in rgb), alpha])
    return bytes(lut)


def render(caption: Caption):
    """The caption's objects on a clear canvas the size of their bounding box (a Pillow RGBA image)."""
    from PIL import Image  # only when drawing: the server starts without it

    x0, y0, w, h = caption.box
    canvas = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
    palette = rgba_palette(caption.palette, caption.video_height >= 720)
    for o in caption.objects:
        if o.width == 0 or o.height == 0:
            continue
        image = Image.frombytes("P", (o.width, o.height), rle_decode(o.rle, o.width, o.height))
        image.putpalette(palette, rawmode="RGBA")
        cx, cy, cw, ch = _shown(o)
        if (cx, cy, cw, ch) != (0, 0, o.width, o.height):
            image = image.crop((cx, cy, cx + cw, cy + ch))
        canvas.alpha_composite(image.convert("RGBA"), (o.x - x0, o.y - y0))
    return canvas


def png(caption: Caption) -> bytes:
    buf = io.BytesIO()
    render(caption).save(buf, "PNG", optimize=False, compress_level=3)
    return buf.getvalue()


@dataclass(frozen=True, slots=True)
class PgsTrack:
    """A PGS track read for the preview."""

    sets: list[DisplaySet]
    captions: list[Caption]
    bytes_read: int  # from the file it came from
    language: str = ""  # a Matroska track's Language element ("eng"); "" for a .sup

    def sup(self) -> bytes:
        return write_sup(self.sets)

    @property
    def sup_size(self) -> int:
        """The .sup's size: each segment gets a 10-byte "PG" header."""
        return sum(len(ds.data) + 10 * sum(1 for _ in segments(ds.data)) for ds in self.sets)


def read_track(path: Path, number: int | None = None) -> PgsTrack:
    """A .sup file, or track `number` of a Matroska file (read through its Cues: `matroska.NoCues` without)."""
    if number is None:
        data = path.read_bytes()
        sets = read_sup(data)
        return PgsTrack(sets, captions(sets), len(data))
    with matroska.MatroskaFile(path) as mkv:
        track = mkv.track(number)
        if track.codec != CODEC:
            raise PgsError(f"track {number} is {track.codec or 'of no codec'}, not PGS")
        sets = from_matroska(mkv.blocks(number))
        return PgsTrack(sets, captions(sets), mkv.bytes_read, track.language)
