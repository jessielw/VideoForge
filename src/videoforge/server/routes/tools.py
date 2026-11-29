"""Tools page: Batch extract (core/extract.py), gMKVExtract's job over many MKVs, run beside the queue
(server/extract_runner.py)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import os
from pathlib import Path
import re
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from videoforge.core import extract
from videoforge.server.routes.system import _under

router = APIRouter(prefix="/api/tools")

IDENTIFY_AT_ONCE = 4  # mkvmerge -J runs at once (each mostly waits on a share)
_NUMBERS = re.compile(r"(\d+)")


def _natural(p: Path) -> list[Any]:
    """E2 before E10, ignoring case, as the page lists names."""
    return [int(s) if s.isdigit() else s.lower() for s in _NUMBERS.split(p.name)]


def _allowed(request: Request, p: Path) -> bool:
    roots = request.app.state.settings.roots
    return p.is_absolute() and (not roots or any(_under(p, r) for r in roots))


def _item(item: extract.Item) -> dict[str, Any]:
    return asdict(item) | {"full_read": item.full_read}


@router.post("/extract/identify")
def identify(request: Request, paths: list[str] = Body(..., embed=True)) -> dict[str, Any]:  # noqa: B008
    """What each MKV holds; a folder stands for the Matroska files in it (not its subfolders)."""
    files: list[Path] = []
    left: list[dict[str, str]] = []
    for raw in paths:
        p = Path(raw)
        if not _allowed(request, p):
            left.append({"path": raw, "reason": "outside the folders the folder browser can open"})
        elif p.is_dir():
            try:
                found = [c for c in p.iterdir() if c.is_file() and c.suffix.lower() in extract.EXTENSIONS]
            except OSError as ex:
                left.append({"path": raw, "reason": ex.strerror or str(ex)})
                continue
            if not found:
                left.append({"path": raw, "reason": "no Matroska files in it"})
            files += sorted(found, key=_natural)
        elif not p.is_file():
            left.append({"path": raw, "reason": "not found"})
        elif p.suffix.lower() not in extract.EXTENSIONS:
            left.append({"path": raw, "reason": "not a Matroska file (mkvextract reads MKV, MKA, MKS, WebM)"})
        else:
            files.append(p)
    files = list({os.path.normcase(str(p)): p for p in files}.values())
    mkvmerge = request.app.state.config.tools.mkvmerge

    def one(p: Path) -> dict[str, Any]:
        try:
            source = extract.identify(p, mkvmerge)
        except extract.ExtractError as ex:
            return {"path": str(p), "items": [], "error": str(ex)}
        return {"path": str(p), "items": [_item(i) for i in source.items], "error": ""}

    with ThreadPoolExecutor(max_workers=IDENTIFY_AT_ONCE, thread_name_prefix="extract-identify") as pool:
        return {"files": list(pool.map(one, files)), "left": left}


@router.get("/extract")
def state(request: Request) -> dict[str, Any]:
    return request.app.state.extract.snapshot()


class FileChoice(BaseModel):
    path: str
    keys: list[str]


class RunRequest(BaseModel):
    files: list[FileChoice]
    folder: str | None = None  # None: next to each source
    chapters: Literal["xml", "ogm"] = "xml"
    overwrite: bool = False


@router.post("/extract/run")
def run(request: Request, body: RunRequest) -> dict[str, Any]:
    """Start a batch: each file's chosen items (keys from identify)."""
    folder = None
    if body.folder:
        folder = Path(body.folder)
        if not _allowed(request, folder) or not folder.is_dir():
            raise HTTPException(422, f"{body.folder} isn't a folder VideoForge can write to")
    files = [(Path(f.path), f.keys) for f in body.files if f.keys]
    if not files:
        raise HTTPException(422, "Nothing is chosen to extract")
    for p, _ in files:
        if not _allowed(request, p):
            raise HTTPException(403, f"{p} is outside the folders the folder browser can open")
    options = extract.Options(folder, extract.ChapterFormat(body.chapters), body.overwrite)
    try:
        request.app.state.extract.start(files, options, request.app.state.config.tools)
    except RuntimeError as ex:
        raise HTTPException(409, str(ex)) from None
    return request.app.state.extract.snapshot()


@router.post("/extract/cancel")
def cancel(request: Request) -> dict[str, Any]:
    request.app.state.extract.cancel()
    return request.app.state.extract.snapshot()
