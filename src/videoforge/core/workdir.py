"""Working folders: beside the source or under a global work folder shared by all profiles.

StaxRip's folder is `<source>_temp/`; ours has its own name so neither tool
touches the other's files. Its top holds what comes from the source alone (the
index, an enhancement layer, HDR metadata, burn-in extracts), which every job on
the source shares. Each job's own files are in `<label>/` (`main/` without a
label): its script, encodes, chapters, log and records. In a global work folder,
the shared source files live under `_shared/` and the job files under their
profile and optional template subfolder. Cleanup archives the records first.
A node's folder carries its tag: `<source>.<tag>_tmp/`.
"""

from __future__ import annotations

from dataclasses import dataclass
from glob import escape
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import threading
import time

SUFFIX = "_tmp"
MAIN = "main"  # the job folder of a job without a label
LOG_NAME = "videoforge.log"
FINISHED_NAME = "finished-steps.json"  # finished files, for any job on the source (note_finished)
RECORD_GLOB = "*.videoforge.json"  # record.RECORD_SUFFIX
KEPT_LOG_SUFFIX = ".videoforge.log"
KEEP_RECORDS = 100  # of each kind (records, logs) in the folder keep_records copies to
SHARED = "_shared"
TAG = re.compile(r"[a-z0-9]{1,16}")  # a node's part of its work folders' names (work_dir)
FOLDER_NAME_LIMIT = 80
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _valid_folder(name: str) -> bool:
    return bool(
        name and name == name.strip(" .") and not _INVALID.search(name) and not PureWindowsPath(name).is_reserved()
    )


def work_subfolder(value: str) -> str:
    """A template's optional single folder name, portable with the template."""
    if not isinstance(value, str):
        raise ValueError("Work subfolder must be a folder name")
    name = value.strip()
    if name and (len(name) > FOLDER_NAME_LIMIT or not _valid_folder(name) or name.lower().endswith(SUFFIX)):
        raise ValueError(
            "Work subfolder must be a folder name of up to 80 characters. Use a single name without a _tmp suffix."
        )
    return name


@dataclass(frozen=True, slots=True)
class WorkLocation:
    """A job's chosen workspace, saved with the job across profile and settings changes."""

    root: Path
    profile: str
    subfolder: str = ""

    def __post_init__(self) -> None:
        if (
            not self.root.is_absolute()
            or not isinstance(self.profile, str)
            or not _valid_folder(self.profile)
            or self.profile.lower() == SHARED
            or self.profile.lower().endswith(SUFFIX)
        ):
            raise ValueError("Invalid work folder location")
        object.__setattr__(self, "subfolder", work_subfolder(self.subfolder))

    @classmethod
    def for_profile(cls, root: Path, profile: str, profile_id: str, subfolder: str) -> WorkLocation:
        if (
            not _valid_folder(profile)
            or profile.lower() == SHARED
            or profile.lower().endswith(SUFFIX)
            or "~" in profile
            or profile.startswith(".")
        ):
            stem = _INVALID.sub("_", profile).replace("~", "_").strip(" .") or "Profile"
            if PureWindowsPath(stem).is_reserved():
                stem = "_" + stem
            profile = f"{stem}~{profile_id[:8]}"
        return cls(root, profile, subfolder)

    @property
    def group(self) -> Path:
        return self.root / self.profile / self.subfolder


def _source_folder(source: Path, tag: str = "") -> str:
    path = os.path.normcase(os.path.abspath(source))
    key = sha256(os.fsencode(path)).hexdigest()[:16]
    name = _INVALID.sub("_", Path(path).name)[:64].strip(" .")
    return f"{name or 'source'}-{key}{_tagged(tag)}"


def _tagged(tag: str) -> str:
    """The folder's ending. A node (another machine running this source's job) has a folder of its own, told by its
    tag: the claims on a folder's files only hold inside one process. It still ends in SUFFIX, so what skips work
    folders skips it too."""
    if not tag:
        return SUFFIX
    if not TAG.fullmatch(tag):
        raise ValueError(f"Invalid work folder tag: {tag!r}")
    return f".{tag}{SUFFIX}"


