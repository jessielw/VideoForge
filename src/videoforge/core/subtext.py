"""Text subtitles for the preview: SRT and ASS/SSA cues, from a file or an MKV track's blocks, as plain text.

ASS override tags ({\\i1}, {\\pos(...)}), SRT's HTML-like tags and ASS line breaks are reduced to plain lines;
a vector drawing ({\\p1}) shows as "[drawing]". An ASS cue keeps its style (and actor) name: "Signs" or "OP"
says what a line is.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from videoforge.core import matroska

UTF8, ASS, SSA = "S_TEXT/UTF8", "S_TEXT/ASS", "S_TEXT/SSA"
CODECS = (UTF8, ASS, SSA)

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
