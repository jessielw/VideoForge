"""Subtitle preview (core/subpreview.py): a track's cues, as text or as images drawn on request, and an MKV
track saved next to the source as mkvextract would write it (PGS as .sup for an OCR tool, VobSub as .idx + .sub,
text as .srt / .ass / .ssa).

A source track is read through the MKV's Cues; an added file as it is. The track is read once and kept
(CACHE_TRACKS, keyed by the file's size and time), so each image is drawn from memory as the page asks for it.
"""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from videoforge.core import matroska, subpreview
from videoforge.core.models import SubTrack, track_key
from videoforge.core.probe import TS
from videoforge.server.routes.jobs import _entry, queue_of

router = APIRouter(prefix="/api")

CACHE_TRACKS = 4
_cache: OrderedDict[tuple, tuple[subpreview.Preview, float]] = OrderedDict()
_cache_lock = threading.Lock()


def _track(request: Request, job_id: str, key: str) -> tuple[SubTrack, Path, int | None]:
    """The job's subtitle track by its key: the file to read and the Matroska track number (None: the file
    as it is)."""
    e = _entry(queue_of(request), job_id)
    if e.probed is None:
        raise HTTPException(409, "The job's files haven't been read yet")
    subs = [*e.probed.source.subs, *e.probed.external_subs]
    t = next((s for s in subs if track_key(s) == key), None)
    if t is None:
        raise HTTPException(404, f"No subtitle track {key}")
    if t.format not in subpreview.FORMATS:
        raise HTTPException(422, f"{t.format.upper()} subtitles can't be previewed")
    if t.external_path is not None:
        return t, t.external_path, None
    source = e.probed.source
    if source.path is None or source.container not in ("", "Matroska"):
        kind = "a transport stream" if source.container == TS else source.container or "this container"
        raise HTTPException(422, f"Preview reads subtitles from MKV sources only, not from {kind}")
    return t, source.path, t.number if t.number is not None else t.id + 1


def _read(t: SubTrack, path: Path, number: int | None) -> tuple[subpreview.Preview, float]:
    try:
        st = path.stat()
    except OSError as ex:
        raise HTTPException(404, f"Can't read {path}: {ex.strerror or ex}") from None
    key = (str(path), number, t.format, st.st_size, st.st_mtime_ns)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    started = time.perf_counter()
    try:
        preview = subpreview.read(path, t.format, number)
    except matroska.NoCues:
        raise HTTPException(
            422,
            "This MKV has no index (Cues) for the track, so it can't be read without reading the whole file. "
            "Remuxing it with mkvmerge adds one.",
        ) from None
    except (*subpreview.ERRORS, subpreview.PreviewError) as ex:
        raise HTTPException(422, f"Couldn't read the subtitles: {ex}") from None
    except OSError as ex:
        raise HTTPException(422, f"Couldn't read {path.name}: {ex.strerror or ex}") from None
    entry = (preview, time.perf_counter() - started)
    with _cache_lock:
        _cache[key] = entry
        while len(_cache) > CACHE_TRACKS:
            _cache.popitem(last=False)
    return entry


def save_paths(source: Path, number: int, language: str, suffixes: list[str], *, forced: bool = False) -> list[Path]:
    """gMKVExtract's names, which pairing reads back as that source track ("_trackN_"); "_forced" after them
    for the forced captions alone, which pairing reads as forced."""
    stem = f"{source.stem}_track{number}_[{language or 'und'}]{'_forced' if forced else ''}"
    return [source.with_name(stem + suffix) for suffix in suffixes]