def work_dir(source: Path, root: Path | None = None, tag: str = "") -> Path:
    if root is None:
        return source.with_name(source.name + _tagged(tag))
    return root / SHARED / _source_folder(source, tag)


def job_dir(source: Path, label: str, location: WorkLocation | None = None, tag: str = "") -> Path:
    """A labeled job folder inside the legacy source folder or in its chosen profile and template."""
    if location is None:
        return work_dir(source, tag=tag) / (label or MAIN)
    # A stored/imported label can predate the current filename checks.
    if label and not _valid_folder(label):
        label = f"job-{sha256(label.encode()).hexdigest()[:16]}"
    return location.group / _source_folder(source, tag) / (label or MAIN)


def plain_work_path(root: Path, folder: Path) -> bool:
    """Never traverse symlinks or junctions inside an organized workspace during reuse or cleanup."""
    if not folder.is_relative_to(root):
        return False
    while folder != root:
        if folder.is_symlink() or folder.is_junction():
            return False
        folder = folder.parent
    return True


def organized_job_dirs(root: Path, work: Path) -> list[Path]:
    """Find saved variants of this source at either supported depth."""
    name = escape(work.name)
    folders = [*root.glob(f"*/{name}/*"), *root.glob(f"*/*/{name}/*")]
    return sorted(
        p for p in folders if p.relative_to(root).parts[0].lower() != SHARED and plain_work_path(root, p) and p.is_dir()
    )


def remove_work_dir(source: Path) -> bool:
    """Delete a source's working folder; False if there was none. Raises OSError when a file can't go."""
    folder = work_dir(source)
    if not folder.is_dir():
        return False
    shutil.rmtree(folder)
    return True


def clean_work_dir(source: Path, records_dir: Path | None) -> dict[Path, Path]:
    """Archive provenance before deleting working files. An archive failure leaves the folder intact."""
    if records_dir is None:
        raise OSError("No records folder is set, so the working files were kept")
    kept = keep_records(source, records_dir)
    remove_work_dir(source)
    return kept


def work_dir_size(source: Path, *, folder: Path | None = None) -> int:
    """Size for the cleanup confirmation; never descend into linked folders."""

    def failed(error: OSError) -> None:
        raise error

    folder = work_dir(source) if folder is None else folder
    if not folder.exists():
        return 0
    size = 0
    for here, dirs, files in os.walk(folder, onerror=failed):
        dirs[:] = [d for d in dirs if not (p := Path(here, d)).is_symlink() and not p.is_junction()]
        size += sum(Path(here, name).lstat().st_size for name in files)
    return size


@dataclass(frozen=True, slots=True)
class FinishedFile:
    """A file a step wrote and finished, as it was then: a file whose size or mtime changed since doesn't count."""

    step: str  # the step id that wrote it
    fingerprint: str  # that step's fingerprint (same as a step now = made with the same settings)
    size: int
    mtime_ns: int
    seconds: float  # how long the step took
    at: float  # when it finished (epoch seconds)
    portable: str = ""  # Step.portable_fingerprint: the same in any job's folder (pipeline/share.py)


_finished_lock = threading.Lock()  # audio steps finish on several threads


def note_finished(
    folder: Path, step: str, fingerprint: str, outputs: list[Path], seconds: float, portable: str = ""
) -> None:
    """Note a finished step's outputs in the folder's finished-steps.json, so any job on the source (a rerun,
    a re-added job, a variant with another label) can offer them for reuse. Never raises."""
    try:
        with _finished_lock:
            path = folder / FINISHED_NAME
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = {}
            for out in outputs:
                if out.parent == folder and out.is_file():
                    st = out.stat()
                    doc[out.name] = {
                        "step": step,
                        "fingerprint": fingerprint,
                        "size": st.st_size,
                        "mtime_ns": st.st_mtime_ns,
                        "seconds": seconds,
                        "at": time.time(),
                        "portable": portable,
                    }
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
            os.replace(tmp, path)
    except OSError:
        pass


