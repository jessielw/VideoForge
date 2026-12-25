"""How a reused video was made: what the record of the job that encoded it says, for the new job's record.

A job given an existing encode (JobInputs.encode) runs no encoder, so by itself its record could only name the
file. When VideoForge made that file, a record of it is usually still around: in the raw encode's own folder, in a
work folder beside the muxed file or on the same source, in the global work folder, or among the records kept from
deleted work folders. Only a certain match counts, since a wrong one would put another encode's log in an NFO.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
import logging
import os
from pathlib import Path
from typing import Any

from videoforge.core.job import JobSpec
from videoforge.core.record import read_record
from videoforge.core.workdir import RECORD_GLOB, SUFFIX

logger = logging.getLogger(__name__)

_CLOCK_SLACK = 2.0  # seconds: records and some file systems don't keep fractions


def find_original(spec: JobSpec, records_dir: Path | None = None) -> dict[str, Any] | None:
    """The `video` of the record that made the job's reused video, with the `source` it was encoded from, the
    `record` it is from and when that run `finished`. None without a certain match. Never raises."""
    encode = spec.inputs.encode
    if encode is None:
        return None
    try:
        return _find(encode, spec, records_dir)
    except Exception:  # a bug here must not fail the job
        logger.exception("%s: looking for the record of %s failed", spec.name, encode)
        return None


def _find(encode: Path, spec: JobSpec, records_dir: Path | None) -> dict[str, Any] | None:
    st = encode.stat()
    found: list[tuple[float, dict[str, Any]]] = []
    for path in _records(encode, spec, records_dir):
        doc = read_record(path)
        if doc is None or not (_used(doc, path, encode, st) or _made(doc, encode, st)):
            continue
        original = _original(doc, path)
        if original is not None:
            found.append((_time((doc.get("run") or {}).get("finished")) or 0.0, original))
    # A run that reused the encode after a failed one may not have its statistics: one that has them goes first,
    # then the earliest, which is nearest to the encode.
    summaries = {tuple(o["encoder_summary"]) for _, o in found if o.get("encoder_summary")}
    if len(summaries) > 1:
        logger.info("%s: records disagree on how %s was made; none is used", spec.name, encode)
        return None
    found.sort(key=lambda f: (not f[1].get("encoder_summary"), f[0]))
    return found[0][1] if found else None


def _records(encode: Path, spec: JobSpec, records_dir: Path | None) -> Iterator[Path]:
    places: list[tuple[Path, str]] = [
        (encode.parent, RECORD_GLOB),
        (encode.parent, f"*{SUFFIX}/{RECORD_GLOB}"),
        (encode.parent, f"*{SUFFIX}/*/{RECORD_GLOB}"),
        (spec.work_dir, RECORD_GLOB),
        (spec.work_dir, f"*/{RECORD_GLOB}"),
    ]
    if spec.work_location is not None:
        root = spec.work_location.root
        places += [(root, f"*/*{SUFFIX}/*/{RECORD_GLOB}"), (root, f"*/*/*{SUFFIX}/*/{RECORD_GLOB}")]
    if records_dir is not None:
        places.append((records_dir, RECORD_GLOB))
    seen: set[str] = set()
    for folder, pattern in places:
        for path in folder.glob(pattern):
            key = _key(path)
            if key not in seen:
                seen.add(key)
                yield path


def _used(doc: dict[str, Any], path: Path, encode: Path, st: os.stat_result) -> bool:
    """The record's run muxed this very file: it names it (or a file of that name beside the record, when the work
    folder was moved), and the file has not been written since."""
    named = (doc.get("video") or {}).get("encode")
    if not isinstance(named, str) or not named:
        return False
    beside = path.parent == encode.parent and named.replace("\\", "/").rsplit("/", 1)[-1] == encode.name
    finished = _time((doc.get("run") or {}).get("finished"))
    return (beside or _key(Path(named)) == _key(encode)) and (
        finished is not None and st.st_mtime <= finished + _CLOCK_SLACK
    )


def _made(doc: dict[str, Any], encode: Path, st: os.stat_result) -> bool:
    """The file is the record's output: its size to the byte, and its name or (renamed) its time."""
    output = doc.get("output") or {}
    if not st.st_size or output.get("size") != st.st_size:
        return False
    modified = _time(output.get("modified"))
    return output.get("name") == encode.name or (modified is not None and abs(st.st_mtime - modified) <= _CLOCK_SLACK)


def _original(doc: dict[str, Any], path: Path) -> dict[str, Any] | None:
    video = doc.get("video") or {}
    if not video.get("encoded"):
        # That job reused the video as well: what its own record found
        earlier = video.get("original")
        return earlier if isinstance(earlier, dict) else None
    return video | {
        "source": doc.get("source"),
        "record": str(path),
        "finished": (doc.get("run") or {}).get("finished"),
    }


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _time(value: Any) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None
