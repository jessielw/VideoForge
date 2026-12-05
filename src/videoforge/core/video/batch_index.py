"""Tools › Batch index: a source's index for each chosen source filter, built ahead of any job.

The index goes where a job's index step looks for it (core/pipeline/build.py's index_steps): the top of the
source's work folder, `<source>_tmp/`, with the same file name. A job made later finds it and opens its video
in seconds: FFMS2's indexer (core/video/ffindex.py) keeps a valid index, L-SMASH and BestSource read theirs.

FFMS2 and L-SMASH build theirs as a .partial moved into place (ffindex.py, lwindex.py), so a cancel leaves none.
BestSource writes its own when it's done, through a two-line script that vspipe opens.
"""

from __future__ import annotations

import glob
from pathlib import Path
import sys

from videoforge.core.pipeline.build import index_key
from videoforge.core.pipeline.steps import Step
from videoforge.core.video.script import ffms2_index, index_exists, source_line
from videoforge.core.video.settings import SourceFilter
from videoforge.core.workdir import work_dir

# What Batch index lists: the sources a job takes (the New jobs page's)
EXTENSIONS = (".mkv", ".mp4", ".m4v", ".m2ts", ".mts", ".ts")

LABELS = {SourceFilter.FFMS2: "FFMS2", SourceFilter.BESTSOURCE: "BestSource", SourceFilter.LSMASH: "L-SMASH Works"}


def indexed(source: Path, source_filter: SourceFilter, work: Path | None = None) -> bool:
    return index_exists(source, source_filter, work or work_dir(source))


def index_files(source: Path, source_filter: SourceFilter, work: Path | None = None) -> list[Path]:
    """The source filter's index files for the source, as they are now."""
    work = work or work_dir(source)
    if source_filter is SourceFilter.BESTSOURCE:
        return [Path(p) for p in glob.glob(str(work / f"{glob.escape(source.name)}.*.bsindex"))]
    if source_filter is SourceFilter.LSMASH:
        files = [work / (source.name + ".lwi")]
    else:
        files = [ffms2_index(source, work)]
    return [p for p in files if p.is_file()]


def remove(source: Path, source_filter: SourceFilter, work: Path | None = None) -> None:
    """Delete the source filter's index (to build it again). Raises OSError."""
    work = work or work_dir(source)
    for p in index_files(source, source_filter, work):
        p.unlink()
    marker = work / f".{source_filter.value}.indexed"  # a job's index step's: it runs again
    marker.unlink(missing_ok=True)


def script_path(source: Path, source_filter: SourceFilter, work: Path | None = None) -> Path:
    """The script BestSource's index is built through (deleted once it's done)."""
    return (work or work_dir(source)) / f".batch-index.{source_filter.value}.vpy"


def script(source: Path, source_filter: SourceFilter, work: Path | None = None) -> str:
    lines = [
        "import vapoursynth as vs",
        "core = vs.core",
        source_line(source, source_filter, work or work_dir(source)),
        "src.set_output()",
    ]
    return "\n".join(lines) + "\n"


def step(source: Path, source_filter: SourceFilter, vspipe: str, work: Path | None = None) -> Step:
    """The step that builds the index. For BestSource, script(...) must be written to script_path(...) first."""
    work = work or work_dir(source)
    if source_filter is SourceFilter.FFMS2:
        argv: tuple[str, ...] = (
            sys.executable,
            "-m",
            "videoforge.core.video.ffindex",
            str(source),
            str(ffms2_index(source, work)),
        )
    elif source_filter is SourceFilter.LSMASH:
        argv = (sys.executable, "-m", "videoforge.core.video.lwindex", str(source), str(work / (source.name + ".lwi")))
    else:
        argv = (vspipe, "--info", str(script_path(source, source_filter, work)), "-")
    return Step(
        f"index.{source_filter.value}",
        f"Index with {LABELS[source_filter]}",
        argvs=(argv,),
        inputs=(source,),
        owns=(index_key(source, source_filter),),  # a preview or job building the same index waits for this one
    )
