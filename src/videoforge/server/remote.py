"""A job's run on a node, from this side: it stands in for pipeline/run.py's run_job in the queue.

run_remote sends the job (or finds it again after a restart), then takes in what the node tells: the same log lines,
steps and progress a run here would give, through the same callbacks. The hub decides what only it can know: whether
the output may be written, and, for a node without shared storage, where the uploaded file goes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import time
from typing import TYPE_CHECKING, Any
import uuid

from videoforge.core import custom_audio
from videoforge.core.config import AppConfig
from videoforge.core.execute.process import CancelToken, LogFn
from videoforge.core.job import (
    JobResult,
    JobSpec,
    JobState,
    JobStatus,
    OutputPolicy,
    RemoteRun,
    SentFile,
    StepRecord,
    StepRun,
    StepStatus,
)
from videoforge.core.models import Issue, Plan
from videoforge.core.path_map import JOB, Access, Outgoing
from videoforge.core.pipeline.run import OutputTarget, existing_output, missing_inputs, place
from videoforge.core.pipeline.steps import ProgressFn, Step, StepProgress
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.workdir import work_dir
from videoforge.server.nodes import Inbox, Node, Nodes

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet

logger = logging.getLogger(__name__)
SHARE_LAG = 15.0  # seconds a file the node wrote may take to show here: network shares cache their folders
GONE = 120.0  # seconds a node may be away during a run before the user is told: a dropped connection is back sooner
NODE_MADE = "node"  # the fingerprint of an output record whose steps ran on a node: it matches no step here


class NotEnded(Exception):
    """The run didn't end here: its job isn't done, failed or cancelled."""


class Detached(NotEnded):
    """VideoForge is stopping: the run goes on without it, and is found again on the next start."""


class Lost(NotEnded):
    """The node no longer has the run (it restarted, or never got it): the job goes back in the queue."""


class Away(NotEnded):
    """The node went offline before it got the run: the job goes back in the queue."""


class TakenBack(NotEnded):
    """The user took the job back from a node that's away."""


@dataclass(slots=True)
class Told:
    """What the node said of its run beyond the result, for the job's record."""

    ran: JobSpec | None = None  # the job in the node's own work folders
    script: str | None = None
    versions: dict[str, str] = field(default_factory=dict)


def custom_problem(node_allows: bool, encoders: list[custom_audio.CustomAudioEncoder]) -> str:
    """Why a node won't run the job's custom audio encoders, "" when it does."""
    for e in encoders:
        if problems := e.problems(allow_commands=node_allows):
            return f"{e.label}: {problems[0]}"
    return ""


def cache_key(source: Path) -> str:
    """A source's folder in a node's cache."""
    return work_dir(source, source.parent).name


def cleanup(node: Node, source: Path, nodes: Nodes) -> dict[str, Any]:
    """The work folder a node has for a source, as Nodes.clean asks for it. Raises Unreachable."""
    if node.access is Access.TRANSFER:
        return {"cache": cache_key(source)}
    return {"source": nodes.path_map(node).to_node(source), "tag": node.tag}


def _digest(path: Path) -> str:
    return hashlib.sha256(os.path.normcase(os.path.abspath(path)).encode()).hexdigest()[:8]


def _start_message(
    ref: RemoteRun, node: Node, nodes: Nodes, spec: JobSpec, plan: Plan, state: JobState, app: AppConfig, audio: list
) -> dict[str, Any]:
    if ref.target is None:
        raise ValueError("A run needs an output")
    out = Outgoing(nodes.path_map(node), spec)
    job = out.job(node.tag)
    # Whether the output may be written was settled here (existing_output)
    job.output_policy = OutputPolicy.REPLACE
    return {
        "type": "start",
        "run": ref.run,
        "job": spec.id,
        "name": spec.name,
        "access": node.access.value,
        "rule_set": spec.rule_set,
        "spec": to_json(job, out),
        "plan": to_json(plan, out),
        "target": out(ref.target),
        "replaces": ref.original is not None,
        "inputs": [
            {"name": f.path.name, "digest": _digest(f.path), "size": f.size, "mtime_ns": f.mtime_ns} for f in ref.inputs
        ],
        "steps": state.node_steps.get(node.id) or {},
        "redo": list(state.redo),
        "cache": cache_key(spec.inputs.source),
        "cache_gb": node.cache_gb,
        "custom_audio": [e.to_json() for e in audio],
        "options": {
            "parallel_audio": app.parallel_audio,
            "encoder_priority": app.encoder_priority.value,
            "tool_priority": app.tool_priority.value,
        },
    }


