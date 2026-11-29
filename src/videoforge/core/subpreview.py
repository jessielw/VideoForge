"""A subtitle track as the preview shows it: its cues (text, or images drawn on request) and what Save writes.

One shape for every format the preview reads:

- PGS: a .sup, or an MKV track (core/pgs.py); Save writes a .sup.
- VobSub: an .idx / .sub pair, or an MKV track (core/vobsub.py); Save writes an .idx and a .sub.
- SRT, ASS / SSA: a file, or an MKV track (core/subtext.py); Save writes an .srt, .ass or .ssa.

An MKV track is read through its Cues (core/matroska.py), never the whole file.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from videoforge.core import matroska, pgs, subtext, vobsub
from videoforge.core.models import SubFormat

IMAGE_FORMATS = (SubFormat.PGS, SubFormat.VOBSUB)
TEXT_FORMATS = (SubFormat.SRT, SubFormat.ASS)
FORMATS = (*IMAGE_FORMATS, *TEXT_FORMATS)
# What a file of each format can be, added to a job as it is
FILE_SUFFIXES = {
    SubFormat.PGS: (".sup",),
    SubFormat.VOBSUB: (".idx",),
    SubFormat.SRT: (".srt",),
    SubFormat.ASS: (".ass", ".ssa"),
}
MKV_CODECS = {
    SubFormat.PGS: (pgs.CODEC,),
    SubFormat.VOBSUB: (vobsub.CODEC,),
    SubFormat.SRT: (subtext.UTF8,),
    SubFormat.ASS: (subtext.ASS, subtext.SSA),
}
ERRORS = (matroska.MatroskaError, pgs.PgsError, vobsub.VobSubError)


class PreviewError(ValueError):
    """A track the preview can't read as the format it was given."""


@dataclass(frozen=True, slots=True)
class Cue:
    start_ms: float
    end_ms: float | None  # None: shown until the next one (the track's last)
    forced: bool = False
    text: str | None = None  # a text subtitle's line(s)
    style: str = ""  # an ASS line's style (and actor)
    box: tuple[int, int, int, int] | None = None  # an image's x, y, width, height on the canvas


@dataclass(frozen=True, slots=True)
class Preview:
    format: SubFormat
    cues: list[Cue]
    packets: int  # the track's units: display sets, SPU packets, events
    bytes_read: int
    canvas: tuple[int, int] = (0, 0)  # what an image's box is placed on (the video's frame)
    language: str = ""  # an MKV track's Language element ("eng"), for Save's names
    image: Callable[[int], bytes] | None = field(default=None, repr=False)  # cue n as a PNG
    save: Callable[[], dict[str, bytes]] | None = field(default=None, repr=False)  # suffix -> contents
    save_size: int = 0
    save_suffixes: tuple[str, ...] = ()  # what save() writes, without writing it

    @property
    def kind(self) -> str:
        return "image" if self.format in IMAGE_FORMATS else "text"


def read(path: Path, fmt: SubFormat, number: int | None = None) -> Preview:
    """Track `number` of an MKV, or (None) a file of the format as it is."""
    if fmt not in FORMATS:
        raise PreviewError(f"{fmt.upper()} subtitles can't be previewed")
    if number is None:
        return _file(path, fmt)
    with matroska.MatroskaFile(path) as mkv:
        track = mkv.track(number)
        if track.codec not in MKV_CODECS[fmt]:
            raise PreviewError(f"track {number} is {track.codec or 'of no codec'}, not {fmt.upper()}")
        if fmt == SubFormat.PGS:
            sets = pgs.from_matroska(mkv.blocks(number))
            return _pgs(pgs.PgsTrack(sets, pgs.captions(sets), mkv.bytes_read, track.language), save=True)
        if fmt == SubFormat.VOBSUB:
            return _vobsub(vobsub.from_matroska(mkv, number), save=True)
        blocks = mkv.blocks(number)
        cues = subtext.from_matroska(track.codec, blocks)
        files = {subtext.suffix(track.codec): subtext.write(track.codec, track.codec_private, blocks)}
        return _text(cues, fmt, len(blocks), mkv.bytes_read, track.language, files)


def _file(path: Path, fmt: SubFormat) -> Preview:
    if path.suffix.lower() not in FILE_SUFFIXES[fmt]:
        raise PreviewError(f"a {fmt.upper()} preview reads {' or '.join(FILE_SUFFIXES[fmt])} files")
    if fmt == SubFormat.PGS:
        return _pgs(pgs.read_track(path), save=False)
    if fmt == SubFormat.VOBSUB:
        return _vobsub(vobsub.read_idx(path), save=False)
    cues = subtext.read_file(path)
    return _text(cues, fmt, len(cues), path.stat().st_size)


def _pgs(track: pgs.PgsTrack, *, save: bool) -> Preview:
    caps = track.captions
    return Preview(
        SubFormat.PGS,
        [Cue(c.start_ms, c.end_ms, c.forced, box=c.box) for c in caps],
        len(track.sets),
        track.bytes_read,
        (caps[0].video_width, caps[0].video_height) if caps else (0, 0),
        track.language,
        image=lambda n: pgs.png(caps[n]),
        save=(lambda: {".sup": track.sup()}) if save else None,
        save_size=track.sup_size if save else 0,
        save_suffixes=(".sup",) if save else (),
    )


def _vobsub(track: vobsub.VobSubTrack, *, save: bool) -> Preview:
    spus = track.spus
    files: dict[str, bytes] = {}

    def written() -> dict[str, bytes]:
        if not files:
            idx, sub = vobsub.write(track)
            files.update({".idx": idx, ".sub": sub})
        return files

    return Preview(
        SubFormat.VOBSUB,
        [Cue(s.start_ms, s.stop_ms, s.forced, box=(s.x, s.y, s.width, s.height)) for s in spus],
        len(track.packets),
        track.bytes_read,
        (track.header.width, track.header.height),
        track.language,
        image=lambda n: vobsub.png(spus[n], track.header),
        save=written if save else None,
        # each SPU takes whole 2048-byte packs (about 2,019 bytes of it in each), plus the .idx
        save_size=sum(-(-len(d) // 2019) * vobsub.PACK for _, d in track.packets) if save else 0,
        save_suffixes=(".idx", ".sub") if save else (),
    )


def _text(
    cues: list[subtext.TextCue],
    fmt: SubFormat,
    packets: int,
    read: int,
    language: str = "",
    files: dict[str, bytes] | None = None,  # an MKV track's, as Save writes it (small: built at once)
) -> Preview:
    return Preview(
        fmt,
        [Cue(c.start_ms, c.end_ms, text=c.text, style=c.style) for c in cues],
        packets,
        read,
        language=language,
        save=(lambda: files) if files else None,
        save_size=sum(map(len, files.values())) if files else 0,
        save_suffixes=tuple(files or ()),
    )
