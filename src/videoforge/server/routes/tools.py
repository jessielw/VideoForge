"""Tools page: Batch extract (core/extract.py), gMKVExtract's job over many MKVs, run beside the queue
(server/extract_runner.py); Header edit (core/mkvheader.py), mkvpropedit over many MKVs; Batch index
(core/video/batch_index.py), sources indexed ahead of their jobs (server/index_runner.py)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import os
from pathlib import Path
import re
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from videoforge.core import extract, matroska, mkvheader
from videoforge.core.execute import process
from videoforge.core.video import batch_index
from videoforge.core.video.settings import SourceFilter
from videoforge.core.workdir import SUFFIX, work_dir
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


def _matroska_files(request: Request, paths: list[str]) -> tuple[list[Path], list[dict[str, str]]]:
    """The Matroska files the paths name, a folder standing for the ones in it (not its subfolders), each
    once; and the paths left out, each with why."""
    files: list[Path] = []
    left: list[dict[str, str]] = []
    for raw in paths:
        p = Path(raw)
        if not _allowed(request, p):
            left.append({"path": raw, "reason": "outside the folders the folder browser can open"})
        elif p.is_dir():
            try:
                found = [c for c in p.iterdir() if c.is_file() and c.suffix.lower() in matroska.EXTENSIONS]
            except OSError as ex:
                left.append({"path": raw, "reason": ex.strerror or str(ex)})
                continue
            if not found:
                left.append({"path": raw, "reason": "no Matroska files in it"})
            files += sorted(found, key=_natural)
        elif not p.is_file():
            left.append({"path": raw, "reason": "not found"})
        elif p.suffix.lower() not in matroska.EXTENSIONS:
            left.append({"path": raw, "reason": "not a Matroska file (MKV, MKA, MKS, WebM)"})
        else:
            files.append(p)
    return list({os.path.normcase(str(p)): p for p in files}.values()), left


@router.post("/extract/identify")
def identify(request: Request, paths: list[str] = Body(..., embed=True)) -> dict[str, Any]:  # noqa: B008
    """What each MKV holds."""
    files, left = _matroska_files(request, paths)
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


# --- Header edit ---


def _header(h: mkvheader.Header) -> dict[str, Any]:
    return {"path": str(h.path), "title": h.title, "tracks": [asdict(t) for t in h.tracks], "error": ""}


@router.post("/header/read")
def read_headers(request: Request, paths: list[str] = Body(..., embed=True)) -> dict[str, Any]:  # noqa: B008
    """Each MKV's title and tracks."""
    files, left = _matroska_files(request, paths)
    mkvmerge = request.app.state.config.tools.mkvmerge

    def one(p: Path) -> dict[str, Any]:
        try:
            return _header(mkvheader.read(p, mkvmerge))
        except mkvheader.HeaderError as ex:
            return {"path": str(p), "title": "", "tracks": [], "error": str(ex)}

    with ThreadPoolExecutor(max_workers=IDENTIFY_AT_ONCE, thread_name_prefix="header-read") as pool:
        return {"files": list(pool.map(one, files)), "left": left}


class TrackChange(BaseModel):
    number: int
    kind: str
    name: str | None = None
    language: str | None = None
    flags: dict[str, bool] = {}


class HeaderChange(BaseModel):
    path: str
    title: str | None = None
    tracks: list[TrackChange] = []


def _reading(request: Request, path: Path) -> str:
    """The name of a job that is reading the file now (its index, scan, test encode or run), else ""."""
    target = os.path.normcase(os.path.abspath(path))
    for e in request.app.state.queue.entries():
        source = e.spec.inputs.source
        if source is not None and os.path.normcase(os.path.abspath(source)) == target:
            if e.running or e.indexing or e.scanning or e.sampling or e.cropping or e.probing:
                return e.spec.name or source.name
    return ""