def run_remote(
    node: Node,
    nodes: Nodes,
    spec: JobSpec,
    plan: Plan,
    rule_set: RuleSet,
    app: AppConfig,
    *,
    state: JobState,
    log: LogFn,
    cancel: CancelToken,
    target: OutputTarget | None,
    progress: ProgressFn,
    on_record: Callable[[StepRecord], None],
    on_step: Callable[[StepRun], None],
    step_log: Callable[[StepRun, str], None],
    save: Callable[[], None],
    transfer: Callable[[dict[str, Any] | None], None],
    offline: Callable[[bool], None],
    gone: Callable[[float], None],
    encoders: list[custom_audio.CustomAudioEncoder],
    told: Told,
    run_id: str,
) -> JobResult:
    """run_job on a node, with the queue's callbacks. transfer: a download's or upload's progress; offline: whether
    the node is away; gone: it has been for a while (seconds), once each time. Raises Detached, Lost or TakenBack when
    the run doesn't end here."""
    ref = state.remote
    if ref is None:
        ended = _refusal(spec, plan, target, state)
        if ended is not None:
            _settle(state, ended)
            return ended
        if target is None:
            raise ValueError("A run needs an output")
        state.run = []
        ref = RemoteRun(node.id, run_id, time.time(), target.path, target.original, plan=to_json(plan))
        for path in dict.fromkeys(spec.inputs.files()):
            st = path.stat()
            ref.inputs.append(SentFile(path, st.st_size, st.st_mtime_ns))
        message = _start_message(ref, node, nodes, spec, plan, state, app, encoders)
        json.dumps(message)  # a bug in it is this job's failure, before the node is involved
        if node.access is Access.TRANSFER:
            _partial(ref).unlink(missing_ok=True)  # of an upload given up
            _partial(ref).parent.mkdir(parents=True, exist_ok=True)
        box = nodes.open(ref)
        state.remote, state.ran_on = ref, node.name
        box.save = save
        save()
        log(f"Runs on {node.name}")
    else:
        message = None
        box = nodes.open(ref)
        box.save = save
        log(f"Found again on {node.name}")

    def control() -> dict[str, Any]:
        return {
            "cancel": cancel.cancelled,
            "paused": cancel.paused,
            "priority": cancel.priority.value if cancel.priority else None,
            "pause_after_pass1": state.pause_after_pass1,
        }

    box.control = control
    cancel.listen(lambda: nodes.tell(ref.run))
    if message is not None:
        nodes.keep(node.id, cleanup(node, spec.inputs.source, nodes))
        if not nodes.send(node.id, message | {"control": control()}):
            box.save = None
            raise Away(f"{node.name} went offline")
        # (lost on the way: the node's next hello lacks it)
    else:
        nodes.tell(ref.run)
    keep_partial = False
    try:
        end = _listen(
            box, ref, node, nodes, state, cancel, log, progress, on_record, on_step, step_log, transfer, offline, gone
        )
        if end is None:  # cancelled while the node is away: it stops when it's back
            nodes.drop(ref.run)
            result = JobResult(plan, JobStatus.CANCELLED, error="Cancelled")
        else:
            result = _result(end, ref, node, nodes, spec, plan, told, log)
        if node.id in state.node_steps and not state.node_steps[node.id]:
            del state.node_steps[node.id]
        _settle(state, result)
        state.redo, state.keep = [], []
        if result.status is JobStatus.PAUSED:
            state.pause_after_pass1 = False
        if result.output == ref.target:
            _own(state, result.output)
        return result
    except Detached:
        keep_partial = True
        raise
    finally:
        box.save = None
        if node.access is Access.TRANSFER and not keep_partial:
            with box.lock:
                if ref.uploaded is None:
                    _partial(ref).unlink(missing_ok=True)
                elif ref.uploaded == ref.target:  # published, but the run was given up before it said so
                    _own(state, ref.uploaded)


def _own(state: JobState, output: Path | None) -> None:
    """The output is the job's own file from now on: its next run may replace it, wherever it runs."""
    if output is not None and output.is_file():
        record = StepRecord("mux", NODE_MADE, [output])
        record.capture_outputs()
        state.steps["mux"] = record


def _settle(state: JobState, result: JobResult) -> None:
    state.status, state.output, state.issues, state.error = result.status, result.output, result.issues, result.error


