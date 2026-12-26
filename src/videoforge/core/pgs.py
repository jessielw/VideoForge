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
from dataclasses import dataclass, replace
import io
from pathlib import Path
import struct
from typing import cast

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
    picked = []
    for c in caps:
        objects = tuple(o for o in c.objects if o.forced)
        if objects:
            picked.append(Caption(c.start_ms, c.end_ms, objects, c.palette, c.video_width, c.video_height))
    return _own_sets(picked)


def _own_sets(caps: list[Caption], *, clear_between: bool = True) -> list[DisplaySet]:
    """Each caption as display sets of its own: an epoch start with its objects (their forced flags kept), its
    palette and one window around them, then one that clears it at its end. clear_between off leaves out a clear
    the next caption replaces at the same time."""
    sets = []
    number = 0
    for i, c in enumerate(caps):
        objects = c.objects
        x, y, w, h = c.box
        window = _seg(WDS, struct.pack(">BBHHHH", 1, 0, x, y, w, h))
        placed = bytearray()
        for oid, o in enumerate(objects):
            flags = (_FORCED if o.forced else 0) | (_CROPPED if o.crop else 0)
            placed += struct.pack(">HBBHH", oid, 0, flags, o.x, o.y)
            if o.crop:
                placed += struct.pack(">HHHH", *o.crop)
        head = struct.pack(">HHB", c.video_width, c.video_height, 0x10)
        pcs = head + struct.pack(">HBBBB", number, EPOCH_START, 0, 0, len(objects)) + placed
        palette = struct.pack(">BB", 0, 0) + b"".join(bytes(entry) for entry in c.palette)
        ods = b"".join(_ods(oid, o) for oid, o in enumerate(objects))
        data = _seg(PCS, pcs) + window + _seg(PDS, palette) + ods + _seg(END, b"")
        sets.append(DisplaySet(round(c.start_ms * 90), data))
        number = (number + 1) & 0xFFFF
        replaced = i + 1 < len(caps) and caps[i + 1].start_ms == c.end_ms
        if c.end_ms is not None and (clear_between or not replaced):
            clear = _seg(PCS, head + struct.pack(">HBBBB", number, 0, 0, 0, 0)) + window + _seg(END, b"")
            sets.append(DisplaySet(round(c.end_ms * 90), clear))
            number = (number + 1) & 0xFFFF
    return sets


@dataclass(frozen=True, slots=True)
class Placement:
    """place()'s result: the display sets to burn, and how many captions it moved, how many of those it cut apart at
    clear rows, and how many it scaled down because nothing else fits them."""

    sets: list[DisplaySet]
    captions: int
    moved: int
    split: int
    scaled: int
    width: int  # the frame the sets are for: the captions' less the crop
    height: int


