"""The job queue: jobs in memory (spec, state, cached probe and plan), persisted in the
store, probed in a small thread pool, and admitted in order by the queue scheduler.

Next to it, the index lane: jobs asked to be indexed get their work folder, script and source
index, one at a time by a thread of its own (alongside a running encode), and nothing else. The
steps are recorded like a run's, so the encode reuses them. Nothing else indexes: the preview opens
only indexed sources, and a template's auto crop waits in the lane and runs after the index. A job
can't be edited while it is being indexed. The lane is kept across restarts, and (a setting) a job
waits while an encode reads its disk, unless it was asked for by itself (Index now).

Pause suspends the running job's tools and the index lane's together, and resume lets them go on (a tool
started meanwhile starts paused; Start resumes too). The Queue's priority choice is the running ones' for the
rest of their run; the next ones get the Settings' again.

Every change is saved and announced on the event hub. An edit replans from the
cached probe (no file access) and clears the last run's outcome, but keeps the
finished steps, so a rerun only redoes what the edit touched.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from functools import partial
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any
import uuid

from videoforge.core import job_file
from videoforge.core.config import AppConfig, Tools
from videoforge.core.custom_audio import CustomAudioEncoder
from videoforge.core.disks import disks, low_space
from videoforge.core.events import EventBus, IndexFinished, JobFinished, JobStarted, NodeOffline, QueueFinished
from videoforge.core.execute import process
from videoforge.core.execute.control import Priority
from videoforge.core.execute.mux import MuxSettings, extra_container
from videoforge.core.execute.process import Cancelled, CancelToken, ToolError
from videoforge.core.idle import IN_USE, RESUME_IDLE, IdleStart, idle_seconds
from videoforge.core.job import (
    STEP_TAIL,
    JobResult,
    JobSpec,
    JobState,
    JobStatus,
    OutputPolicy,
    RunMade,
    StepRecord,
    StepRun,
    StepStatus,
    auto_field,
    clean_label,
    clean_output_name,
    plan_spec,
    probe_spec,
)
from videoforge.core.jobs import ProbedInputs, external_tracks
from videoforge.core.models import (
    AudioMatch,
    Issue,
    JobInputs,
    Overrides,
    Plan,
    Severity,
    SubTrack,
    TemplateSubs,
    VideoInfo,
    track_key,
)
from videoforge.core.naming import NamePolicy
from videoforge.core.notify import Sender, send as notify_send
from videoforge.core.original import find_original
from videoforge.core.path_map import Access, Outgoing, Unreachable
from videoforge.core.pipeline import claims, crfsearch, edits, optimize
from videoforge.core.pipeline.build import (
    JobSteps,
    auto_crop,
    build_steps,
    field_scan_steps,
    index_steps,
    indexed,
    job_output,
    output_path,
    script_reads,
    source_rpu,
)
from videoforge.core.pipeline.reuse import ReuseOffer, reuse_offers
from videoforge.core.pipeline.run import PASS1, OutputTarget, missing_inputs, run_job
from videoforge.core.pipeline.sample import PERCENTS, QUICK, amount, finish, prepare_steps, sample_steps
from videoforge.core.pipeline.share import Sharing
from videoforge.core.pipeline.steps import ProgressFn, Step, StepProgress, run_steps
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.record import JsonLines, RunRecorder, event, used_tools
from videoforge.core.rule_set import RuleSet
from videoforge.core.subtitle_order import SortPrefs
from videoforge.core.template import CropMode, Template, apply_audio, apply_subs, template_choice
from videoforge.core.tools import versions as tool_versions
from videoforge.core.video import burn as burn_in
from videoforge.core.video.metrics import NO_GPU, Gpu, Screen
from videoforge.core.video.script import ffms2_index
from videoforge.core.video.settings import Crop, EncoderSettings, FilterCategory, FilterStep, VideoSettings
from videoforge.core.workdir import WorkLocation, clean_job_dir, clean_work_dir, plain_work_path
from videoforge.server.concurrency import Concurrency, RunPaths, encoder_type
from videoforge.server.events import EventHub
from videoforge.server.nodes import LOCAL, LOCAL_NAME, Link, Node, Nodes
from videoforge.server.remote import (
    Detached,
    Lost,
    NotEnded,
    TakenBack,
    Told,
    cleanup,
    custom_problem,
    run_remote,
)
from videoforge.server.settings import WORK_ROOT
from videoforge.server.store import Store
from videoforge.server.takes import output_resolution

LOG_LINES = 5000
STEP_LINES = 3000  # per step, in memory
_PROGRESS_INTERVAL = 0.25  # seconds between progress events per job
_ETA_AFTER = (0.01, 5.0)  # a job's time left is guessed once this run moved overall this far, for this long
logger = logging.getLogger(__name__)
LANE_SETTING = "index_lane"  # the store's record of the lane: job ids in order, the one being indexed first
SCHEDULE_SETTING = "scheduled_start"  # the store's record of Start at: epoch seconds, or None
# A scheduled start found this late (the computer slept through it) is dropped, not run: a queue starting
# out of the blue hours later is worse than one that didn't start. One found past at launch is always dropped.
SCHEDULE_GRACE = 600.0
IDLE_SETTING = "idle_start"  # the store's IdleStart rule
MAX_GROUP_NAME = 80


def clean_group_name(name: object) -> str:
    """A queue group's name as given, trimmed: 1 to MAX_GROUP_NAME characters (two groups may share one)."""
    text = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(text) <= MAX_GROUP_NAME:
        raise ValueError(f"A group name is 1 to {MAX_GROUP_NAME} characters")
    return text


_OUTFILE = ("outfile.shared", "outfile.exists", "outfile.missing")  # JobQueue._refresh_outputs' issue codes


def _same_file(path: Path | None) -> str:
    """A path as the file system compares it (Windows: case-insensitive), without touching the disk."""
    return os.path.normcase(os.path.abspath(path)) if path is not None else ""


VIDEO_STEPS = frozenset({"video", "video.pass1", "video.pass2"})  # pipeline/build.py's video encodes
DONE_STEPS = frozenset({StepStatus.DONE, StepStatus.REUSED})


def _video_only(e: Entry) -> bool:
    """The run is in its video encode and nothing else: no audio encode beside it, no demux, index or mux. The
    steps before the video (the audio encodes among them, which start on their own threads) are all finished."""
    runs = list(e.state.run)
    at = next((n for n, r in enumerate(runs) if r.id in VIDEO_STEPS and r.status is StepStatus.RUNNING), None)
    return (
        at is not None
        and all(r.status in DONE_STEPS for r in runs[:at])
        and not any(r.status is StepStatus.RUNNING and r.id not in VIDEO_STEPS for r in runs[at:])
    )


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:  # an unreachable share
        return False


DEFAULT_NODE = "default_node"  # the store's: where new jobs run
MAX_LOST = 3  # runs in a row a node may lose before the job fails: something in it takes the node down


class JobView(StrEnum):
    """What the queue shows for a job."""

    PROBING = "probing"
    ERROR = "error"  # the probe failed
    CROPPING = "cropping"  # detecting the crop (a template's auto crop)
    INDEXING = "indexing"  # the index lane is on it
    SAMPLING = "sampling"  # the index lane runs its test encode (core/pipeline/sample.py)
    SCANNING = "scanning"  # the index lane runs its field scan (core/video/fieldscan.py)
    INDEX_QUEUED = "index-queued"  # waiting in the index lane
    READY = "ready"
    WARN = "warn"
    BLOCKED = "blocked"
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    INVALID = "invalid"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    PAUSED = "paused"  # stopped after pass 1 on purpose; Run goes on with pass 2


class Busy(RuntimeError):
    """The job is queued or running, so it can't be edited or removed."""


class _GiveWay(Exception):
    """A try of the optimizer is done and other jobs wait in the index lane."""


class _Unchanged(StrEnum):
    VALUE = "unchanged"


@dataclass(eq=False)
class Entry:
    spec: JobSpec
    state: JobState
    probed: ProbedInputs | None = None
    plan: Plan | None = None
    probe_error: str = ""
    probing: bool = False
    cropping: bool = False
    queued: bool = False
    running: bool = False
    index_queued: bool = False
    indexing: bool = False
    index_on_probe: bool = False  # a new job: the index lane takes it once it is probed (auto_index)
    crop_pending: bool = False  # the lane detects the crop after indexing (a template's auto crop)
    queue_after_crop: bool = False  # queued with its auto crop pending: the lane crops it first, then it's queued
    index_now: bool = False  # asked for by itself (Index now): doesn't wait for an encode on its disk
    index_held: bool = False  # waiting in the lane while an encode reads its disk
    index_error: str = ""
    crop_error: str = ""  # why the lane's auto crop failed: the job keeps the crop it had
    index_wait_reason: str = ""
    sample_percent: int | None = None  # in the lane for a test encode of this much of the video
    sampling: bool = False  # the lane runs its test encode (indexed by now: the preview opens)
    # The lane runs its field scan (indexed by now: the preview opens, and it can be edited, since the scan
    # doesn't read its settings; not runnable until it's done, as for a test encode)
    scanning: bool = False
    sample_error: str = ""
    # the lane's sample is a CRF search for it (core/pipeline/crfsearch.py), or the optimizer (optimize.py)
    search: crfsearch.Target | optimize.Goal | None = None
    search_error: str = ""
    optimize_error: str = ""
    gave_way: bool = False  # its optimizer stopped for other jobs in the lane, and goes on after them (_search)
    # Held by whatever may build the source's index: the index lane, auto-crop, and a preview request
    # for a clip the preview worker doesn't hold yet. Two processes never index one source at once.
    # Every job on the source shares it (JobQueue._attach): they share the work folder.
    source_lock: threading.Lock = field(default_factory=threading.Lock)
    progress: dict[str, Any] | None = None
    log: deque[str] = field(default_factory=lambda: deque(maxlen=LOG_LINES))
    # The last run's output per step (in memory; state.run keeps only each step's tail).
    step_lines: dict[str, deque[str]] = field(default_factory=dict)
    event_seq: int = 0  # log/step snapshot boundary, per job and server lifetime
    # The queue group it's shown in (JobQueue._groups), "" for none. A group's jobs are always next to each
    # other in the queue order (JobQueue._normalize_groups). A queue matter only: not in the spec or job file.
    group: str = ""
    # The labels of the steps whose command edit (spec.command_edits) was dropped since the user last looked:
    # the job's settings changed their command
    edits_reset: list[str] = field(default_factory=list)
    node: str = ""  # the machine it's to run on (server/nodes.py), "" for any. A queue matter, like the group
    # Why this machine can't run it though a node could: the plan is then made without this machine's tools
    local_problem: str = ""
    offline: bool = False  # running on a node that's away
    lost: int = 0  # runs in a row whose node lost them
    # Per node: what _unable found, and what it was found with (it's asked for each time the queue looks around)
    able: dict[str, tuple[Any, Any, Any, str]] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def source_video(self) -> VideoInfo | None:
        """The source's video as probed (None before the probe)."""
        if self.plan is not None:
            return self.plan.source.video
        return self.probed.source.video if self.probed is not None else None

    @property
    def burn(self) -> SubTrack | None:
        """The subtitle track the job burns into its video (None before the plan)."""
        return self.plan.burn if self.plan is not None else None

    @property
    def busy(self) -> bool:
        return self.queued or self.running

    @property
    def past_pass1(self) -> bool:
        """Running, and its video's pass 1 is done (or reused) in this run: too late to pause after it."""
        return self.running and any(
            r.id == PASS1 and r.status in (StepStatus.DONE, StepStatus.REUSED) for r in self.state.run
        )

    @property
    def runnable(self) -> bool:
        return (
            self.plan is not None
            and not self.plan.blocked
            and not self.busy
            and not self.cropping
            and not self.indexing
            and not self.sampling
            and not self.scanning
            and not self.crop_pending
        )

    @property
    def status(self) -> JobView:
        if self.running:
            return JobView.RUNNING
        if self.queued:
            return JobView.QUEUED
        if self.indexing:
            return JobView.INDEXING
        if self.sampling:
            return JobView.SAMPLING
        if self.scanning:
            return JobView.SCANNING
        if self.index_queued:
            return JobView.INDEX_QUEUED
        if self.state.status is not None:
            return JobView(self.state.status.value)
        if self.probe_error:
            return JobView.ERROR
        if self.cropping:
            return JobView.CROPPING
        if self.plan is None:
            return JobView.PROBING
        if self.plan.blocked:
            return JobView.BLOCKED
        if any(i.severity is Severity.WARN for i in self.plan.issues):
            return JobView.WARN
        return JobView.READY


@dataclass
class ActiveRun:
    entry: Entry
    token: CancelToken
    kind: str
    paths: RunPaths
    target: OutputTarget | None
    node: Node
    plan: Plan | None
    error: str = ""
    status: JobStatus = JobStatus.FAILED
    ended: NotEnded | None = None  # a run on a node that didn't end here


@dataclass
class Services:
    """The slow core calls the queue makes; tests swap in fakes."""

    probe: Callable[[JobSpec, AppConfig], ProbedInputs] = probe_spec
    run: Callable[..., JobResult] = run_job
    detect_crop: Callable[[JobSpec], Crop] | None = None  # reads the source (VapourSynth)
    release_preview: Callable[[list[str]], None] | None = None  # frees the jobs' preview clips (their open files)
    runner: Callable[..., None] = process.run  # the index lane's tool runner
    versions: Callable[[Tools, Sequence[str]], dict[str, str]] | None = tool_versions  # for job records
    send_notification: Sender = notify_send  # one message to one Apprise URL
    idle_seconds: Callable[[], float | None] = idle_seconds  # since the last input; None where unreadable
    find_gpu: Callable[[str, str], Gpu] | None = None  # for CVVDP: metrics.find_gpu; None: no CVVDP
    list_gpus: Callable[[str], tuple[tuple[Gpu, ...], str]] | None = None  # to pick from: metrics.list_gpus


