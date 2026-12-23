"""A node's own copies of the files it can't see: `<cache>/<source>/`, one folder per source, shared by its jobs.

  in/<hash>/<name>     a downloaded input, under its own name (track names and output names come from it). The
                       job's work folder sits beside the source in here, so a later run resumes in it
  out/<job>/           what the job muxes, until it's uploaded
  used                 touched by each run; "done" in it once the last one finished its output

trim() keeps the whole under its limit: finished sources go first, the longest unused before the others.
"""

from __future__ import annotations

from collections.abc import Collection
import logging
import os
from pathlib import Path
import re
import shutil

logger = logging.getLogger(__name__)
_SAFE = re.compile(r'[^<>:"/\\|?*\x00-\x1f]+')
USED = "used"


def safe_name(name: str) -> str:
    """name when it's one plain file or folder name; ValueError otherwise."""
    if not isinstance(name, str) or not _SAFE.fullmatch(name) or name in (".", "..") or name != name.strip():
        raise ValueError(f"Not a file name: {name!r}")
    return name


def folder_size(folder: Path) -> int:
    size = 0
    for here, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not (p := Path(here, d)).is_symlink() and not p.is_junction()]
        for name in files:
            try:
                size += Path(here, name).lstat().st_size
            except OSError:
                continue
    return size


class Cache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def source(self, key: str) -> Path:
        return self.root / safe_name(key)

    def input(self, key: str, digest: str, name: str) -> Path:
        return self.source(key) / "in" / safe_name(digest) / safe_name(name)

    def output(self, key: str, job: str) -> Path:
        return self.source(key) / "out" / safe_name(job)

    def touch(self, key: str, *, done: bool = False) -> None:
        folder = self.source(key)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / USED).write_text("done" if done else "", encoding="utf-8")

    def drop(self, key: str) -> None:
        shutil.rmtree(self.source(key), ignore_errors=True)

    def trim(self, limit: int, keep: Collection[str] = ()) -> int:
        """Delete sources until the cache is within limit bytes; the bytes freed. Never one in keep (running)."""
        if not self.root.is_dir():
            return 0
        found = []
        for folder in self.root.iterdir():
            marker = folder / USED
            if not marker.is_file():  # not one of ours
                continue
            done = marker.read_text(encoding="utf-8") == "done"
            found.append((not done, marker.stat().st_mtime, folder, folder_size(folder)))
        total, freed = sum(f[3] for f in found), 0
        for _, _, folder, size in sorted(found, key=lambda f: f[:2]):
            if total - freed <= limit:
                break
            if folder.name in keep:
                continue
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                freed += size
                logger.info("Cache: %s deleted (%.1f GB)", folder.name, size / 1024**3)
        return freed
