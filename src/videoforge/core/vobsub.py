"""VobSub (DVD subtitles) for the preview: SPU packets -> images, from an MKV track or an .idx / .sub pair, and an
.idx / .sub written from an MKV track for an OCR tool.

An SPU packet is a 2-bit run-length bitmap in two interlaced fields, then control sequences: when to show and
hide it (in 1024/90000 s ticks after the packet's time), whether it's forced, its area, and which 4 of the
16-colour palette (and alphas) its 4 values take. The palette and frame size come from the .idx header, which
an MKV keeps as the track's CodecPrivate. A .sub is an MPEG program stream: each SPU split over 2048-byte packs
as private stream 1, substream 0x20 + the stream's index.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import io
import os
from pathlib import Path
import re
import struct

from videoforge.core import lang, matroska

CODEC = "S_VOBSUB"
PACK = 2048
_TICK_MS = 1024 / 90  # an SPU control sequence's delay unit, in ms


class VobSubError(ValueError):
    """Not VobSub data this reader can follow."""


@dataclass(frozen=True, slots=True)
class IdxHeader:
    width: int = 720
    height: int = 480
    palette: tuple[tuple[int, int, int], ...] = ()  # 16 RGB colours

    @staticmethod
    def parse(text: str) -> IdxHeader:
        width, height, palette = 720, 480, ()
        for line in text.splitlines():
            key, _, value = line.partition(":")
            key = key.strip().lower()
            if key == "size":
                m = re.match(r"\s*(\d+)\s*x\s*(\d+)", value)
                if m:
                    width, height = int(m[1]), int(m[2])
            elif key == "palette":
                colours = [c.strip() for c in value.split(",") if c.strip()]
                palette = tuple(
                    (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
                    for c in colours
                    if re.fullmatch(r"[0-9a-fA-F]{6}", c)
                )
        return IdxHeader(width, height, palette)


@dataclass(frozen=True, slots=True)
class Spu:
    """One SPU packet, decoded far enough to time and place it; the bitmap is drawn on request."""

    pts_ms: float  # the packet's time
    data: bytes
    start_ms: float  # pts + its start-display delay
    stop_ms: float | None  # pts + its stop-display delay; None when it has none
    forced: bool
    x: int
    y: int
    width: int
    height: int
    colors: tuple[int, int, int, int]  # palette indexes of the values 0..3
    alphas: tuple[int, int, int, int]  # 0 (clear) .. 15 (opaque)
    offsets: tuple[int, int]  # the top and bottom fields' RLE start


def parse_spu(data: bytes, pts_ms: float) -> Spu | None:
    """A packet's control sequences; None for one that never shows a picture."""
    if len(data) < 4:
        return None
    size, ctrl = struct.unpack(">HH", data[:4])
    data = data[:size] if size <= len(data) else data
    start = stop = None
    forced = False
    colors, alphas = (0, 1, 2, 3), (0, 15, 15, 15)
    area = offsets = None
    pos = ctrl
    seen = set()
    while pos + 4 <= len(data) and pos not in seen:
        seen.add(pos)
        delay, nxt = struct.unpack(">HH", data[pos : pos + 4])
        at = pts_ms + delay * _TICK_MS
        i = pos + 4
        while i < len(data):
            cmd = data[i]
            i += 1
            if cmd == 0xFF:
                break
            if cmd in (0x00, 0x01):
                if start is None:
                    start = at
                forced = forced or cmd == 0x00
            elif cmd == 0x02:
                stop = at
            elif cmd in (0x03, 0x04):
                v = int.from_bytes(data[i : i + 2], "big")
                quad = (v & 0xF, (v >> 4) & 0xF, (v >> 8) & 0xF, (v >> 12) & 0xF)
                colors, alphas = (quad, alphas) if cmd == 0x03 else (colors, quad)
                i += 2
            elif cmd == 0x05:
                b = data[i : i + 6]
                if len(b) == 6:
                    area = (
                        b[0] << 4 | b[1] >> 4,
                        (b[1] & 0xF) << 8 | b[2],
                        b[3] << 4 | b[4] >> 4,
                        (b[4] & 0xF) << 8 | b[5],
                    )
                i += 6
            elif cmd == 0x06:
                offsets = struct.unpack(">HH", data[i : i + 4]) if i + 4 <= len(data) else None
                i += 4
            elif cmd == 0x07:  # colour/contrast change: a size, skipped
                i += int.from_bytes(data[i : i + 2], "big")
            else:
                break  # unknown command: nothing after it can be read
        if nxt == pos:
            break
        pos = nxt
    if start is None or area is None or offsets is None:
        return None
    x1, x2, y1, y2 = area
    if x2 < x1 or y2 < y1:
        return None
    return Spu(pts_ms, data, start, stop, forced, x1, y1, x2 - x1 + 1, y2 - y1 + 1, colors, alphas, offsets)


