"""Header edit (Tools › Header edit): an MKV's title and its tracks' names, languages and flags, read with
mkvmerge -J and changed in place with mkvpropedit, which rewrites the header only (no remux: instant, even
for a remux on a network share).

A track is edited by its TrackNumber (mkvpropedit's "track:@N"). A language is written as given, an IETF
tag ("es-419"): mkvpropedit sets the legacy ISO 639-2 element from it ("spa").
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from videoforge.core import matroska
from videoforge.core.config import Tools, mkv_ui
from videoforge.core.execute import process
from videoforge.core.execute.process import LogFn
from videoforge.core.probe import mkvmerge_identify

EXTENSIONS = matroska.EXTENSIONS

# Each flag: (mkvmerge -J's property, mkvpropedit's property). A flag mkvmerge doesn't list is off,
# except enabled, which is on unless the file says otherwise.
FLAGS: dict[str, tuple[str, str]] = {
    "default": ("default_track", "flag-default"),
    "forced": ("forced_track", "flag-forced"),
    "enabled": ("enabled_track", "flag-enabled"),
    "hearing_impaired": ("flag_hearing_impaired", "flag-hearing-impaired"),
    "visual_impaired": ("flag_visual_impaired", "flag-visual-impaired"),
    "text_descriptions": ("flag_text_descriptions", "flag-text-descriptions"),
    "original": ("flag_original", "flag-original"),
    "commentary": ("flag_commentary", "flag-commentary"),
}
KINDS = ("video", "audio", "subtitles")
_TAG = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")


class HeaderError(ValueError):
    """A file this tool can't edit, or an edit it can't make."""


@dataclass(frozen=True, slots=True)
class Track:
    id: int  # mkvmerge's track id
    number: int  # TrackNumber: what mkvpropedit edits ("track:@N")
    kind: str  # video, audio, subtitles
    codec: str
    format: str  # mkvmerge's name for the codec
    language: str  # the IETF tag when written, else the ISO 639-2 one ("und" for none)
    name: str
    flags: dict[str, bool]


@dataclass(frozen=True, slots=True)
class Header:
    path: Path
    title: str
    tracks: list[Track]


def read(path: Path, mkvmerge: str) -> Header:
    """The file's title and tracks, by mkvmerge -J (its header only: quick)."""
    if path.suffix.lower() not in EXTENSIONS:
        raise HeaderError(f"{path.name}: mkvpropedit edits Matroska files only ({', '.join(EXTENSIONS)})")
    try:
        data = mkvmerge_identify(path, mkvmerge)
    except (OSError, ValueError, RuntimeError) as ex:
        raise HeaderError(str(ex)) from None
    container = data.get("container", {})
    if container.get("type") != "Matroska":
        raise HeaderError(f"{path.name} isn't a Matroska file")
    tracks = []
    for t in data.get("tracks", []):
        if t.get("type") not in KINDS:
            continue
        props: dict[str, Any] = t.get("properties", {})
        flags = {flag: bool(props.get(prop, flag == "enabled")) for flag, (prop, _) in FLAGS.items()}
        tracks.append(
            Track(
                id=t["id"],
                number=int(props.get("number") or t["id"] + 1),
                kind=t["type"],
                codec=props.get("codec_id", ""),
                format=t.get("codec", ""),
                language=props.get("language_ietf") or props.get("language") or "und",
                name=props.get("track_name", ""),
                flags=flags,
            )
        )
    return Header(path, container.get("properties", {}).get("title", ""), tracks)


@dataclass(frozen=True, slots=True)
class TrackEdit:
    number: int
    kind: str  # what the track was when the edit was made: a file remuxed since doesn't get it
    name: str | None = None  # None: as it is; "": no name
    language: str | None = None  # an IETF tag; None: as it is
    flags: Mapping[str, bool] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FileEdit:
    title: str | None = None  # None: as it is; "": no title
    tracks: list[TrackEdit] = field(default_factory=list)


def check(header: Header, edit: FileEdit) -> None:
    """An edit that fits the file as it is now (HeaderError otherwise)."""
    by_number = {t.number: t for t in header.tracks}
    for e in edit.tracks:
        t = by_number.get(e.number)
        if t is None or t.kind != e.kind:
            raise HeaderError(f"{header.path.name} has no {e.kind} track {e.number} any more: read it again")
        if e.language is not None and not _TAG.match(e.language):
            raise HeaderError(f"{e.language!r} isn't a language tag")
        unknown = set(e.flags) - set(FLAGS)
        if unknown:
            raise HeaderError(f"no flag {', '.join(sorted(unknown))}")


def argv(mkvpropedit: str, header: Header, edit: FileEdit) -> list[str]:
    """One mkvpropedit call for the edit, each value only where it changes; [] when nothing does."""
    out: list[str] = []
    if edit.title is not None and edit.title != header.title:
        out += ["--edit", "info", *(["--set", f"title={edit.title}"] if edit.title else ["--delete", "title"])]
    by_number = {t.number: t for t in header.tracks}
    for e in edit.tracks:
        t = by_number[e.number]
        sets: list[str] = []
        if e.name is not None and e.name != t.name:
            sets += ["--set", f"name={e.name}"] if e.name else ["--delete", "name"]
        if e.language is not None and e.language.lower() != t.language.lower():
            sets += ["--set", f"language={e.language}"]
        for flag, on in e.flags.items():
            if on != t.flags[flag]:
                sets += ["--set", f"{FLAGS[flag][1]}={int(on)}"]
        if sets:
            out += ["--edit", f"track:@{e.number}", *sets]
    return [mkvpropedit, str(header.path), *mkv_ui(mkvpropedit), *out] if out else []


def write(path: Path, edit: FileEdit, tools: Tools, log: LogFn) -> Header:
    """Apply the edit to the file as it is now and read it back. Raises HeaderError, process.ToolError."""
    header = read(path, tools.mkvmerge)
    check(header, edit)
    command = argv(tools.mkvpropedit, header, edit)
    if not command:
        return header
    process.run([command], log)
    return read(path, tools.mkvmerge)