def _refusal(spec: JobSpec, plan: Plan, target: OutputTarget | None, state: JobState) -> JobResult | None:
    """Why the run doesn't start, as run_job would say it."""
    if plan.blocked:
        return JobResult(
            plan, JobStatus.SKIPPED, error="; ".join(i.message for i in plan.issues if i.severity == "block")
        )
    if missing := missing_inputs(spec):
        return JobResult(plan, JobStatus.FAILED, error="Missing input: " + ", ".join(str(p) for p in missing))
    if target is None:
        return JobResult(plan, JobStatus.FAILED, error="No output folder is set. Choose one on the Output tab")
    if target.path.resolve() == spec.inputs.source.resolve():
        return JobResult(plan, JobStatus.FAILED, error=f"The output would overwrite the source ({target.path})")
    if refused := existing_output(spec.output_policy, target, state.steps.get("mux")):
        return JobResult(plan, refused[0], error=refused[1])
    return None


def _listen(
    box: Inbox,
    ref: RemoteRun,
    node: Node,
    nodes: Nodes,
    state: JobState,
    cancel: CancelToken,
    log: LogFn,
    progress: ProgressFn,
    on_record: Callable[[StepRecord], None],
    on_step: Callable[[StepRun], None],
    step_log: Callable[[StepRun, str], None],
    transfer: Callable[[dict[str, Any] | None], None],
    offline: Callable[[bool], None],
    gone: Callable[[float], None],
) -> dict[str, Any] | None:
    """Take in the run's events until its end (returned). None: cancelled while the node is away."""
    away, since, told = False, 0.0, False
    transferring = False
    while True:
        try:
            event = box.events.get(timeout=0.5)
        except queue.Empty:
            if (now_away := not nodes.online(node.id)) != away:
                away, since, told = now_away, time.monotonic(), False
                log(f"{node.name} is {'offline. The run goes on there' if away else 'back'}")
                offline(away)
            if away and cancel.cancelled:
                return None
            if away and not told and (seconds := time.monotonic() - since) >= GONE:
                told = True
                gone(seconds)
            continue
        kind = event.get("kind")
        if kind == "detach":
            raise Detached
        if kind == "taken":
            raise TakenBack
        if "seq" in event and kind != "finished":  # (its end is taken in once the job is saved: it can come again)
            ref.seq = event["seq"]
        if transferring and kind not in ("transfer", "log"):
            transferring = False
            transfer(None)
        if kind == "log":
            run = next((r for r in state.run if r.id == event.get("step")), None) if event.get("step") else None
            if run is not None:
                step_log(run, event["line"])
            else:
                log(event["line"])
        elif kind == "step":
            if run := _take_step(state, event):
                on_step(run)
        elif kind == "steps":
            state.node_steps[node.id] = event["steps"]
            on_record(StepRecord("", ""))
        elif kind == "progress":
            step = Step(event["id"], event["label"])
            progress(
                StepProgress(
                    event["index"],
                    event["total"],
                    step,
                    event["fraction"],
                    event["overall"],
                    event["reused"],
                    event["fps"],
                    event["eta"],
                    event["rest"],
                )
            )
        elif kind == "transfer":
            transferring = True
            transfer(event)
        elif kind == "finished":
            if event.get("steps") is not None:
                state.node_steps[node.id] = event["steps"]
            if event.get("status") == "lost":
                raise Lost(event.get("error") or f"{node.name} no longer has it")
            return event


def _take_step(state: JobState, event: dict[str, Any]) -> StepRun | None:
    """A step's change into the job's list, whose entries stay the same objects through a run."""
    at, new = event["index"], from_json(StepRun, event["step"])
    if at == 0 and new.status is StepStatus.PENDING:
        state.run = []
    if at < 0 or at > len(state.run):
        return None
    if at == len(state.run):
        state.run.append(new)
        return new
    run = state.run[at]
    for name in StepRun.__dataclass_fields__:
        setattr(run, name, getattr(new, name))
    return run


