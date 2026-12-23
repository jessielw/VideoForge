"""A job: what to build (JobSpec, edited in the UI) and what its last run did (JobState).

Both are plain data persisted through plan_io's codec. The Plan (the rule set's
audio/subtitle decisions) isn't stored with the spec: it is recomputed from the
probed inputs on every edit.

A job either encodes its own video (VapourSynth + x264/x265 into its work
folder) or reuses an existing encode given in its inputs (e.g. from StaxRip).
For the first kind the planner is handed a *planned* encode: the file the video
steps will write, with the size and frame rate it will have, so the rule set's
rules don't need to know where the encode comes from.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
import uuid

from videoforge.core import lang, naming
from videoforge.core.config import AppConfig, Tools
from videoforge.core.execute.mux import MUXERS, MuxSettings, mux_issues
from videoforge.core.jobs import ProbedInputs, plan_job, probe_inputs
from videoforge.core.models import (
    Issue,
    JobInputs,
    Overrides,
    Plan,
    Severity,
    SourceInfo,
    SubSort,
    TemplateAudio,
    TemplateChoice,
    TemplateSubs,
    TrackOverride,
    VideoInfo,
    track_key,
    with_copies,
)
from videoforge.core.tools import tool_issues
from videoforge.core.video import encoders, fieldscan, filters, hdr, options, target
from videoforge.core.video.qpf import qpf_paths
from videoforge.core.video.script import SOURCE_PLUGINS
from videoforge.core.video.settings import EncoderSettings, VideoSettings
from videoforge.core.workdir import WorkLocation, job_dir, plain_work_path, work_dir

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet
    from videoforge.core.subtitle_order import SortPrefs


class JobStatus(StrEnum):
    """How a run ended."""

    DONE = "done"  # muxed and passes validation
    INVALID = "invalid"  # muxed, but the output fails validation
    FAILED = "failed"  # a tool failed or an input is missing
    SKIPPED = "skipped"  # the plan is blocked
    CANCELLED = "cancelled"
    PAUSED = "paused"  # stopped on purpose after the video's pass 1; the next run goes on with pass 2


class OutputPolicy(StrEnum):
    STOP = "stop"
    SKIP = "skip"
    RENAME = "rename"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True)
class CommandEdit:
    """The user's own command line for one step (core/pipeline/edits.py). base: the fingerprint of the command
    VideoForge made when it was edited; once that changes (the job's settings did), the edit is dropped."""

    base: str
    argvs: tuple[tuple[str, ...], ...]


@dataclass(slots=True)
class JobResult:
    plan: Plan
    status: JobStatus
    output: Path | None = None
    issues: list[Issue] = field(default_factory=list)  # validation of the output
    error: str = ""
    work_dir: Path | None = None  # the job's own kept folder (JobSpec.job_dir)
    encoded_audio: dict[int, Path] = field(default_factory=dict)  # plan.audio position -> encode in work_dir


@dataclass(slots=True)
class JobSpec:
    inputs: JobInputs  # inputs.encode set = reuse that encode instead of encoding the video
    rule_set: str
    overrides: Overrides = field(default_factory=Overrides)  # incl. the original language
    video: VideoSettings = field(default_factory=VideoSettings)
    encoder: EncoderSettings = field(default_factory=EncoderSettings)
    # Keyframes on the chapter starts (a qpfile): the chapters from AutoQPF, or from the chapter file when given
    qpf: bool = True
    output_dir: Path | None = None
    mux: MuxSettings = field(default_factory=MuxSettings)
    # Detect the crop once the source can be read, then clear (a template's auto crop).
    autocrop: bool = False
    # Set the Field step from the source's field scan once there is one, then clear (a template's Field: Auto).
    autofield: bool = False
    # A template's audio, waiting for the source's tracks: then it becomes the job's audio overrides.
    audio_template: TemplateAudio | None = None
    # ... and its subtitle rules, waiting for the source's (and added files') subtitle tracks.
    subs_template: TemplateSubs | None = None
    # What the last template set for the audio / the subtitles (template.template_choice).
    audio_from_template: TemplateChoice | None = None
    subs_from_template: TemplateChoice | None = None
    # The output's file name without its extension; "" = the rule set's name for it (the source's).
    output_name: str = ""
    # Tells runs of one source apart (e.g. "dubbed"): added to the output name, and in the job record.
    label: str = ""
    output_policy: OutputPolicy = OutputPolicy.STOP
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    work_location: WorkLocation | None = None
    # Step id -> the user's command for it, in place of the one VideoForge makes (core/pipeline/edits.py)
    command_edits: dict[str, CommandEdit] = field(default_factory=dict)
    # Set only on the copy a node runs: its work folders carry the node's tag (workdir.work_dir)
    work_tag: str = ""

    @staticmethod
    def upgrade_json(data: dict[str, Any]) -> dict[str, Any]:
        """Jobs saved before rule sets had their name: `profile` held the rule set's id."""
        return {"rule_set": data["profile"], **data} if "profile" in data else data

    @property
    def name(self) -> str:
        return self.inputs.source.name

    @property
    def encodes_video(self) -> bool:
        return self.inputs.encode is None

    @property
    def work_dir(self) -> Path:
        """The source's work folder, shared by every job on it (what comes from the source alone)."""
        return work_dir(self.inputs.source, self.work_location.root if self.work_location else None, self.work_tag)

    @property
    def job_dir(self) -> Path:
        """The job's own folder for its script, encodes, log and records."""
        return job_dir(self.inputs.source, self.label, self.work_location, self.work_tag)

    @property
    def cleanup_dir(self) -> Path:
        return self.job_dir if self.work_location else self.work_dir

    def prepare_work_dirs(self) -> None:
        work, home = self.work_dir, self.job_dir
        if self.work_location and not all(plain_work_path(self.work_location.root, p) for p in (work, home)):
            raise OSError("A work folder is linked to another location")
        home.mkdir(parents=True, exist_ok=True)
        work.mkdir(parents=True, exist_ok=True)

    @property
    def video_output(self) -> Path:
        return self.job_dir / encoders.output_name(self.encoder)

    @property
    def makes_chapters(self) -> bool:
        """Whether AutoQPF writes the chapters the job muxes (from the source's, or generated): no chapter file."""
        return self.makes_qpfile and self.inputs.chapters is None

    @property
    def makes_qpfile(self) -> bool:
        """Whether the encode gets a qpfile (keyframes on the chapter starts), from the chapters the job muxes:
        the user's chapter file when given, else AutoQPF's."""
        return self.encodes_video and self.qpf

    def container(self, rule_set: RuleSet) -> str:
        """The job's container: its own pick when the rule set offers it, else the rule set's."""
        return offered(self.mux.container, rule_set)


def offered(container: str, rule_set: RuleSet) -> str:
    """A container pick ("" = the rule set's) as the rule set makes it: the pick when it's offered, else its own."""
    return container if container in rule_set.containers else rule_set.container


def default_issues(spec: JobSpec, plan: Plan) -> list[Issue]:
    """Once the tracks were reordered (a drag, Sort, or a template that sorts): a Default track whose language
    isn't the first track's, which players would pick over the track now on top. One language's tracks in any
    order (forced English first, Default on full English) are left alone, and so is every flag: only a warning."""
    if not spec.overrides.order:
        return []
    out = []
    for kind, tracks in (("audio", plan.audio), ("subtitle", plan.subs)):
        default = next((i for i, t in enumerate(tracks) if t.default), None)
        if not default or lang.base_of(tracks[default].language) == lang.base_of(tracks[0].language):
            continue
        out.append(
            Issue(
                Severity.WARN,
                f"{'audio' if kind == 'audio' else 'subs'}.default_not_first",
                f"Default {kind} is {lang.display_name(tracks[default].language)} (track {default + 1}), but "
                f"{lang.display_name(tracks[0].language)} is first. Players pick the Default track: move Default if "
                "the first track should play",
            )
        )
    return out


def extra_issues(spec: JobSpec, rule_set: RuleSet) -> list[Issue]:
    """The extra muxer arguments were typed for another container's tool than the job's (mux.extra_container)."""
    typed = spec.mux.extra_container
    if not spec.mux.extra or typed is None:
        return []
    was, now = offered(typed, rule_set), spec.container(rule_set)
    if was == now:
        return []
    return [
        Issue(
            Severity.WARN,
            "mux.extra_container",
            f"The extra arguments were typed for {MUXERS[was].label}, but the container is now {MUXERS[now].label}. "
            "Change or clear them",
        )
    ]


def clean_label(text: str) -> str:
    """A label as it can go into a file name: characters Windows refuses dropped, no dots or spaces at the ends."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text).strip(" .")


def clean_output_name(text: str) -> str:
    """An output name as typed, made a file name; a container's extension typed with it is dropped
    (the job's container adds its own)."""
    name = clean_label(text)
    for ext in {m.extension for m in MUXERS.values()}:
        if name.lower().endswith(ext):
            return clean_label(name[: -len(ext)])
    return name


@dataclass(slots=True)
class StepRecord:
    """A finished pipeline step: a rerun with the same fingerprint and outputs skips it."""

    id: str
    fingerprint: str
    outputs: list[Path] = field(default_factory=list)
    seconds: float = 0.0
    output_stats: dict[str, list[int]] = field(default_factory=dict)

    def capture_outputs(self) -> None:
        """Remember the completed files; old records without these stamps must be revalidated."""
        self.output_stats = {}
        for path in self.outputs:
            st = path.stat()
            self.output_stats[str(path)] = [st.st_size, st.st_mtime_ns]

    def outputs_match(self, outputs: list[Path]) -> bool:
        if outputs != self.outputs:
            return False
        try:
            for path in outputs:
                st = path.stat()
                if not path.is_file() or self.output_stats.get(str(path)) != [st.st_size, st.st_mtime_ns]:
                    return False
        except OSError:
            return False
        return True


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    REUSED = "reused"  # done in an earlier run, skipped
    FAILED = "failed"
    CANCELLED = "cancelled"


STEP_TAIL = 30  # output lines a StepRun keeps (persisted with the job; the full log is videoforge.log)


@dataclass(slots=True)
class StepRun:
    """One step of the last run, as the job's Log tab shows it."""

    id: str
    label: str
    command: str = ""  # the command line; "" = runs inside VideoForge
    status: StepStatus = StepStatus.PENDING
    exit_code: int | None = None
    seconds: float = 0.0
    error: str = ""
    tail: list[str] = field(default_factory=list)  # its last output lines

    def log(self, line: str) -> None:
        self.tail.append(line)
        del self.tail[:-STEP_TAIL]


@dataclass(slots=True)
class RunMade:
    """What the last run that wrote the output made, taken as it ended (an action may move the file)."""

    output_bytes: int
    source_bytes: int | None = None
    seconds: float = 0.0  # the run's wall time
    reused: int = 0  # steps it took from an earlier run


@dataclass(slots=True)
class SentFile:
    """An input as it was when its job was sent to a node: what the node must find, or download."""

    path: Path
    size: int
    mtime_ns: int


@dataclass(slots=True)
class RemoteRun:
    """A run on a node (another machine), kept with the job so VideoForge finds it again after a restart."""

    node: str  # the node's id
    run: str  # the run's id
    started: float  # epoch seconds
    target: Path | None = None  # the output this run reserved
    original: tuple[int, int, int] | None = None  # what was at the target then (pipeline/run.py's identity)
    inputs: list[SentFile] = field(default_factory=list)
    plan: dict[str, Any] = field(default_factory=dict)  # as sent, for the record when VideoForge restarted meanwhile
    seq: int = 0  # the last of the node's events taken in
    uploaded: Path | None = None  # where a transfer's output was put


@dataclass(slots=True)
class JobState:
    steps: dict[str, StepRecord] = field(default_factory=dict)
    run: list[StepRun] = field(default_factory=list)  # the last run's steps, in order
    status: JobStatus | None = None  # of the last run
    output: Path | None = None
    issues: list[Issue] = field(default_factory=list)
    error: str = ""
    keep: list[str] = field(default_factory=list)  # steps the user chose to reuse on the next run (run_steps' keep)
    redo: list[str] = field(default_factory=list)  # ... and to make again: not taken from another job (run_steps' redo)
    made: RunMade | None = None  # the last run that wrote the output (done or invalid)
    pause_after_pass1: bool = False  # stop (JobStatus.PAUSED) once the video's pass 1 is done; cleared when it does
    remote: RemoteRun | None = None  # the run under way on a node
    ran_on: str = ""  # the node's name the last run was on; "" = this machine
    # Finished steps by node id, as that node wrote them: its own paths, so nothing here reads them. They go back to
    # it with the next run, which resumes there.
    node_steps: dict[str, dict[str, Any]] = field(default_factory=dict)


def planned_encode(spec: JobSpec, source: SourceInfo) -> SourceInfo:
    """The encode the video steps will write: cropped/resized size, pixel aspect, the source's frame rate, and the
    encoder's format (AVC, HEVC, ...), so a rule set can check the codec before the encode."""
    path = spec.video_output
    v = source.video
    if v is None:
        return SourceInfo(path=path, name=path.name, video=None)
    width, height = spec.video.output_size(v.width, v.height)
    sar = spec.video.output_sar(v.width, v.height, v.sar) or Fraction(1)
    return SourceInfo(
        path=path,
        name=path.name,
        video=VideoInfo(
            width=width,
            height=height,
            default_duration_ns=v.default_duration_ns,
            sar_num=sar.numerator,
            sar_den=sar.denominator,
            format=spec.encoder.encoder.video_format,
        ),
    )


def spec_inputs(spec: JobSpec) -> JobInputs:
    """The inputs the planner sees: the user's, plus the chapter file AutoQPF will write."""
    if spec.makes_chapters:
        return replace(spec.inputs, chapters=qpf_paths(spec.job_dir).chapters)
    return spec.inputs


def probe_spec(spec: JobSpec, app: AppConfig) -> ProbedInputs:
    """Probe the source (and a reused encode). Slow on network shares: keep the result."""
    probed = probe_inputs(spec.inputs, app)
    if spec.encodes_video:
        probed = replace(probed, encode=planned_encode(spec, probed.source))
    return replace(probed, inputs=spec_inputs(spec))


def replan(spec: JobSpec, probed: ProbedInputs) -> ProbedInputs:
    """A cached probe brought up to date with the spec's video settings (crop, encoder, chapters)."""
    if spec.encodes_video:
        probed = replace(probed, encode=planned_encode(spec, probed.source))
    return replace(probed, inputs=spec_inputs(spec))


def field_scan(spec: JobSpec) -> fieldscan.FieldScan | None:
    """The source's field scan (the index lane's, in its work folder), once there is one."""
    return fieldscan.read(spec.work_dir / fieldscan.REPORT) if spec.encodes_video else None


def auto_field(spec: JobSpec, video: VideoInfo | None) -> str | None:
    """A template's Field: Auto once the source is probed: the source's field scan's fix on the job's settings
    (filters.field_fix: its chain as the only Field step, Apply pulldown and a source filter that can for a flagged
    source), autofield cleared, and what it did for the job's log. A source the scan skips (MediaInfo: progressive,
    no pulldown flags) keeps no Field step. None when nothing is pending, or the scan is still to come."""
    if not spec.autofield:
        return None
    scan = field_scan(spec) if fieldscan.scans(video) else None
    if scan is None and fieldscan.scans(video):
        return None
    spec.autofield = False
    if scan is None:
        return "Field: Auto: no Field step (MediaInfo: progressive, without pulldown flags)"
    said = fieldscan.summary(scan)
    fix = filters.field_fix(scan, video, spec.video)
    if fix is None:
        return f"Field: Auto: {said}, so no Field step"
    before, spec.video = spec.video, fix.apply(spec.video)
    done = [f"the {fix.step.name} step" if fix.step else "no Field step"]
    if fix.pulldown and not before.pulldown:
        done.append("Apply pulldown on")
    if fix.source_filter is not before.source_filter:
        done.append(f"source filter {SOURCE_PLUGINS[fix.source_filter][1]}")
    return f"Field: Auto: {said}: " + ", ".join(done)


def field_issues(spec: JobSpec, video: VideoInfo | None) -> list[Issue]:
    """The Field step's issues (filters.field_issues). A template's Field: Auto waiting for the source's scan blocks:
    the scan decides the step, and a run without it would encode combed or decimated frames the scan would fix."""
    if spec.autofield and fieldscan.scans(video):
        return [
            Issue(
                Severity.BLOCK,
                "video.field_auto",
                "Field: Auto waits for the source's field scan: index the job (Video tab, Scan fields), "
                "or choose a Field step by hand",
            )
        ]
    return filters.field_issues(video, spec.video, field_scan(spec))


def plan_spec(spec: JobSpec, probed: ProbedInputs, rule_set: RuleSet, tools: Tools | None = None) -> Plan:
    """The rule set's plan for the job. With tools, an audio encode whose tools are missing blocks it."""
    plan = plan_job(rule_set, replan(spec, probed), spec.overrides.original_language, spec.overrides)
    plan.inputs = spec.inputs  # what the user gave; generated files aren't inputs
    if tools is not None:
        plan.issues += tool_issues(plan, tools, spec.container(rule_set), rule_set.audio_settings())
    plan.issues += mux_issues(plan, spec.container(rule_set))
    plan.issues += extra_issues(spec, rule_set)
    plan.issues += default_issues(spec, plan)
    plan.issues += naming.issues(spec)
    if spec.encodes_video:
        plan.issues += encoders.issues(spec.encoder, probed.source.video, spec.makes_qpfile)
        plan.issues += options.option_issues(spec.encoder, tools)
        plan.issues += hdr.issues(probed.source.video, spec.encoder, tools, spec.video)
        plan.issues += field_issues(spec, probed.source.video)
        plan.issues += target.issues(spec.encoder, plan, spec.container(rule_set))
    return plan


def track_defaults(spec: JobSpec, probed: ProbedInputs, rule_set: RuleSet) -> dict[str, dict[str, Any]]:
    """What the rule set makes of each planned track with no hand edits, by track key: the track editor's
    starting values, which it saves no override for. A track the rule set leaves out is kept False, with what the
    rule set makes of it once it's kept by hand (its encode and title), so the editor shows that from the moment
    it's ticked; a track missing here is one even a hand keep leaves out."""
    o = spec.overrides
    probed = replan(spec, probed)
    base = Overrides(original_language=o.original_language, copies=list(o.copies))
    plan = plan_job(rule_set, probed, o.original_language, base)
    out: dict[str, dict[str, Any]] = {}

    def record(p: Plan, kept: bool) -> None:
        for a in p.audio:
            if (key := track_key(a.source)) not in out:
                out[key] = {
                    "kept": kept,
                    "title": a.title,
                    "language": a.language,
                    "action": a.action.value,
                    "layout": str(a.out_layout),
                    "bitrate_kbps": a.bitrate_kbps,
                } | ({"default": a.default} if kept else {})
        for s in p.subs:
            if (key := track_key(s.source)) not in out:
                out[key] = {"kept": kept, "title": s.title, "language": s.language} | (
                    {"default": s.default} if kept else {}
                )

    record(plan, True)
    src = probed.source
    left_out = [
        k
        for t in [*src.audio, *probed.external_audio, *src.subs, *probed.external_subs]
        if (k := track_key(t)) not in out
    ]
    if left_out:
        kept = replace(base, tracks={k: TrackOverride(exclude=False) for k in left_out})
        record(plan_job(rule_set, probed, o.original_language, kept), False)
    return out


def track_order(
    spec: JobSpec, probed: ProbedInputs, plan: Plan, rule_set: RuleSet, kind: str, by: SubSort, prefs: SortPrefs
) -> list[str]:
    """The job's audio ("audio": source tracks, added files and copies) or subtitle ("sub") track keys sorted
    (core.subtitle_order) by the language, title and flags each will be written with: a hand edit, else what the
    rule set makes of it. Audio has no forced or SDH tracks: one language keeps its order."""
    from videoforge.core.subtitle_order import SortItem, sort_subs
    from videoforge.core.template import sub_traits

    o = spec.overrides
    auto = track_defaults(spec, probed, rule_set)
    src = probed.source
    if kind == "audio":
        tracks: list = with_copies([*src.audio, *(probed.external_audio if rule_set.external_audio else [])], o.copies)
        prefs = replace(prefs, kinds=False)
    else:
        tracks = [*src.subs, *probed.external_subs]
    items = []
    for t in tracks:
        key = track_key(t)
        ov, a = o.tracks.get(key), auto.get(key, {})
        flags = {}
        if kind != "audio":
            detected, traits = rule_set.detected(t, plan.original_language), sub_traits(t)
            flags = {
                k: bool((ov.flags if ov else {}).get(k, detected.get(k, traits[k])))
                for k in ("forced", "hearing_impaired", "commentary")
            }
        language = (ov.language if ov else None) or a.get("language") or t.language
        title = ov.title if ov and ov.title is not None else a.get("title", t.title)
        items.append(SortItem(key, language, title or "", **flags))
    return sort_subs(items, by, prefs)


def with_sub_order(spec: JobSpec, plan: Plan, subs: list[str]) -> Overrides:
    """The job's overrides with the subtitles in this order, saved as the output order like a track editor
    drag; the audio keeps its order (the saved one, else the plan's)."""
    o, ours = spec.overrides, set(subs)
    audio = [k for k in o.order if k not in ours] if o.order else [track_key(p.source) for p in plan.audio]
    return replace(o, order=audio + subs)
