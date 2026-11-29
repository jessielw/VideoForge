"""Batch extract (Tools › Batch extract), gMKVExtract's job: what an MKV holds, and the parts chosen written out.

- A subtitle track whose every block has a cue point (mkvmerge writes one per subtitle block) is read through
  the Cues (core/matroska.py) and written as mkvextract writes it, byte for byte: a 6 GB remux's PGS track over
  SMB takes 0.2 s, where mkvextract reads the whole file (73 s).
- The rest goes to one mkvextract call per file, every mode in one pass: chapters, tags and attachments come
  from the file's header (instant), audio and video need the whole file read. A subtitle track the index
  doesn't cover, or one the fast read fails on, joins that call.

The outputs take gMKVExtract's names (a track's are what pairing reads back as that source track), next to the
source or in one folder. Each file's outputs are written to a staging folder beside them and moved into place
once all of them are there, so a cancel or a failure leaves nothing half written.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from videoforge.core import matroska, pgs, subtext, vobsub
from videoforge.core.config import Tools, mkv_ui
from videoforge.core.execute import process
from videoforge.core.execute.process import CancelToken, LogFn
from videoforge.core.probe import mkvmerge_identify

# What mkvextract reads: Matroska only (an MP4 or a TS needs a remux first)
EXTENSIONS = (".mkv", ".mka", ".mks", ".mk3d", ".webm")


class Kind(StrEnum):
    VIDEO = "video"
    AUDIO = "audio"
    SUBTITLES = "subtitles"
    ATTACHMENT = "attachment"
    CHAPTERS = "chapters"
    TAGS = "tags"


class ChapterFormat(StrEnum):
    XML = "xml"  # Matroska's chapter XML: editions, languages, everything
    OGM = "ogm"  # mkvextract --simple: CHAPTER01=... lines


class ExtractError(ValueError):
    """A file this tool can't take apart, or a request it can't do."""


# The file mkvextract writes for each codec (gMKVExtract's list). A codec not here isn't offered.
_SUFFIXES = {
    "V_MPEG4/ISO/AVC": ".h264",
    "V_MPEGH/ISO/HEVC": ".h265",
    "V_MPEGI/ISO/VVC": ".h266",
    "V_AV1": ".ivf",
    "V_VP8": ".ivf",
    "V_VP9": ".ivf",
    "V_MPEG1": ".m1v",
    "V_MPEG2": ".m2v",
    "V_MS/VFW/FOURCC": ".avi",
    "V_THEORA": ".ogv",
    "V_PRORES": ".mov",
    "A_AAC": ".aac",
    "A_AC3": ".ac3",
    "A_EAC3": ".eac3",
    "A_DTS": ".dts",
    "A_TRUEHD": ".thd",
    "A_MLP": ".mlp",
    "A_FLAC": ".flac",
    "A_OPUS": ".opus",
    "A_VORBIS": ".ogg",
    "A_ALAC": ".caf",
    "A_TTA1": ".tta",
    "A_WAVPACK4": ".wv",
    "A_MPEG/L1": ".mp1",
    "A_MPEG/L2": ".mp2",
    "A_MPEG/L3": ".mp3",
    "A_PCM/INT/LIT": ".wav",
    "A_PCM/INT/BIG": ".wav",
    "A_PCM/FLOAT/IEEE": ".wav",
    subtext.UTF8: ".srt",
    subtext.ASS: ".ass",
    subtext.SSA: ".ssa",
    "S_ASS": ".ass",
    "S_SSA": ".ssa",
    "S_TEXT/WEBVTT": ".vtt",
    "S_TEXT/USF": ".usf",
    "S_KATE": ".ogg",
    pgs.CODEC: ".sup",
    "S_HDMV/TEXTST": ".textst",
    vobsub.CODEC: ".idx",
}
# Codecs written without mkvextract, read through the Cues
NATIVE = (pgs.CODEC, vobsub.CODEC, *subtext.CODECS)
_ATTACHMENT_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_PROGRESS = re.compile(r"Progress: (\d+)%")


def suffix(codec: str) -> str:
    """The extension mkvextract's file gets ("" for a codec it isn't offered for); AAC in any profile is .aac."""
    return ".aac" if codec.startswith("A_AAC") else _SUFFIXES.get(codec, "")


@dataclass(frozen=True, slots=True)
class Item:
    """One thing a file holds that can be written out."""

    key: str  # "track:<id>", "attachment:<id>", "chapters", "tags"
    kind: Kind
    id: int = 0  # mkvmerge's track or attachment id (mkvextract's)
    number: int = 0  # a track's TrackNumber (gMKVExtract's names, the Cues)
    codec: str = ""  # a track's codec id; an attachment's MIME type
    format: str = ""  # mkvmerge's name for the codec ("SubRip/SRT")
    language: str = ""  # a track's ISO 639-2 Language ("eng")
    name: str = ""  # a track's name; an attachment's file name
    default: bool = False
    forced: bool = False
    size: int | None = None  # an attachment's bytes
    entries: int = 0  # chapters or tags
    frames: int | None = None  # a track's blocks, by mkvmerge's statistics tags
    suffix: str = ""  # a track's file, "" when mkvextract can't write it
    fast: bool = False  # a subtitle track read through the index, not the whole file

    @property
    def full_read(self) -> bool:
        """mkvextract reads the whole file for it."""
        return self.kind in (Kind.VIDEO, Kind.AUDIO, Kind.SUBTITLES) and not self.fast


@dataclass(frozen=True, slots=True)
class Source:
    path: Path
    items: list[Item]

    def item(self, key: str) -> Item:
        for i in self.items:
            if i.key == key:
                return i
        raise ExtractError(f"{self.path.name} has no {key}")


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _fast(codec: str, props: dict[str, Any]) -> bool:
    """A subtitle track the Cues cover block for block (mkvmerge's statistics give the count to compare)."""
    if codec not in NATIVE:
        return False
    entries = _int(props.get("num_index_entries")) or 0
    frames = _int(props.get("tag_number_of_frames"))
    return entries > 0 and (frames is None or entries >= frames)


def identify(path: Path, mkvmerge: str) -> Source:
    """What an MKV holds, by mkvmerge -J (its header: quick)."""
    if path.suffix.lower() not in EXTENSIONS:
        raise ExtractError(f"{path.name}: mkvextract reads Matroska files only ({', '.join(EXTENSIONS)})")
    try:
        data = mkvmerge_identify(path, mkvmerge)
    except (OSError, ValueError, RuntimeError) as ex:
        raise ExtractError(str(ex)) from None
    if data.get("container", {}).get("type") != "Matroska":
        raise ExtractError(f"{path.name} isn't a Matroska file")
    items: list[Item] = []
    for t in data.get("tracks", []):
        kind = {"video": Kind.VIDEO, "audio": Kind.AUDIO, "subtitles": Kind.SUBTITLES}.get(t.get("type", ""))
        if kind is None:
            continue
        props = t.get("properties", {})
        codec = props.get("codec_id", "")
        items.append(
            Item(
                key=f"track:{t['id']}",
                kind=kind,
                id=t["id"],
                number=_int(props.get("number")) or t["id"] + 1,
                codec=codec,
                format=t.get("codec", ""),
                language=props.get("language") or "und",
                name=props.get("track_name", ""),
                default=bool(props.get("default_track")),
                forced=bool(props.get("forced_track")),
                frames=_int(props.get("tag_number_of_frames")),
                suffix=suffix(codec),
                fast=kind == Kind.SUBTITLES and _fast(codec, props),
            )
        )
    for a in data.get("attachments", []):
        items.append(
            Item(
                key=f"attachment:{a['id']}",
                kind=Kind.ATTACHMENT,
                id=a["id"],
                codec=a.get("content_type", ""),
                name=a.get("file_name", ""),
                size=_int(a.get("size")),
            )
        )
    chapters = sum(_int(c.get("num_entries")) or 0 for c in data.get("chapters", []))
    if chapters:
        items.append(Item(key="chapters", kind=Kind.CHAPTERS, entries=chapters))
    tags = sum(_int(g.get("num_entries")) or 0 for g in [*data.get("global_tags", []), *data.get("track_tags", [])])
    if tags:
        items.append(Item(key="tags", kind=Kind.TAGS, entries=tags))
    return Source(path, items)


# --- names ---


def track_paths(
    source: Path,
    number: int,
    language: str,
    suffixes: Sequence[str],
    *,
    forced: bool = False,
    folder: Path | None = None,
) -> list[Path]:
    """gMKVExtract's names for a track, which pairing reads back as that source track ("_trackN_"); "_forced"
    after them for an image track's forced captions alone, which pairing reads as forced."""
    stem = f"{source.stem}_track{number}_[{language or 'und'}]{'_forced' if forced else ''}"
    return [(folder or source.parent) / (stem + s) for s in suffixes]


def attachment_name(item: Item) -> str:
    """An attachment's file name made safe to write: no folders, nothing Windows refuses."""
    name = _ATTACHMENT_NAME.sub("_", item.name).strip().rstrip(". ")
    return name or f"attachment{item.id}"


def outputs(source: Path, item: Item, opts: Options) -> list[Path]:
    """Where an item is written: tracks with gMKVExtract's names, attachments in a folder of the source's
    name (an episode's fonts apart from the next one's), chapters and tags beside the tracks."""
    folder = opts.folder or source.parent
    if item.kind == Kind.ATTACHMENT:
        return [folder / f"{source.stem}_attachments" / attachment_name(item)]
    if item.kind == Kind.CHAPTERS:
        return [folder / f"{source.stem}_chapters{'.txt' if opts.chapters == ChapterFormat.OGM else '.xml'}"]
    if item.kind == Kind.TAGS:
        return [folder / f"{source.stem}_tags.xml"]
    if not item.suffix:
        raise ExtractError(f"mkvextract can't write {item.codec or 'this'} track {item.id}")
    suffixes = [".idx", ".sub"] if item.codec == vobsub.CODEC else [item.suffix]
    return track_paths(source, item.number, item.language, suffixes, folder=folder)


# --- extraction ---


@dataclass(frozen=True, slots=True)
class Options:
    folder: Path | None = None  # None: next to each source
    chapters: ChapterFormat = ChapterFormat.XML
    overwrite: bool = False  # False: an item whose files are all there already is left as it is


@dataclass(slots=True)
class Result:
    written: list[Path] = field(default_factory=list)
    kept: list[Path] = field(default_factory=list)  # there already (not overwriting)
    fell_back: list[str] = field(default_factory=list)  # fast reads that failed, and why: mkvextract wrote them
    full_read: bool = False  # mkvextract read the whole file


def native_files(mkv: matroska.MatroskaFile, item: Item) -> dict[str, bytes]:
    """A subtitle track's file(s) as mkvextract writes them, from its blocks found through the Cues."""
    track = mkv.track(item.number)
    blocks = mkv.blocks(item.number)
    if item.frames is not None and len(blocks) != item.frames:
        raise matroska.MatroskaError(f"the index finds {len(blocks)} of the track's {item.frames} blocks")
    if track.codec == pgs.CODEC:
        return {".sup": pgs.write_sup(pgs.from_matroska(blocks))}
    if track.codec == vobsub.CODEC:
        idx, sub = vobsub.write(vobsub.from_blocks(track, blocks))
        return {".idx": idx, ".sub": sub}
    if track.codec in subtext.CODECS:
        return {subtext.suffix(track.codec): subtext.write(track.codec, track.codec_private, blocks)}
    raise matroska.MatroskaError(f"{track.codec} isn't read through the index")


def mkvextract_argv(mkvextract: str, source: Source, plan: list[tuple[Item, list[Path]]], opts: Options) -> list[str]:
    """One mkvextract call for the items, each mode once (a single pass over the file)."""
    tracks = [f"{i.id}:{outs[0]}" for i, outs in plan if i.kind in (Kind.VIDEO, Kind.AUDIO, Kind.SUBTITLES)]
    attachments = [f"{i.id}:{outs[0]}" for i, outs in plan if i.kind == Kind.ATTACHMENT]
    argv = [mkvextract, str(source.path), *mkv_ui(mkvextract)]
    if tracks:
        argv += ["tracks", *tracks]
    if attachments:
        argv += ["attachments", *attachments]
    for i, outs in plan:
        if i.kind == Kind.CHAPTERS:
            argv += ["chapters", *(["--simple"] if opts.chapters == ChapterFormat.OGM else []), str(outs[0])]
        elif i.kind == Kind.TAGS:
            argv += ["tags", str(outs[0])]
    return argv


def extract(
    source: Source,
    keys: Sequence[str],
    tools: Tools,
    opts: Options,
    *,
    log: LogFn,
    progress: Callable[[float], None] = lambda _: None,
    cancel: CancelToken | None = None,
) -> Result:
    """Write the items `keys` names of one file. Raises ExtractError, process.ToolError, process.Cancelled."""
    folder = opts.folder or source.path.parent
    if not folder.is_dir():
        raise ExtractError(f"{folder} isn't a folder")
    result = Result()
    todo: list[tuple[Item, list[Path]]] = []
    for key in dict.fromkeys(keys):
        item = source.item(key)
        outs = outputs(source.path, item, opts)
        if not opts.overwrite and all(p.is_file() for p in outs):
            result.kept += outs
        else:
            todo.append((item, outs))
    if not todo:
        progress(1.0)
        return result

    staging = Path(tempfile.mkdtemp(prefix=".videoforge-extract-", dir=folder))
    try:
        # Each item's files under the staging folder as they'll be under the output folder
        plan = [(i, outs, [staging / p.relative_to(folder) for p in outs]) for i, outs in todo]
        for _, _, staged in plan:
            for p in staged:
                p.parent.mkdir(parents=True, exist_ok=True)
        fast = [(i, staged) for i, _, staged in plan if i.fast]
        slow_keys = {i.key for i in _read_fast(source, fast, result, log, cancel)}
        slow = [(i, staged) for i, _, staged in plan if not i.fast or i.key in slow_keys]
        if slow:
            result.full_read = any(i.kind in (Kind.VIDEO, Kind.AUDIO, Kind.SUBTITLES) for i, _ in slow)

            def line(text: str) -> None:
                m = _PROGRESS.search(text)
                if m:
                    progress(int(m.group(1)) / 100)
                else:
                    log(text)

            process.run([mkvextract_argv(tools.mkvextract, source, slow, opts)], line, cancel)
            missing = [p for _, staged in slow for p in staged if not p.is_file()]
            if missing:
                raise ExtractError(f"mkvextract didn't write {', '.join(p.name for p in missing)}")
        for _, outs, staged in plan:
            for out, p in zip(outs, staged, strict=True):
                out.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, out)
                result.written.append(out)
        progress(1.0)
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _read_fast(
    source: Source, fast: list[tuple[Item, list[Path]]], result: Result, log: LogFn, cancel: CancelToken | None
) -> list[Item]:
    """Write each subtitle track through the index to its staged files; the ones that failed, for mkvextract."""
    if not fast:
        return []
    try:
        mkv = matroska.MatroskaFile(source.path)
    except (matroska.MatroskaError, OSError) as ex:
        log(f"The index can't be read ({ex}); mkvextract reads the file instead")
        result.fell_back += [f"track {i.id}: {ex}" for i, _ in fast]
        return [i for i, _ in fast]
    failed = []
    with mkv:
        for i, staged in fast:
            if cancel is not None and cancel.cancelled:
                raise process.Cancelled()
            try:
                files = native_files(mkv, i)
            except (matroska.MatroskaError, pgs.PgsError, vobsub.VobSubError, OSError, ValueError) as ex:
                log(f"Track {i.id}: the index read failed ({ex}); mkvextract reads the file instead")
                result.fell_back.append(f"track {i.id}: {ex}")
                failed.append(i)
                continue
            for p in staged:
                p.write_bytes(files[p.suffix])
            log(f"Track {i.id} read through the index ({sum(map(len, files.values())):,} bytes)")
    return failed