def _fit(pos: int, size: int, limit: int, margin: int) -> int:
    """Where a span starting at pos goes in 0..limit: unchanged when it's inside, else the least move that brings
    it in plus the margin (less when the margin doesn't fit); too big to fit, at 0."""
    if 0 <= pos and pos + size <= limit:
        return pos
    if size >= limit:
        return 0
    room = min(margin, (limit - size) // 2)
    return room if pos < 0 else limit - size - room


def _stack(spans: list[tuple[int, int]], limit: int, margin: int) -> list[int] | None:
    """New starts for spans (start, size), in order and apart: each where _fit puts it, pushed down past the one
    above, then up from the bottom edge. None when together they're taller than limit."""
    if not spans:
        return []
    if sum(size for _, size in spans) > limit:
        return None
    starts = [_fit(pos, size, limit, margin) for pos, size in spans]
    for i in range(1, len(spans)):
        starts[i] = max(starts[i], starts[i - 1] + spans[i - 1][1])
    starts[-1] = min(starts[-1], limit - spans[-1][1])
    for i in range(len(spans) - 2, -1, -1):
        starts[i] = min(starts[i], starts[i + 1] - spans[i][1])
    return starts


def _rows(units: list[tuple[int, int, int, int]]) -> tuple[list[list[int]], list[int], list[int]]:
    """Boxes (x, y, w, h) in groups that share rows, from top to bottom: each group's boxes, top and bottom."""
    groups: list[list[int]] = []
    tops: list[int] = []
    bottoms: list[int] = []
    for i in sorted(range(len(units)), key=lambda i: units[i][1]):
        _x, y, _w, h = units[i]
        if groups and y < bottoms[-1]:
            groups[-1].append(i)
            bottoms[-1] = max(bottoms[-1], y + h)
        else:
            groups.append([i])
            tops.append(y)
            bottoms.append(y + h)
    return groups, tops, bottoms


def _arrange(units: list[tuple[int, int, int, int]], width: int, height: int, margin: int) -> list[tuple[int, int]]:
    """New (x, y) for boxes (x, y, w, h) so all of them are in a width x height picture, in their order from top to
    bottom: boxes that share rows move together. Raises ValueError when they don't fit."""
    groups, tops, bottoms = _rows(units)
    starts = _stack([(t, b - t) for t, b in zip(tops, bottoms, strict=True)], height, margin)
    if starts is None:
        raise ValueError("taller than the picture")
    out: dict[int, tuple[int, int]] = {}
    for g, top, start in zip(groups, tops, starts, strict=True):
        x0 = min(units[i][0] for i in g)
        x1 = max(units[i][0] + units[i][2] for i in g)
        if x1 - x0 > width:
            raise ValueError("wider than the picture")
        dx, dy = _fit(x0, x1 - x0, width, margin) - x0, start - top
        for i in g:
            out[i] = (units[i][0] + dx, units[i][1] + dy)
    return [out[i] for i in range(len(units))]


def _bitmap(o: Placed) -> bytes:
    """The object's palette indexes, the part on screen (its crop) only, row by row."""
    full = rle_decode(o.rle, o.width, o.height)
    cx, cy, cw, ch = _shown(o)
    if (cx, cy, cw, ch) == (0, 0, o.width, o.height):
        return full
    return b"".join(full[(cy + r) * o.width + cx : (cy + r) * o.width + cx + cw] for r in range(ch))


def _clear(palette: tuple[tuple[int, int, int, int, int], ...]) -> bytes:
    """The indexes that draw nothing: the palette's fully transparent entries and the ones it doesn't set (not
    index 0 as such: a track can draw with it)."""
    shown = {e[0] for e in palette if e[4] > 0}
    return bytes(i for i in range(256) if i not in shown)


def _bands(objects: list[Placed], clear: bytes) -> list[tuple[int, int, int, int, bytes]]:
    """Each object cut at its clear rows: (x, y, w, h, indexes) for each run of rows that draw something."""
    out = []
    for o in objects:
        _cx, _cy, w, h = _shown(o)
        pixels = _bitmap(o)
        r = 0
        while r < h:
            if not pixels[r * w : (r + 1) * w].translate(None, clear):
                r += 1
                continue
            first = r
            while r < h and pixels[r * w : (r + 1) * w].translate(None, clear):
                r += 1
            out.append((o.x, o.y + first, w, r - first, pixels[first * w : r * w]))
    return out


def rle_encode(rows: list[bytes]) -> bytes:
    """Palette indexes, row by row, as PGS run-length data (rle_decode's reverse)."""
    out = bytearray()
    for row in rows:
        i = 0
        while i < len(row):
            color = row[i]
            n = 1
            while i + n < len(row) and row[i + n] == color and n < 16383:
                n += 1
            if color and n < 3:
                out += bytes((color,)) * n
            elif color == 0:
                out += b"\x00" + (bytes((n,)) if n < 64 else bytes((0x40 | n >> 8, n & 0xFF)))
            else:
                out += b"\x00" + (bytes((0x80 | n, color)) if n < 64 else bytes((0xC0 | n >> 8, n & 0xFF, color)))
            i += n
        out += b"\x00\x00"
    return bytes(out)


def _compose(
    bands: list[tuple[int, int, int, int, bytes]], at: list[tuple[int, int]], fill: int, forced: bool
) -> Placed:
    """The bands where they go, as one object (FFmpeg's PGS decoder, SubText's, draws two objects at most)."""
    x0 = min(x for x, _ in at)
    y0 = min(y for _, y in at)
    x1 = max(x + b[2] for (x, _), b in zip(at, bands, strict=True))
    y1 = max(y + b[3] for (_, y), b in zip(at, bands, strict=True))
    w, h = x1 - x0, y1 - y0
    canvas = bytearray(bytes((fill,)) * (w * h))
    for (x, y), (_bx, _by, bw, bh, pixels) in zip(at, bands, strict=True):
        for r in range(bh):
            k = (y - y0 + r) * w + x - x0
            canvas[k : k + bw] = pixels[r * bw : (r + 1) * bw]
    rows = [bytes(canvas[r * w : (r + 1) * w]) for r in range(h)]
    return Placed(x0, y0, w, h, rle_encode(rows), forced, None)


def _ycrcb(r: int, g: int, b: int, hd: bool) -> tuple[int, int, int]:
    """rgba_palette's reverse: studio-range Y'CrCb (BT.709 for HD, BT.601 below)."""
    kr, kb = (0.2126, 0.0722) if hd else (0.299, 0.114)
    rn, gn, bn = r / 255, g / 255, b / 255
    y = kr * rn + (1 - kr - kb) * gn + kb * bn
    cr = (rn - y) / (2 * (1 - kr))
    cb = (bn - y) / (2 * (1 - kb))
    return tuple(max(0, min(255, round(v))) for v in (16 + 219 * y, 128 + 224 * cr, 128 + 224 * cb))  # ty: ignore[invalid-explicit-return]


def _scale(
    c: Caption, bands: list[tuple[int, int, int, int, bytes]], width: int, height: int, margin: int
) -> tuple[Placed, tuple[tuple[int, int, int, int, int], ...]]:
    """The last resort for a caption nothing else fits: its bands stacked in order with the clear rows between them
    cut down to a small gap, then scaled down to fit inside the margins, centred, with a palette of its own."""
    from PIL import Image  # only here: the server starts without it

    hd = c.video_height >= 720
    lut = rgba_palette(c.palette, hd)
    gap = max(1, round(height * 0.01))
    x0 = min(b[0] for b in bands)
    cw = max(b[0] + b[2] for b in bands) - x0
    groups, tops, bottoms = _rows([b[:4] for b in bands])
    rows: list[tuple[int, int]] = []  # (band, y in the stack)
    y = 0
    for n, (g, top, bottom) in enumerate(zip(groups, tops, bottoms, strict=True)):
        if n:
            y += min(top - bottoms[n - 1], gap)
        rows += [(i, y + bands[i][1] - top) for i in g]
        y += bottom - top
    ch = y
    canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    for i, r_y in rows:
        bx, _by, bw, bh, pixels = bands[i]
        image = Image.frombytes("P", (bw, bh), pixels)
        image.putpalette(lut, rawmode="RGBA")
        canvas.alpha_composite(image.convert("RGBA"), (bx - x0, r_y))
    room_w, room_h = max(1, width - 2 * margin), max(1, height - 2 * margin)
    factor = min(1.0, room_w / cw, room_h / ch)
    size = (max(1, int(cw * factor)), max(1, int(ch * factor)))
    scaled = canvas.convert("RGBa").resize(size, Image.Resampling.LANCZOS).convert("RGBA")
    indexed = scaled.quantize(colors=255, method=Image.Quantize.FASTOCTREE)
    colors = indexed.getpalette("RGBA") or []
    palette = tuple(
        (i, *_ycrcb(colors[i * 4], colors[i * 4 + 1], colors[i * 4 + 2], hd), colors[i * 4 + 3])
        for i in range(len(colors) // 4)
    )
    w, h = size
    data = indexed.tobytes()
    rle = rle_encode([data[r * w : (r + 1) * w] for r in range(h)])
    centre = x0 + cw // 2
    x = max(0, min(width - w, centre - w // 2))
    return Placed(x, (height - h) // 2, w, h, rle, c.forced, None), palette


def place(
    sets: list[DisplaySet] | list[Caption],
    crop: tuple[int, int, int, int],
    source: tuple[int, int] | None = None,
    margin: float = 0.02,
) -> Placement:
    """The track on the picture a crop (left, top, right, bottom) leaves, for burning in after the crop, so no
    caption is cut off. Every caption moves by the crop; one that would be cut off (it sits in black bars the crop
    removes) is brought in, the first of these that works:

    1. As one, by the least that shows it all, plus margin (a fraction of the cropped height): a caption of two
       lines in two objects stays together.
    2. Object by object, in their order from top to bottom (a sign at the top and dialogue at the bottom, each
       moved in from its bar).
    3. Cut apart at the rows that draw nothing (only there, so nothing drawn is cut), the parts moved in the same
       way and put back together as one object: one full-frame object with text at the top, the bottom and an
       intertitle in the middle.
    4. Scaled down: the parts stacked in order, the clear rows between them cut to a small gap, and shrunk to fit
       inside the margins, centred, re-coloured to a palette of its own.

    Only what a caption draws counts: an object reaching out of the picture loses its clear edges (padding) first,
    so one whose drawn part is inside stays put. A caption's display sets one after another that share objects (a
    fade, a line added) are placed together, so an object doesn't jump from one to the next.

    Each caption is written as display sets of its own (_own_sets), their frame the cropped one. source is the
    video's size, which the crop counts in: a track made for another size (a UHD disc's 1080p PGS) has the crop
    scaled to its own frame, which SubText stretches onto the cropped picture. sets may be the track's captions()
    already (a caller placing one track for several crops reads it once)."""
    if sets and isinstance(sets[0], Caption):
        caps = cast("list[Caption]", sets)
    else:
        caps = captions(cast("list[DisplaySet]", sets))
    if not caps:
        return Placement([], 0, 0, 0, 0, 0, 0)
    vw, vh = caps[0].video_width, caps[0].video_height
    left, top, right, bottom = crop
    if source is not None and source != (vw, vh) and source[0] > 0 and source[1] > 0:
        sx, sy = vw / source[0], vh / source[1]
        left, right, top, bottom = round(left * sx), round(right * sx), round(top * sy), round(bottom * sy)
    width, height = vw - left - right, vh - top - bottom
    if width <= 0 or height <= 0:
        raise PgsError(f"the crop leaves nothing of the subtitles' {caps[0].video_width}x{caps[0].video_height} frame")
    pad = round(height * margin)

    # Each caption's objects on the cropped frame, keyed by what they are in the track (so a caption's display sets
    # can be told apart from the next caption's); one reaching out of the picture loses its clear rows and columns
    # first, so only what it draws counts (and one that draws nothing goes).
    trimmed: dict[tuple, Placed | None] = {}
    prepared: list[list[tuple[tuple, Placed]]] = []
    for c in caps:
        clear = None
        objects = []
        for o in c.objects:
            moved_o = replace(o, x=o.x - left, y=o.y - top)
            key = (moved_o.x, moved_o.y, o.width, o.height, o.crop, o.rle)
            if not _inside(moved_o, width, height):
                clear = clear if clear is not None else _clear(c.palette)
                if (key, clear) not in trimmed:
                    trimmed[key, clear] = _trim(moved_o, clear)
                moved_o = trimmed[key, clear]
                if moved_o is None:
                    continue
            objects.append((key, moved_o))
        prepared.append(objects)

    out: list[Caption | None] = [None] * len(caps)
    moved = split = scaled = 0
    for run in _runs(caps, prepared):
        # A caption's display sets one after another (a fade, a line added) share objects: placed together, an
        # object stays where it is from one to the next.
        union: dict[tuple, Placed] = {}
        for i in run:
            for key, o in prepared[i]:
                union.setdefault(key, o)
        shifts = _shifts(list(union.values()), width, height, pad) if union else []
        if shifts is not None or len(run) == 1:
            shift = dict(zip(union, shifts or [], strict=False))
            for i in run:
                c, objects = caps[i], prepared[i]
                if not objects:
                    continue
                if shifts is None:  # one caption that moving its objects can't fit: cut apart, or scaled
                    placed, palette, how = _refit(c, [o for _, o in objects], width, height, pad)
                    split += how == "split"
                    scaled += how == "scaled"
                    moved += 1
                else:
                    placed = [replace(o, x=o.x + shift[k][0], y=o.y + shift[k][1]) for k, o in objects]
                    palette = c.palette
                    moved += any(shift[k] != (0, 0) for k, _ in objects)
                out[i] = Caption(c.start_ms, c.end_ms, tuple(placed), palette, width, height)
        else:  # the run together doesn't fit: each caption on its own
            for i in run:
                if not prepared[i]:
                    continue
                c = caps[i]
                objects = [o for _, o in prepared[i]]
                one = _shifts(objects, width, height, pad)
                if one is not None:
                    placed = [replace(o, x=o.x + dx, y=o.y + dy) for o, (dx, dy) in zip(objects, one, strict=True)]
                    palette = c.palette
                    moved += any(d != (0, 0) for d in one)
                else:
                    placed, palette, how = _refit(c, objects, width, height, pad)
                    split += how == "split"
                    scaled += how == "scaled"
                    moved += 1
                out[i] = Caption(c.start_ms, c.end_ms, tuple(placed), palette, width, height)
    kept = [c for c in out if c is not None]
    return Placement(_own_sets(kept, clear_between=False), len(caps), moved, split, scaled, width, height)


def _inside(o: Placed, width: int, height: int) -> bool:
    _cx, _cy, w, h = _shown(o)
    return 0 <= o.x and 0 <= o.y and o.x + w <= width and o.y + h <= height


def _trim(o: Placed, clear: bytes) -> Placed | None:
    """The object less its clear rows and columns at the edges (its padding), re-encoded; None when it draws
    nothing. The part on screen only (its crop applied)."""
    _cx, _cy, w, h = _shown(o)
    pixels = _bitmap(o)
    rows = [pixels[r * w : (r + 1) * w] for r in range(h)]
    drawn = [r for r in range(h) if rows[r].translate(None, clear)]
    if not drawn:
        return None
    first, last = drawn[0], drawn[-1] + 1
    x0 = min(len(rows[r]) - len(rows[r].lstrip(clear)) for r in drawn)
    x1 = max(len(rows[r].rstrip(clear)) for r in drawn)
    if (x0, first, x1, last) == (0, 0, w, h):
        return o
    kept = [row[x0:x1] for row in rows[first:last]]
    return Placed(o.x + x0, o.y + first, x1 - x0, last - first, rle_encode(kept), o.forced, None)


def _runs(caps: list[Caption], prepared: list[list[tuple[tuple, Placed]]]) -> Iterator[list[int]]:
    """The captions in runs: one after another with no gap, each sharing an object with the one before."""
    run: list[int] = []
    for i, c in enumerate(caps):
        if run:
            before = caps[run[-1]]
            shared = {k for k, _ in prepared[run[-1]]} & {k for k, _ in prepared[i]}
            if before.end_ms != c.start_ms or not shared:
                yield run
                run = []
        run.append(i)
    if run:
        yield run


def _shifts(objects: list[Placed], width: int, height: int, margin: int) -> list[tuple[int, int]] | None:
    """How far each object moves, without cutting any apart: all as one when their box fits (a caption of two lines
    stays together), else object by object in order (_arrange). None when that can't fit them."""
    units = [(o.x, o.y, _shown(o)[2], _shown(o)[3]) for o in objects]
    x0 = min(u[0] for u in units)
    y0 = min(u[1] for u in units)
    x1 = max(u[0] + u[2] for u in units)
    y1 = max(u[1] + u[3] for u in units)
    if x1 - x0 <= width and y1 - y0 <= height:
        d = (_fit(x0, x1 - x0, width, margin) - x0, _fit(y0, y1 - y0, height, margin) - y0)
        return [d] * len(objects)
    try:
        at = _arrange(units, width, height, margin)
    except ValueError:
        return None
    return [(x - u[0], y - u[1]) for (x, y), u in zip(at, units, strict=True)]


def _refit(
    c: Caption, objects: list[Placed], width: int, height: int, margin: int
) -> tuple[list[Placed], tuple[tuple[int, int, int, int, int], ...], str]:
    """A caption moving its objects can't fit: cut apart at its clear rows and put back together as one object
    ("split"), else scaled down ("scaled")."""
    palette = c.palette
    clear = _clear(palette)
    bands = _bands(objects, clear)
    try:
        if not clear:
            raise ValueError("no index draws nothing")
        at = _arrange([b[:4] for b in bands], width, height, margin)
    except ValueError:
        one, palette = _scale(c, bands, width, height, margin)
        return [one], palette, "scaled"
    fill = clear[0]
    if fill not in {e[0] for e in palette}:
        palette = tuple(sorted((*palette, (fill, 16, 128, 128, 0))))
    return [_compose(bands, at, fill, c.forced)], palette, "split"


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