class JobQueue:
    def __init__(
        self,
        app: AppConfig,
        rule_sets: Callable[[str], RuleSet],
        store: Store,
        events: EventHub,
        services: Services | None = None,
        probe_workers: int = 2,
        queue_events: JsonLines | None = None,
        bus: EventBus | None = None,
        records_dir: Path | None = None,
        nodes: Nodes | None = None,
    ) -> None:
        self.app, self.rule_sets, self.store, self.events = app, rule_sets, store, events
        self.nodes = nodes or Nodes(store, events)
        self.nodes.changed = self._queue_changed  # a machine came, went, or was set up otherwise
        self.custom_audio: list[CustomAudioEncoder] = []  # Settings' own encoders: a node is sent the ones it needs
        self.services = services or Services()
        self.queue_events = queue_events  # every job's events in one stream (core/record.py)
        self.records_dir = records_dir  # where a deleted work folder's records go (app.delete_work_dir)
        # What a run did, for notifications, actions and plugins (core/events.py); the hub above is the browser's.
        self.bus = bus or EventBus()
        self._entries: dict[str, Entry] = {}
        self._source_locks: dict[str, threading.Lock] = {}  # per work folder (Entry.source_lock)
        self._tool_sources: set[str] = set()  # work folders Tools › Batch index is indexing (claim_source)
        self._removed: dict[str, tuple[Entry, int]] = {}  # last 100 removals, undo until server restart
        self._order: list[str] = []
        self._groups: dict[str, str] = {}  # queue groups: name by id (a batch shown together, e.g. a season)
        self._lock = threading.RLock()
        self._probes = ThreadPoolExecutor(max_workers=probe_workers, thread_name_prefix="probe")
        self._worker: threading.Thread | None = None
        self._active = False  # a worker owns the queue; cleared (under the lock) when it decides to stop
        self._runs: dict[str, ActiveRun] = {}  # insertion order is admission order
        self._gone: set[str] = set()  # nodes the user was told are away (_node_gone), until they're back
        self._admission = threading.Condition(self._lock)
        self.concurrency = Concurrency.model_validate(store.get_global("concurrency", {}))
        self._waiting: dict[str, str] = {}
        self._lane_paths: RunPaths | None = None
        self._sample_kind: str | None = None
        self._stop_after_current = False
        self._closing = False  # shutdown() began: a job starting now is cancelled at once
        self._paused = False  # pause(): the running job's and the index lane's tools are suspended
        self._scheduled: float | None = None  # schedule_start(): when the queue starts, epoch seconds
        self._missed_start: float | None = None  # a scheduled start that was dropped, until the user's seen it
        self._scheduler: threading.Thread | None = None
        self._schedule_wake = threading.Event()
        self.schedule_tick = 15.0  # seconds between the scheduler's looks at the clock (it may sleep, or change)
        self.idle_start = IdleStart.model_validate(store.get_global(IDLE_SETTING) or {})
        self.idle_supported = False  # load() asks: whether this machine's input time can be read
        self._idle_run = False  # the running queue was started by idle_start (pause_in_use applies to it)
        self._idle_paused = False  # ... and is paused because the computer's in use
        self._indexer: threading.Thread | None = None
        self._index_active = False  # the lane's thread is working; cleared (under the lock) when it decides to stop
        self._index_order: list[str] = []  # the lane's jobs, in the order they're indexed
        self._index_cancel: CancelToken | None = None
        self._index_wake = threading.Event()
        self.index_waits_for_disk = True  # the lane holds a job back while an encode reads its disk
        self.index_during_video = True  # ... but not while the encode only encodes video (a slow, light read)
        self.cvvdp_screen = Screen.MONITOR  # what CVVDP looks at the picture on
        self.cvvdp_choice = ""  # the GPU quality scores measure CVVDP on, by name; "": the fastest
        self.sample_quality = False  # a test encode measures its quality (SSIMULACRA2, XPSNR, CVVDP) after it
        self.auto_index = True  # a new job goes in the index lane once probed
        burn_in.in_use = self._placed_in_use  # pruning placed subtitles keeps this queue's (one queue per app)
        self.auto_crop = True  # ... and its crop is detected (after the index; a template's fixed crop stays)
        # Settings' word on the name template's switches, by rule set id (NamePolicy): what a job takes with a
        # template or its rule set's defaults; its own Output tab edits come after.
        self.name_policies: dict[str, NamePolicy] = {}
        self.sub_sort = SortPrefs()  # Settings' subtitle sort: languages first, by kind

    def _name_by_policy(self, spec: JobSpec) -> None:
        """The job's naming switches as Settings has them for its rule set, over its template's."""
        if (policy := self.name_policies.get(spec.rule_set)) is not None:
            spec.mux = policy.apply(spec.mux)

    # --- state ---------------------------------------------------------------------

    def entries(self) -> list[Entry]:
        with self._lock:
            return [self._entries[i] for i in self._order]

    def get(self, job_id: str) -> Entry:
        with self._lock:
            return self._entries[job_id]

    @property
    def running(self) -> bool:
        return self._active

    def queue_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "active_ids": list(self._runs),
                "waiting": dict(self._waiting),
                "current": next(iter(self._runs), None),
                "stop_after_current": self._stop_after_current,
                "scheduled_start": self._scheduled,  # epoch seconds, or None
                "missed_start": self._missed_start,  # a scheduled start that was dropped (dismiss_missed_start)
                "idle_start": self.idle_start.model_dump(),
                "idle_supported": self.idle_supported,
                "idle_paused": self._idle_paused,  # paused by idle_start's pause_in_use, resumes by itself
                "paused": self._paused,
                "priority": next((t.priority for t in self._tokens()), None),  # the Queue's choice, while running
                "queued": sum(e.queued for e in self.entries()),
                "indexing": next((e.id for e in self.entries() if e.indexing), None),
                "sampling": next((e.id for e in self.entries() if e.sampling), None),
                "scanning": next((e.id for e in self.entries() if e.scanning), None),
                "index_queued": sum(e.index_queued for e in self.entries()),
                "index_held": sum(
                    e.index_queued and e.index_held for e in self.entries()
                ),  # of those, waiting for a disk
            }

    def _save(self, e: Entry) -> None:
        try:
            interrupted = self._closing and e.id in self._runs and e.state.status is JobStatus.CANCELLED
            running = e.running or interrupted
            self.store.save_job(e.spec, e.state, queued=e.queued, running=running, group=e.group, node=e.node)
        except sqlite3.ProgrammingError:
            # The store closed after a shutdown that stopped waiting for this job: the store keeps it as
            # running, so the next start queues it again, as after a crash.
            if not self._closing:
                raise

    def _changed(self, e: Entry) -> None:
        self.events.publish("job", id=e.id, status=e.status.value)

    def _queue_changed(self) -> None:
        with self._admission:
            self._admission.notify_all()
            self.events.publish("queue", **self.queue_state())

    def rule_set(self, e: Entry) -> RuleSet:
        return self.rule_sets(e.spec.rule_set)

    def _attach(self, e: Entry) -> None:
        """Under the lock: e shares its source's lock with the other jobs on the source."""
        e.source_lock = self._source_locks.setdefault(_same_file(e.spec.work_dir), threading.Lock())

    def _siblings(self, e: Entry) -> list[Entry]:
        """Under the lock: other variants sharing the source's work folder."""
        folder = _same_file(e.spec.work_dir)
        return [o for o in self._entries.values() if o is not e and _same_file(o.spec.work_dir) == folder]

    @property
    def work_root(self) -> Path | None:
        root = self.store.get_global(WORK_ROOT)
        return Path(root) if root else None

    def new_work_location(self, subfolder: str = "") -> WorkLocation | None:
        if (root := self.work_root) is not None:
            pid, name = self.store.active_profile()
            return WorkLocation.for_profile(root, name, pid, subfolder)
        return None

    # --- loading and adding ----------------------------------------------------------

    def load(self) -> None:
        """Jobs from the store; a job the server stopped in the middle of is queued again, unless it runs on a
        node (it went on there: _found_again), and the index lane goes on where it stopped (a job stopped
        mid-index is indexed again)."""
        groups = self.store.load_groups()
        with self._lock:
            self._groups = groups
        found: list[ActiveRun] = []
        for stored in self.store.load_jobs():
            e = Entry(stored.spec, stored.state, queued=stored.queued or stored.running)
            e.group = stored.group if stored.group in groups else ""
            e.node = stored.node if self.nodes.find(stored.node) else ""
            run = self._found_again(e) if stored.running else None
            if run is not None:
                e.queued, e.running = False, True
                found.append(run)
            elif stored.running:
                e.state.remote = None
                e.state.status = None
                e.state.error = (
                    "Interrupted: the server stopped during this job; it resumes after its last finished step"
                )
            with self._lock:
                self._attach(e)
                self._entries[e.id] = e
                self._order.append(e.id)
                if run is not None:
                    self._runs[e.id] = run
            self._save(e)
        for run in found:
            self._launch(run)
        with self._lock:  # repairs a group split up or left empty (an older version, a crash)
            if self._normalize_groups():
                self.store.reorder(self._order)
        lane = [i for i in self.store.get_global(LANE_SETTING) or [] if i in self._entries]
        logger.info(
            "%d job(s) loaded, %d queued, %d to index",
            len(self._entries),
            sum(e.queued for e in self._entries.values()),
            len(lane),
        )
        with self._lock:  # every job is probing until this returns, so the lane takes none before its order is set
            self.probe([e.id for e in self.entries()])
            if lane:
                self.index(lane)
                self._index_order = [i for i in lane if i in self._index_order] + [
                    i for i in self._index_order if i not in lane
                ]
                self._save_lane()
        self.idle_supported = self.services.idle_seconds() is not None
        if self.idle_start.enabled:
            if self.idle_supported:
                logger.info("Start when idle: on (%d min)", self.idle_start.minutes)
                self._wake_scheduler()
            else:
                logger.warning("Start when idle is on, but this system's idle time can't be read: it won't start")
        if (at := self.store.get_global(SCHEDULE_SETTING)) is not None:
            if at > time.time():
                logger.info("Queue scheduled to start at %s", _clock(at))
                self._arm_schedule(at)
            else:  # the app wasn't running then: dropped, and the user is told
                logger.warning("Scheduled start at %s passed while VideoForge was closed: not started", _clock(at))
                with self._lock:
                    self._missed_start = at
                    self.store.set_global(SCHEDULE_SETTING, None)

    def add(
        self,
        found: Iterable[JobInputs],
        rule_set_id: str,
        *,
        original_language: str | None = None,
        output_dir: Path | None = None,
        output_beside_source: bool = False,
        video: VideoSettings | None = None,
        encoder: EncoderSettings | None = None,
        template: Template | None = None,
        replace_existing: Iterable[str] = (),
        subs_default: TemplateSubs | None = None,
        auto_index: bool | None = None,
        auto_crop: bool | None = None,
        group_name: str | None = None,
        work_location: WorkLocation | None | _Unchanged = _Unchanged.VALUE,
        node: str | None = None,
    ) -> tuple[list[Entry], list[str]]:
        """One job per matched source, starting from the rule set's video and mux defaults, or the template,
        then the given settings; subs_default (Settings' subtitle rules) for a job its template sets none for
        (unless the rule set picks tracks by its own rules).
        A source already in the queue is kept unless its exact job ID is explicitly replaced.
        auto_index / auto_crop override Settings' for this batch (None: the setting).
        group_name: the new jobs go in a queue group of that name, when there are two or more.
        output_beside_source: each job's output folder is its source's folder (output_dir is not used).
        node: the machine the new jobs run on, "" for any (None: default_node).
        Returns (new jobs, names skipped because they are busy)."""
        if group_name is not None:
            group_name = clean_group_name(group_name)
        node = self.default_node if node is None else self._machine(node)
        rule_set = self.rule_sets(rule_set_id)
        index_new = self.auto_index if auto_index is None else auto_index
        crop_new = self.auto_crop if auto_crop is None else auto_crop
        replacements = set(replace_existing)
        if isinstance(work_location, _Unchanged):
            work_location = self.new_work_location(template.work_subfolder if template else "")
        added, skipped = [], []
        with self._lock:
            for inputs in found:
                existing = self._find_source(inputs.source, work_location)
                if existing is not None:
                    if existing.id not in replacements or existing.busy or existing.indexing or existing.scanning:
                        skipped.append(existing.spec.name)
                        continue
                    if not self.remove([existing.id]):
                        skipped.append(existing.spec.name)
                        continue
                v, enc = rule_set.video_defaults()
                spec = JobSpec(
                    inputs=inputs,
                    rule_set=rule_set_id,
                    overrides=Overrides(original_language=original_language),
                    video=v,
                    encoder=enc,
                    mux=rule_set.mux_defaults(),
                    output_dir=inputs.source.parent if output_beside_source else output_dir,
                    work_location=work_location,
                )
                if template is not None:
                    template.apply(spec)
                self._name_by_policy(spec)
                if (
                    crop_new
                    and not video
                    and spec.encodes_video
                    and (template is None or template.crop_mode is not CropMode.FIXED)
                ):
                    spec.autocrop = True
                if spec.subs_template is None and subs_default is not None and not rule_set.picks_tracks:
                    spec.subs_template = _copy(subs_default)
                if video:
                    spec.video = _copy(video)
                    spec.autofield = False  # its Field steps are the given settings'
                if encoder:
                    spec.encoder = _copy(encoder)
                e = Entry(spec, JobState(), index_on_probe=index_new and not video and spec.encodes_video, node=node)
                with self._lock:
                    self._attach(e)
                    self._entries[e.id] = e
                    self._order.append(e.id)
                self._save(e)
                added.append(e)
                self.events.publish("job.added", id=e.id)
        if group_name is not None and len(added) > 1:
            self.group([e.id for e in added], group_name)
        self.probe([e.id for e in added])
        return added, skipped

    def save_job_file(self, e: Entry) -> Path | None:
        """The job's file (core/job_file.py) in its folder in the work folder, as the job is now; None when it
        can't be written (never fatal)."""
        try:
            return job_file.write(e.spec)
        except OSError as ex:
            logger.warning("%s: job file not written (%s)", e.spec.name, ex)
            return None

    def import_jobs(self, paths: Iterable[Path]) -> tuple[list[Entry], list[dict[str, str]]]:
        """Add the jobs saved in job files (a file, a job folder, or a source's work folder: every job in it),
        exactly as they were: their own settings, no template or default applied, a new id. A job whose source
        already has a job with that label is left out. Returns (new jobs, [{path, reason}] for the ones not added)."""
        added: list[Entry] = []
        left: list[dict[str, str]] = []
        for given in paths:
            try:
                files = job_file.find(given)
            except OSError as ex:
                left.append({"path": str(given), "reason": f"Not found ({ex.strerror or ex})"})
                continue
            if not files:
                left.append(
                    {"path": str(given), "reason": f"No {job_file.FILE_NAME} in this folder or the folders in it"}
                )
            for file in files:
                try:
                    spec = job_file.read(file)
                    self.rule_sets(spec.rule_set)  # a rule set this install doesn't have
                except (ValueError, OSError, KeyError, LookupError) as ex:
                    left.append({"path": str(file), "reason": str(ex)})
                    continue
                with self._lock:
                    twin = next(
                        (
                            o
                            for o in self._entries.values()
                            if _same_file(o.spec.inputs.source) == _same_file(spec.inputs.source)
                            and o.spec.label.lower() == spec.label.lower()
                            and _same_file(o.spec.job_dir.parent) == _same_file(spec.job_dir.parent)
                        ),
                        None,
                    )
                    if twin is not None:
                        left.append({"path": str(file), "reason": f"{twin.spec.name} is already in the queue"})
                        continue
                    e = Entry(spec, JobState(), node=self.default_node)
                    self._attach(e)
                    self._entries[e.id] = e
                    self._order.append(e.id)
                    self._save(e)
                added.append(e)
                self.events.publish("job.added", id=e.id)
        self.probe([e.id for e in added])
        return added, left

    def _find_source(self, source: Path, location: WorkLocation | None = None) -> Entry | None:
        """A queued job on this source in the requested workspace."""
        key = _same_file(source)
        group = _same_file(location.group if location else None)
        return next(
            (
                e
                for e in self.entries()
                if _same_file(e.spec.inputs.source) == key
                and _same_file(e.spec.work_location.group if e.spec.work_location else None) == group
            ),
            None,
        )

    def duplicate(self, ids: Iterable[str]) -> list[Entry]:
        """A copy of each job, right after it: same source and settings, with a label of its own so it writes
        its own file and has its own folder. It starts with the job's records of the source's shared files (the
        index), and its run links the job's files it would make the same way (pipeline/share.py): an unchanged
        video or audio encode. It makes the rest."""
        copies: list[Entry] = []
        with self._lock:
            for job_id in dict.fromkeys(ids):
                e = self._entries.get(job_id)
                if e is None:
                    continue
                spec = _copy(e.spec)
                spec.id, spec.label = uuid.uuid4().hex[:12], self._free_label(e)
                shared = e.spec.work_dir
                steps = {  # (a run may be adding to them)
                    k: _copy(v) for k, v in dict(e.state.steps).items() if all(p.parent == shared for p in v.outputs)
                }
                c = Entry(spec, JobState(steps=steps), probed=_copy(e.probed), probing=e.probed is None)
                c.group = e.group  # right after the job, so in its group
                c.node = e.node
                self._attach(c)
                self._entries[c.id] = c
                self._order.insert(self._order.index(e.id) + 1, c.id)
                self._replan(c)
                if self._claim_lane(c):
                    self.index([c.id])
                self._save(c)
                copies.append(c)
            if copies:
                self.store.reorder(self._order)
        for c in copies:
            self.events.publish("job.added", id=c.id)
        self.probe([c.id for c in copies if c.probing])
        return copies

    def _free_label(self, e: Entry) -> str:
        """Under the lock: a label no job on e's source has: "v2", "v3"... or the job's own with "-2", "-3"...
        A copy's copy goes on with the series (v2 -> v3, dubbed-2 -> dubbed-3)."""
        taken = {o.spec.label.lower() for o in [e, *self._siblings(e)]}
        base = re.sub(r"-\d+$", "", e.spec.label)
        base = "" if re.fullmatch(r"v\d+", base, re.IGNORECASE) else base
        n = 2
        while (label := f"{base}-{n}" if base else f"v{n}").lower() in taken:
            n += 1
        return label

    # --- probing and planning --------------------------------------------------------

    def probe(self, ids: Iterable[str]) -> None:
        with self._lock:
            for job_id in ids:
                e = self.get(job_id)
                if e.running and e.plan is not None:  # (one found again on a node after a restart has none yet)
                    continue
                e.probing, e.probe_error, e.probed, e.plan = True, "", None, None
                self._changed(e)
                self._probes.submit(self._probe, e, replace(e.spec))

    def _probe(self, e: Entry, spec: JobSpec) -> None:
        try:
            probed = self.services.probe(spec, self.app)
        except Exception as ex:  # shown on the job
            with self._lock:
                if spec.inputs is not e.spec.inputs:
                    return  # a newer probe is reading the changed inputs
                e.probing, e.probe_error = False, f"{type(ex).__name__}: {ex}"
                if e.queued:
                    e.queued = False
                    self._save(e)
            self._log(e, f"Probe failed: {e.probe_error}")
            logger.warning("%s: probe failed: %s", e.spec.name, e.probe_error)
        else:
            with self._lock:
                if spec.inputs is not e.spec.inputs:
                    return
                e.probing, e.probed = False, probed
                if self._apply_tracks(e):
                    self._save(e)
                self._replan(e)
                if e.queued and e.plan is None:
                    e.queued = False
                    self._save(e)
                # in its queue place: probes finish out of order (two at once), the lane still goes top to bottom
                if self._claim_lane(e):
                    self.index([e.id], in_order=True)  # under the lock: the job never shows ready in between
                elif e.index_on_probe:
                    self.index([e.id], in_order=True)
                e.index_on_probe = False
        self._changed(e)
        self._index_wake.set()
        self._queue_changed()

    def _apply_tracks(self, e: Entry) -> bool:
        """Under the lock: a template's pending audio and subtitles become the job's overrides once its
        tracks are known. A rule set without a track editor chooses tracks by its own rules, so there
        they're dropped."""
        s = e.spec
        if (s.audio_template is None and s.subs_template is None) or e.probed is None:
            return False
        if self.rule_set(e).track_editor:
            if s.audio_template is not None:
                if s.audio_template.mode is AudioMatch.RULES and s.overrides.original_language is None:
                    self._replan(e)  # rules can ask for the original language: pin the rule set's guess first
                audio = e.probed.source.audio
                s.overrides = apply_audio(s.overrides, s.audio_template, audio, s.overrides.original_language)
                s.audio_from_template = template_choice(s.overrides, [track_key(t) for t in audio])
            if s.subs_template is not None:
                subs = e.probed.source.subs + e.probed.external_subs
                s.overrides = apply_subs(s.overrides, s.subs_template, subs, self.sub_sort)
                s.subs_from_template = template_choice(s.overrides, [track_key(t) for t in subs])
        s.audio_template = s.subs_template = None
        return True

    def _claim_lane(self, e: Entry) -> bool:
        """Under the lock: whether a probed job has a template's auto crop or Field: Auto for the index lane. The
        caller then puts the job in the lane."""
        crop = self._claim_crop(e)
        field = self._claim_field(e)
        return crop or field

    def _claim_field(self, e: Entry) -> bool:
        """Under the lock: a template's Field: Auto once the job is probed. A source with a field scan already, or
        none to have, gets its Field step now (_auto_field); True when the lane's scan comes first. The job blocks
        meanwhile (job.field_issues), and _scanned sets its step."""
        if not e.spec.autofield or e.probed is None or e.busy or self._auto_field(e):
            return False
        return not e.scanning  # (a scan under way: _scanned)

    def _auto_field(self, e: Entry) -> bool:
        """Under the lock: job.auto_field on the job; when it set the Field step (or found none was needed), the job
        is planned again, saved, and the job's log says what it did."""
        line = auto_field(e.spec, e.source_video)
        if line is None:
            return False
        self._replan(e)
        self._save(e)
        self._log(e, line)
        return True

    def _claim_crop(self, e: Entry) -> bool:
        """Under the lock: once the job is probed, a pending auto crop waits for the index lane (it reads
        the source, so it's indexed first, one job at a time). The caller then puts the job in the lane."""
        if (
            not e.spec.autocrop
            or e.cropping
            or e.crop_pending
            or e.probed is None
            or e.busy
            or self.services.detect_crop is None
        ):
            return False
        e.crop_pending = True
        return True

    def _detect_crop(self, e: Entry) -> None:
        """On the index lane, holding the job's source lock, after its index."""
        with self._lock:
            e.cropping, e.crop_error = True, ""
            cancel = self._index_cancel
        self._changed(e)
        failure = ""
        try:
            detect = self.services.detect_crop
            if detect is None:  # _crop_due checked it
                raise RuntimeError("No crop detection")
            reads = list(script_reads(e.spec, e.source_video, e.burn))
            if rpu := source_rpu(e.spec, e.source_video):
                reads.append(rpu)
            with claims.files.hold(reads, cancel=cancel):
                crop, origin = auto_crop(e.spec, e.source_video, self.app.tools.dovi_tool, detect(e.spec))
        except Exception as ex:  # shown on the job and in its log; the crop stays as it was
            if isinstance(ex, Cancelled) or self._closing or (cancel is not None and cancel.cancelled):
                with self._lock:  # stopped, or the app is closing (its preview stops): not a failed detection
                    e.cropping = False
                raise Cancelled() from ex  # spec.autocrop stays: the crop is still pending
            failure = str(ex) or type(ex).__name__
            self._log(e, f"Auto-crop failed: {type(ex).__name__}: {ex}")
            logger.warning("%s: auto-crop failed: %s: %s", e.spec.name, type(ex).__name__, ex)
            crop, origin = None, ""
        with self._lock:
            e.cropping = False
            if self._entries.get(e.id) is not e:  # removed meanwhile
                return
            if crop is None and e.queue_after_crop:
                e.queue_after_crop = False  # not queued with the crop it had: Auto crop or a hand crop first
                self._admission.notify_all()
            if e.spec.autocrop:  # an edit since didn't set a crop or another template
                e.spec.autocrop = False
                e.crop_error = failure
                if crop is not None:
                    e.spec.video.crop = crop
                    self._replan(e)
                self._save(e)
        if crop is not None:
            sides = f"left {crop.left}, top {crop.top}, right {crop.right}, bottom {crop.bottom}"
            self._log(e, f"Auto-crop: {sides}, from {origin}")
        self._changed(e)
        self._index_wake.set()

    def _scanned(self, e: Entry) -> None:
        """After the lane's steps: the jobs on the source (its variants share the work folder and its field scan)
        planned again, so their field issues follow the scan, and a template's Field: Auto on them set from it."""
        if not field_scan_steps(e.spec, e.source_video):
            return
        with self._lock:
            for other in self._entries.values():
                if other.spec.work_dir == e.spec.work_dir and other.plan is not None and not other.busy:
                    if not self._auto_field(other):
                        self._replan(other)
                    self._changed(other)

    def _replan(self, e: Entry) -> None:
        if e.probed is None:
            return
        # A keep-AR resize follows the source and crop (a new probe, an auto-crop, a template's width).
        v = e.probed.source.video
        if v is not None and e.spec.video.fit_resize(v.width, v.height, v.sar):
            self._save(e)
        try:
            e.plan = plan_spec(e.spec, e.probed, self.rule_set(e), self.app.tools)
            e.local_problem = ""
            if e.plan.blocked and e.node != LOCAL and self.nodes.remote:
                self._plan_for_nodes(e, e.probed)
            if e.spec.overrides.original_language is None:  # pin the guess so it survives edits
                e.spec.overrides.original_language = e.plan.original_language
        except Exception as ex:  # a rule set bug shouldn't take the queue down
            e.plan, e.probe_error = None, f"Planning failed: {type(ex).__name__}: {ex}"
        self._prune_edits(e)
        self._refresh_outputs([e])

    def _plan_for_nodes(self, e: Entry, probed: ProbedInputs) -> None:
        """e's plan is blocked here: when only this machine's tools are to blame, a node can still run it."""
        plan = plan_spec(e.spec, probed, self.rule_set(e))
        if e.plan is None or plan.blocked:
            return
        kept = {i.message for i in plan.issues}
        missing = [i.message for i in e.plan.issues if i.severity is Severity.BLOCK and i.message not in kept]
        e.plan, e.local_problem = plan, "; ".join(missing) or "This machine can't run it"

    def steps(self, e: Entry, spec: JobSpec | None = None) -> JobSteps:
        """The steps a job would run (with spec in place of its own), its command edits applied: a preview,
        nothing is started. Raises ToolError or ValueError when they can't be made."""
        if e.plan is None:
            raise ValueError("VideoForge hasn't read the job's tracks yet")
        spec = spec or e.spec
        rule_set = self.rule_set(e)
        out_dir = spec.output_dir or Path("<output folder>")
        return build_steps(spec, e.plan, rule_set, self.app, output_path(spec, e.plan, rule_set, out_dir))

    def edit_command(
        self, job_id: str, step_id: str, texts: Sequence[str] | None, *, allow_commands: bool = False
    ) -> list[str]:
        """Save the user's command(s) for one of a job's steps (one line per piped command), or with texts None go
        back to VideoForge's. Clears the job's notes of dropped edits. Returns warnings that didn't stop it;
        raises Busy, KeyError (no such step) or ValueError (a command that can't be used)."""
        e = self.get(job_id)
        warnings: list[str] = []
        with self._lock:
            if e.busy:
                raise Busy(f"{e.spec.name} is queued or running")
            if texts is None:
                e.spec.command_edits.pop(step_id, None)
            else:
                spec = replace(e.spec, command_edits={})  # the step as VideoForge makes it
                built = self.steps(e, spec)
                step = next((s for s in built.steps if s.id == step_id), None)
                if step is None:
                    raise KeyError(f"The job has no step {step_id!r}")
                command, warnings = edits.parse(texts, step, allow_commands=allow_commands, rule_set=self.rule_set(e))
                if command.argvs == step.argvs:
                    e.spec.command_edits.pop(step_id, None)  # as VideoForge makes it: no edit
                else:
                    e.spec.command_edits[step_id] = command
            e.edits_reset.clear()
            self._save(e)
        self._changed(e)
        return warnings

    def dismiss_edits_reset(self, job_id: str) -> None:
        e = self.get(job_id)
        with self._lock:
            e.edits_reset.clear()
        self._changed(e)

    def _prune_edits(self, e: Entry) -> None:
        """Drop the job's command edits its settings made stale (or whose step is gone), noting them for the user.
        The run drops them too; this tells the user while they're still editing."""
        if not e.spec.command_edits or e.plan is None:
            return
        try:
            built = self.steps(e)
        except Exception:
            return
        ids = {s.id for s in built.steps}
        gone = [(s.id, s.label) for s in built.stale_edits]
        gone += [(i, f"step {i}") for i in e.spec.command_edits if i not in ids]
        if not gone:
            return
        for step_id, label in gone:
            e.spec.command_edits.pop(step_id, None)
            if label not in e.edits_reset:
                e.edits_reset.append(label)
        self._save(e)

    def _refresh_outputs(self, fresh: Iterable[Entry] = ()) -> None:
        """Under the lock: each planned job's issues about the file it writes, as StaxRip's assistant warns of
        them. Two jobs writing one file block (the idle ones: a queued or running job keeps its file), and a file
        that is already there, and isn't the job's own last output, warns. The fresh jobs (just planned) have
        their file looked at again; the others keep what their last look found."""
        fresh_ids = {e.id for e in fresh}
        outputs: dict[str, Path] = {}
        for e in self.entries():
            if e.plan is None:
                continue
            try:
                path = job_output(e.spec, e.plan, self.rule_set(e))
            except Exception as ex:  # a rule set's naming bug shows when the job runs
                logger.debug("%s: no output path (%s)", e.spec.name, ex)
                continue
            if path is not None:
                outputs[e.id] = path
        sharing: dict[str, list[Entry]] = defaultdict(list)
        for e in self.entries():
            if e.id in outputs:
                sharing[_same_file(outputs[e.id])].append(e)
        for e in self.entries():
            if e.plan is None or e.running:
                continue
            old = [i for i in e.plan.issues if i.code in _OUTFILE]
            new: list[Issue] = []
            if e.spec.output_dir is None:
                new.append(Issue(Severity.BLOCK, "outfile.missing", "Choose an output folder in the Output tab"))
            path = outputs.get(e.id)
            others = [o for o in sharing[_same_file(path)] if o is not e] if path is not None else []
            if others and not e.busy:
                names = ", ".join(dict.fromkeys(o.spec.name for o in others))
                new.append(
                    Issue(
                        Severity.BLOCK,
                        "outfile.shared",
                        f"Another job ({names}) writes the same file, {path.name if path else ''}: give one a "
                        "label (Output tab), or another output name or folder",
                    )
                )
            if e.id not in fresh_ids:
                new += [i for i in old if i.code == "outfile.exists"]
            elif (
                path is not None
                and _exists(path)
                and not (e.state.output is not None and _same_file(e.state.output) == _same_file(path))
            ):
                new.append(
                    Issue(
                        Severity.WARN,
                        "outfile.exists",
                        f"{path} already exists: {e.spec.output_policy.value} (Output tab)",
                    )
                )
            if new != old:
                e.plan.issues = [i for i in e.plan.issues if i.code not in _OUTFILE] + new
                if e.id not in fresh_ids:  # the caller announces its own
                    self._changed(e)

    def replan_all(self) -> None:
        """Plan every probed, idle job again (e.g. a tool path changed: missing tools block)."""
        for e in self.entries():
            with self._lock:
                if e.busy or e.probed is None:
                    continue
                self._replan(e)
            self._changed(e)

    # --- editing -----------------------------------------------------------------------

    def update(
        self,
        job_id: str,
        *,
        video: VideoSettings | None = None,
        encoder: EncoderSettings | None = None,
        overrides: Overrides | None = None,
        output_dir: Path | None | _Unchanged = _Unchanged.VALUE,
        qpf: bool | None = None,
        rule_set: str | None = None,
        inputs: JobInputs | None = None,
        mux: MuxSettings | None = None,
        container: str | None = None,
        template: Template | None = None,
        label: str | None = None,
        output_name: str | None = None,
        output_policy: OutputPolicy | None = None,
        original_language: str | None | _Unchanged = _Unchanged.VALUE,
    ) -> Entry:
        """Change a job's settings and replan: the template first, then the given settings (container
        alone keeps the job's extra muxer arguments). New inputs (added subtitle files, chapters) are
        read at once; a different encode means probing again. original_language changes only that in
        the job's overrides; None has the rule set read it from the source again (and pins it)."""
        e = self.get(job_id)
        reprobe = False
        with self._lock:
            if e.busy:
                raise Busy(f"{e.spec.name} is queued or running")
            if e.indexing:
                raise Busy(f"{e.spec.name} is being indexed")
            if e.sampling:
                raise Busy(f"{e.spec.name} is running a test encode or CRF search")
            s = e.spec
            if inputs is not None and inputs != s.inputs:
                if inputs.source != s.inputs.source:
                    raise ValueError("A job's source can't change")
                reprobe = (
                    e.probed is None
                    or inputs.encode != s.inputs.encode
                    or inputs.encode_track_id != s.inputs.encode_track_id
                    or inputs.audio != s.inputs.audio
                )
                s.inputs = inputs
                if not reprobe and e.probed is not None:
                    ext, issues = external_tracks(e.probed.source, inputs.subtitles, inputs.subtitle_languages)
                    e.probed = replace(e.probed, external_subs=ext, issues=issues)
            if rule_set is not None and rule_set != s.rule_set:
                self.rule_sets(rule_set)  # unknown -> KeyError
                s.rule_set = rule_set
            if template is not None:
                template.apply(s)
                self._name_by_policy(s)
            if video is not None:
                if video.crop != s.video.crop:
                    s.autocrop = False  # a crop set by hand wins over a pending detection
                    e.crop_error = ""
                if _field_steps(video) != _field_steps(s.video):
                    s.autofield = False  # ... and a Field step over a pending Field: Auto
                s.video = video
            if encoder is not None:
                s.encoder = encoder
            if overrides is not None:
                s.overrides = overrides
            if not isinstance(original_language, _Unchanged):
                s.overrides = replace(s.overrides, original_language=original_language)
            if not isinstance(output_dir, _Unchanged):
                s.output_dir = output_dir
            if qpf is not None:
                s.qpf = qpf
            if mux is not None:
                s.mux = replace(mux, extra_container=extra_container(mux, s.mux))
            if container is not None:
                s.mux = replace(s.mux, container=container)
            if label is not None:
                s.label = clean_label(label)
            if output_name is not None:
                s.output_name = clean_output_name(output_name)
            if output_policy is not None:
                s.output_policy = output_policy
            e.state.status, e.state.error, e.state.issues = None, "", []
            if not reprobe:
                self._apply_tracks(e)
                self._replan(e)
            self._save(e)
            if reprobe:
                self.probe([e.id])
            elif self._claim_lane(e):
                self.index([e.id])
            elif self.auto_index and self._burn_missing(e):
                self.index([e.id], first=True)  # only the subtitle's extract to run: the preview opens again
        self._changed(e)
        return e

    def _placed_in_use(self) -> set[Path]:
        """The placed subtitle files (burn.placed) of jobs with work under way or waiting for it: queued or running,
        in the index lane, test encoding or scanning. burn._prune keeps them. Read without the lock, which a thread
        placing a track for the preview must not wait on (it holds burn's own lock)."""
        used = set()
        for e in list(self._entries.values()):
            if e.burn is not None and (e.busy or e.indexing or e.index_queued or e.sampling or e.scanning):
                if (path := burn_in.placed(e.burn, e.spec.work_dir, e.spec.video.crop)) is not None:
                    used.add(path)
        return used

    def _burn_missing(self, e: Entry) -> bool:
        """An indexed source whose job now burns a subtitle that isn't extracted yet (ticking Burn in): its index
        is the extract alone, the source's index reused."""
        return (
            e.burn is not None
            and not e.index_queued
            and indexed(e.spec, e.source_video, None)
            and not indexed(e.spec, e.source_video, e.burn)
        )

    def remove(self, ids: Iterable[str]) -> list[str]:
        removed = []
        with self._lock:
            for job_id in ids:
                e = self._entries.get(job_id)
                if e is None or e.busy or e.indexing or e.sampling or e.scanning:
                    continue
                self._removed[job_id] = (e, self._order.index(job_id))
                while len(self._removed) > 100:
                    del self._removed[next(iter(self._removed))]
                del self._entries[job_id]
                self._order.remove(job_id)
                self.store.delete_job(job_id)
                removed.append(job_id)
            if removed:
                self._refresh_outputs()
        if removed and self.services.release_preview is not None:
            self.services.release_preview(removed)  # their work folders may be deleted next
        for job_id in removed:
            self.events.publish("job.removed", id=job_id)
        return removed

    def restore(self, ids: Iterable[str]) -> list[str]:
        """Undo queue removal. A job back beside another on its source that writes the same file is blocked
        (outfile.shared) until one of them gets a label."""
        restored = []
        with self._lock:
            for job_id in reversed(list(ids)):
                if job_id not in self._removed:
                    continue
                e, position = self._removed.pop(job_id)
                e.queued = e.index_queued = e.index_now = e.index_held = False
                e.crop_pending = e.queue_after_crop = False  # removed while waiting in the lane: claimed again below
                if e.group not in self._groups:  # ungrouped meanwhile
                    e.group = ""
                if self.nodes.find(e.node) is None:  # a machine removed meanwhile
                    e.node = ""
                position = min(position, len(self._order))
                if span := [i for i, o in enumerate(self._order) if self._entries[o].group == e.group != ""]:
                    position = min(max(position, span[0]), span[-1] + 1)  # back in its group, wherever it is now
                self._attach(e)
                self._entries[job_id] = e
                self._order.insert(position, job_id)
                self._replan(e)
                self._save(e)
                restored.append(job_id)
            self._normalize_groups()
            self.store.reorder(self._order)
            # a template's auto crop still pending (removed before the lane got to it, or with its index stopped):
            # in the lane again, as when it was added
            if lane := [i for i in restored if self._claim_lane(self._entries[i])]:
                self.index(lane, in_order=True)
        for job_id in restored:
            self.events.publish("job.added", id=job_id)
        return restored

    def reorder(self, ids: list[str]) -> None:
        with self._lock:
            known = [i for i in ids if i in self._entries]
            self._order = known + [i for i in self._order if i not in known]
            self._normalize_groups()
            self.store.reorder(self._order)
            self._admission.notify_all()
        self.events.publish("order", ids=list(self._order))

    # --- queue groups ------------------------------------------------------------------

    def group_names(self) -> dict[str, str]:
        with self._lock:
            return dict(self._groups)

    def _normalize_groups(self) -> bool:
        """Under the lock: each group's jobs together, where its first job is, in their order; a group with no
        jobs left goes (unless a removed job that can still be restored is in it). Whether the order changed."""
        members: dict[str, list[str]] = defaultdict(list)
        for job_id in self._order:
            if g := self._entries[job_id].group:
                members[g].append(job_id)
        order: list[str] = []
        for job_id in self._order:
            g = self._entries[job_id].group
            if not g:
                order.append(job_id)
            elif members[g] and members[g][0] == job_id:
                order.extend(members[g])
        changed = order != self._order
        self._order = order
        kept = set(members) | {e.group for e, _ in self._removed.values()}
        for g in [g for g in self._groups if g not in kept]:
            del self._groups[g]
            self.store.delete_group(g)
        return changed

    def _regroup(self, changed: Iterable[Entry]) -> None:
        """Under the lock, after the order or groups changed: keep the groups together, save, and tell."""
        for e in changed:
            self._save(e)
            self._changed(e)
        self._normalize_groups()
        self.store.reorder(self._order)
        self._admission.notify_all()
        self.events.publish("order", ids=list(self._order))

    def move(self, ids: Iterable[str], before: str | None, group: str) -> None:
        """Move jobs (in their queue order) to just before `before` (the end when None), into `group`
        ("" for none). A job moves out of its group or into another this way; moving all of a group's jobs
        with their own group moves the group. A place inside another group ends up just past it."""
        with self._lock:
            if group and group not in self._groups:
                raise KeyError(f"No queue group {group!r}")
            wanted = set(ids)
            moving = [i for i in self._order if i in wanted]
            if not moving:
                return
            rest = [i for i in self._order if i not in wanted]
            if before in wanted:  # the place is the first job after it that stays
                after = self._order[self._order.index(before) :]
                before = next((i for i in after if i not in wanted), None)
            at = rest.index(before) if before in rest else len(rest)
            self._order = rest[:at] + moving + rest[at:]
            changed = [self._entries[i] for i in moving if self._entries[i].group != group]
            for e in changed:
                e.group = group
            self._regroup(changed)

    def group(self, ids: Iterable[str], name: object) -> str:
        """A new group of these jobs (out of any other), where the first of them is; its id."""
        name = clean_group_name(name)
        with self._lock:
            wanted = set(ids)
            moving = [i for i in self._order if i in wanted]
            if not moving:
                raise KeyError("No such jobs")
            gid = uuid.uuid4().hex[:12]
            self._groups[gid] = name
            self.store.save_group(gid, name)
            first = self._order.index(moving[0])
            rest = [i for i in self._order if i not in wanted]
            at = sum(1 for i in self._order[:first] if i not in wanted)
            self._order = rest[:at] + moving + rest[at:]
            for i in moving:
                self._entries[i].group = gid
            self._regroup([self._entries[i] for i in moving])
        return gid

    def ungroup(self, group: str) -> None:
        """The group goes; its jobs stay where they are."""
        with self._lock:
            if group not in self._groups:
                raise KeyError(f"No queue group {group!r}")
            del self._groups[group]
            self.store.delete_group(group)
            changed = [e for e in self._entries.values() if e.group == group]
            for e in changed:
                e.group = ""
            self._regroup(changed)

    def rename_group(self, group: str, name: object) -> None:
        name = clean_group_name(name)
        with self._lock:
            if group not in self._groups:
                raise KeyError(f"No queue group {group!r}")
            self._groups[group] = name
            self.store.save_group(group, name)
            for e in self._entries.values():
                if e.group == group:
                    self._changed(e)

    # --- running -----------------------------------------------------------------------

    def enqueue(self, ids: Iterable[str] | None = None) -> list[str]:
        """Queue explicit runnable jobs, or only pending work by default. Retries/reruns are explicit."""
        wanted = set(ids) if ids is not None else None
        queued, lane = [], []
        with self._lock:
            for e in self.entries():
                if not (e.state.status is None if wanted is None else e.id in wanted) or self._tool_busy(e):
                    continue
                if self._crop_first(e):  # never encoded uncropped: the lane crops it, then queues it
                    if e.indexing or e.cropping or e.index_queued:  # in the lane already: it crops after the index
                        e.crop_pending = True
                    elif self._claim_crop(e):
                        lane.append(e.id)
                    e.queue_after_crop = True
                    queued.append(e.id)
                    continue
                if e.runnable:
                    e.queued = True
                    e.index_queued = e.index_now = e.index_held = False  # the run indexes it first anyway
                    e.sample_percent = e.search = None
                    self._save(e)  # its last result stays until it runs: unqueued again, it shows as it was
                    queued.append(e.id)
            self._save_lane()
            if lane:
                self.index(lane, in_order=True)
        for job_id in queued:
            self._changed(self.get(job_id))
        self._queue_changed()
        return queued

    def _crop_first(self, e: Entry) -> bool:
        """Under the lock: whether a job being queued still has a template's auto crop pending (its index was
        stopped, or it came back with undo) that the lane runs first."""
        return (
            e.spec.autocrop
            and e.spec.encodes_video
            and self.services.detect_crop is not None
            and e.probed is not None
            and e.plan is not None
            and not e.plan.blocked
            and not e.busy
        )

    def apply_crop(self, ids: Iterable[str], crop: Crop) -> dict[str, Any]:
        return self._apply_video(ids, "crop", lambda video: replace(video, crop=crop))

    def apply_filters(self, ids: Iterable[str], filters: list[FilterStep]) -> dict[str, Any]:
        """One filter chain on several jobs. Each keeps its crop and resize values (the chain only places them)."""

        def change(video: VideoSettings) -> VideoSettings:
            return replace(video, filters=[replace(s) for s in filters])  # no step is shared between jobs

        return self._apply_video(ids, "filter", change, custom="Uses a custom script, so filters don't apply")

    def _apply_video(
        self, ids: Iterable[str], what: str, change: Callable[[VideoSettings], VideoSettings], custom: str = ""
    ) -> dict[str, Any]:
        """custom: why a job with a custom script is skipped ("": it isn't)."""
        updated: list[str] = []
        skipped: dict[str, str] = {}
        failed: dict[str, str] = {}
        for job_id in dict.fromkeys(ids):
            with self._lock:
                try:
                    entry = self.get(job_id)
                    if entry.spec.inputs.encode is not None:
                        skipped[job_id] = f"Uses an existing encode, so there's nothing to {what}"
                        continue
                    if custom and entry.spec.video.custom is not None:
                        skipped[job_id] = custom
                        continue
                    self.update(job_id, video=change(entry.spec.video))
                    updated.append(job_id)
                except Busy as ex:
                    skipped[job_id] = str(ex)
                except (KeyError, ValueError, OSError) as ex:
                    failed[job_id] = str(ex)
        return {"updated": updated, "skipped": skipped, "failed": failed}

    def dequeue(self, ids: Iterable[str]) -> None:
        with self._lock:
            for job_id in ids:
                e = self._entries.get(job_id)
                if e is not None and e.queue_after_crop:
                    e.queue_after_crop = False  # the lane still crops it, but it isn't queued after
                    self._admission.notify_all()
                    self._changed(e)
                if e is not None and e.queued:
                    e.queued = False
                    # Its settings can change now: queued or started again, it's asked again.
                    e.state.keep = []
                    e.state.redo = []
                    self._save(e)
                    self._changed(e)
        self._queue_changed()

    def start_targets(self, ids: Iterable[str] | None = None) -> list[Entry]:
        """The jobs a start would run: the given ones that are runnable or queued; with none given, the
        queued ones (a job runs only once it's queued, explicitly)."""
        with self._lock:
            entries = self.entries()
            if ids is not None:
                wanted = set(ids)
                return [e for e in entries if e.id in wanted and ((e.runnable and not self._tool_busy(e)) or e.queued)]
            return [e for e in entries if e.queued]

    def reuse_offers(self, e: Entry) -> list[ReuseOffer]:
        """The finished files e's next run could reuse (core/pipeline/reuse.py); [] when it can't be built."""
        if e.plan is None or e.running or e.node not in ("", LOCAL):  # the files are here; a node reuses its own
            return []
        try:
            return reuse_offers(e.spec, e.plan, self.rule_set(e), self.app, e.state.steps)
        except (ToolError, OSError, ValueError) as ex:
            logger.warning("%s: no reuse offers (%s)", e.spec.name, ex)
            return []

    @staticmethod
    def reuse_answered(e: Entry) -> bool:
        """Whether e is queued with its reuse question answered (on Queue), not yet used up by a run."""
        return e.queued and bool(e.state.keep or e.state.redo)

    def choose_reuse(self, choices: dict[str, Iterable[str]]) -> None:
        """The user's answer to the reuse question, per job: the sections to reuse (offer ids). Those are
        kept on the next run whatever their settings; the other offered sections are made again (not taken
        from another job on the source either)."""
        for job_id, chosen in choices.items():
            e = self._entries.get(job_id)
            if e is None or e.running:
                continue
            offers, wanted = self.reuse_offers(e), set(chosen)
            with self._lock:
                if e.running or self._entries.get(job_id) is not e:
                    continue
                e.state.keep = [s for o in offers if o.id in wanted for s in o.steps]
                e.state.redo = [s for o in offers if o.id not in wanted for s in o.steps]
                for o in offers:
                    if o.id not in wanted:
                        for s in o.steps:
                            e.state.steps.pop(s, None)
                self._save(e)
            logger.info(
                "%s: reuse %s, redo %s",
                e.spec.name,
                [o.id for o in offers if o.id in wanted] or "nothing",
                [o.id for o in offers if o.id not in wanted] or "nothing",
            )

    # --- scheduled start ----------------------------------------------------------

    def schedule_start(self, at: float | None) -> None:
        """Start the queue at `at` (epoch seconds), with whatever is queued then; None takes the schedule
        back. Kept in the store: one that passes while the app is closed is dropped on the next launch
        (missed_start). ValueError for a time already past, or with the queue running."""
        with self._lock:
            if self._closing:
                return
            if at is not None:
                if at <= time.time():
                    raise ValueError("That time has already passed")
                if self._active:
                    raise ValueError("The queue is already running")
            self._missed_start = None
            if at is None:
                self._clear_schedule()
            else:
                self._arm_schedule(at)
        if at is None:
            logger.info("Scheduled start taken back")
        else:
            logger.info("Queue scheduled to start at %s", _clock(at))
        self._queue_changed()

    def dismiss_missed_start(self) -> None:
        with self._lock:
            self._missed_start = None
        self._queue_changed()

    def set_idle_start(self, rule: IdleStart) -> None:
        """The Start when idle rule (a standing one, kept in the store). Turning it or its pause_in_use off
        resumes a run it paused."""
        with self._lock:
            if self._closing:
                return
            if rule.enabled and not self.idle_supported:
                raise ValueError("This system's idle time can't be read, so Start when idle can't work here")
            self.idle_start = rule
            self.store.set_global(IDLE_SETTING, rule.model_dump())
            release = self._idle_paused and not (rule.enabled and rule.pause_in_use)
            if rule.enabled:
                self._wake_scheduler()
        logger.info(
            "Start when idle: %s",
            f"on ({rule.minutes} min{f', {rule.start_from}-{rule.until}' if rule.start_from else ''})"
            if rule.enabled
            else "off",
        )
        if release:
            self.resume(auto=True)
        self._queue_changed()

    def _arm_schedule(self, at: float) -> None:
        with self._lock:
            self._scheduled = at
            self.store.set_global(SCHEDULE_SETTING, at)
            self._wake_scheduler()

    def _wake_scheduler(self) -> None:
        """Under the lock: the scheduler looks again now (started if it isn't running)."""
        self._schedule_wake.set()
        if self._scheduler is None and not self._closing:
            self._scheduler = threading.Thread(target=self._schedule_loop, name="queue-schedule", daemon=True)
            self._scheduler.start()

    def _clear_schedule(self) -> None:
        """Under the lock: no scheduled start (the store's either)."""
        if self._scheduled is not None:
            self._scheduled = None
            self.store.set_global(SCHEDULE_SETTING, None)
            self._schedule_wake.set()

    def _schedule_loop(self) -> None:
        """Looks at the wall clock every schedule_tick seconds, not one long sleep: a computer that sleeps, or
        whose clock changes, is still on time (or found late, then SCHEDULE_GRACE decides). Also watches the
        idle time for idle_start."""
        while True:
            with self._lock:
                at = self._scheduled
                watching = self.idle_start.enabled and self.idle_supported
                if (at is None and not watching) or self._closing:
                    self._scheduler = None
                    return
                self._schedule_wake.clear()
            if at is not None and (late := time.time() - at) >= 0:
                self._fire_schedule(at, late)
                continue
            if watching:
                try:
                    self._idle_tick()
                except Exception:  # never the end of the scheduler
                    logger.exception("Start when idle failed")
            wait = self.schedule_tick if at is None else min(at - time.time(), self.schedule_tick)
            self._schedule_wake.wait(max(wait, 0))

    def _idle_tick(self) -> None:
        """Start the queue once the computer's idle long enough (in the window); a run that started pauses
        while the computer's in use and resumes once it's idle RESUME_IDLE again."""
        if (idle := self.services.idle_seconds()) is None:
            return
        rule = self.idle_start
        with self._lock:
            if self._closing or not rule.enabled:
                return
            active, idle_run, idle_paused, paused = self._active, self._idle_run, self._idle_paused, self._paused
            queued = sum(e.queued for e in self.entries())
        if not active:
            if queued and idle >= rule.minutes * 60 and rule.in_window(datetime.now().time()):
                logger.info("Idle for %d min: starting %d queued job(s)", idle // 60, queued)
                self.start(idle=True)
        elif idle_run and rule.pause_in_use:
            if not paused and idle < IN_USE:
                logger.info("The computer's in use: queue paused until it's idle again")
                self.pause(auto=True)
            elif idle_paused and idle >= RESUME_IDLE:
                logger.info("Idle again: queue resumed")
                self.resume(auto=True)

    def _fire_schedule(self, at: float, late: float) -> None:
        with self._lock:
            if self._scheduled != at or self._closing:
                return
            self._clear_schedule()
            if late > SCHEDULE_GRACE:
                self._missed_start = at
            queued = sum(e.queued for e in self.entries())
            running = self._active
        if late > SCHEDULE_GRACE:
            logger.warning("Scheduled start at %s found %d min late (asleep?): not started", _clock(at), late // 60)
        elif running:
            logger.info("Scheduled start at %s: the queue was already running", _clock(at))
        elif not queued:
            logger.info("Scheduled start at %s: nothing queued", _clock(at))
        else:
            logger.info("Scheduled start at %s: starting %d queued job(s)", _clock(at), queued)
            self.start()
            return
        self._queue_changed()

    def start(self, *, idle: bool = False) -> None:
        """Run the queued jobs. `idle`: started by idle_start, so its pause_in_use applies."""
        self.resume(auto=idle)
        with self._lock:
            if self._closing:
                return
            self._clear_schedule()  # started by hand (or by the schedule, which already cleared it)
            self._stop_after_current = False
            if not self._active or not idle:
                self._idle_run, self._idle_paused = idle, False
            if not self._active:
                self._active = True
                self._worker = threading.Thread(target=self._work, name="queue-worker", daemon=True)
                self._worker.start()
        self._queue_changed()

    def pause_after_pass1(self, ids: Iterable[str] | None, on: bool) -> list[str]:
        """Ask the given jobs (default: the running one) to stop once the video's pass 1 is done (status paused,
        the app can be closed; Run goes on with pass 2), or take the request back. Only a 2-pass encode has a
        pass 1, and a running one already past it is left out too. Returns the jobs it set."""
        changed = []
        with self._lock:
            wanted = set(ids) if ids is not None else set(list(self._runs)[:1])
            targets = [e for e in self.entries() if e.id in wanted]
            for e in targets:
                if not (e.spec.encodes_video and e.spec.encoder.passes == 2) or e.state.pause_after_pass1 == on:
                    continue
                if on and e.past_pass1:  # on pass 2 already: it would pause after pass 1 of the next run instead
                    continue
                e.state.pause_after_pass1 = on
                if e.state.remote is not None:
                    self.nodes.tell(e.state.remote.run)
                self._save(e)
                changed.append(e)
        for e in changed:
            self._changed(e)
        return [e.id for e in changed]

    def stop_after_current(self, *, cancel: bool = False) -> None:
        with self._lock:
            self._stop_after_current = True
            if cancel:
                self.cancel_current()
            self._queue_changed()

    def cancel_current(self, job_id: str | None = None) -> None:
        with self._lock:
            for run in self._runs.values():
                if job_id is None or run.entry.id == job_id:
                    run.token.cancel()

    def _held(self, node: Node | None = None) -> bool:
        """Under the lock: whether the queue is paused on a machine. idle_start pauses this one only: it's the one
        in use."""
        return self._paused and (node is None or node.local or not self._idle_paused)

    def _token(self, node: Node | None = None) -> CancelToken:
        """Under the lock: a new run's token, with the Settings' priorities, paused if the queue is."""
        token = CancelToken(encoder_priority=self.app.encoder_priority, tool_priority=self.app.tool_priority)
        if self._held(node):
            token.pause()
        if self._closing and (
            node is None or node.local
        ):  # taken just before shutdown() cancelled (it saw no token yet)
            token.cancel()
        return token

    def _tokens(self, *, local: bool = False) -> list[CancelToken]:
        """local: only what runs on this machine."""
        tokens = [run.token for run in self._runs.values() if run.node.local or not local]
        return tokens + ([self._index_cancel] if self._index_cancel is not None else [])

    def pause(self, *, auto: bool = False) -> None:
        """Suspend the running job's tools and the index lane's (nothing running: nothing to pause). `auto`:
        idle_start's pause_in_use; a pause by the user takes the run back from it (it won't resume it)."""
        with self._lock:
            tokens = self._tokens(local=auto)
            self._paused = bool(tokens or self._runs) or self._paused  # (all on nodes: no job starts here then)
            for token in tokens:
                token.pause()
            self._idle_paused = auto and self._paused
            if not auto:
                self._idle_run = False
        self._queue_changed()

    def resume(self, *, auto: bool = False) -> None:
        """Resume the paused tools. One by the user takes the run back from idle_start's pause_in_use."""
        with self._lock:
            was, self._paused = self._paused, False
            for token in self._tokens():
                token.resume()
            changed = was or self._idle_paused
            self._idle_paused = False
            if not auto:
                self._idle_run = False
        if changed:
            self._queue_changed()

    def set_priority(self, priority: Priority | None) -> None:
        """The running job's and the index lane's tools get this priority, for the rest of their run (None: the
        Settings' again)."""
        with self._lock:
            for token in self._tokens():
                token.set_priority(priority)
        self._queue_changed()

    def _settle(self) -> None:
        """Under the lock: with nothing left running, the queue isn't paused."""
        if not self._active and not self._index_active and not self._runs:
            self._paused = False

    def wait(self, timeout: float | None = None) -> None:
        if self._worker is not None:
            self._worker.join(timeout)

    def shutdown(self, timeout: float = 10) -> None:
        """Stop for good: the running job is cancelled and waited for (it ends cancelled). One that doesn't
        stop in time is left as the store has it, running, so the next start queues it again. One on a node goes
        on there, and the next start finds it."""
        with self._lock:
            self._closing = True
            self._stop_after_current = True
            deadline = time.monotonic() + timeout
            for token in self._tokens(local=True):
                token.cancel()
            self.nodes.detach()
            self._admission.notify_all()
            self._schedule_wake.set()  # the scheduler ends; the store keeps the time for the next launch
        self.stop_indexing()
        self.wait(max(0, deadline - time.monotonic()))
        with self._admission:  # the runs found again have no worker
            self._admission.wait_for(lambda: not self._runs, max(0, deadline - time.monotonic()))
        if self._indexer is not None:
            self._indexer.join(max(0, deadline - time.monotonic()))
        self._probes.shutdown(wait=False, cancel_futures=True)

    def _next(self) -> Entry | None:
        with self._lock:
            return next((e for e in self.entries() if e.queued), None)

    def set_concurrency(self, policy: Concurrency) -> None:
        with self._admission:
            self.store.set_global("concurrency", policy.model_dump())
            self.concurrency = policy
            self._admission.notify_all()
            self._index_wake.set()

    def _capacity(self, kind: str, node: Node | None = None) -> str:
        """Under the lock: why a machine (default: this one) can't take a run of this kind now, "" when it can."""
        if node is not None and not node.local:
            active = [run.kind for run in self._runs.values() if run.node.id == node.id]
            return self.nodes.concurrency(node).waiting(kind, active)
        active = [run.kind for run in self._runs.values() if run.node.local]
        if self.concurrency.limit_samples and self._sample_kind is not None:
            active.append(self._sample_kind)
        return self.concurrency.waiting(kind, active)

    # --- which machine takes which job -------------------------------------------------

    def _machine(self, node_id: str) -> str:
        """A Run on choice: a machine's id, or "" for any. KeyError for one that isn't there."""
        if node_id and self.nodes.find(node_id) is None:
            raise KeyError(node_id)
        return node_id

    @property
    def default_node(self) -> str:
        """The machine new jobs run on, "" for any."""
        node = str(self.store.get_global(DEFAULT_NODE) or "")
        return node if self.nodes.find(node) else ""

    def set_default_node(self, node_id: str) -> None:
        self.store.set_global(DEFAULT_NODE, self._machine(node_id))

    def set_node(self, ids: Iterable[str], node_id: str) -> dict[str, Any]:
        """Which machine the jobs run on ("" for any). A running job stays where it is: {updated, skipped}."""
        self._machine(node_id)
        updated, skipped = [], {}
        with self._lock:
            for job_id in dict.fromkeys(ids):
                e = self._entries.get(job_id)
                if e is None:
                    continue
                if e.running:
                    skipped[job_id] = f"{_variant(e)} is running"
                    continue
                e.node = node_id
                self._replan(e)  # whether this machine's tools matter to it
                self._save(e)
                updated.append(job_id)
        for job_id in updated:
            self._changed(self.get(job_id))
        self._queue_changed()
        return {"updated": updated, "skipped": skipped}

    def nodes_changed(self) -> None:
        """The machines were set up otherwise: whether this one's missing tools block a job may have changed."""
        self.replan_all()
        self._queue_changed()

    def node_removed(self, node_id: str) -> None:
        with self._lock:
            for e in self.entries():
                e.able.pop(node_id, None)
                known = e.state.node_steps.pop(node_id, None)
                if e.node == node_id or known is not None:
                    e.node = "" if e.node == node_id else e.node
                    self._save(e)
        self.nodes_changed()

    def take_back(self, job_id: str) -> bool:
        """Take a running job back from its node, for another machine: it's queued again, for any machine if it was
        that node's. The node stops it, at once or when it's back. False when it isn't running on one."""
        with self._lock:
            run = self._runs.get(job_id)
            if run is None or run.node.local or run.entry.state.remote is None:
                return False
            self.nodes.take_back(run.entry.state.remote.run)
        return True

    def _encoders(self, plan: Plan) -> list[CustomAudioEncoder]:
        used = {a.action for a in plan.audio}
        return [c for c in self.custom_audio if c.action in used]

    def _unable(self, e: Entry, node: Node) -> str:
        """Under the lock: why a machine that takes jobs can't run this one, "" when it can."""
        if problem := self._not_taken(e, node):
            return problem
        if node.local:
            return e.local_problem
        if e.plan is None:
            return ""
        if e.spec.command_edits:
            return f"Its edited commands are for {LOCAL_NAME}"
        link = self.nodes.link(node.id)
        known = e.able.get(node.id)
        if known is None or known[0] is not e.plan or known[1] is not node or known[2] is not link:
            known = e.able[node.id] = (e.plan, node, link, self._node_problem(e, e.plan, node, link))
        return known[3]

    def _not_taken(self, e: Entry, node: Node) -> str:
        """Why the user's limits keep a job from a machine, "" when they don't. Run on goes over them, and without
        nodes they'd only leave jobs waiting."""
        if e.node or not self.nodes.remote:
            return ""
        problem = node.takes.problem(encoder_type(e.spec), output_resolution(e.spec, e.plan))
        return f"{node.name} {problem}" if problem else ""

    def _node_problem(self, e: Entry, plan: Plan, node: Node, link: Link | None) -> str:
        hello = link.hello if link else {}
        if problem := self.nodes.rule_set_problem(node, link, e.spec.rule_set):
            return problem
        try:
            rule_set = self.rule_set(e)
            wanted = used_tools(e.spec, plan, e.spec.container(rule_set))
            output = job_output(e.spec, plan, rule_set)
        except Exception as ex:  # the run reports it
            logger.debug("%s: %s", e.spec.name, ex)
            return ""
        # dee_shim: DeeZy does without it
        if missing := [t for t in wanted if t != "dee_shim" and t not in (hello.get("tools") or [])]:
            return f"{node.name} doesn't have {', '.join(missing)}"
        if problem := custom_problem(bool(hello.get("allow_commands")), self._encoders(plan)):
            return f"{node.name} can't use {problem}"
        problem = Outgoing(self.nodes.path_map(node), e.spec).problems(output)
        return f"{node.name}: {problem}" if problem else ""

    @staticmethod
    def _worked(e: Entry, node: Node) -> bool:
        """Whether a machine has finished steps of this job that its next run there goes on from."""
        if node.local:
            return any(k.startswith(("video", "audio")) for k in e.state.steps)
        return bool(e.state.node_steps.get(node.id))

    def _better(self, e: Entry, node: Node) -> bool:
        """Under the lock: whether to leave the job to another machine: this machine, for one whose finished files
        the user chose to reuse, or one that's free now and has done part of it."""
        for other in self.nodes.all():
            if other.id == node.id or e.node or self.nodes.unavailable(other) or self._unable(e, other):
                continue
            if e.state.keep:
                if other.local:
                    return True
            elif self._worked(e, other) and not self._worked(e, node):
                if not self._held(other) and not self._capacity(encoder_type(e.spec), other):
                    return True
        return False

    def _choose(self, queued: list[Entry]) -> tuple[ActiveRun | None, dict[str, str]]:
        """Under the lock: the next run, and why the jobs that could have been it wait. Each machine, in the user's
        order, takes the first queued job it's allowed and able to run: strictly in queue order, as ever."""
        waiting: dict[str, str] = {}
        machines = self.nodes.all()
        for node in machines:
            if self.nodes.unavailable(node):
                continue
            for e in queued:
                if e.node not in ("", node.id) or self._unable(e, node) or self._better(e, node):
                    continue
                run, reason = self._candidate(e, node)
                if run is not None:
                    return run, {}
                waiting.setdefault(e.id, reason)
                break
        for e in queued:
            if e.id in waiting:
                continue
            reasons = []
            for node in machines:
                if e.node not in ("", node.id):
                    continue
                if not (reason := self.nodes.unavailable(node) or self._unable(e, node)):
                    break  # it only waits its turn there
                reasons.append(reason)
            else:
                waiting[e.id] = "; ".join(reasons)
        return None, waiting

    def _found_again(self, e: Entry) -> ActiveRun | None:
        """The run a job had on a node when VideoForge stopped; None when it had none."""
        ref = e.state.remote
        node = self.nodes.find(ref.node) if ref is not None else None
        if ref is None or node is None or node.local:
            return None
        try:
            plan = from_json(Plan, ref.plan)
        except (KeyError, TypeError, ValueError):
            logger.exception("%s: its run on %s can't be read", e.spec.name, node.name)
            return None
        self.nodes.open(ref)  # now: the node drops a run nobody knows when it connects
        target = OutputTarget(ref.target, ref.original) if ref.target is not None else None
        paths = RunPaths.for_job(self._spec_on(e, node), ref.target)
        return ActiveRun(e, self._token(node), encoder_type(e.spec), paths, target, node, plan)

    @staticmethod
    def _spec_on(e: Entry, node: Node) -> JobSpec:
        """The job with the work folders it has on a machine."""
        return e.spec if node.local else replace(e.spec, work_tag=node.tag, work_location=None)

    def _candidate(self, e: Entry, node: Node) -> tuple[ActiveRun | None, str]:
        if self._held(node):
            return None, "Queue paused"
        if e.plan is None:
            return None, "Waiting for the source probe"
        kind = encoder_type(e.spec)
        if reason := self._capacity(kind, node):
            return None, reason
        spec = self._spec_on(e, node)
        target, error = None, ""
        try:
            output = job_output(e.spec, e.plan, self.rule_set(e))
            if output is not None:
                target = OutputTarget.select(output, e.spec.output_policy, e.state)
            paths = RunPaths.for_job(spec, target.path if target else None)
        except Exception as ex:  # includes a rule set's output naming callback
            # Let the worker record and report this job's failure in the usual order.
            paths = RunPaths(spec.job_dir, spec.work_dir, frozenset(), frozenset())
            error = str(ex)
        for run in self._runs.values():
            if paths.conflicts(run.paths):
                return None, f"Waiting for {_variant(run.entry)} to release its files"
        if self._lane_paths and paths.conflicts(self._lane_paths):
            return None, "The index/sample lane is using this job's files"
        return ActiveRun(e, self._token(node), kind, paths, target, node, e.plan, error), ""

    def _take_next(self) -> ActiveRun | None:
        """Claim the next run (_choose) and its token before launching its thread."""
        with self._admission:
            while True:
                queued = [] if self._stop_after_current else [e for e in self.entries() if e.queued]
                run, waiting = self._choose(queued)
                if waiting != self._waiting:
                    self._waiting = waiting
                    if waiting:
                        self.events.publish("queue", **self.queue_state())
                if not queued and not self._runs and not any(o.queue_after_crop for o in self.entries()):
                    return None  # (a job the lane crops before it's queued: wait for it)
                if run is not None:
                    e = run.entry
                    self._runs[e.id] = run
                    e.queued, e.running, e.progress = False, True, None
                    e.state.status, e.state.error = None, ""
                    try:
                        self._save(e)
                        self._changed(e)
                        self._queue_changed()
                    except Exception as ex:
                        run.error = f"Could not start the job: {ex}"
                    return run
                self._admission.wait()

    def _work(self) -> None:
        batch: list[ActiveRun] = []
        started = time.monotonic()
        while True:
            with self._admission:
                run = self._take_next()
                if run is None:
                    left = sum(e.queued for e in self.entries()) if self._stop_after_current else 0
                    self._active = False
                    self._idle_run = self._idle_paused = False
                    self._settle()
                    self._queue_changed()
                    break
            batch.append(run)
            self._launch(run)
        if batch and not self._closing:
            statuses = tuple(run.status for run in batch if run.ended is None)
            seconds = time.monotonic() - started
            self.bus.emit(QueueFinished(statuses, seconds, left))
            self.events.publish("queue.finished", statuses=[s.value for s in statuses], seconds=seconds, left=left)

    def _launch(self, run: ActiveRun) -> None:
        try:
            threading.Thread(target=self._execute, args=(run,), name=f"job-{run.entry.id}", daemon=True).start()
        except RuntimeError as ex:
            self._finish_run(run, ex)

    def _execute(self, run: ActiveRun) -> None:
        error = None
        try:
            if run.error:
                raise ToolError(run.error)
            with _open_log(run.entry) or contextlib.nullcontext() as log_file:
                run.status = self._run(run, log_file)
        except NotEnded as ex:
            run.ended = ex
        except Exception as ex:
            logger.exception("%s: job worker failed", run.entry.spec.name)
            error = ex
        finally:
            self._finish_run(run, error)

    def _finish_run(self, run: ActiveRun, error: Exception | None) -> None:
        e = run.entry
        ref = e.state.remote
        with self._admission:
            try:
                if run.ended is not None and not isinstance(run.ended, Detached):
                    e.lost += isinstance(run.ended, Lost)
                    if e.lost >= MAX_LOST:
                        error = ToolError(f"{run.node.name} lost this job {e.lost} times: {run.ended}")
                    else:
                        self._requeue(run, run.ended)
                elif run.ended is None:
                    e.lost = 0
                if error is not None:
                    e.state.status, e.state.error = JobStatus.FAILED, str(error)
                    if not self._closing and run.plan is not None:
                        result = JobResult(run.plan, JobStatus.FAILED, error=str(error))
                        self.bus.emit(JobFinished(_copy(e.spec), result, 0, None))
                if not isinstance(run.ended, Detached):  # (that one stays running: the next start finds it)
                    e.running, e.state.remote = False, None
                elif ref is None:  # stopped before the node was told
                    e.running, e.queued = False, True
                e.progress, e.offline = None, False
                self._save(e)
                if ref is not None and run.ended is None and error is None:
                    self.nodes.forget(ref.run)  # only now that its end is saved
                elif ref is not None and not isinstance(run.ended, Detached):
                    self.nodes.drop(ref.run)
                self._refresh_outputs([e])
                self._changed(e)
            finally:
                self._runs.pop(e.id)
                self._settle()
                self._index_wake.set()
                if self._runs:
                    self._queue_changed()
                self._admission.notify_all()

    def _requeue(self, run: ActiveRun, why: NotEnded) -> None:
        """Under the lock: a run on a node came to nothing, and its job goes back in the queue."""
        e = run.entry
        taken = isinstance(why, TakenBack)
        if taken and e.node == run.node.id:
            e.node = ""
            e.able.clear()
        e.queued, e.state.status = True, None
        e.state.error = "" if taken else f"Interrupted: {why}. It resumes after its last finished step"
        line = f"Taken back from {run.node.name}" if taken else f"{why}: queued again"
        self._log(e, line)
        logger.warning("%s: %s", e.spec.name, line)

    def _run_on(self, run: ActiveRun, told: Told, run_id: str) -> Callable[..., JobResult]:
        """run_job, or its stand-in for the run's node (server/remote.py)."""
        e, node = run.entry, run.node
        if node.local:
            e.state.ran_on = ""
            return self.services.run

        if e.state.remote is None:  # it's given a new run, so it's here
            self._gone.discard(node.id)

        def transfer(event: dict[str, Any] | None) -> None:
            if event is None:
                e.progress = None
                return
            total, speed = event["total"], event["speed"]
            fraction = event["done"] / total if total else 1.0
            e.progress = {
                "step": "Downloading" if event["direction"] == "download" else "Uploading",
                "index": 0,
                "total": 0,
                "fraction": round(fraction, 4),
                "overall": round(fraction, 4),
                "reused": False,
                "fps": None,
                "eta": round((total - event["done"]) / speed) if speed else None,
                "elapsed": 0,
                "left": None,
                "transfer": {k: event[k] for k in ("direction", "done", "total", "speed")},
            }
            self.events.publish("progress", id=e.id, **e.progress)

        def offline(away: bool) -> None:
            e.offline = away
            if not away:
                self._gone.discard(node.id)
            self._changed(e)

        return partial(
            run_remote,
            node,
            self.nodes,
            save=lambda: self._save(e),
            transfer=transfer,
            offline=offline,
            gone=lambda seconds: self._node_gone(node, seconds),
            encoders=self._encoders(run.plan) if run.plan is not None else [],
            told=told,
            run_id=run_id,
        )

    def _node_gone(self, node: Node, seconds: float) -> None:
        """A run's node has been away for a while: tell the user, once for all its runs."""
        with self._lock:
            if node.id in self._gone or self._closing:
                return
            self._gone.add(node.id)
            specs = tuple(_copy(run.entry.spec) for run in self._runs.values() if run.node.id == node.id)
        logger.warning("%s has been offline for %d s with a job running on it", node.name, seconds)
        self.bus.emit(NodeOffline(node.name, specs, seconds, self.nodes.refused(node.id)))

    def _run(self, run: ActiveRun, log_file) -> JobStatus:
        e, token, plan, node = run.entry, run.token, run.plan, run.node
        if plan is None:
            raise RuntimeError(f"{e.spec.name}: run without a plan")
        found = e.state.remote  # a run found again on its node: it started before this VideoForge did
        started = _now() - (max(0.0, time.time() - found.started) if found else 0)
        if self.services.release_preview is not None:
            self.services.release_preview([f"{e.id}:encode"])
        where = "" if node.local else f" on {node.name}"
        logger.info("Job %s %s%s (%s)", e.spec.name, "found again" if found else "started", where, e.id)
        self.save_job_file(e)
        told = Told()
        recorder = RunRecorder(
            e.spec,
            plan,
            self.rule_set(e),
            run.target.path if run.target else None,
            queue_events=self.queue_events,
            versions=self._versions if node.local else lambda _names: told.versions,
            found=(found.run, found.started) if found else None,
            original=find_original(e.spec, self.records_dir, self.queue_events),
        )
        if not found:
            recorder.started_run()
        if recorder.output is not None:  # the compare's index of the last output: FFMS2 won't open a new one by it
            with contextlib.suppress(OSError):
                ffms2_index(recorder.output, e.spec.job_dir).unlink(missing_ok=True)
        if not found:
            self.bus.emit(JobStarted(_copy(e.spec), recorder.output))

        def log(line: str) -> None:
            self._log(e, line, log_file)

        progress = self._progress(e, token)

        def on_record(_r: StepRecord) -> None:
            self._save(e)  # a crash after this step resumes after it

        def on_step(run: StepRun) -> None:
            if run.status is StepStatus.RUNNING:
                e.step_lines[run.id] = deque(maxlen=STEP_LINES)
            if run.status is not StepStatus.PENDING:
                self._index_wake.set()  # a job held back for this one's disk may go (only the video left)
            if run.status is not StepStatus.PENDING:
                self._save(e)
            index = next((i for i, r in enumerate(e.state.run) if r is run), -1)
            recorder.step(run, index, len(e.state.run))
            # index 0 pending = a new run's list starts (the browser drops the last run's)
            with self._lock:
                e.event_seq += 1
                self.events.publish(
                    "step",
                    id=e.id,
                    seq=e.event_seq,
                    index=index,
                    total=len(e.state.run),
                    step=step_json(run, with_tail=False),
                )

        def step_log(run: StepRun, line: str) -> None:
            self._log(e, line, log_file, step=run.id)

        with self._lock:
            e.step_lines = {}
        log(f"### {_variant(e)} ({datetime.now().isoformat(timespec='seconds')})")
        if node.local and not self.concurrency.enabled:
            self._wait_for_siblings(e, token, log)
        run_job = self._run_on(run, told, recorder.run_id)
        try:
            # a node looks at its own disks; what it uploads needs room here
            paths = [e.spec.work_dir, e.spec.job_dir] if node.local else []
            if node.local or node.access is Access.TRANSFER:
                paths += filter(None, [e.spec.output_dir])
            if not found and (short := low_space(paths, self.app.min_free_gb)):
                # Before any step: a run that would fill the disk hours in fails now (and the next job is tried).
                log(short)
                e.state.run = []
                result = JobResult(plan, JobStatus.FAILED, error=short)
                e.state.status, e.state.error = result.status, result.error
            else:
                result = run_job(
                    e.spec,
                    plan,
                    self.rule_set(e),
                    self.app,
                    state=e.state,
                    log=log,
                    cancel=token,
                    target=run.target,
                    progress=progress,
                    on_record=on_record,
                    on_step=on_step,
                    step_log=step_log,
                )
        except NotEnded:
            raise
        except Exception as ex:  # a bug must not kill the queue
            logger.exception("%s: the run raised", e.spec.name)
            result = JobResult(plan, JobStatus.FAILED, error=f"{type(ex).__name__}: {ex}")
            e.state.status, e.state.error = result.status, result.error
        e.state.status = result.status
        if result.status in (JobStatus.DONE, JobStatus.INVALID) and result.output is not None:
            e.state.made = _made(e, result.output, _now() - started)
        if not node.local:
            recorder.ran, recorder.script_text, recorder.node = told.ran, told.script, node.name
        if record := recorder.finished(result, e.state):
            log(f"Job record: {record}")
        if result.status is JobStatus.DONE:
            log(f"Job complete: {result.output}")
        else:
            log(
                f"{e.spec.name}: {result.status.value}"
                + (f" -> {result.output}" if result.output else "")
                + (f" ({result.error})" if result.error else "")
            )
        logger.log(
            logging.INFO if result.status is JobStatus.DONE else logging.WARNING,
            "Job %s: %s%s%s",
            e.spec.name,
            result.status.value,
            f" -> {result.output}" if result.output else "",
            f" ({result.error})" if result.error else "",
        )
        if result.status is JobStatus.PAUSED:
            log(f"{e.spec.name}: paused after pass 1; run it again to go on with pass 2")
        if log_file is not None:
            log_file.close()
        if result.status is JobStatus.DONE and self.app.delete_work_dir:
            record = self._clean_up(e, record)
            self._clean_nodes(e)
        # A shutdown's cancel isn't news (the job resumes on the next start), nor is a pause (no output, not an end).
        if not self._closing and result.status is not JobStatus.PAUSED:
            self.bus.emit(JobFinished(_copy(e.spec), result, _now() - started, record))
        return result.status

    def _wait_for_siblings(self, e: Entry, token: CancelToken, log: Callable[[str], None]) -> None:
        """Before a run: wait while another job on the source is being indexed or cropped (its index steps
        write the shared script). The lane takes no other one while e runs (_take_index). A cancel ends the
        wait, and the run then ends cancelled."""
        said = False
        while True:
            with self._lock:
                busy = next(
                    (o for o in self._siblings(e) if (o.indexing or o.cropping) and o.sample_percent is None), None
                )
            if busy is None or token.cancelled:
                return
            if not said:
                log(f"Waiting for {_variant(busy)}, which is indexing this source")
                said = True
            with self._admission:
                self._admission.wait(0.2)

    def _progress(self, e: Entry, token: CancelToken | None) -> ProgressFn:
        """A run's progress callback (a job's or the index lane's): sets e.progress, with the step's fps and eta
        when its encoder prints them, the seconds since the run started, and the job's time left: the step's eta
        where its encoder gives one, plus the rest of the job at the pace overall moved since this run's own work
        began (steps reused from an earlier run don't count). A pace alone would count a fast pass 1's speed for
        a slow pass 2, and barely move through it. Publishes it at most every _PROGRESS_INTERVAL (a step's start
        and end always). Time paused (the token's) doesn't count."""

        def clock() -> float:
            return _now() - (token.paused_seconds if token is not None else 0.0)

        started = clock()
        last = 0.0
        base: tuple[float, float] | None = None  # (time, overall) at the first step this run does itself

        def progress(p: StepProgress) -> None:
            nonlocal last, base
            now = clock()
            if base is None and not p.reused:
                base = (now, p.overall)
            pace = None  # of the job a second
            if base is not None and p.overall - base[1] >= _ETA_AFTER[0] and now - base[0] >= _ETA_AFTER[1]:
                pace = (p.overall - base[1]) / (now - base[0])
            left = None
            if p.eta is not None and (pace or not p.rest):
                left = p.eta + (round(p.rest / pace) if pace and p.rest else 0)
            elif pace:
                left = round((1 - p.overall) / pace)
            e.progress = {
                "step": p.step.label,
                "index": p.index,
                "total": p.total,
                "fraction": round(p.fraction, 4),
                "overall": round(p.overall, 4),
                "reused": p.reused,
                "fps": None if p.fps is None else round(p.fps, 2),
                "eta": p.eta,
                "elapsed": round(now - started),
                "left": left,
            }
            if p.fraction in (0.0, 1.0) or now - last >= _PROGRESS_INTERVAL:
                last = now
                self.events.publish("progress", id=e.id, **e.progress)

        return progress

    def _contains_job_files(self, folder: Path, job: Entry) -> bool:
        """Under the lock: cleanup must preserve declared inputs and reserved or published outputs."""
        folder = folder.resolve()
        if any(path.is_relative_to(folder) for run in self._runs.values() for path in run.paths.outputs):
            return True
        for entry in (job, *self._entries.values()):
            if entry.state.output and entry.state.output.resolve().is_relative_to(folder):
                return True
            if any(path.resolve().is_relative_to(folder) for path in entry.spec.inputs.files()):
                return True
        return False

    def _delete_work_dir(self, e: Entry) -> dict[Path, Path]:
        """Under the queue lock, archive and delete only files belonging to the selected cleanup folder."""
        spec = e.spec
        folder = spec.cleanup_dir
        key = _same_file(folder)
        for other in self._entries.values():
            if other is not e and _same_file(other.spec.cleanup_dir) == key:
                raise OSError(f"{_variant(other)} uses it too")
        if self._contains_job_files(folder, e):
            raise OSError("It contains a job input or output")
        if spec.work_location is not None:
            if not plain_work_path(spec.work_location.root, folder):
                raise OSError("The work folder is linked to another location")
            with claims.finished_lock:  # another job can be linking a completed encode from this folder
                return clean_job_dir(spec.inputs.source, folder, self.records_dir)
        if key in self._tool_sources:
            raise OSError("Batch index is indexing its source")
        if not e.source_lock.acquire(blocking=False):
            raise OSError("A preview is reading it")
        try:
            return clean_work_dir(spec.inputs.source, self.records_dir)
        finally:
            e.source_lock.release()

    def _clean_up(self, e: Entry, record: Path | None) -> Path | None:
        """Clean a completed job's work folder and return its archived record's location."""
        with self._lock:
            try:
                kept = self._delete_work_dir(e)
            except OSError as ex:
                self._log(e, f"Work folder kept: {ex}")
                return record
        self._log(e, f"Work folder deleted: {e.spec.cleanup_dir}")
        logger.info("%s: work folder deleted (records kept in %s)", e.spec.name, self.records_dir)
        return kept.get(record) if record is not None else None

    def delete_work_dirs(self, entries: Iterable[Entry]) -> tuple[list[str], dict[str, str]]:
        """Clean removed jobs' folders unless another job still needs the folder or cleanup fails."""
        deleted, kept = [], {}
        entries = list(entries)
        for e in entries:
            self._clean_nodes(e)
        folders = {_same_file(e.spec.cleanup_dir): e for e in entries}
        with self._lock:
            for e in folders.values():
                folder = e.spec.cleanup_dir
                if not folder.is_dir():
                    continue
                try:
                    self._delete_work_dir(e)
                except OSError as ex:
                    kept[str(folder)] = str(ex)
                    continue
                deleted.append(str(folder))
                logger.info("Work folder deleted: %s", folder)
        return deleted, kept

    def _clean_nodes(self, e: Entry) -> None:
        """Have the nodes delete the work folders they have for e's source, unless another job there needs them. One
        that's away does it when it's back."""
        with self._lock:
            source = _same_file(e.spec.inputs.source)
            others = [o for o in self._entries.values() if o is not e and _same_file(o.spec.inputs.source) == source]
            for node_id in list(e.state.node_steps):
                node = self.nodes.find(node_id)
                if any(node_id in o.state.node_steps or _on(o, node_id) for o in others):
                    continue
                del e.state.node_steps[node_id]
                if node is None:
                    continue
                try:
                    self.nodes.clean(node, cleanup(node, e.spec.inputs.source, self.nodes))
                except Unreachable as ex:
                    self._log(e, f"Work folder kept on {node.name}: {ex}")

    # --- Tools › Batch index ------------------------------------------------------------

    def claim_source(self, work: Path) -> str:
        """Tools › Batch index takes a source to index it: "" once taken, else why it can't (a job on the source is
        queued, running, or in the index lane). Until release_source, the source's jobs can't be queued, and the
        index lane holds them back."""
        folder = _same_file(work)
        with self._lock:
            for e in self._entries.values():
                if _same_file(e.spec.work_dir) != folder:
                    continue
                if e.running or e.queued:
                    return f"{_variant(e)} is queued or running"
                if e.indexing or e.index_queued or e.sampling or e.scanning or e.cropping:
                    return f"{_variant(e)} is in the index lane"
            self._tool_sources.add(folder)
        self._queue_changed()
        return ""

    def release_source(self, work: Path) -> None:
        with self._lock:
            self._tool_sources.discard(_same_file(work))
        self._index_wake.set()
        self._queue_changed()

    def tool_indexing(self, e: Entry) -> bool:
        """Whether Batch index is indexing the job's source now."""
        with self._lock:
            return self._tool_busy(e)

    def _tool_busy(self, e: Entry) -> bool:
        return bool(self._tool_sources) and _same_file(e.spec.work_dir) in self._tool_sources

    # --- the index lane ------------------------------------------------------------------

    def index(self, ids: Iterable[str], *, first: bool = False, in_order: bool = False) -> list[str]:
        """Put jobs in the index lane, in queue order, after the ones there (`first`: before them, e.g. the
        job open in the editor; one already waiting moves up, and neither waits for an encode on its disk;
        `in_order`: each at its queue place among them, behind any asked for first).
        Jobs that reuse an encode, are queued, running or being indexed are left out. Returns the ids it took."""
        wanted = set(ids)
        taken = []
        with self._lock:
            for e in self.entries():
                if e.id not in wanted or not e.spec.encodes_video or e.busy or e.indexing or e.sampling or e.scanning:
                    continue
                if not e.index_queued or first:
                    e.index_queued, e.index_error = True, ""
                    e.index_now = e.index_now or first
                    taken.append(e.id)
            rest = [i for i in self._index_order if i not in taken]
            if first:
                self._index_order = taken + rest
            elif in_order:
                place = {i: n for n, i in enumerate(self._order)}
                for i in taken:
                    at = next(
                        (
                            n
                            for n, o in enumerate(rest)
                            if o in self._entries and not self._entries[o].index_now and place.get(o, -1) > place[i]
                        ),
                        len(rest),
                    )
                    rest.insert(at, i)
                self._index_order = rest
            else:
                self._index_order = rest + taken
            self._save_lane()
            if taken and not self._index_active and not self._closing:
                self._index_active = True
                self._indexer = threading.Thread(target=self._index_work, name="indexer", daemon=True)
                self._indexer.start()
        self._index_wake.set()
        for job_id in taken:
            self._changed(self.get(job_id))
        self._queue_changed()
        return taken

    def sample(self, job_id: str, percent: int, search: crfsearch.Target | optimize.Goal | None = None) -> bool:
        """A test encode of the job (core/pipeline/sample.py): first in the index lane, which indexes it if it
        has to, then encodes percent of the video. The job is locked meanwhile, but its preview opens once it's
        indexed (one waiting in the lane moves up). With search, a CRF search for that target instead
        (core/pipeline/crfsearch.py; ValueError for a job that doesn't encode at a CRF), or the settings optimizer
        (optimize.py; x264 and x265 only). False for a job that
        reuses an encode, has no plan yet, or is queued, running or being indexed. During its field scan it follows
        the scan."""
        percents = PERCENTS if search is None else (QUICK, *PERCENTS)
        if percent not in percents:
            raise ValueError(f"percent: one of {', '.join(map(str, percents))}")
        target = search.target if isinstance(search, optimize.Goal) else search
        if target is not None and target.needs_gpu and not (gpu := self.cvvdp_gpu()):
            raise ValueError(f"CVVDP needs a GPU: {gpu.error}")
        if target is not None:  # the whole run's, whatever Settings says later
            target = replace(target, screen=self.cvvdp_screen)
            search = replace(search, target=target) if isinstance(search, optimize.Goal) else target
        with self._lock:
            e = self.get(job_id)
            if isinstance(search, optimize.Goal):
                optimize.check(e.spec, search)
            elif search is not None:
                crfsearch.check(e.spec)
            if e.plan is None or e.probe_error or e.busy or e.indexing or e.cropping or e.sampling:
                return False
            e.sample_percent, e.search = percent, search
            if search is None:
                e.sample_error = ""
            elif isinstance(search, optimize.Goal):
                e.optimize_error = ""
            else:
                e.search_error = ""
            if e.scanning:  # the lane is on the job: _index reads it when the scan ends
                return True
            if self.index([job_id], first=True):
                return True
            e.sample_percent = e.search = None
            return False

    def cvvdp_gpu(self) -> Gpu:
        """The GPU quality scores measure CVVDP on, or why they don't. The first call starts VapourSynth, and times
        the GPUs when there are several (seconds), so not under the lock."""
        find = self.services.find_gpu
        return find(self.app.tools.vs_plugins, self.cvvdp_choice) if find else Gpu(error="Vship isn't set up")

    def cvvdp_gpus(self) -> tuple[Gpu, ...]:
        """The GPUs CVVDP could run on, software ones too."""
        return self.services.list_gpus(self.app.tools.vs_plugins)[0] if self.services.list_gpus else ()

    def set_sample_quality(self, on: bool) -> None:
        self.sample_quality = on  # the next test encode's

    def set_index_waits_for_disk(self, on: bool, during_video: bool | None = None) -> None:
        self.index_waits_for_disk = on
        if during_video is not None:
            self.index_during_video = during_video
        self._index_wake.set()  # jobs held back go now (or wait from now)

    def stop_indexing(self, ids: Iterable[str] | None = None) -> None:
        """Take jobs (default: all) out of the index lane; the one being indexed is cancelled."""
        wanted = set(ids) if ids is not None else None
        with self._lock:
            dropped = [e for e in self.entries() if e.index_queued and (wanted is None or e.id in wanted)]
            for e in dropped:
                e.index_queued = e.index_now = e.index_held = e.gave_way = False
                e.sample_percent = e.search = None
                e.crop_pending = e.queue_after_crop = False  # its auto crop stays pending (spec.autocrop): enqueue
            if dropped:
                self._admission.notify_all()
            current = next((e for e in self.entries() if e.indexing or e.sampling or e.scanning or e.cropping), None)
            if self._index_cancel is not None and (wanted is None or current is not None and current.id in wanted):
                self._index_cancel.cancel()
            self._save_lane()
        self._index_wake.set()
        for e in dropped:
            self._changed(e)
        self._queue_changed()

    def _save_lane(self) -> None:
        """Under the lock: the lane's order in the store, so a restart goes on with it. Not once shutting
        down: stopping the lane then keeps it for the next start."""
        if self._closing:
            return
        ids = [e.id for e in self.entries() if e.indexing or e.scanning] + [
            i for i in self._index_order if i in self._entries and self._entries[i].index_queued
        ]
        self.store.set_global(LANE_SETTING, ids)

    def _encode_disks(self) -> frozenset[str]:
        """Under the lock: the disks the encode queue reads now, or is about to (between two jobs)."""
        entries = [run.entry for run in self._runs.values() if run.node.local]
        if not entries and self._active and not self._stop_after_current and (head := self._next()):
            entries.append(head)
        paths = set()
        for entry in entries:
            if self.index_during_video and _video_only(entry):
                continue
            spec = entry.spec
            paths.update(
                filter(None, (spec.inputs.source, spec.inputs.encode, spec.work_dir, spec.job_dir, spec.output_dir))
            )
            paths.update(spec.inputs.audio + spec.inputs.subtitles)
        return frozenset().union(*(disks(p) for p in paths))

    def _index_wait(self, e: Entry, busy: frozenset[str]) -> str:
        if self._tool_busy(e):
            return "Waiting for Batch index, which is indexing this source"
        if self._runs:
            paths = RunPaths.for_job(e.spec, None)
            if any(paths.conflicts(run.paths) for run in self._runs.values()):
                return "A running job is using these files"
            here = {run.entry.id for run in self._runs.values() if run.node.local}
            alone = not self.concurrency.enabled and e.sample_percent is None
            if alone and any(o.id in here for o in self._siblings(e)):
                return "A running job is using this source"
        if e.sample_percent is not None and self.concurrency.limit_samples:
            if reason := self._capacity(encoder_type(e.spec)):
                return reason
        if not e.index_now and busy:
            spec = e.spec
            if busy & (disks(spec.inputs.source) | disks(spec.work_dir) | disks(spec.job_dir)):
                return "Waiting for the encode using this disk"
        return ""

    def _take_index(self) -> tuple[Entry | None, bool, list[Entry]]:
        """(the next job to index, whether any are left, jobs held back or let go). A job still probing
        waits; so does one on a disk an encode reads (`index_waits_for_disk`; not while the encode only
        encodes video, `index_during_video`) unless it was asked for by itself, and a job on another disk goes
        ahead of it. One whose source another job is running waits
        in any case."""
        with self._lock:
            waiting = [
                self._entries[i] for i in self._index_order if i in self._entries and self._entries[i].index_queued
            ]
            self._index_order = [e.id for e in waiting]
            busy = self._encode_disks() if self.index_waits_for_disk else frozenset()
            # a new job still probing that the lane takes once probed: the jobs below it wait for it (seconds)
            place = {i: n for n, i in enumerate(self._order)}
            ahead = min((place[e.id] for e in self._entries.values() if e.probing and e.index_on_probe), default=None)
            taken, changed = None, []
            for e in waiting:
                reason = "" if e.probing else self._index_wait(e, busy)
                held = bool(reason)
                if held != e.index_held or reason != e.index_wait_reason:
                    e.index_held, e.index_wait_reason = held, reason
                    changed.append(e)
                behind = ahead is not None and not e.index_now and place.get(e.id, -1) > ahead
                if taken is None and not e.probing and not held and not behind:
                    taken = e
            if taken is not None and not self._closing:
                self._lane_paths = RunPaths.for_job(taken.spec, None)
                self._sample_kind = encoder_type(taken.spec) if taken.sample_percent is not None else None
                self._index_order.remove(taken.id)
                taken.index_queued, taken.index_now, taken.indexing, taken.progress = False, False, True, None
                self._index_cancel = self._token()
                return taken, True, changed
            if not waiting or self._closing:
                self._index_active = False
                self._settle()
                return None, False, changed
            return None, True, changed

    def _lane_waits(self) -> bool:
        """Whether the lane could take a job now that isn't an optimizer's."""
        with self._lock:
            busy = self._encode_disks() if self.index_waits_for_disk else frozenset()
            kind, self._sample_kind = self._sample_kind, None  # the place the optimizer would leave
            try:
                return any(
                    o.index_queued
                    and not o.probing
                    and not isinstance(o.search, optimize.Goal)
                    and not self._index_wait(o, busy)
                    for o in self._entries.values()
                )
            finally:
                self._sample_kind = kind

    def _index_work(self) -> None:
        while True:
            self._index_wake.clear()
            e, left, changed = self._take_index()
            for c in changed:
                if c is not e:
                    self._changed(c)
            if changed and e is None:
                self._queue_changed()  # the held count changed
            if e is not None:
                self._changed(e)
                self._queue_changed()
                try:
                    self._index(e)
                except Exception as ex:
                    logger.exception("%s: index worker failed", e.spec.name)
                    e.index_error = str(ex)
                finally:
                    with self._lock:
                        e.indexing = e.sampling = e.scanning = e.crop_pending = False
                        e.progress = self._index_cancel = None
                        self._sample_kind = self._lane_paths = None
                        if not (e.gave_way and self.index([e.id])):  # else it's in the lane again, behind the others
                            e.sample_percent = e.search = None
                            e.gave_way = False
                        self._queue_cropped(e)
                        self._save(e)
                        self._save_lane()
                        self._changed(e)
                        self._queue_changed()
            elif left:
                self._index_wake.wait(1.0)
            else:
                break
        self._queue_changed()

    def _queue_cropped(self, e: Entry) -> None:
        """Under the lock, the lane done with e: a job queued while its auto crop was pending is queued now that
        its crop is set. Stopped, or its detection failed, it stays unqueued (never encoded uncropped)."""
        if not e.queue_after_crop:
            return
        e.queue_after_crop = False
        if self._entries.get(e.id) is e and not e.spec.autocrop and e.runnable and not self._tool_busy(e):
            e.queued = True
            e.index_queued = e.index_now = e.index_held = False
        self._admission.notify_all()  # a worker waiting for it takes it now, or stops

    def _index(self, e: Entry) -> None:
        log_file = _open_log(e)  # makes the work folder too

        def log(line: str) -> None:
            self._log(e, line, log_file)

        progress = self._progress(e, self._index_cancel)

        def on_record(_r: StepRecord) -> None:
            with self._lock:
                self._save(e)

        error = ""
        self._queue_event("index.started", e)
        log(f"### {_variant(e)}: index ({datetime.now().isoformat(timespec='seconds')})")
        try:
            if e.probe_error:
                raise ToolError(f"The job couldn't be probed: {e.probe_error}")
            if missing := missing_inputs(e.spec):
                raise ToolError("Missing input: " + ", ".join(str(p) for p in missing))
            e.spec.prepare_work_dirs()
            with self._lock:
                steps = index_steps(e.spec, self.app, e.source_video, e.burn)
                scan = field_scan_steps(e.spec, e.source_video)
                cancel = self._index_cancel
                sharing = [o.id for o in self._entries.values() if o.spec.work_dir == e.spec.work_dir]
            if self.services.release_preview is not None:
                self.services.release_preview(sharing)  # a step may write a file a preview clip holds open
            if cancel is None:
                raise RuntimeError("index lane: no cancel event")
            if not e.source_lock.acquire(blocking=False):
                log("Waiting for the preview, which is indexing this source")
                while not e.source_lock.acquire(timeout=0.2):
                    if cancel.cancelled:
                        raise Cancelled()
            try:
                # The job's records (no run of it can start while it's in the lane), so its encode reuses these steps.
                run_steps(
                    steps,
                    e.state.steps,
                    log=log,
                    cancel=cancel,
                    progress=progress,
                    on_record=on_record,
                    runner=self.services.runner,
                    share=Sharing.for_job(e.spec),
                )
                if e.spec.autocrop and self.services.detect_crop is not None:  # a template's auto crop
                    with self._lock:
                        e.indexing, e.progress = False, None  # it can be edited again (a hand crop wins)
                    self._detect_crop(e)
            finally:
                e.source_lock.release()
            if scan:
                self._scan(e, scan, cancel, log)
        except Cancelled:
            error = "Cancelled"
        except (ToolError, OSError, ValueError) as ex:
            error = str(ex)
        except Exception as ex:  # a bug must not stop the lane
            logger.exception("%s: indexing raised", e.spec.name)
            error = f"{type(ex).__name__}: {ex}"
        log(f"{e.spec.name}: index " + (f"failed ({error})" if error else "done"))
        if error and error != "Cancelled":
            logger.warning("%s: index failed: %s", e.spec.name, error)
        else:
            logger.info("%s: index %s", e.spec.name, "canceled" if error else "done")
        self._queue_event("index.finished", e, error=error or None)
        if not self._closing:
            self.bus.emit(IndexFinished(_copy(e.spec), error or None))
        with self._lock:  # a test encode asked for during the scan (sample) is read with the scan's end
            percent = None if error else e.sample_percent
            if percent is not None:
                e.indexing, e.scanning, e.sampling, e.progress = False, False, True, None
            else:
                e.scanning = False  # one asked for from here goes in the lane again
        if percent is not None:
            self._changed(e)
            self._queue_changed()
            if e.search is not None:
                self._search(e, percent, e.search, log, progress, on_record)
            else:
                self._sample(e, percent, log, progress, on_record)
        if log_file is not None:
            log_file.close()
        e.index_error = "" if error == "Cancelled" else error

    def _scan(self, e: Entry, steps: list[Step], cancel: CancelToken, log: Callable[[str], None]) -> None:
        """The lane's field scan of an indexed job (build.field_scan_steps), with the source unlocked: the preview
        opens and the job can be edited meanwhile (JobView.SCANNING). An edit saves the job, so the steps' records
        go to their own dict and into the job's under the lock. Then the jobs on the source are planned again."""
        with self._lock:
            e.indexing, e.scanning, e.progress = False, True, None
            records = {s.id: r for s in steps if (r := e.state.steps.get(s.id)) is not None}
        self._changed(e)
        self._queue_changed()

        def on_record(r: StepRecord) -> None:
            with self._lock:
                e.state.steps[r.id] = r
                self._save(e)

        run_steps(
            steps,
            records,
            log=log,
            cancel=cancel,
            progress=self._progress(e, cancel),
            on_record=on_record,
            runner=self.services.runner,
            share=Sharing.for_job(e.spec),
        )
        self._scanned(e)

    def _sample(
        self, e: Entry, percent: int, log: Callable[[str], None], progress: ProgressFn, on_record: Callable
    ) -> None:
        """The lane's test encode of an indexed job: the script's info, then the sample's steps (their records
        are the job's, so the same sample again is reused), with sample_quality its quality score. The result
        goes to sample.json; a failure to e.sample_error."""
        error = ""
        self._queue_event("sample.started", e, percent=percent)
        log(f"### {_variant(e)}: test encode, {percent}% ({datetime.now().isoformat(timespec='seconds')})")
        try:
            with self._lock:
                if e.plan is None:
                    raise ToolError("The job has no plan")
                spec, plan, container = e.spec, e.plan, e.spec.container(self.rule_set(e))
                cancel, quality = self._index_cancel, self.sample_quality
                app = self.app
            if cancel is None:
                raise RuntimeError("index lane: no cancel event")
            if self.services.release_preview is not None:
                self.services.release_preview([f"{e.id}:sample"])  # its clips hold the MKV a rerun writes
            run = partial(
                run_steps,
                records=e.state.steps,
                log=log,
                cancel=cancel,
                progress=progress,
                on_record=on_record,
                runner=self.services.runner,
            )
            run(prepare_steps(spec, plan, app))
            cvvdp = self.cvvdp_gpu() if quality else NO_GPU
            screen = self.cvvdp_screen
            run(sample_steps(spec, plan, app, container, percent, quality, cvvdp=cvvdp, screen=screen))
            result = finish(spec, plan, container, percent, e.state.steps, quality, app=app, screen=screen)
            rate = f"{result.kbps:.0f} kb/s" if result.kbps is not None else "no bitrate (no frame rate)"
            size = f", about {result.estimate_mb / 1000:.2f} GB for the whole video" if result.estimate_mb else ""
            score = f", SSIMULACRA2 {result.ssimulacra2:.2f}" if result.ssimulacra2 is not None else ""
            score += f", XPSNR {result.xpsnr:.2f} dB" if result.xpsnr is not None else ""
            score += f", CVVDP {result.cvvdp:.2f}" if result.cvvdp is not None else ""
            score += f" (worst block {result.cvvdp_worst:.2f})" if result.cvvdp_worst is not None else ""
            log(f"Test encode: {result.frames} frames of {result.total_frames}, {rate}{size}{score}")
        except Cancelled:
            error = "Cancelled"
        except (ToolError, OSError, ValueError) as ex:
            error = str(ex)
        except Exception as ex:  # a bug must not stop the lane
            logger.exception("%s: test encode raised", e.spec.name)
            error = f"{type(ex).__name__}: {ex}"
        log(f"{e.spec.name}: test encode " + (f"failed ({error})" if error else "done"))
        self._queue_event("sample.finished", e, error=error or None)
        with self._lock:
            e.sample_error = "" if error == "Cancelled" else error

    def _search(
        self,
        e: Entry,
        percent: int,
        wanted: crfsearch.Target | optimize.Goal,
        log: Callable[[str], None],
        progress: ProgressFn,
        on_record: Callable,
    ) -> None:
        """The lane's CRF search of an indexed job, or its settings optimizer: the script's info, then the tries (each
        a sample with its quality score, their records the job's, so one made before is reused). The result goes to
        search.json or optimize.json, after every try too; a failure to e.search_error or e.optimize_error.
        An optimizer takes an hour or more, so after a try it lets the other jobs in the lane go first (gave_way)."""
        error = ""
        goal, target = (wanted, wanted.target) if isinstance(wanted, optimize.Goal) else (None, wanted)
        what, event = ("Optimizer", "optimize") if goal is not None else ("CRF search", "search")
        most = goal.budget if goal is not None else crfsearch.MAX_TRIES + crfsearch.CHECKS
        if not e.gave_way:
            self._queue_event(f"{event}.started", e, percent=percent, metric=target.metric.value, target=target.value)
        e.gave_way = False
        started = datetime.now().isoformat(timespec="seconds")
        log(f"### {_variant(e)}: {what} for {target}, {amount(percent)} ({started})")
        try:
            with self._lock:
                if e.plan is None:
                    raise ToolError("The job has no plan")
                spec, plan, container = e.spec, e.plan, e.spec.container(self.rule_set(e))
                cancel, app = self._index_cancel, self.app
            if cancel is None:
                raise RuntimeError("index lane: no cancel event")
            run = partial(
                run_steps,
                records=e.state.steps,
                log=log,
                cancel=cancel,
                on_record=on_record,
                runner=self.services.runner,
            )
            run(prepare_steps(spec, plan, app), progress=progress)

            def run_try(steps: list[Step], n: int) -> None:
                def tried(p: StepProgress) -> None:  # the tries share the bar, as many as there can be
                    label = f"{what}, try {n + 1}: {p.step.label}"
                    overall = min(1.0, (n + p.overall) / most)
                    progress(replace(p, step=replace(p.step, label=label), overall=overall, eta=None))

                run(steps, progress=tried)
                self._changed(e)  # the try shows on the job
                if goal is not None and self._lane_waits():
                    raise _GiveWay

            gpu = self.cvvdp_gpu() if target.needs_gpu else NO_GPU
            if goal is not None:
                optimize.optimize(
                    spec,
                    plan,
                    app,
                    container,
                    percent,
                    goal,
                    e.state.steps,
                    run_try,
                    log,
                    gpu,
                    lambda: self._changed(e),
                )
            else:
                result = crfsearch.search(spec, plan, app, container, percent, target, e.state.steps, run_try, log, gpu)
                found = crfsearch.answer(result.tries, target)
                if found is None:
                    lowest = min(t.crf for t in result.tries)
                    log(f"CRF search: no CRF tried reaches {target} (the lowest: {lowest:g})")
                else:
                    log(f"CRF search: CRF {found:g} is the highest that reaches {target}")
                    if result.checked:
                        log(f"CRF search: CRF {result.crf:g} reaches it on other scenes too")
                    elif result.checked is not None:
                        log(f"CRF search: on other scenes not even CRF {result.crf:g} reaches it")
                    best = next((t for t in result.tries if t.crf == found), None)
                    if over := crfsearch.over_source(best, plan):
                        log(f"CRF search: that's {over}. A lower target makes it smaller")
        except _GiveWay:
            log(f"{e.spec.name}: Optimizer waits for the other jobs in the index lane, then goes on")
            e.gave_way = True
            return
        except Cancelled:
            error = "Cancelled"
        except (ToolError, OSError, ValueError) as ex:
            error = str(ex)
        except Exception as ex:  # a bug must not stop the lane
            logger.exception("%s: %s raised", e.spec.name, what)
            error = f"{type(ex).__name__}: {ex}"
        log(f"{e.spec.name}: {what} " + (f"failed ({error})" if error else "done"))
        self._queue_event(f"{event}.finished", e, error=error or None)
        with self._lock:
            said = "" if error == "Cancelled" else error
            if goal is not None:
                e.optimize_error = said
            else:
                e.search_error = said

    def _versions(self, names: Sequence[str]) -> dict[str, str]:
        return self.services.versions(self.app.tools, names) if self.services.versions else {}

    def job_log(self, job_id: str, line: str) -> None:
        """A line in a job's log from outside a run (an action or a plugin, after the job ended): shown in
        the browser and appended to <source>_tmp/videoforge.log (when there still is one: a done job's may
        be deleted). A job no longer in the queue is skipped."""
        with self._lock:
            e = self._entries.get(job_id)
        if e is None:
            return
        log_file = _open_log(e) if e.spec.job_dir.is_dir() else None
        try:
            self._log(e, line, log_file)
        finally:
            if log_file is not None:
                log_file.close()

    def _queue_event(self, kind: str, e: Entry, **fields: Any) -> None:
        if self.queue_events is not None:
            self.queue_events.write(event(kind, job=e.id, name=e.spec.name, **fields))

    def _log(self, e: Entry, line: str, file=None, step: str | None = None) -> None:
        """step: the step whose output it is (several run at once while audio encodes run beside the video)."""
        with self._lock:
            e.log.append(line)
            if step is not None:
                e.step_lines.setdefault(step, deque(maxlen=STEP_LINES)).append(line)
            e.event_seq += 1
            self.events.publish("log", id=e.id, seq=e.event_seq, line=line, step=step)
        if file is not None:
            try:
                file.write(f"{datetime.now():%H:%M:%S} {line}\n")
            except OSError:
                pass

    def log_snapshot(self, e: Entry) -> dict[str, Any]:
        with self._lock:
            return {"seq": e.event_seq, "steps": self.step_output(e), "lines": list(e.log)}

    def step_output(self, e: Entry) -> list[dict[str, Any]]:
        """The last run's steps with their output: all of it while it's in memory, else the saved tail."""
        out = []
        for run in e.state.run:
            lines = e.step_lines.get(run.id)
            item = step_json(run, with_tail=False)
            item["lines"] = list(lines) if lines is not None else list(run.tail)
            item["partial"] = lines is None and len(run.tail) >= STEP_TAIL
            out.append(item)
        return out


def _on(e: Entry, node_id: str) -> bool:
    return e.running and e.state.remote is not None and e.state.remote.node == node_id


def step_json(run: StepRun, *, with_tail: bool = True) -> dict[str, Any]:
    data = to_json(run)
    if not with_tail:
        data.pop("tail")
    return data


def _made(e: Entry, output: Path, seconds: float) -> RunMade | None:
    """What a run that wrote its output made, for the job's summary; None when the file can't be read."""

    def size(path: Path) -> int | None:
        try:
            return path.stat().st_size
        except OSError:
            return None

    made = size(output)
    if made is None:
        return None
    reused = sum(r.status is StepStatus.REUSED for r in e.state.run)
    return RunMade(made, size(e.spec.inputs.source), round(seconds, 1), reused)


def _variant(e: Entry) -> str:
    """A job as told apart from the others on its source."""
    return f"{e.spec.name} ({e.spec.label})" if e.spec.label else e.spec.name


def _field_steps(video: VideoSettings) -> list[tuple[str, bool]]:
    """A job's Field steps, as a hand edit changes them."""
    return [(f.script, f.enabled) for f in video.filters if f.category is FilterCategory.FIELD]


def _copy(obj):
    from copy import deepcopy

    return deepcopy(obj)


def _clock(at: float) -> str:
    """A scheduled time for the log, in the server's local time."""
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


def _now() -> float:
    import time

    return time.monotonic()


def _open_log(e: Entry):
    """The job's own log, appended to on every run."""
    try:
        if e.spec.work_location and not plain_work_path(e.spec.work_location.root, e.spec.job_dir):
            return None
        e.spec.job_dir.mkdir(parents=True, exist_ok=True)
        return open(e.spec.job_dir / "videoforge.log", "a", encoding="utf-8", buffering=1)
    except OSError:
        return None
