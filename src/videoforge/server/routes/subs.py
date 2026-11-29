"""Subtitle preview: a PGS track's captions as images, read through the MKV's Cues (core/pgs.py), and its .sup
saved next to the source for an OCR tool.

The track is read once per request for its captions and kept (CACHE_TRACKS, keyed by the file's size and
time), so each caption's image is drawn from memory as the page asks for it.
"""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from videoforge.core import matroska, pgs
from videoforge.core.models import SubFormat, SubTrack, track_key
from videoforge.core.probe import TS
from videoforge.server.routes.jobs import _entry, queue_of

router = APIRouter(prefix="/api")

CACHE_TRACKS = 4
_cache: OrderedDict[tuple, tuple[pgs.PgsTrack, float]] = OrderedDict()
_cache_lock = threading.Lock()


def _track(request: Request, job_id: str, key: str) -> tuple[SubTrack, Path, int | None]:
    """The job's subtitle track by its key: the file to read and the Matroska track number (None: a .sup)."""
    e = _entry(queue_of(request), job_id)
    if e.probed is None:
        raise HTTPException(409, "The job's files haven't been read yet")
    subs = [*e.probed.source.subs, *e.probed.external_subs]
    t = next((s for s in subs if track_key(s) == key), None)
    if t is None:
        raise HTTPException(404, f"No subtitle track {key}")
    if t.format != SubFormat.PGS:
        raise HTTPException(422, "Only PGS subtitles can be previewed")
    if t.external_path is not None:
        if t.external_path.suffix.lower() != ".sup":
            raise HTTPException(422, "Only a .sup file or a track of an MKV source can be previewed")
        return t, t.external_path, None
    source = e.probed.source
    if source.path is None or source.container not in ("", "Matroska"):
        kind = "a transport stream" if source.container == TS else source.container or "this container"
        raise HTTPException(422, f"Preview reads subtitles from MKV sources only, not from {kind}")
    return t, source.path, t.number if t.number is not None else t.id + 1


def _read(path: Path, number: int | None) -> tuple[pgs.PgsTrack, float]:
    try:
        st = path.stat()
    except OSError as ex:
        raise HTTPException(404, f"Can't read {path}: {ex.strerror or ex}") from None
    key = (str(path), number, st.st_size, st.st_mtime_ns)
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    started = time.perf_counter()
    try:
        track = pgs.read_track(path, number)
    except matroska.NoCues:
        raise HTTPException(
            422,
            "This MKV has no index (Cues) for the track, so it can't be read without reading the whole file. "
            "Remuxing it with mkvmerge adds one.",
        ) from None
    except (matroska.MatroskaError, pgs.PgsError) as ex:
        raise HTTPException(422, f"Couldn't read the subtitles: {ex}") from None
    except OSError as ex:
        raise HTTPException(422, f"Couldn't read {path.name}: {ex.strerror or ex}") from None
    entry = (track, time.perf_counter() - started)
    with _cache_lock:
        _cache[key] = entry
        while len(_cache) > CACHE_TRACKS:
            _cache.popitem(last=False)
    return entry


def sup_path(source: Path, number: int, language: str) -> Path:
    """gMKVExtract's name, which pairing reads back as that source track ("_trackN_")."""
    return source.with_name(f"{source.stem}_track{number}_[{language or 'und'}].sup")


@router.get("/jobs/{job_id}/subtitle-preview")
def subtitle_preview(request: Request, job_id: str, key: str) -> dict[str, Any]:
    """A PGS track's captions: times, forced flags and places (each image from .../image)."""
    t, path, number = _track(request, job_id, key)
    track, seconds = _read(path, number)
    caps = track.captions
    video = (caps[0].video_width, caps[0].video_height) if caps else (0, 0)
    save = None if number is None else sup_path(path, number, track.language)
    return {
        "key": key,
        "path": str(path),
        "number": number,
        "display_sets": len(track.sets),
        "forced": sum(c.forced for c in caps),
        "video": {"width": video[0], "height": video[1]},
        "bytes_read": track.bytes_read,
        "file_bytes": path.stat().st_size,
        "seconds": round(seconds, 3),
        "sup_bytes": track.sup_size,
        "save_path": str(save) if save else None,
        "saved": bool(save and save.is_file()),
        "captions": [
            {
                "start_ms": round(c.start_ms),
                "end_ms": None if c.end_ms is None else round(c.end_ms),
                "forced": c.forced,
                "box": dict(zip(("x", "y", "width", "height"), c.box, strict=True)),
            }
            for c in caps
        ],
    }


@router.get("/jobs/{job_id}/subtitle-preview/image")
def subtitle_image(request: Request, job_id: str, key: str, n: int) -> Response:
    """Caption n of the track as a PNG, cropped to its objects, transparent around the text."""
    _, path, number = _track(request, job_id, key)
    track, _ = _read(path, number)
    if not 0 <= n < len(track.captions):
        raise HTTPException(404, f"No caption {n}")
    return Response(
        pgs.png(track.captions[n]), media_type="image/png", headers={"Cache-Control": "private, max-age=600"}
    )


@router.post("/jobs/{job_id}/subtitle-preview/save")
def save_sup(request: Request, job_id: str, key: str = Body(..., embed=True)) -> dict[str, Any]:
    """The track as a .sup next to the source (gMKVExtract's name), for an OCR tool."""
    _, path, number = _track(request, job_id, key)
    if number is None:
        raise HTTPException(422, "This track is a .sup file already")
    track, _ = _read(path, number)
    out = sup_path(path, number, track.language)
    data = track.sup()
    if out.is_file():
        if out.read_bytes() == data:
            return {"path": str(out), "bytes": len(data), "written": False}
        raise HTTPException(409, f"{out.name} is already there with other contents. Move or delete it first.")
    partial = out.with_name(out.name + ".partial")
    try:
        partial.write_bytes(data)
        os.replace(partial, out)
    except OSError as ex:
        partial.unlink(missing_ok=True)
        raise HTTPException(422, f"Couldn't write {out}: {ex.strerror or ex}") from None
    return {"path": str(out), "bytes": len(data), "written": True}
