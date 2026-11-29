"""Built-in plugin: L-SMASH Works indexes for FrameForge.

FrameForge (source vs encode comparison screenshots) reads a finished job's work folder: the record
tells it the field filter to replay, and an index there saves it from indexing the source and the
encode itself (a minute or two per episode over a network share). VideoForge's own indexes are FFMS2's,
which only load in the exact FFMS2 and FFmpeg build that wrote them, so after a job is done this adds
L-SMASH Works ones (they load on any OS with the same L-SMASH Works release):

    <source>_tmp/<source file name>.lwi           the source
    <source>_tmp/<label>/<output file name>.lwi   the encode

Each is built by `python -m videoforge.core.video.lwindex` in a process of its own. Off until it is
switched on: Settings → Plugins → Configure FrameForge indexes, or in videoforge.toml:

    [plugins.frameforge]
    index = "first"  # "off" (the default); "first": only the lowest episode of each season in the
                     # source's folder (E01, or the first one a pack has), and every movie; "all"
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

from videoforge.plugins import JobFinished, JobStatus, Plugin, PluginContext
from videoforge.plugins.builtin import MANIFESTS

MODES = MANIFESTS["frameforge"].settings[0].choices
EPISODE = re.compile(r"(?i)(?<![a-z0-9])S(\d{1,3})E(\d{1,4})")
VIDEO_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".m2ts", ".mts", ".ts", ".avi", ".mov", ".webm", ".mpg", ".mpeg", ".vob"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def mode(settings: dict[str, Any] | Any) -> str:
    value = str(settings.get("index", "off")).strip().lower()
    return value if value in MODES else "off"


def season_episode(text: str | None) -> tuple[int, int] | None:
    found = EPISODE.search(text or "")
    return (int(found[1]), int(found[2])) if found else None


def first_of_season(source: Path, episode: str | None) -> bool:
    """No other video in the source's folder is an earlier episode of the same season.

    Specials (E00) don't count as earlier. A source without SxxEyy (a movie) is always first.
    """
    mine = season_episode(episode) or season_episode(source.name)
    if mine is None:
        return True
    season, number = mine
    try:
        names = [p.name for p in source.parent.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS]
    except OSError:
        return True
    for name in names:
        other = season_episode(name)
        if other is not None and other[0] == season and 1 <= other[1] < number:
            return False
    return True


def index_targets(record: dict[str, Any], record_path: Path) -> list[tuple[str, Path, Path]]:
    """(what, media, index) for the source and the encode, at the paths FrameForge looks in."""
    source = Path(record["source"]["path"])
    output = Path(record["output"]["path"])
    job_dir = Path(record.get("job_dir") or record_path.parent)
    work_dir = Path(record.get("work_dir") or job_dir.parent)
    return [
        ("source", source, work_dir / f"{source.name}.lwi"),
        ("encode", output, job_dir / f"{output.name}.lwi"),
    ]


def build_index(media: Path, index: Path) -> tuple[bool, str]:
    """(ok, what the helper said: "N frames" / "already there", or the error)."""
    result = subprocess.run(
        [sys.executable, "-m", "videoforge.core.video.lwindex", str(media), str(index)],
        capture_output=True,
        text=True,
        errors="replace",
        creationflags=_NO_WINDOW,
        check=False,
    )
    if result.returncode == 0:  # its own line; VapourSynth's warnings (a plugin loaded twice) go to stderr
        said = [line for line in result.stdout.splitlines() if line.startswith("lsmas index: ")]
        return True, said[-1].removeprefix("lsmas index: ") if said else ""
    # L-SMASH Works' "Creating lwi index file N%" progress and VapourSynth's warnings aren't the error
    lines = [
        line
        for line in (result.stdout + "\n" + result.stderr).splitlines()
        if line.strip() and not line.startswith("Creating lwi index file") and "already loaded" not in line
    ]
    return False, lines[-1] if lines else ""


def finished(event: JobFinished, ctx: PluginContext) -> None:
    chosen = mode(ctx.settings)
    if chosen == "off" or event.status is not JobStatus.DONE or event.record is None:
        return
    job = event.spec.id
    record = json.loads(event.record.read_text(encoding="utf-8"))
    targets = index_targets(record, event.record)
    source = targets[0][1]
    if chosen == "first" and not first_of_season(source, record.get("job", {}).get("episode")):
        ctx.job_log(job, "FrameForge indexes: skipped (not the first episode of its season in the source folder)")
        return
    for what, media, index in targets:
        if not index.parent.is_dir():
            ctx.job_log(job, f"FrameForge {what} index: skipped, {index.parent} is gone (work folders deleted?)")
            continue
        if not media.is_file():
            ctx.job_log(job, f"FrameForge {what} index: skipped, {media} isn't there")
            continue
        started = time.monotonic()
        ok, last = build_index(media, index)
        took = time.monotonic() - started
        if ok:
            ctx.job_log(job, f"FrameForge {what} index: {index.name} ({last or 'done'}, {took:.1f} s)")
        else:
            ctx.job_log(job, f"FrameForge {what} index failed: {last or 'no output'}")
            ctx.log.warning("FrameForge %s index of %s failed: %s", what, media, last)


_manifest = MANIFESTS["frameforge"]
plugin = Plugin(
    name=_manifest.name,
    version=_manifest.version,
    description=_manifest.description,
    on_job_finished=finished,
)
