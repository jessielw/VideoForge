"""Text subtitles for the preview: SRT and ASS/SSA cues, from a file or an MKV track's blocks, as plain text;
and an MKV text track written out as a file (write), as mkvextract writes it.

ASS override tags ({\\i1}, {\\pos(...)}), SRT's HTML-like tags and ASS line breaks are reduced to plain lines;
a vector drawing ({\\p1}) shows as "[drawing]". An ASS cue keeps its style (and actor) name: "Signs" or "OP"
says what a line is.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re

from videoforge.core import matroska

UTF8, ASS, SSA = "S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA"
CODECS = (UTF8, ASS, SSA)
BOM = b"\xef\xbb\xbf"

_SRT_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")
_ASS_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[.,](\d{1,3})")
_OVERRIDE = re.compile(r"\{[^}]*\}")
_DRAWING = re.compile(r"\\p[1-9]")
_HTML = re.compile(r"</?[a-zA-Z][^>]*>")


@dataclass(frozen=True, slots=True)
class TextCue:
    start_ms: float
    end_ms: float | None
    text: str
    style: str = ""  # ASS: the style, with the actor after it when there is one ("Default · Kiki")


def decode(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _ms(h: str, m: str, s: str, frac: str) -> int:
    # ASS has centiseconds ("0:01:02.34"), SRT milliseconds
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(frac.ljust(3, "0")[:3])


def _lines(text: str) -> str:
    """One kind of line break (mkvmerge keeps an SRT's CRLF in its blocks)."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def plain_srt(text: str) -> str:
    text = _OVERRIDE.sub("", _lines(text))  # {\an8} turns up in SRTs too
    return _HTML.sub("", text).strip()


def plain_ass(text: str) -> str:
    if any(_DRAWING.search(tags) for tags in _OVERRIDE.findall(text)):
        return "[drawing]"
    text = _OVERRIDE.sub("", _lines(text))
    return text.replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ").strip()


def parse_srt(text: str) -> list[TextCue]:
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", text.replace("\r\n", "\n")):
        lines = block.strip("\n").split("\n")
        for i, line in enumerate(lines[:2]):  # the time line, after the cue number or first
            m = _SRT_TIME.search(line)
            if m:
                g = m.groups()
                body = plain_srt("\n".join(lines[i + 1 :]))
                cues.append(TextCue(_ms(*g[:4]), _ms(*g[4:]), body))
                break
    return sorted(cues, key=lambda c: c.start_ms)


def _style(style: str, name: str) -> str:
    return f"{style.strip()} · {name.strip()}" if name.strip() else style.strip()


def parse_ass(text: str) -> list[TextCue]:
    """The [Events] section's Dialogue lines, read by its Format line."""
    fields: list[str] = []
    cues = []
    events = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            events = stripped.lower() == "[events]"
            continue
        if not events or ":" not in stripped:
            continue
        kind, rest = stripped.split(":", 1)
        if kind.lower() == "format":
            fields = [f.strip().lower() for f in rest.split(",")]
        elif kind.lower() == "dialogue" and fields:
            values = [v.strip() for v in rest.split(",", len(fields) - 1)]
            row = dict(zip(fields, values, strict=False))
            start, end = _ASS_TIME.match(row.get("start", "")), _ASS_TIME.match(row.get("end", ""))
            if not start or not end:
                continue
            cues.append(
                TextCue(
                    _ms(*start.groups()),
                    _ms(*end.groups()),
                    plain_ass(row.get("text", "")),
                    _style(row.get("style", ""), row.get("name", "")),
                )
            )
    return sorted(cues, key=lambda c: c.start_ms)


def read_file(path: Path) -> list[TextCue]:
    text = decode(path.read_bytes())
    return parse_srt(text) if path.suffix.lower() == ".srt" else parse_ass(text)


def suffix(codec: str) -> str:
    return {UTF8: ".srt", ASS: ".ass", SSA: ".ssa"}[codec]


# --- Save: an MKV text track as mkvextract writes it, byte for byte ---


def _eol(raw: bytes) -> bytes:
    """Line breaks as mkvextract writes them: the platform's (CRLF on Windows)."""
    return raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").replace(b"\n", os.linesep.encode())


def _span(b: matroska.Block) -> tuple[int, int]:
    return b.timestamp_ns, b.timestamp_ns + (b.duration_ns or 0)


def _srt_time(ns: int) -> str:
    ms = ns // 1_000_000  # cut, not rounded, as mkvextract does
    return f"{ms // 3_600_000:02}:{ms // 60_000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def _ass_time(ns: int) -> str:
    cs = ns // 10_000_000
    return f"{cs // 360_000}:{cs // 6000 % 60:02}:{cs // 100 % 60:02}.{cs % 100:02}"


def write(codec: str, codec_private: bytes, blocks: list[matroska.Block]) -> bytes:
    """The track as a file: SRT entries numbered in time order; ASS / SSA as the header (CodecPrivate)
    and its events back in their ReadOrder, Start and End put back after Layer (or SSA's Marked)."""
    eol = os.linesep.encode()
    if codec == UTF8:
        out = [BOM]
        for n, b in enumerate(blocks, 1):
            start, end = _span(b)
            times = f"{n}\n{_srt_time(start)} --> {_srt_time(end)}\n".encode()
            out.append(_eol(times + b.data.rstrip(b"\r\n") + b"\n\n"))
        return b"".join(out)
    fmt = _events_format(codec_private)
    events = []
    for i, b in enumerate(blocks):
        values = dict(zip(_BLOCK_FIELDS, b.data.rstrip(b"\r\n").split(b",", len(_BLOCK_FIELDS) - 1), strict=False))
        start, end = _span(b)
        values |= {"start": _ass_time(start).encode(), "end": _ass_time(end).encode(), "marked": b"Marked=0"}
        line = b"Dialogue: " + b",".join(values.get(_ALIASES.get(f, f), b"") for f in fmt)
        order = values.get("readorder", b"").strip()
        events.append((int(order) if order.isdigit() else i, i, _eol(line) + eol))
    header = _eol(codec_private.removeprefix(BOM).rstrip(b"\r\n")) + eol
    return BOM + header + b"".join(line for *_, line in sorted(events))


# A Matroska ASS / SSA block's fields; the file's line is built in its Format line's order. mkvmerge keeps no
# SSA "Marked" value (mkvextract writes Marked=0).
_BLOCK_FIELDS = ("readorder", "layer", "style", "name", "marginl", "marginr", "marginv", "effect", "text")
_ALIASES = {"actor": "name"}
_DEFAULT_FORMAT = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]


