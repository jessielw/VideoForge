"""L-SMASH Works' index (.lwi) of a file, built in a process of its own:

    python -m videoforge.core.video.lwindex <media> <cachefile>

For tools that read a job's work folder (the built-in FrameForge plugin writes these). An .lwi loads in
the same L-SMASH Works release on any OS: it checks the file's size and its own format version, not the
path, so one built here saves a Windows FrameForge from indexing over the network. A process of its own
because opening L-SMASH Works sources from two threads of one process at once can crash it, and the
preview may be using it.

A valid index already there is kept. A new one is written next to the cachefile and moved into place
when complete, so a canceled run leaves none.
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import sys

_FILE_SIZE = re.compile(rb"<FileSize=(\d+)>")


def size_matches(index: Path, media: Path) -> bool:
    """The index is of a file this size (what L-SMASH Works itself checks before trusting one)."""
    try:
        with index.open("rb") as f:
            head = f.read(4096)
        found = _FILE_SIZE.search(head)
        return found is not None and int(found[1]) == media.stat().st_size
    except OSError:
        return False


def make_index(media: Path, cachefile: Path, out=sys.stdout) -> None:
    if cachefile.is_file() and size_matches(cachefile, media):
        out.write("lsmas index: already there\n")
        return
    import vapoursynth as vs

    partial = cachefile.with_name(cachefile.name + ".partial")
    partial.unlink(missing_ok=True)
    clip = vs.core.lsmas.LWLibavSource(str(media), cachefile=str(partial))  # pyright: ignore[reportAttributeAccessIssue]
    frames = clip.num_frames
    del clip
    os.replace(partial, cachefile)
    out.write(f"lsmas index: {frames} frames\n")


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit("usage: python -m videoforge.core.video.lwindex <media> <cachefile>")
    try:
        make_index(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as e:  # the message is the caller's error
        print(e, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
