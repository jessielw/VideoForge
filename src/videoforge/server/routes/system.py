"""Folder browser, rule sets, app settings, health, and the event WebSocket."""

from __future__ import annotations

import asyncio
from datetime import datetime
import os
from pathlib import Path
import re
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Body, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict

from videoforge import applog, version
from videoforge.core import naming
from videoforge.core.execute.mux import MUXERS
from videoforge.core.plan_io import to_json
from videoforge.core.template import Template
from videoforge.core.video.filters import PRESETS
from videoforge.server import output_folders, recent_dirs, reveal
from videoforge.server.events import EventHub

router = APIRouter(prefix="/api")


@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    """`local`: the browser is on this computer, so Show in folder can open its file manager."""
    return {"ok": True, "version": version(), "local": reveal.local(request)}


@router.get("/clock")
def clock() -> dict[str, Any]:
    """This computer's time and time zone: Start when idle's hours follow it, which can differ from the
    browser's (a Docker container without TZ runs on UTC)."""
    now = datetime.now().astimezone()
    offset = now.utcoffset()
    return {
        "now": now.timestamp(),
        "utc_offset": round(offset.total_seconds() / 60) if offset else 0,  # minutes east of UTC
        "zone": now.tzname() or "",
    }


APP_LOG_LINES = 2000
APP_LOG_MAX = 20000


@router.get("/app-log")
def app_log(request: Request, tail: int = APP_LOG_LINES) -> dict[str, Any]:
    """This session's app log: its last lines, its file and the folder the sessions' files are kept in."""
    path = applog.current()
    folder = path.parent if path else request.app.state.settings.data_dir / "logs"
    return {
        "path": str(path) if path else None,
        "folder": str(folder),
        "lines": applog.tail(max(1, min(tail, APP_LOG_MAX))),
    }


# --- folder browser -------------------------------------------------------------------


@router.get("/fs/roots")
def roots(request: Request) -> list[str]:
    return [str(p) for p in request.app.state.settings.roots]


_WINDOWS_PROGRAMS = {".exe", ".bat", ".cmd", ".com"}


def _is_program(entry: os.DirEntry[str]) -> bool:
    """A file a tool path can point at: on Windows by its extension; elsewhere one that can run, or has no
    extension (a program whose execute bit got lost, e.g. copied over SMB: the tool check then says so)."""
    suffix = Path(entry.name).suffix.lower()
    if os.name == "nt":
        return suffix in _WINDOWS_PROGRAMS
    return not suffix or os.access(entry.path, os.X_OK)


@router.get("/fs/list")
def list_dir(request: Request, path: str, extensions: str = "", programs: bool = False) -> dict[str, Any]:
    """A folder's subfolders and files (files filtered by comma-separated extensions, or to programs)."""
    folder = Path(path)
    allowed = request.app.state.settings.roots
    if allowed and not any(_under(folder, r) for r in allowed):
        raise HTTPException(403, "Outside the folders the folder browser can open (Settings › Files & folders)")
    if not folder.is_dir():
        raise HTTPException(404, f"No folder {path}")
    wanted = {e.strip().lower() for e in extensions.split(",") if e.strip()}
    dirs, files = [], []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    if entry.is_dir():
                        dirs.append({"name": entry.name, "path": entry.path, "mtime": entry.stat().st_mtime})
                    elif _is_program(entry) if programs else not wanted or Path(entry.name).suffix.lower() in wanted:
                        st = entry.stat()
                        files.append({"name": entry.name, "path": entry.path, "size": st.st_size, "mtime": st.st_mtime})
                except OSError:
                    continue
    except OSError as ex:
        raise HTTPException(403, str(ex)) from None
    key = lambda d: d["name"].lower()
    parent = str(folder.parent) if folder.parent != folder else None
    return {"path": str(folder), "parent": parent, "dirs": sorted(dirs, key=key), "files": sorted(files, key=key)}


@router.post("/fs/kinds")
def path_kinds(request: Request, paths: list[str] = Body(..., embed=True)) -> list[dict[str, str]]:  # noqa: B008
    """What each dropped or pasted path is: file, folder, missing, or outside the browsable folders."""
    allowed = request.app.state.settings.roots
    out = []
    for raw in paths:
        p = Path(raw)
        if not p.is_absolute():
            kind = "missing"
        elif allowed and not any(_under(p, r) for r in allowed):
            kind = "outside"
        else:
            kind = "folder" if p.is_dir() else "file" if p.is_file() else "missing"
        out.append({"path": str(p) if p.is_absolute() else raw, "kind": kind})
    return out


