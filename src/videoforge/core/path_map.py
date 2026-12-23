"""A job's paths as another machine (a node) reads them.

A node reaches a job's files in one of three ways (Access):

- SAME: every path is the same there.
- MAPPED: the same share under another path (`Z:\\media` here, `/mnt/media` there). The longest rule that holds a
  path rewrites it, in the node's own style (Windows or not).
- TRANSFER: the node sees none of them. It downloads the inputs and uploads the output.

Outgoing writes each Path of a job for the node (plan_io.to_json's path), Incoming reads it there (from_json's).
What the node makes itself goes by name, not by path: the job's folder, the source's work folder, a downloaded
input, the output of a transfer. Only the node knows where those are.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from videoforge.core.job import JobSpec

# No absolute path starts with one of these, on any system
JOB, WORK, OUT = "<job>", "<work>", "<out>"
_INPUT = re.compile(r"<in (\d+)>")
# An absolute path inside other text (a script, extra arguments): a drive or a network share. A POSIX one can't be
# told from a regular expression or a division, so those are looked for by the rules' own folders.
_WINDOWS_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|(?<![\\\w])\\\\[^\\/\s\"']+[\\/]")


class Access(StrEnum):
    SAME = "same"
    MAPPED = "mapped"
    TRANSFER = "transfer"


class Unreachable(ValueError):
    """A node can't get to a path. The message says which and why."""


@dataclass(frozen=True, slots=True)
class PathRule:
    hub: str  # a folder as this machine sees it
    node: str  # the same folder as the node sees it


def pure(path: str, windows: bool) -> PurePath:
    return PureWindowsPath(path) if windows else PurePosixPath(path)


def absolute(path: str, windows: bool) -> bool:
    return pure(path, windows).is_absolute()


@dataclass(frozen=True, slots=True)
class PathMap:
    access: Access = Access.SAME
    rules: tuple[PathRule, ...] = ()
    node_windows: bool = False
    hub_windows: bool = isinstance(Path(), PureWindowsPath)

    def to_node(self, path: str | PurePath) -> str:
        """A path here as the node writes it. Raises Unreachable."""
        found = pure(str(path), self.hub_windows)
        if self.access is Access.SAME:
            if self.node_windows != self.hub_windows:
                raise Unreachable("It runs another system than this machine, so its paths need mapping")
            return str(path)
        if self.access is Access.TRANSFER:
            raise Unreachable(f"{path} isn't one of the job's files")
        return self._mapped(found, [(r.hub, r.node) for r in self.rules], self.hub_windows, self.node_windows)

    @staticmethod
    def _mapped(path: PurePath, rules: Iterable[tuple[str, str]], here: bool, there: bool) -> str:
        best: tuple[PurePath, str] | None = None
        if ".." not in path.parts:  # it would leave the folder a rule names
            for near, far in rules:
                folder = pure(near, here)
                if path.is_relative_to(folder) and (best is None or len(folder.parts) > len(best[0].parts)):
                    best = folder, far
        if best is None:
            raise Unreachable(f"{path} is outside the folders it shares with this machine")
        return str(pure(best[1], there).joinpath(*path.relative_to(best[0]).parts))

    def mentioned(self, text: str) -> str:
        """The first path in a piece of text (a script, extra arguments) that would be wrong on the node; "" when
        there is none. Text is never rewritten: only its writer knows what it means."""
        if self.access is Access.SAME or not text:
            return ""
        if self.hub_windows:
            m = _WINDOWS_PATH.search(text)
            return text[m.start() :].split("\n")[0].split('"')[0].split("'")[0][:80] if m else ""
        for rule in self.rules:
            if rule.hub != "/" and rule.hub.rstrip("/") + "/" in text:
                return rule.hub
        return ""


def job_texts(spec: JobSpec) -> list[tuple[str, str]]:
    """The free text in a job that can hold a path: (what it is, the text)."""
    v, enc = spec.video, spec.encoder
    out: list[tuple[str, str]] = []
    if spec.encodes_video:
        if v.custom is not None:
            out.append(("The custom script", v.custom))
        else:
            out += [(f"The {s.name} filter", s.script) for s in v.filters if s.enabled]
        out.append(("The encoder's extra arguments", enc.extra))
        out += [(f"The encoder option {k}", str(value)) for k, value in enc.options.items()]
    out.append(("The muxer's extra arguments", spec.mux.extra))
    return out


@dataclass(slots=True)
class Outgoing:
    """Writes the paths of one job for a node. spec: the job as it is here. The files a run makes are in its own
    folders, which the node has elsewhere: they go by name."""

    map: PathMap
    spec: JobSpec
    inputs: tuple[Path, ...] = field(init=False)  # what a transfer downloads, by position

    def __post_init__(self) -> None:
        self.inputs = tuple(dict.fromkeys(self.spec.inputs.files()))

    def job(self, tag: str) -> JobSpec:
        """The job as a node with this tag runs it: its own work folders, and nothing that's settled here already."""
        inputs = replace(self.spec.inputs, subtitle_languages={})  # by path, and used by the probe only
        return replace(self.spec, inputs=inputs, work_tag=tag, work_location=None, command_edits={})

    def __call__(self, path: Path) -> str:
        given = path in self.inputs  # an input in a work folder is still an input
        for name, folder in ((JOB, self.spec.job_dir), (WORK, self.spec.work_dir)):
            if not given and path.is_relative_to(folder):
                return "/".join((name, *path.relative_to(folder).parts))
        if self.map.access is Access.TRANSFER:
            if given:
                return f"<in {self.inputs.index(path)}>"
            if self.spec.output_dir is not None and path.is_relative_to(self.spec.output_dir):
                return "/".join((OUT, *path.relative_to(self.spec.output_dir).parts))
        return self.map.to_node(path)

    def problems(self, output: Path | None = None) -> str:
        """Why the job can't run on the node as far as its files go, "" when it can."""
        for what, text in job_texts(self.spec):
            if found := self.map.mentioned(text):
                return f"{what} names a path it may not have: {found}"
        try:
            for path in (*self.inputs, *(p for p in (self.spec.output_dir, output) if p is not None)):
                self(path)
        except Unreachable as ex:
            return str(ex)
        return ""


@dataclass(slots=True)
class Incoming:
    """Reads on the node what Outgoing wrote. The folders are filled in once the job's spec is read (its paths are
    never inside them)."""

    inputs: Sequence[Path] = ()
    out: Path | None = None
    job: Path | None = None
    work: Path | None = None

    def __call__(self, text: str) -> Path:
        head, *rest = text.split("/")
        if m := _INPUT.fullmatch(text):
            return self.inputs[int(m.group(1))]
        folders = {JOB: self.job, WORK: self.work, OUT: self.out}
        if head not in folders:
            return Path(text)
        folder = folders[head]
        if folder is None or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in rest):
            raise ValueError(f"Unexpected path: {text}")
        return folder.joinpath(*rest)