def finished_files(folder: Path) -> dict[str, FinishedFile]:
    """The folder's finished files that are still as their step left them, by file name."""
    try:
        doc = json.loads((folder / FINISHED_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = {}
    for name, d in doc.items() if isinstance(doc, dict) else ():
        try:
            f = FinishedFile(
                d["step"], d["fingerprint"], d["size"], d["mtime_ns"], d["seconds"], d["at"], d.get("portable", "")
            )
            st = (folder / name).stat()
        except (OSError, KeyError, TypeError):
            continue
        if (st.st_size, st.st_mtime_ns) == (f.size, f.mtime_ns):
            found[name] = f
    return found


def forget_finished(outputs: tuple[Path, ...]) -> None:
    """Invalidate completion before a step replaces files, including a run that later fails."""
    with _finished_lock:
        for folder in {p.parent for p in outputs}:
            path = folder / FINISHED_NAME
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(doc, dict):
                    continue
                for out in outputs:
                    if out.parent == folder:
                        doc.pop(out.name, None)
                tmp = path.with_name(path.name + ".tmp")
                tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
                os.replace(tmp, path)
            except (OSError, ValueError):
                continue


_archive_lock = threading.Lock()


def keep_records(source: Path, dest: Path, keep: int = KEEP_RECORDS) -> dict[Path, Path]:
    with _archive_lock:
        return _copy_and_prune(source, dest, keep, work_dir(source))


def clean_job_dir(source: Path, folder: Path, records_dir: Path | None) -> dict[Path, Path]:
    """Archive and remove one organized job's files. Its source cache is kept for reuse."""
    if records_dir is None:
        raise OSError("No records folder is set, so the working files were kept")
    with _archive_lock:
        kept = _copy_and_prune(source, records_dir, KEEP_RECORDS, folder, job_only=True)
    if folder.is_dir():
        shutil.rmtree(folder)
    return kept


def _copy_and_prune(source: Path, dest: Path, keep: int, folder: Path, *, job_only: bool = False) -> dict[Path, Path]:
    """Copy a work folder's job records and logs into dest before the folder is deleted: the records
    by their own names, a job folder's log as `<source name>.<label>.videoforge.log` (`main`'s, and one
    at the top from before job folders, as `<source name>.videoforge.log`). dest keeps the newest `keep`
    of each. Returns {original file: its copy}."""
    records, logs = list(folder.glob(RECORD_GLOB)), list(folder.glob(LOG_NAME))
    if not job_only:
        records.extend(folder.glob("*/" + RECORD_GLOB))
        logs.extend(folder.glob("*/" + LOG_NAME))
    files = [(p, p.name) for p in sorted(records)]
    for log in sorted(logs):
        main = log.parent.name == MAIN if job_only else log.parent in (folder, folder / MAIN)
        label = "" if main else f".{log.parent.name}"
        files.append((log, source.name + label + KEPT_LOG_SUFFIX))
    if not files:
        return {}
    dest.mkdir(parents=True, exist_ok=True)
    copied = {}
    for path, name in files:
        target = dest / name
        suffix = KEPT_LOG_SUFFIX if name.lower().endswith(KEPT_LOG_SUFFIX) else RECORD_GLOB[1:]
        number = 2
        while target.exists():
            target = dest / f"{name[: -len(suffix)]}.{number}{suffix}"
            number += 1
        shutil.copyfile(path, target)  # a fresh mtime: the newest copies are the ones kept
        copied[path] = target
    for pattern in (RECORD_GLOB, "*" + KEPT_LOG_SUFFIX):
        old = sorted(dest.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)[keep:]
        for path in old:
            path.unlink(missing_ok=True)
    return copied
