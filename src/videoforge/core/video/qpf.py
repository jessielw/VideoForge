"""Chapters and the encoder's qpfile, through the user's AutoQPF library (0.3+).

AutoQPF reads the source's chapters (MediaInfo's), or generates them every N% of the runtime when there are none,
only tagged ones (names that are timestamps) or a TS's program menu without chapters, and gives their frames at the
clip's rate. The qpfile has one "<frame> K" line per chapter start, so the encoder puts a keyframe there and the
chapters land on clean cuts; the chapters go out as OGM text, muxed as the release's. With the user's chapter file
(OGM text or Matroska XML), the qpfile alone is made, from it (qpf_from_chapters): the mux takes the user's file.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path


@dataclass(frozen=True, slots=True)
class QpfFiles:
    qpfile: Path
    chapters: Path  # OGM text, muxed as the release's chapters


def qpf_paths(work_dir: Path) -> QpfFiles:
    # the 0.2 names (AutoQPF's <qpf stem>_chapters.txt), which job records and plans already carry
    return QpfFiles(work_dir / "chapters.qpf", work_dir / "chapters_chapters.txt")


def make_qpf(source: Path, work_dir: Path, fps: Fraction, chunk_percent: float = 5.0) -> QpfFiles | None:
    """Write the qpfile and chapter file at the clip's exact rate; None when the source has neither chapters nor a
    runtime to generate them from."""
    from auto_qpf import ChapterType, NoChapterDataError, build_qpf

    try:
        result = build_qpf(source, fps, chunk_percent=chunk_percent, keep=(ChapterType.NAMED, ChapterType.NUMBERED))
    except NoChapterDataError:
        return None
    files = qpf_paths(work_dir)
    files.chapters.write_text(result.ogm_text(), encoding="utf-8")
    files.qpfile.write_text(result.qpf_text(), encoding="utf-8")
    return files


def qpf_from_chapters(chapters: Path, work_dir: Path, fps: Fraction) -> int:
    """Write the qpfile from the user's chapter file (Matroska XML by its .xml suffix, OGM text otherwise). The
    number of chapters; 0 when none could be read (no qpfile is written)."""
    from auto_qpf import ImproperChapterError, frame_numbers, qpf_text, read_chapter_file

    try:
        found = read_chapter_file(chapters)
    except ImproperChapterError:
        return 0
    if not found:
        return 0
    qpf_paths(work_dir).qpfile.write_text(qpf_text(frame_numbers(found, fps)), encoding="utf-8")
    return len(found)