@router.get("/jobs/{job_id}/subtitle-preview")
def subtitle_preview(request: Request, job_id: str, key: str) -> dict[str, Any]:
    """A track's cues: times, forced flags, and each one's text or place on the picture (its image from
    .../image)."""
    t, path, number = _track(request, job_id, key)
    preview, seconds = _read(t, path, number)
    suffixes = list(preview.save_suffixes)
    saves = [] if number is None else save_paths(path, number, preview.language, suffixes)
    forced_saves = (
        save_paths(path, number, preview.language, suffixes, forced=True)
        if number is not None and preview.forced_save_size
        else []
    )

    def cue(c: subpreview.Cue) -> dict[str, Any]:
        row: dict[str, Any] = {
            "start_ms": round(c.start_ms),
            "end_ms": None if c.end_ms is None else round(c.end_ms),
            "forced": c.forced,
        }
        if c.box is not None:
            row["box"] = dict(zip(("x", "y", "width", "height"), c.box, strict=True))
        if c.text is not None:
            row["text"] = c.text
            row["style"] = c.style
        return row

    return {
        "key": key,
        "format": preview.format,
        "kind": preview.kind,
        "path": str(path),
        "number": number,
        "packets": preview.packets,
        "forced": sum(c.forced for c in preview.cues),
        "canvas": {"width": preview.canvas[0], "height": preview.canvas[1]},
        "bytes_read": preview.bytes_read,
        "file_bytes": path.stat().st_size,
        "seconds": round(seconds, 3),
        "save_bytes": preview.save_size,
        "save_paths": [str(p) for p in saves],
        "saved": bool(saves) and all(p.is_file() for p in saves),
        "forced_save_bytes": preview.forced_save_size,
        "forced_save_paths": [str(p) for p in forced_saves],
        "forced_saved": bool(forced_saves) and all(p.is_file() for p in forced_saves),
        "cues": [cue(c) for c in preview.cues],
    }


@router.get("/jobs/{job_id}/subtitle-preview/image")
def subtitle_image(request: Request, job_id: str, key: str, n: int) -> Response:
    """Image cue n as a PNG, cropped to what it shows, transparent around it."""
    t, path, number = _track(request, job_id, key)
    preview, _ = _read(t, path, number)
    if preview.image is None:
        raise HTTPException(422, "A text subtitle has no images")
    if not 0 <= n < len(preview.cues):
        raise HTTPException(404, f"No cue {n}")
    return Response(preview.image(n), media_type="image/png", headers={"Cache-Control": "private, max-age=600"})


@router.post("/jobs/{job_id}/subtitle-preview/save")
def save_track(
    request: Request,
    job_id: str,
    key: str = Body(..., embed=True),
    forced: bool = Body(False, embed=True),
    folder: str | None = Body(None, embed=True),
) -> dict[str, Any]:
    """An MKV track next to the source with gMKVExtract's names (.sup, .idx + .sub, .srt, .ass, .ssa); forced:
    an image track's forced captions alone ("..._forced.sup"); folder: an existing folder to write them in
    instead (a local disk to OCR from; pairing only finds them next to the source)."""
    into = None
    if folder:
        into = Path(folder)
        if not into.is_absolute() or not into.is_dir():
            raise HTTPException(422, f"{folder} isn't a folder")
    t, path, number = _track(request, job_id, key)
    if number is None:
        raise HTTPException(422, "This track is a file already")
    preview, _ = _read(t, path, number)
    if preview.save is None:
        raise HTTPException(422, "This track can't be saved")
    if forced and not preview.forced_save_size:
        raise HTTPException(422, "Only a track with both forced and other captions saves its forced ones alone")
    files = preview.save(forced)
    outs = save_paths(path, number, preview.language, list(files), forced=forced)
    if into is not None:
        outs = [into / p.name for p in outs]
    there = [p for p in outs if p.is_file()]
    if there:
        if len(there) == len(outs) and all(p.read_bytes() == files[p.suffix] for p in outs):
            return {"paths": [str(p) for p in outs], "bytes": sum(map(len, files.values())), "written": False}
        names = ", ".join(p.name for p in there)
        raise HTTPException(
            409,
            f"{names} {'is' if len(there) == 1 else 'are'} already there with other contents. "
            f"Move or delete {'it' if len(there) == 1 else 'them'} first.",
        )
    written: list[Path] = []
    for out in outs:
        partial = out.with_name(out.name + ".partial")
        try:
            partial.write_bytes(files[out.suffix])
            os.replace(partial, out)
        except OSError as ex:
            for p in [*written, *(o.with_name(o.name + ".partial") for o in outs)]:
                p.unlink(missing_ok=True)
            raise HTTPException(422, f"Couldn't write {out}: {ex.strerror or ex}") from None
        written.append(out)
    return {"paths": [str(p) for p in outs], "bytes": sum(map(len, files.values())), "written": True}