def _events_format(codec_private: bytes) -> list[str]:
    events = False
    for line in decode(codec_private).splitlines():
        s = line.strip()
        if s.startswith("["):
            events = s.lower() == "[events]"
        elif events and s.lower().startswith("format:"):
            return [f.strip().lower() for f in s.split(":", 1)[1].split(",")]
    return _DEFAULT_FORMAT


def from_matroska(codec: str, blocks: list[matroska.Block]) -> list[TextCue]:
    """An MKV text track's blocks: SRT text as it is; ASS / SSA as ReadOrder, Layer, Style, Name, MarginL,
    MarginR, MarginV, Effect, Text (Matroska's layout, Start and End taken out). A block without a
    duration ends at the next one."""
    cues = []
    for i, b in enumerate(blocks):
        start = b.timestamp_ns / 1e6
        if b.duration_ns is not None:
            end = start + b.duration_ns / 1e6
        else:
            end = blocks[i + 1].timestamp_ns / 1e6 if i + 1 < len(blocks) else None
        text = decode(b.data)
        if codec == UTF8:
            cues.append(TextCue(start, end, plain_srt(text)))
            continue
        parts = text.split(",", 8)
        if len(parts) < 9:
            cues.append(TextCue(start, end, plain_ass(parts[-1])))
            continue
        cues.append(TextCue(start, end, plain_ass(parts[8]), _style(parts[2], parts[3])))
    return cues