def _result(
    end: dict[str, Any],
    ref: RemoteRun,
    node: Node,
    nodes: Nodes,
    spec: JobSpec,
    plan: Plan,
    told: Told,
    log: LogFn,
) -> JobResult:
    status, output, target = JobStatus(end["status"]), None, ref.target
    if (made := end.get("output")) and target is not None:
        name = str(made["name"])
        if made.get("target"):
            output = target
        elif name and Path(name).name == name:
            output = target.with_name(name)
    told.ran = replace(spec, work_tag=node.tag, work_location=None)
    told.script, told.versions = end.get("script"), end.get("versions") or {}
    encoded = {}
    for n, text in (end.get("encoded_audio") or {}).items():
        head, _, name = str(text).partition("/")
        if head == JOB:
            encoded[int(n)] = told.ran.job_dir / name
    if output is not None and status in (JobStatus.DONE, JobStatus.INVALID):
        deadline = time.monotonic() + SHARE_LAG
        while not output.is_file():
            if nodes.detached:
                raise Detached
            if time.monotonic() > deadline:
                log(f"{node.name} wrote {output}, but it doesn't show here yet")
                break
            time.sleep(0.2)
    return JobResult(
        plan,
        status,
        output,
        from_json(list[Issue], end.get("issues") or []),
        end.get("error") or "",
        spec.job_dir,
        encoded,
    )


# --- files for a node without shared storage ------------------------------------------------


class Conflict(RuntimeError):
    """A file isn't as the run needs it. The node is told, and gives up."""


def _partial(ref: RemoteRun) -> Path:
    if ref.target is None:
        raise Conflict("The run has no output")
    return ref.target.with_name(ref.target.name + ".partial")


def read_input(ref: RemoteRun, n: int, offset: int, length: int) -> bytes:
    """A piece of a run's input. Raises Conflict when the file changed since the run began."""
    f = ref.inputs[n]
    try:
        with open(f.path, "rb") as src:
            st = os.fstat(src.fileno())
            if (st.st_size, st.st_mtime_ns) != (f.size, f.mtime_ns):
                raise Conflict(f"{f.path.name} changed since the job started")
            src.seek(offset)
            return src.read(length)
    except OSError as ex:
        raise Conflict(f"{f.path.name} can't be read ({ex.strerror or ex})") from None


def uploaded_size(box: Inbox) -> int:
    with box.lock:
        try:
            return _partial(box.ref).stat().st_size
        except FileNotFoundError:
            return 0


def write_output(box: Inbox, offset: int, data: bytes) -> int:
    """A piece of the output at offset; its size so far. One sent again (its answer was lost) just lands again."""
    with box.lock:
        partial = _partial(box.ref)
        size = partial.stat().st_size if partial.exists() else 0
        if offset > size:
            raise Conflict(f"The upload has {size} bytes, not {offset}")
        with open(partial, "r+b" if partial.exists() else "w+b") as f:
            f.seek(offset)
            f.write(data)
            f.truncate()
        if offset == 0:
            box.upload_digest, box.upload_size = hashlib.sha256(), 0
        if box.upload_digest is not None and box.upload_size == offset:
            box.upload_digest.update(data)
            box.upload_size += len(data)
        return offset + len(data)


def finish_output(box: Inbox, size: int, sha256: str, rejected: str | None) -> dict[str, Any]:
    """Check the uploaded file and put it in its place, never over one the run didn't know of. {name, error}: an
    output that failed its checks, or found its place taken, is kept under another name."""
    with box.lock:
        ref, partial = box.ref, _partial(box.ref)
        target = ref.target
        if target is None:
            raise Conflict("The run has no output")
        if ref.uploaded is not None:  # asked again: the first answer was lost
            return {"name": ref.uploaded.name, "error": "" if ref.uploaded == target or rejected else _TAKEN}
        found = partial.stat().st_size if partial.exists() else -1
        if found != size:
            raise Conflict(f"The upload has {max(found, 0)} of {size} bytes")
        if box.upload_digest is None or box.upload_size != size:  # VideoForge restarted, or a piece came twice
            digest = hashlib.sha256()
            with open(partial, "rb") as f:
                while piece := f.read(16 * 1024 * 1024):
                    digest.update(piece)
            box.upload_digest, box.upload_size = digest, size
        if box.upload_digest.hexdigest() != sha256:
            partial.unlink()
            box.upload_digest, box.upload_size = None, 0
            raise Conflict("The upload arrived damaged")
        error, original = "", ref.original
        final = target.with_name(f"{target.stem}.unpublished-{uuid.uuid4().hex[:8]}{target.suffix}")
        if rejected is None:
            known = None if original is None else (original[0], original[1], original[2])
            try:
                place(partial, OutputTarget(target, known))
                final = target
            except OSError as ex:
                logger.warning("An uploaded output couldn't be put in its place: %s", ex)
                error = str(ex)
        if final != target:
            partial.rename(final)
        ref.uploaded = final
        if box.save is not None:
            box.save()
        return {"name": final.name, "error": error}


_TAKEN = "The file at the output path appeared or changed during the run, so it was kept"
