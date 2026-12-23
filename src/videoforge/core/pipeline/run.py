"""Run one job end to end: its steps (resuming past finished ones), then the rule set's checks.

UI-free: progress, log lines and cancel come in as callables/tokens, so the
server's queue worker and the CLI drive the same code.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import errno
import os
from pathlib import Path
import time
from typing import TYPE_CHECKING
import uuid

from videoforge.core.config import AppConfig
from videoforge.core.execute import process
from videoforge.core.execute.process import Cancelled, CancelToken, LogFn, ToolError
from videoforge.core.job import JobResult, JobSpec, JobState, JobStatus, OutputPolicy, StepRecord, StepRun, StepStatus
from videoforge.core.models import Issue, JobInputs, Plan, Severity, SourceInfo
from videoforge.core.pairing import VIDEO_REUSE_CONTAINERS
from videoforge.core.pipeline.build import build_steps, output_path
from videoforge.core.pipeline.share import Sharing
from videoforge.core.pipeline.steps import Held, ProgressFn, Runner, run_steps
from videoforge.core.probe import ProbeError, probe
from videoforge.core.tools import tool_issues
from videoforge.core.video import hdr, info

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet

Prober = Callable[[Path, str], SourceInfo]

PASS1 = "video.pass1"  # the step JobState.pause_after_pass1 stops after (a 2-pass encode's first)


class _InvalidOutput(Exception):
    pass


def invalid_error(issues: list[Issue], rejected: Path | None, output: Path) -> str:
    """An invalid run's error: how many checks failed and where the file is, not the checks again (they're its
    issues). A rejected candidate is kept under an unpublished name; a reused output stays where it is."""
    n = sum(1 for i in issues if i.severity is Severity.BLOCK)
    failed = f"{n} output check{'s' if n != 1 else ''} failed"
    if rejected is None:
        return failed
    return f"{failed}. The file is kept as {rejected.name} instead of {output.name}"


def _identity(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
        return stat.st_size, stat.st_mtime_ns, stat.st_ino
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class OutputTarget:
    path: Path
    original: tuple[int, int, int] | None

    @classmethod
    def select(cls, base: Path, policy: OutputPolicy, state: JobState) -> OutputTarget:
        path = base
        original = _identity(path)
        own = state.steps.get("mux")
        if original is not None and policy is OutputPolicy.RENAME and not (own and own.outputs_match([path])):
            number = 2
            while original is not None:
                path = base.with_name(f"{base.stem}.{number}{base.suffix}")
                original = _identity(path)
                number += 1
        return cls(path, original)

    @classmethod
    def at(cls, path: Path) -> OutputTarget:
        """The path as it is now, on this machine: another machine's identity of the same file differs."""
        return cls(path, _identity(path))


def existing_output(policy: OutputPolicy, target: OutputTarget, own: StepRecord | None) -> tuple[JobStatus, str] | None:
    """Why a run ends before it starts, by the job's Existing output choice: a file is at the target that isn't the
    job's own last output (own: its mux step's record). None when it may run."""
    output = target.path
    if target.original is None or (own is not None and own.outputs_match([output])):
        return None
    if policy is OutputPolicy.STOP:
        return (
            JobStatus.FAILED,
            f"The output already exists ({output}). Change Existing output on the Output tab to skip, "
            "rename or replace it",
        )
    if policy is OutputPolicy.SKIP:
        return JobStatus.SKIPPED, f"Kept existing output: {output}"
    return None


# What a file system without hard links answers (many network mounts)
_NO_LINKS = {errno.EPERM, errno.EACCES, errno.ENOSYS, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EMLINK}


def place(candidate: Path, target: OutputTarget) -> None:
    """Move a finished file to its target, never over a file the run didn't know of: the target must be as it was
    when the run reserved it. Raises OSError, the candidate left where it is."""
    path = target.path
    if _identity(path) != target.original:
        raise OSError(f"The file at the output path appeared or changed during the run, so it was kept ({path})")
    if target.original is not None:
        candidate.replace(path)
    # An exclusive publication: even a file appearing after the check cannot be overwritten.
    elif os.name == "nt":
        candidate.rename(path)  # Windows rename refuses an existing target
    else:
        try:
            os.link(candidate, path)
        except OSError as ex:
            if ex.errno not in _NO_LINKS:
                raise
            # No hard links here: take the name with an empty file of our own (refused if there is one), then
            # replace that.
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
            try:
                candidate.replace(path)
            except OSError:
                path.unlink(missing_ok=True)
                raise
        else:
            candidate.unlink()


def missing_inputs(spec: JobSpec) -> list[Path]:
    """The user's input files that aren't there (generated files are the steps' business)."""
    return [p for p in spec.inputs.files() if not p.exists()]