def decode_bitmap(spu: Spu) -> bytes:
    """The 2-bit values (0..3), row by row: the two fields interleaved."""
    w, h = spu.width, spu.height
    out = bytearray(w * h)
    data = spu.data
    for field, offset in enumerate(spu.offsets):
        nib = offset * 2  # position in nibbles

        def take() -> int:
            nonlocal nib
            byte = nib >> 1
            v = 0 if byte >= len(data) else (data[byte] >> 4 if not nib & 1 else data[byte] & 0xF)
            nib += 1
            return v

        for y in range(field, h, 2):
            x = 0
            row = y * w
            while x < w:
                v = take()
                if v < 0x4:
                    v = v << 4 | take()
                    if v < 0x10:
                        v = v << 4 | take()
                        if v < 0x40:
                            v = v << 4 | take()
                run, color = v >> 2, v & 3
                if run == 0 or x + run > w:
                    run = w - x
                if color:
                    out[row + x : row + x + run] = bytes((color,)) * run
                x += run
            if nib & 1:
                nib += 1  # each line starts on a byte
            if nib >> 1 >= len(data):
                break
    return bytes(out)


def render(spu: Spu, header: IdxHeader):
    """The SPU's area as a Pillow RGBA image."""
    from PIL import Image  # only when drawing

    palette = header.palette or tuple((v, v, v) for v in (0, 255, 128, 0) * 4)
    lut = bytearray(256 * 4)
    for value in range(4):
        r, g, b = palette[spu.colors[value] % len(palette)]
        lut[value * 4 : value * 4 + 4] = bytes((r, g, b, spu.alphas[value] * 17))
    image = Image.frombytes("P", (spu.width, spu.height), decode_bitmap(spu))
    image.putpalette(bytes(lut), rawmode="RGBA")
    return image.convert("RGBA")


def png(spu: Spu, header: IdxHeader) -> bytes:
    buf = io.BytesIO()
    render(spu, header).save(buf, "PNG", compress_level=3)
    return buf.getvalue()


@dataclass(frozen=True, slots=True)
class VobSubTrack:
    header: IdxHeader
    header_text: str  # the .idx header as it came (CodecPrivate, or the .idx's lines before the first "id:")
    packets: list[tuple[float, bytes]]  # (time in ms, SPU packet)
    spus: list[Spu]  # the packets that show something, each with an end
    bytes_read: int
    language: str = ""  # the MKV track's Language element ("eng")


def _spus(packets: list[tuple[float, bytes]], durations: list[float | None] | None = None) -> list[Spu]:
    out = []
    for i, (pts, data) in enumerate(packets):
        spu = parse_spu(data, pts)
        if spu is None:
            continue
        if spu.stop_ms is None:
            end = None
            duration = durations[i] if durations else None
            if duration is not None:
                end = pts + duration
            elif i + 1 < len(packets):
                end = packets[i + 1][0]
            spu = replace(spu, stop_ms=end)
        out.append(spu)
    return out


def forced_only(track: VobSubTrack) -> VobSubTrack:
    """The track with its forced packets only, for an OCR tool (each SPU packet stands alone); a packet that
    shows nothing right after a forced one stays, as what clears it."""
    keep = []
    after_forced = False
    for ms, data in track.packets:
        spu = parse_spu(data, ms)
        if spu.forced if spu is not None else after_forced:
            keep.append((ms, data))
        after_forced = spu is not None and spu.forced
    return replace(track, packets=keep, spus=[s for s in track.spus if s.forced])