@router.post("/header/write")
def write_header(request: Request, body: HeaderChange) -> dict[str, Any]:
    """One file's changes, written in place by mkvpropedit; the file's header as it is afterwards."""
    path = Path(body.path)
    if not _allowed(request, path):
        raise HTTPException(403, f"{path} is outside the folders the folder browser can open")
    job = _reading(request, path)
    if job:
        raise HTTPException(409, f"{job} is reading this file now. Edit it once that's done.")
    edit = mkvheader.FileEdit(
        title=body.title,
        tracks=[mkvheader.TrackEdit(t.number, t.kind, t.name, t.language, t.flags) for t in body.tracks],
    )
    try:
        header = mkvheader.write(path, edit, request.app.state.config.tools, log=lambda _: None)
    except mkvheader.HeaderError as ex:
        raise HTTPException(422, str(ex)) from None
    except (process.ToolError, OSError) as ex:
        raise HTTPException(422, f"mkvpropedit couldn't write {path.name}: {ex}") from None
    return _header(header)


# --- Batch index ---


def _video_files(request: Request, paths: list[str]) -> tuple[list[Path], list[dict[str, str]]]:
    """The sources the paths name, a folder standing for the ones in it and its subfolders (a movie per folder),
    work folders (`<source>_tmp`) left out, each once; and the paths left out, each with why."""
    files: list[Path] = []
    left: list[dict[str, str]] = []

    def source(p: Path) -> bool:
        return p.suffix.lower() in batch_index.EXTENSIONS

    for raw in paths:
        p = Path(raw)
        if not _allowed(request, p):
            left.append({"path": raw, "reason": "outside the folders the folder browser can open"})
        elif p.is_dir():
            found: list[Path] = []
            for here, dirs, names in os.walk(p):
                dirs[:] = [d for d in dirs if not d.endswith(SUFFIX) and not d.startswith(".")]
                found += [Path(here, n) for n in names if source(Path(n))]
            if not found:
                left.append({"path": raw, "reason": "no video files in it"})
            files += sorted(found, key=lambda f: [_natural(Path(part)) for part in f.relative_to(p).parts])
        elif not p.is_file():
            left.append({"path": raw, "reason": "not found"})
        elif not source(p):
            left.append({"path": raw, "reason": "not a video source (" + ", ".join(batch_index.EXTENSIONS) + ")"})
        else:
            files.append(p)
    return list({os.path.normcase(str(p)): p for p in files}.values()), left


def _index_view(p: Path, root: Path | None) -> dict[str, Any]:
    work = work_dir(p, root)
    return {"path": str(p), "indexed": [f.value for f in SourceFilter if batch_index.indexed(p, f, work)]}


@router.post("/index/list")
def index_list(request: Request, paths: list[str] = Body(..., embed=True)) -> dict[str, Any]:  # noqa: B008
    """The sources the paths name, each with the source filters it has an index for already."""
    files, left = _video_files(request, paths)
    root = request.app.state.queue.work_root
    return {"files": [_index_view(p, root) for p in files], "left": left}


@router.get("/index")
def index_state(request: Request) -> dict[str, Any]:
    return request.app.state.batch_index.snapshot()


class IndexRunRequest(BaseModel):
    paths: list[str]
    filters: list[SourceFilter]
    replace: bool = False


@router.post("/index/run")
def index_run(request: Request, body: IndexRunRequest) -> dict[str, Any]:
    """Start a batch: each source's index for each filter, in the order given."""
    if not body.paths:
        raise HTTPException(422, "No files to index")
    if not body.filters:
        raise HTTPException(422, "Choose at least one source filter")
    files = [Path(p) for p in body.paths]
    for p in files:
        if not _allowed(request, p):
            raise HTTPException(403, f"{p} is outside the folders the folder browser can open")
    try:
        request.app.state.batch_index.start(files, body.filters, body.replace, request.app.state.config.tools)
    except RuntimeError as ex:
        raise HTTPException(409, str(ex)) from None
    return request.app.state.batch_index.snapshot()


@router.post("/index/drop")
def index_drop(request: Request, path: str = Body(..., embed=True)) -> dict[str, Any]:
    """Take a file that is still waiting out of the running batch (409 once it has started)."""
    if not request.app.state.batch_index.drop(Path(path)):
        raise HTTPException(409, "That file isn't waiting in the batch")
    return request.app.state.batch_index.snapshot()


@router.post("/index/cancel")
def index_cancel(request: Request) -> dict[str, Any]:
    request.app.state.batch_index.cancel()
    return request.app.state.batch_index.snapshot()