def run_job(
    spec: JobSpec,
    plan: Plan,
    rule_set: RuleSet,
    app: AppConfig,
    *,
    state: JobState | None = None,
    log: LogFn | None = None,
    cancel: CancelToken | None = None,
    progress: ProgressFn | None = None,
    on_record: Callable[[StepRecord], None] | None = None,
    on_step: Callable[[StepRun], None] | None = None,
    step_log: Callable[[StepRun, str], None] | None = None,
    runner: Runner = process.run,
    prober: Prober = probe,
    target: OutputTarget | None = None,
) -> JobResult:
    """state.steps (the finished steps of earlier runs) is read and updated; state.run is this
    run's steps (the pipeline's, then Validate), and on_step hears each change to one of them
    (first every step as pending). A step's output lines go to step_log (default: log); with
    app.parallel_audio, audio encodes run alongside the video, so callbacks come from more than
    one thread (one at a time). state.keep (steps to reuse whatever their fingerprint) is used up. Each
    finished step's files are noted in their folders (pipeline/share.py), for other jobs on the source, and
    a step without a record can take another job's identical files (not one in state.redo, used up too).
    The rest of state is set from the result."""
    state = state if state is not None else JobState()
    state.run = []
    log = log or (lambda _line: None)
    on_step = on_step or (lambda _run: None)
    result = _run(
        spec, plan, rule_set, app, state, log, cancel, progress, on_record, on_step, step_log, runner, prober, target
    )
    state.status, state.output, state.issues, state.error = result.status, result.output, result.issues, result.error
    return result


def _failed_step(state: JobState, error: str) -> str:
    """The error, led by the step it happened in (1-based, of all steps)."""
    ordered = list(enumerate(state.run, 1))
    if state.run and state.run[-1].id == "validate" and state.run[-1].status is StepStatus.FAILED:
        ordered.reverse()
    for n, r in ordered:
        if r.status in (StepStatus.FAILED, StepStatus.RUNNING):
            where = f"Step {n}/{len(state.run)} · {r.label}"
            return f"{where}: {error.removeprefix(r.label + ': ')}"
    return error


