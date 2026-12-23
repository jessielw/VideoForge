"""A subtitle track burned into the video (StaxRip's hardcoded subtitle: Project.AddHardcodedSubtitleFilter).

The track editor marks one subtitle track to burn in (TrackOverride.burn; a template's subtitle rule can too): the
plan leaves it out of the mux (plan.burn) and the script draws it with the bundled SubText plugin, text formats
(SRT, ASS) with sub.TextFile, image ones (PGS, VobSub) with sub.ImageFile. A source track is extracted to the work
folder first (mkvextract, with the index); an added file is read where it is.

StaxRip puts the filter right after the crop. Text is drawn there (libass lays it out on the cropped picture, so
it can't land in black bars the crop removes). An image subtitle is a picture of the source's whole frame, which
SubText stretches onto a clip of another size. A PGS track on a cropped picture is rewritten for it first
(placed(), pgs.place: each caption moved by the crop, one in the black bars moved in) and drawn after the crop;
a VobSub is drawn before the crop, on the frame it was made for, so a caption in the bars is cut off with them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import glob
import hashlib
import logging
import os
from pathlib import Path
import threading

from videoforge.core import pgs
from videoforge.core.config import mkv_ui
from videoforge.core.execute.process import ToolError
from videoforge.core.models import Issue, Overrides, Severity, SubFormat, SubTrack, VideoInfo, track_key
from videoforge.core.video.settings import Crop

logger = logging.getLogger(__name__)

# What SubText reads, and the extension mkvextract's file takes (VobSub: it writes the .idx and its .sub).
EXTENSIONS = {SubFormat.SRT: ".srt", SubFormat.ASS: ".ass", SubFormat.PGS: ".sup", SubFormat.VOBSUB: ".idx"}
IMAGE = frozenset({SubFormat.PGS, SubFormat.VOBSUB})


def picked(tracks: Iterable[SubTrack], overrides: Overrides) -> list[SubTrack]:
    """The tracks marked to burn in, in the order given (the first one is burned)."""
    out = []
    for t in tracks:
        ov = overrides.tracks.get(track_key(t))
        if ov is not None and ov.burn:
            out.append(t)
    return out


def issues(marked: list[SubTrack]) -> list[Issue]:
    """A format SubText can't draw blocks; more than one marked warns (only the first is burned), and so does one
    the source counts no subtitles in (a short sample's forced track: a count can be stale, so it doesn't block,
    and the run stops on an empty extract, empty())."""
    found = []
    if marked and marked[0].format not in EXTENSIONS:
        found.append(
            Issue(Severity.BLOCK, "subs.burn_format", f"{label(marked[0])}: {marked[0].format} can't be burned in")
        )
    if marked and marked[0].element_count == 0:
        found.append(
            Issue(Severity.WARN, "subs.burn_empty", f"{label(marked[0])} has no subtitles in it: nothing to burn in")
        )
    if len(marked) > 1:
        rest = ", ".join(label(t) for t in marked[1:])
        found.append(
            Issue(Severity.WARN, "subs.burn_many", f"Only one subtitle is burned in ({label(marked[0])}): not {rest}")
        )
    return found


def label(track: SubTrack) -> str:
    return track.external_path.name if track.external_path is not None else f"Subtitle #{track.id}"


def is_image(track: SubTrack) -> bool:
    return track.format in IMAGE


def file(track: SubTrack, work: Path) -> Path:
    """The file the script reads: an added one where it is (a VobSub by its .idx), a source track's extract."""
    if track.external_path is not None and track.extracted_from is None:
        path = track.external_path
        return path.with_suffix(".idx") if track.format is SubFormat.VOBSUB else path
    stem = f"burn.{track.id}"
    if track.external_path is not None:
        # Variants may map different external files to the same source track.
        identity = str(track.external_path.resolve()).encode("utf-8")
        stem += "." + hashlib.sha256(identity).hexdigest()[:16]
    return work / (stem + EXTENSIONS.get(track.format, ".sub"))


def shift_ms(track: SubTrack, source: Path, video: VideoInfo | None) -> int:
    """Shift a source subtitle to the decoded video's origin; MP4 remux starts its selected track at zero."""
    if track.external_path is not None:
        return -(video.start_ms if video else 0) if track.extracted_from is not None else 0
    if source.suffix.lower() in (".mp4", ".m4v"):
        return track.delay_ms
    return -(video.start_ms if video else 0)


def extract_argv(mkvextract: str, source: Path, track: SubTrack, out: Path) -> tuple[str, ...]:
    """mkvextract writes the source's subtitle track to out."""
    return (mkvextract, *mkv_ui(mkvextract), "tracks", str(source), f"{track.id}:{out}")


def files(path: Path, image_pair: bool = False) -> tuple[Path, ...]:
    """A VobSub's index and bitmap payload are one input/output."""
    return (path.with_suffix(".idx"), path.with_suffix(".sub")) if image_pair else (path,)


def dependencies(track: SubTrack, work: Path) -> tuple[Path, ...]:
    return files(file(track, work), track.format is SubFormat.VOBSUB)


def external_stamp(track: SubTrack) -> str:
    """A script/cache key for added subtitles, including an extract's original files."""
    if track.external_path is None:
        return ""
    stamps = []
    for path in files(track.external_path, track.format is SubFormat.VOBSUB):
        try:
            st = path.stat()
            stamps.append((str(path), st.st_size, st.st_mtime_ns))
        except OSError:
            stamps.append((str(path), None, None))
    return f"# Subtitle inputs: {stamps!r}"