def _browsable(request: Request, path: str) -> Path:
    """An absolute path inside the browsable folders (403 outside them)."""
    p = Path(path)
    allowed = request.app.state.settings.roots
    if not p.is_absolute() or (allowed and not any(_under(p, r) for r in allowed)):
        raise HTTPException(403, "Outside the folders the folder browser can open (Settings › Files & folders)")
    return p


@router.post("/fs/mkdir")
def make_dir(request: Request, path: str = Body(...), name: str = Body(...)) -> dict[str, str]:
    """A new folder `name` in the folder `path`."""
    clean = name.strip()
    if not clean or clean in (".", "..") or re.search(r'[<>:"/\\|?*\x00-\x1f]', clean):
        raise HTTPException(422, f"Not a folder name: {name}")
    folder = _browsable(request, path) / clean
    try:
        folder.mkdir()
    except FileExistsError:
        raise HTTPException(409, f"{clean} already exists") from None
    except OSError as ex:
        raise HTTPException(403, str(ex)) from None
    return {"path": str(folder)}


@router.post("/fs/rmdir")
def remove_dir(request: Request, path: str = Body(..., embed=True)) -> dict[str, str]:
    """Delete an empty folder (the picker's undo for a "New folder" made by mistake). Never one with anything
    in it, a browsable root or a drive: other file work belongs in a file manager."""
    folder = _browsable(request, path)
    roots = request.app.state.settings.roots
    if folder.parent == folder or any(_under(r, folder) for r in roots):
        raise HTTPException(403, f"{folder} can't be deleted")
    if folder.is_symlink() or folder.is_junction():
        raise HTTPException(422, f"{folder.name} is a link to a folder, not one")
    if not folder.is_dir():
        raise HTTPException(404, f"No folder {path}")
    try:
        folder.rmdir()
    except OSError as ex:
        if any(folder.iterdir()):
            raise HTTPException(
                409,
                f"{folder.name} has files in it, so VideoForge won't delete it. To delete it, use your file manager.",
            ) from None
        raise HTTPException(403, str(ex)) from None
    return {"path": str(folder)}


def _under(path: Path, root: Path) -> bool:
    # No resolve(): a mapped network drive would turn into its UNC path.
    p, r = (os.path.normcase(os.path.abspath(x)) for x in (path, root))
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


@router.post("/shutdown")
def shutdown(request: Request, tasks: BackgroundTasks) -> dict[str, Any]:
    """Stop VideoForge (a running job is cancelled). How depends on how it runs: `serve` and the tray
    each set `app.state.shutdown`. It runs once this reply has gone out."""
    stop = getattr(request.app.state, "shutdown", None)
    if stop is None:
        raise HTTPException(404, "This server can't be stopped from the page")
    tasks.add_task(stop)
    return {"ok": True}


# --- rule sets and settings -----------------------------------------------------------


@router.get("/rule-sets")
def rule_sets(request: Request) -> list[dict[str, Any]]:
    out = []
    policies = request.app.state.saved.naming
    for pid in request.app.state.rule_set_ids:
        p = request.app.state.queue.rule_sets(pid)
        video, encoder = p.video_defaults()
        out.append(
            {
                "id": pid,
                "name": p.name,
                "container": p.container,
                "external_subtitles": p.external_subtitles,
                "containers": [
                    {"id": c, "label": MUXERS[c].label, "extension": MUXERS[c].extension, "tool": MUXERS[c].tool}
                    for c in dict.fromkeys((p.container, *p.containers))
                ],
                "track_properties": [to_json(t) for t in p.track_properties],
                "track_editor": p.track_editor,
                "picks_tracks": p.picks_tracks,
                "defaults": {
                    "video": to_json(video),
                    "encoder": to_json(encoder),
                    "template": to_json(Template.defaults(p)),
                },
                "default": pid == request.app.state.default_rule_set,
                # Settings' word on the name template's switches for its jobs (naming.NamePolicy)
                "naming": to_json(policies.get(pid, naming.NamePolicy())),
            }
        )
    return out


@router.get("/name-tokens")
def name_tokens() -> dict[str, Any]:
    """The output name template's tokens and filters (core.naming), and the template used when none is typed."""
    return {
        "default_template": naming.DEFAULT_TEMPLATE,
        "tokens": [{"name": t.name, "description": t.description} for t in naming.TOKENS],
        "filters": list(naming.FILTERS),
    }