def from_matroska(mkv: matroska.MatroskaFile, number: int) -> VobSubTrack:
    blocks = mkv.blocks(number)
    return from_blocks(mkv.track(number), blocks, mkv.bytes_read)


def from_blocks(track: matroska.MkvTrack, blocks: list[matroska.Block], bytes_read: int = 0) -> VobSubTrack:
    """An MKV VobSub track from blocks already read (its .idx header is the track's CodecPrivate)."""
    text = track.codec_private.decode("utf-8", "replace")
    packets = [(b.timestamp_ns / 1e6, b.data) for b in blocks]
    durations = [None if b.duration_ns is None else b.duration_ns / 1e6 for b in blocks]
    return VobSubTrack(IdxHeader.parse(text), text, packets, _spus(packets, durations), bytes_read, track.language)


_IDX_TIME = re.compile(r"timestamp:\s*(-?)(\d+):(\d+):(\d+):(\d+),\s*filepos:\s*([0-9a-fA-F]+)")
_IDX_DELAY = re.compile(r"delay:\s*(-?)(\d+):(\d+):(\d+):(\d+)")


def _idx_ms(sign: str, h: str, m: str, s: str, ms: str) -> int:
    v = ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)
    return -v if sign else v


def read_idx(idx: Path) -> VobSubTrack:
    """The first stream of an .idx / .sub pair (the .sub beside it): each timestamp's SPU read at its filepos."""
    text = idx.read_text(encoding="utf-8", errors="replace")
    sub = idx.with_suffix(".sub")
    if not sub.is_file():
        sub = next((p for p in idx.parent.glob(idx.stem + ".*") if p.suffix.lower() == ".sub"), sub)
    head_lines: list[str] = []
    entries: list[tuple[int, int]] = []
    stream = None
    delay = 0
    for line in text.splitlines():
        stripped = line.strip()
        m = re.match(r"id:\s*[^,]*,\s*index:\s*(\d+)", stripped)
        if m:
            if stream is not None and entries:
                break  # the first stream with entries only
            stream = int(m[1])
            continue
        if stream is None:
            head_lines.append(line)
            continue
        m = _IDX_DELAY.match(stripped)
        if m:
            delay = _idx_ms(*m.groups())
            continue
        m = _IDX_TIME.match(stripped)
        if m:
            entries.append((_idx_ms(*m.groups()[:5]) + delay, int(m[6], 16)))
    if stream is None:
        raise VobSubError(f"{idx.name} lists no subtitle stream")
    packets = []
    read = 0
    with open(sub, "rb") as f:
        for ms, pos in entries:
            data, n = _read_spu(f, pos, 0x20 + stream)
            read += n
            if data:
                packets.append((float(ms), data))
    header_text = "\n".join(line for line in head_lines if line.strip() and not line.startswith("#"))
    return VobSubTrack(IdxHeader.parse(header_text), header_text, packets, _spus(packets), read)


def _read_spu(f, pos: int, substream: int) -> tuple[bytes, int]:
    """The SPU starting at a .sub's filepos, gathered from its PES packets; (packet, bytes read)."""
    f.seek(pos)
    buf = f.read(PACK * 4)
    read = len(buf)
    payload = bytearray()
    want = None
    i = 0
    while want is None or len(payload) < want:
        if i + 4 > len(buf):
            more = f.read(PACK * 4)
            if not more:
                break
            read += len(more)
            buf = buf[i:] + more
            i = 0
            continue
        if buf[i : i + 3] != b"\x00\x00\x01":
            i += 1  # resync
            continue
        code = buf[i + 3]
        if code == 0xBA:  # pack header: MPEG-2 (14 bytes and stuffing) or MPEG-1 (12)
            if i + 14 > len(buf):
                more = f.read(PACK)
                read += len(more)
                buf += more
            i += 14 + (buf[i + 13] & 7) if buf[i + 4] & 0xC0 == 0x40 else 12
            continue
        if i + 6 > len(buf):
            more = f.read(PACK)
            read += len(more)
            buf += more
        length = int.from_bytes(buf[i + 4 : i + 6], "big")
        end = i + 6 + length
        while end > len(buf):
            more = f.read(PACK)
            if not more:
                break
            read += len(more)
            buf += more
        if code == 0xBD:
            j = i + 6
            if buf[j] & 0xC0 == 0x80:  # MPEG-2 PES header
                j += 3 + buf[j + 2]
            else:  # MPEG-1: stuffing, STD buffer, timestamps
                while buf[j] == 0xFF:
                    j += 1
                if buf[j] & 0xC0 == 0x40:
                    j += 2
                j += {0x20: 5, 0x30: 10}.get(buf[j] & 0xF0, 1)
            if j < end and buf[j] == substream:
                payload += buf[j + 1 : end]
                if want is None and len(payload) >= 2:
                    want = int.from_bytes(payload[:2], "big")
        i = end
    return bytes(payload[:want] if want else payload), read