def empty(track: SubTrack, work: Path) -> None:
    """Stops the run on a subtitle to burn with nothing in it, before the script opens it (SubText's ImageFile only
    says it "failed to determine the dimensions" of an empty .sup)."""
    path = file(track, work)
    if path.is_file() and path.stat().st_size == 0:
        raise ToolError(
            f"{label(track)} has no subtitles in it, so there is nothing to burn in: "
            "untick Burn in, or burn another subtitle"
        )


def present(track: SubTrack | None, work: Path) -> bool:
    """Whether the file to burn is there (a source track's once the index steps extracted it)."""
    return track is None or all(p.is_file() for p in dependencies(track, work))


def placed(track: SubTrack, work: Path, crop: Crop | None) -> Path | None:
    """A PGS track on a cropped picture: its .sup placed on what the crop leaves (place()), which the script draws
    after the crop, so a caption in the black bars moves in instead of being cut off. None (an image subtitle is
    drawn before the crop, on the frame it was made for): no crop, or VobSub."""
    if track.format is not SubFormat.PGS or crop is None or crop.is_zero:
        return None
    src = file(track, work)
    stem = src.stem
    if src.parent != work:  # an added .sup, read where it is: two of one name can't share a file
        stem += "." + hashlib.sha256(str(src.resolve()).encode("utf-8")).hexdigest()[:16]
    return work / f"{stem}.place-{crop.left}-{crop.top}-{crop.right}-{crop.bottom}.sup"


def place(
    track: SubTrack,
    work: Path,
    crop: Crop | None,
    video: VideoInfo | None,
    log: Callable[[str], None] | None = None,
    *,
    again: bool = False,
) -> pgs.Placement | None:
    """Writes placed()'s file from the track's (once it's there): again rewrites one that's already newer than it.
    The crop counts in the source's pixels (video's size); a track made for another size is scaled to it."""
    out = placed(track, work, crop)
    src = file(track, work)
    if out is None or crop is None or not src.is_file():
        return None
    with _placing:  # the preview's requests come several at a time: one places, the others find its file
        stat = src.stat()
        if not again and out.is_file() and out.stat().st_mtime_ns >= stat.st_mtime_ns:
            return None
        size = (video.width, video.height) if video is not None else None
        result = pgs.place(_captions(src, stat), (crop.left, crop.top, crop.right, crop.bottom), size)
        partial = out.with_name(out.name + ".partial")
        partial.write_bytes(pgs.write_sup(result.sets))
        partial.replace(out)
        _prune(out)
    if log is not None:
        log(
            f"{label(track)} placed on the cropped {result.width}x{result.height} picture: "
            f"{result.moved} of {result.captions} captions moved"
            + (f", {result.split} cut apart at clear rows" if result.split else "")
            + (f", {result.scaled} scaled down to fit" if result.scaled else "")
        )
    return result


_placing = threading.Lock()
_read: dict[Path, tuple[tuple[int, int], list[pgs.Caption]]] = {}  # the last track placed: a crop edit reads it once
KEEP_PLACED = 4  # placed files kept per track (a crop edit writes one per crop): the newest
# The placed files that work under way reads (the queue's: a run, a test encode, an index), which pruning leaves
# alone: a 2-pass encode opens its script again for the second pass. Set by the app; it mustn't take locks a
# thread placing a track (holding _placing) could be waiting on.
in_use: Callable[[], set[Path]] = set


def _captions(src: Path, stat: os.stat_result) -> list[pgs.Caption]:
    stamp = (stat.st_size, stat.st_mtime_ns)
    cached = _read.get(src)
    if cached is None or cached[0] != stamp:
        _read.clear()
        cached = _read[src] = (stamp, pgs.captions(pgs.read_sup(src.read_bytes())))
    return cached[1]


def _prune(out: Path) -> None:
    """Deletes the track's older placed files, but the newest KEEP_PLACED (a 1080p movie's is tens of MB) and the ones
    work under way reads (in_use). One that can't go (open elsewhere) stays; the burn.place step writes a missing one
    again."""
    stem = out.name.rsplit(".place-", 1)[0]
    others = []
    for f in out.parent.glob(f"{glob.escape(stem)}.place-*.sup"):
        try:
            others.append((f.stat().st_mtime_ns, f))
        except OSError:
            continue
    try:
        busy = in_use()
    except Exception:  # pruning is housekeeping: never fail a placement over it
        logger.exception("Couldn't tell which placed subtitles are in use: none deleted")
        return
    for _, f in sorted(others, reverse=True)[KEEP_PLACED:]:
        if f in busy:
            continue
        try:
            f.unlink()
        except OSError:
            pass


def prepare(track: SubTrack | None, work: Path, crop: Crop | None, video: VideoInfo | None) -> None:
    """place() before a script that draws its file runs (the preview, a test encode): a track that can't be read
    leaves it missing, and the script's SubText says so."""
    if track is None:
        return
    try:
        place(track, work, crop, video)
    except (OSError, pgs.PgsError) as ex:
        logger.warning("Placing %s on the cropped picture failed: %s", label(track), ex)


def drawn_before_crop(track: SubTrack, work: Path, crop: Crop | None) -> bool:
    """An image subtitle not placed on the cropped picture (VobSub, or no crop): drawn on its own frame."""
    return is_image(track) and placed(track, work, crop) is None


def lines(track: SubTrack, work: Path, crop: Crop | None = None) -> list[str]:
    plugin = "ImageFile" if is_image(track) else "TextFile"
    path = placed(track, work, crop) or file(track, work)
    return [f"clip = core.sub.{plugin}(clip, file={str(path)!r})"]