@router.get("/filter-presets")
def filter_presets() -> list[dict[str, Any]]:
    """The built-in filter presets (core.video.filters), in their categories' chain order."""
    return [to_json(p) for p in sorted(PRESETS, key=lambda p: p.category.rank)]


class ExtractOptions(BaseModel):
    """Batch extract's output options, as last left."""

    model_config = ConfigDict(extra="forbid", strict=True)
    where: Literal["source", "folder"]
    folder: str
    chapters: Literal["xml", "ogm"]
    overwrite: bool


@router.get("/settings")
def get_settings(request: Request) -> dict[str, Any]:
    store = request.app.state.store
    folders = output_folders.clean(store.get_setting(output_folders.KEY, []))
    default = store.get_setting(output_folders.DEFAULT_KEY, "")
    return {
        "output_dir": store.get_setting("output_dir", ""),
        "last_dir": store.get_setting("last_dir", ""),
        # The last folder of each kind of Browse (New jobs' "sources", "output"...); last_dir is the one they share.
        "last_dirs": store.get_setting("last_dirs", {}),
        "output_folders": folders,
        # The folders a Browse picked from lately, newest first (the file browser's Recent menu).
        "recent_dirs": recent_dirs.clean(store.get_setting(recent_dirs.KEY, [])),
        # The default only counts while it is still a pinned folder.
        "output_default": default if any(f["pinned"] and f["path"] == default for f in folders) else "",
        # Null until chosen in this profile.
        "output_beside_source": store.get_setting("output_beside_source"),
        "extract_options": store.get_setting("extract_options"),
    }


@router.put("/settings")
def put_settings(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    store = request.app.state.store
    for key in ("output_dir", "last_dir"):
        if key in body:
            store.set_setting(key, body[key])
    if "last_dirs" in body:
        dirs = body["last_dirs"]
        if not isinstance(dirs, dict) or not all(isinstance(v, str) for v in dirs.values()):
            raise HTTPException(422, "last_dirs: expected folder paths by kind")
        store.set_setting("last_dirs", store.get_setting("last_dirs", {}) | dirs)
    if "recent_dir" in body:  # one folder used now: to the front of recent_dirs
        if not isinstance(body["recent_dir"], str) or not body["recent_dir"].strip():
            raise HTTPException(422, "recent_dir: expected a folder path")
        saved = recent_dirs.clean(store.get_setting(recent_dirs.KEY, []))
        store.set_setting(recent_dirs.KEY, recent_dirs.remember(saved, body["recent_dir"]))
    if recent_dirs.KEY in body:
        try:
            store.set_setting(recent_dirs.KEY, recent_dirs.clean(body[recent_dirs.KEY]))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if output_folders.KEY in body:
        try:
            store.set_setting(output_folders.KEY, output_folders.clean(body[output_folders.KEY]))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if output_folders.DEFAULT_KEY in body:
        if not isinstance(body[output_folders.DEFAULT_KEY], str):
            raise HTTPException(422, "output_default: expected a folder path or empty")
        store.set_setting(output_folders.DEFAULT_KEY, body[output_folders.DEFAULT_KEY])
    if "output_beside_source" in body:
        if not isinstance(body["output_beside_source"], bool):
            raise HTTPException(422, "output_beside_source: true or false")
        store.set_setting("output_beside_source", body["output_beside_source"])
    if "extract_options" in body:
        try:
            options = ExtractOptions.model_validate(body["extract_options"])
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        store.set_setting("extract_options", options.model_dump())
    return get_settings(request)


# --- events -------------------------------------------------------------------------


@router.websocket("/events")
async def events(ws: WebSocket) -> None:
    hub: EventHub = ws.app.state.events
    await ws.accept()
    q = hub.subscribe()

    async def send() -> None:
        await ws.send_json({"type": "hello", **ws.app.state.queue.queue_state()})
        while True:
            await ws.send_json(await q.get())

    # Also read, or a closed connection (the page gone, or the server shutting down) would only be noticed
    # at the next event, and the server's shutdown would wait for this handler until its timeout.
    sender = asyncio.create_task(send())
    try:
        while (await ws.receive())["type"] != "websocket.disconnect":
            pass
    except (WebSocketDisconnect, asyncio.CancelledError, RuntimeError):
        pass
    finally:
        sender.cancel()
        hub.unsubscribe(q)