# --- writing an .idx / .sub ---


def _pts(value: int, marker: int) -> bytes:
    """A 33-bit PTS as a PES header's 5 bytes."""
    return bytes(
        (
            marker << 4 | ((value >> 29) & 0x0E) | 1,
            (value >> 22) & 0xFF,
            ((value >> 14) & 0xFE) | 1,
            (value >> 7) & 0xFF,
            ((value << 1) & 0xFE) | 1,
        )
    )


def _pack_header(scr: int) -> bytes:
    """An MPEG-2 pack header (no stuffing) with its system clock reference."""
    return b"\x00\x00\x01\xba" + bytes(
        (
            0x44 | ((scr >> 27) & 0x38) | ((scr >> 28) & 0x03),
            (scr >> 20) & 0xFF,
            0x04 | ((scr >> 12) & 0xF8) | ((scr >> 13) & 0x03),
            (scr >> 5) & 0xFF,
            0x04 | ((scr << 3) & 0xF8),
            0x01,
            0x01,
            0x89,
            0xC3,  # program mux rate, as DVDs have it
            0xF8,  # no stuffing
        )
    )


def _packs(spu: bytes, pts: int, substream: int) -> bytes:
    """One SPU as 2048-byte packs: private stream 1, the PTS on the first, padding (or stuffing) to the end."""
    out = bytearray()
    first = True
    rest = spu
    while rest:
        header = b"\x81\x80\x05" + _pts(pts, 2) if first else b"\x81\x00\x00"
        room = PACK - 14 - 6 - len(header) - 1
        chunk, rest = rest[:room], rest[room:]
        spare = room - len(chunk)
        stuffing = spare if 0 < spare < 6 else 0  # too little room for a padding packet: stuff the header
        if stuffing:
            header = header[:2] + bytes((header[2] + stuffing,)) + header[3:] + b"\xff" * stuffing
        body = header + bytes((substream,)) + chunk
        pack = _pack_header(pts) + b"\x00\x00\x01\xbd" + len(body).to_bytes(2, "big") + body
        if len(pack) < PACK:
            pad = PACK - len(pack) - 6
            pack += b"\x00\x00\x01\xbe" + pad.to_bytes(2, "big") + b"\xff" * pad
        out += pack
        first = False
    return bytes(out)


def _stamp(ms: float) -> str:
    v = max(0, round(ms))
    return f"{v // 3_600_000:02d}:{v // 60_000 % 60:02d}:{v // 1000 % 60:02d}:{v % 1000:03d}"


def write(track: VobSubTrack) -> tuple[bytes, bytes]:
    """(.idx, .sub) of the track, one stream (index 0), as mkvextract lays them out."""
    code = lang.primary(lang.normalize(track.language or "und")) if track.language else "--"
    if len(code) != 2:
        code = "--"
    sub = bytearray()
    head = [line.rstrip() for line in track.header_text.strip().splitlines()]
    if not any(line.lower().startswith("langidx:") for line in head):
        head.append("langidx: 0")
    lines = ["# VobSub index file, v7 (do not modify this line!)", *head, "", f"id: {code}, index: 0"]
    for ms, data in track.packets:
        lines.append(f"timestamp: {_stamp(ms)}, filepos: {len(sub):09x}")
        sub += _packs(data, round(ms * 90), 0x20)
    # mkvextract ends its lines with the platform's line break (CRLF on Windows)
    return (os.linesep.join(lines) + os.linesep).encode("utf-8"), bytes(sub)