def _run(
    spec, plan, rule_set, app, state, log, cancel, progress, on_record, on_step, step_log, runner, prober, target
) -> JobResult:
    if plan.blocked:
        reasons = "; ".join(i.message for i in plan.issues if i.severity is Severity.BLOCK)
        return JobResult(plan, JobStatus.SKIPPED, error=reasons)
    missing = missing_inputs(spec)
    if missing:
        return JobResult(plan, JobStatus.FAILED, error="Missing input: " + ", ".join(str(p) for p in missing))
    # a plan made before a tool went missing (warnings, like the split DEE encoders' left-out dialnorm, don't stop it)
    no_tools = [
        i
        for i in tool_issues(plan, app.tools, spec.container(rule_set), rule_set.audio_settings())
        if i.severity is Severity.BLOCK
    ]
    if no_tools:
        return JobResult(plan, JobStatus.FAILED, error="; ".join(i.message for i in no_tools))
    if spec.output_dir is None:
        return JobResult(plan, JobStatus.FAILED, error="No output folder is set. Choose one on the Output tab")
    output = output_path(spec, plan, rule_set, spec.output_dir)
    try:
        target = target or OutputTarget.select(output, spec.output_policy, state)
    except OSError as ex:
        return JobResult(plan, JobStatus.FAILED, error=str(ex))
    output = target.path
    if output.resolve() == spec.inputs.source.resolve():
        return JobResult(
            plan,
            JobStatus.FAILED,
            error=f"The output would overwrite the source ({output}). Change the output name or folder",
        )

    partial = output.with_name(output.name + ".partial")
    if {output.resolve(), partial.resolve()} & {p.resolve() for p in spec.inputs.files()}:
        return JobResult(plan, JobStatus.FAILED, error="The output or its partial file would overwrite a job input")
    work = spec.job_dir
    encoded: dict[int, Path] = {}
    rejected: Path | None = None
    validate = StepRun("validate", "Validate")
    issues = []

    def result(status: JobStatus, **kw) -> JobResult:
        return JobResult(plan, status, work_dir=work, encoded_audio=encoded, **kw)

    try:
        original = target.original
        if _identity(output) != original:
            return result(JobStatus.FAILED, error=f"The output changed after it was reserved ({output})")
        if refused := existing_output(spec.output_policy, target, state.steps.get("mux")):
            return result(refused[0], error=refused[1])

        def validate_output(path: Path) -> None:
            nonlocal issues
            validate.status = StepStatus.RUNNING
            on_step(validate)
            log("== Validate")
            started = time.monotonic()
            # Probe temporary bytes, but validate the intended container/name (e.g. MP4, not .partial).
            found = replace(prober(path, app.tools.mkvmerge), path=output, name=output.name)
            if found.video is None:
                issues = [Issue(Severity.BLOCK, "video.missing", "The output has no video track")]
            else:
                issues = rule_set.validate_output(plan, found)
            if spec.encodes_video:
                issues += hdr.output_issues(plan.source.video, spec.encoder, found, spec.video_output)
                found_info = info.read(work / info.SCRIPT_INFO)
                issues += info.length_issues(plan.source.video, found_info, pulldown=spec.video.pulldown)
            blocking = [i.message for i in issues if i.severity is Severity.BLOCK]
            for issue in issues:
                validate.log(f"{issue.severity.value}: {issue.message}")
            validate.status = StepStatus.FAILED if blocking else StepStatus.DONE
            validate.error, validate.seconds = "; ".join(blocking), round(time.monotonic() - started, 1)
            on_step(validate)
            if blocking:
                raise _InvalidOutput(validate.error)

        def publish(candidate: Path, target: Path) -> None:
            nonlocal rejected
            try:
                validate_output(candidate)
                place(candidate, OutputTarget(target, original))
            except Exception:
                if candidate.exists():
                    rejected = target.with_name(f"{target.stem}.unpublished-{uuid.uuid4().hex[:8]}{target.suffix}")
                    candidate.rename(rejected)
                    log(f"Unpublished output kept for inspection: {rejected}")
                raise

        built = build_steps(spec, plan, rule_set, app, output, publish=publish)
        encoded = built.encoded_audio
        for step in built.stale_edits:
            log(f"Your edit to {step.label} was reset: its settings changed since, so it runs VideoForge's command")
        for step_id in built.edited:
            log(f"{next(s.label for s in built.steps if s.id == step_id)}: runs your edited command")
        state.run = [s.to_run() for s in built.steps] + [validate]
        for r in state.run:
            on_step(r)
        spec.prepare_work_dirs()
        output.parent.mkdir(parents=True, exist_ok=True)

        keep, state.keep = state.keep, []
        redo, state.redo = state.redo, []
        run_steps(
            built.steps,
            state.steps,
            log=log,
            cancel=cancel,
            progress=progress,
            on_record=on_record,
            runner=runner,
            runs=state.run[:-1],
            on_step=on_step,
            step_log=step_log,
            parallel=app.parallel_audio,
            keep=keep,
            share=Sharing.for_job(spec),
            redo=redo,
            hold=lambda step: state.pause_after_pass1 and step.id == PASS1,
        )
        if validate.status is StepStatus.PENDING:  # the final file itself was reused
            validate_output(output)
        return result(JobStatus.DONE, output=output, issues=issues)
    except _InvalidOutput:
        # The issues say why (and the Validate step's error lists them); the error says what became of the file.
        return result(
            JobStatus.INVALID, output=rejected or output, issues=issues, error=invalid_error(issues, rejected, output)
        )
    except Held:
        state.pause_after_pass1 = False  # the next run goes on with pass 2
        return result(JobStatus.PAUSED)
    except Cancelled:
        return result(JobStatus.CANCELLED, error="Cancelled")
    except (ToolError, OSError, ValueError) as e:
        for r in state.run:  # a step that raised outside run_steps (Validate's probe)
            if r.status is StepStatus.RUNNING:
                r.status, r.error = StepStatus.FAILED, str(e)
                on_step(r)
        return result(JobStatus.FAILED, output=rejected, error=_failed_step(state, str(e)))
    finally:
        output.with_name(output.name + ".partial").unlink(missing_ok=True)


def spec_from_plan(plan: Plan, out_dir: Path) -> JobSpec:
    """A job for a plan.json entry: it reuses the plan's encode (no video steps)."""
    inputs = plan.inputs
    if inputs is None:
        if plan.source.path is None:
            raise ValueError("The plan has no source file")
        inputs = JobInputs(
            plan.source.path,
            plan.encode_path,
            [s.source.external_path for s in plan.subs if s.source.external_path],
            plan.chapters_path,
        )
    return JobSpec(inputs=inputs, rule_set=plan.rule_set, overrides=plan.overrides, output_dir=out_dir)


def run_plan(
    plan: Plan,
    out_dir: Path,
    rule_set: RuleSet,
    app: AppConfig,
    *,
    output_policy: OutputPolicy = OutputPolicy.STOP,
    **kwargs,
) -> JobResult:
    """Run a ready-made plan (plan.json; the encode already exists)."""
    spec = spec_from_plan(plan, out_dir)
    spec.output_policy = output_policy
    encode = plan.encode_path
    if (
        not plan.blocked
        and plan.encode_video is None
        and encode is not None
        and encode.suffix.lower() in VIDEO_REUSE_CONTAINERS
        and encode.is_file()
    ):
        # Plans saved before the video track was recorded can still be run directly.
        try:
            video = probe(encode, app.tools.mkvmerge, video_track_id=spec.inputs.encode_track_id).video
        except (ProbeError, OSError, ValueError) as ex:
            return JobResult(plan, JobStatus.FAILED, error=str(ex))
        if video is None:
            return JobResult(plan, JobStatus.FAILED, error=f"No selected video track in {encode.name}")
        plan = replace(plan, encode_video=video)
    return run_job(spec, plan, rule_set, app, **kwargs)
