"""The node's side of the connection, and the runs it does for the hub.

One thread keeps the connection (and opens it again when it's lost), one sends, and each run has its own. A run
doesn't notice a lost connection: what it did waits in its spool until the hub has taken it in.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
import logging
import os
from pathlib import Path
import shutil
import threading
import time
from typing import TYPE_CHECKING, Any
import uuid

from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException
from websockets.sync.client import ClientConnection, connect

from videoforge import build, version
from videoforge.core import custom_audio
from videoforge.core.config import AppConfig, Tools
from videoforge.core.disks import low_space
from videoforge.core.execute.control import Priority
from videoforge.core.execute.process import Cancelled, CancelToken
from videoforge.core.job import JobResult, JobSpec, JobState, JobStatus, StepRecord, StepRun
from videoforge.core.models import Plan
from videoforge.core.path_map import JOB, Access, Incoming
from videoforge.core.pipeline.run import OutputTarget, run_job
from videoforge.core.pipeline.steps import StepProgress
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.record import used_tools
from videoforge.core.tools import find, versions
from videoforge.core.workdir import WorkLocation, work_dir
from videoforge.node.cache import Cache
from videoforge.node.protocol import BATCH, CONNECT_PATH, MAX_MESSAGE, PROTOCOL, dumps, loads
from videoforge.node.spool import Spool, saved_runs
from videoforge.node.transfer import HubFiles, TransferError
from videoforge.usage import Meter

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet

logger = logging.getLogger(__name__)
RECONNECT = (1.0, 30.0)  # seconds between tries, doubling from the first to the second
# ... with a key the hub refuses: rarely, since wrong keys count like wrong passwords, and would lock this address
# out of the hub's page too
WRONG_KEY = 300.0
USAGE = 3.0  # seconds between two messages on how busy this computer is
LOCAL_PROFILE = "Node"  # the profile folder in a node's own work folder
GB = 1024**3


class Refused(RuntimeError):
    """The hub won't have this node (another version, a wrong key)."""


@dataclass(slots=True)
class Services:
    """What tests swap out."""

    run: Callable[..., JobResult] = run_job
    rule_set: Callable[[str], RuleSet] | None = None
    rule_sets: Callable[[], dict[str, dict[str, str]]] | None = None  # rule_sets.installed
    versions: Callable[[Tools, list[str]], dict[str, str]] = versions


@dataclass(eq=False)
class Run:
    id: str
    spool: Spool
    token: CancelToken = field(default_factory=CancelToken)
    state: JobState = field(default_factory=JobState)
    live: dict[str, Any] | None = None  # the newest progress not sent yet
    source: str = ""  # its folder in the cache (a transfer)
    done: bool = True  # nothing works on it any more
    dropped: bool = False  # the hub doesn't want it: gone once it stops


class Agent:
    def __init__(
        self,
        hub: str,
        key: str,
        name: str,
        app: AppConfig,
        data_dir: Path,
        *,
        work_root: Path | None = None,
        cache_dir: Path | None = None,
        services: Services | None = None,
        reconnect: tuple[float, float] = RECONNECT,
    ) -> None:
        build()  # read now: files updated later aren't the code that's running
        self.hub, self.key, self.name = hub.rstrip("/"), key, name
        self.app, self.work_root = app, work_root
        self.cache = Cache(cache_dir or data_dir / "cache")
        self.runs_dir = data_dir / "runs"
        self.services = services or Services()
        if self.services.rule_sets is None:
            from videoforge.rule_sets import installed

            self.services.rule_sets = installed
        self.rule_sets = self.services.rule_sets()  # now, like build()
        self.reconnect = reconnect
        self.instance = uuid.uuid4().hex  # tells this process from another one using its key
        self.connected = threading.Event()
        self.trouble = ""  # why there's no connection, once a try has failed (the tray shows it)
        self.refused = False  # by the hub: trying again won't help until someone does something
        self._closing = threading.Event()
        self._cond = threading.Condition()  # the runs, and what there is to send
        self._outbox: list[dict[str, Any]] = []
        self._ws: ClientConnection | None = None
        self._runs = {i: Run(i, s) for i, s in saved_runs(self.runs_dir).items()}
        for run in self._runs.values():
            if not run.spool.finished:  # this node stopped during it: the hub starts it again, from its last step
                run.spool.add("finished", status="lost", error="The node stopped during this job")

    @property
    def busy(self) -> bool:
        """Whether it's working on a job."""
        with self._cond:
            return any(not r.done for r in self._runs.values())

    # --- the connection ----------------------------------------------------------------

    def serve(self) -> None:
        """Until close(). Every trouble with the hub is waited out."""
        delay, said = self.reconnect[0], ""
        while not self._closing.is_set():
            started, wait, refused = time.monotonic(), 0.0, False
            try:
                self._session()
                trouble = "The hub closed the connection"
            except Refused as ex:
                trouble, refused = f"The hub refused this node: {ex}", True
            except InvalidStatus as ex:
                code = ex.response.status_code
                trouble = f"The hub answered HTTP {code}"
                if code in (401, 403):
                    trouble, wait, refused = "The hub refused this node's key", WRONG_KEY, True
            except (OSError, ConnectionClosed, WebSocketException, ValueError) as ex:
                trouble = f"No connection to {self.hub} ({ex or type(ex).__name__})"
            finally:
                self.connected.clear()
            if self._closing.is_set():
                return
            self.trouble, self.refused = trouble, refused
            if time.monotonic() - started > 60:  # it held for a while
                delay, said = self.reconnect[0], ""
            if trouble != said:
                logger.warning("%s. Trying again until it works", trouble)
                said = trouble
            self._closing.wait(max(delay, wait))
            delay = min(delay * 2, self.reconnect[1])

    def _session(self) -> None:
        url = "ws" + self.hub.removeprefix("http") + CONNECT_PATH
        headers = {"Authorization": f"Bearer {self.key}"}
        with connect(url, additional_headers=headers, max_size=MAX_MESSAGE, open_timeout=15) as ws:
            ws.send(dumps(self._hello()))
            answer = loads(ws.recv(timeout=30))
            if answer["type"] != "welcome":
                raise Refused(answer.get("reason") or "no reason given")
            for run_id in answer.get("drop") or []:
                self._drop(run_id)
            with self._cond:
                self._outbox.clear()
                for run_id, seq in (answer.get("resume") or {}).items():
                    if run := self._runs.get(run_id):
                        run.spool.resume(int(seq))
                if self._closing.is_set():  # close() came while there was no connection to end yet
                    return
                self._ws = ws
            logger.info("Connected to %s as %s", self.hub, answer.get("name") or self.name)
            self.trouble, self.refused = "", False
            self.connected.set()
            over = threading.Event()
            sender = threading.Thread(target=self._send, args=(ws, over), name="node-send", daemon=True)
            sender.start()
            threading.Thread(target=self._tell_tools, name="node-tools", daemon=True).start()
            threading.Thread(target=self._tell_usage, args=(over,), name="node-usage", daemon=True).start()
            try:
                for text in ws:
                    self._received(loads(text))
            finally:
                over.set()
                with self._cond:
                    self._ws = None
                    self._cond.notify_all()
                sender.join(5)

    def _hello(self) -> dict[str, Any]:
        with self._cond:
            runs = [r.id for r in self._runs.values() if not r.dropped]
        return {
            "type": "hello",
            "protocol": PROTOCOL,
            "version": version(),
            "build": build(),
            "instance": self.instance,
            "name": self.name,
            "windows": os.name == "nt",
            "rule_sets": self.rule_sets,
            "allow_commands": self.app.allow_commands,
            "tools": [n for n in Tools.__dataclass_fields__ if find(n, getattr(self.app.tools, n))],
            "work_root": str(self.work_root) if self.work_root else None,
            "runs": runs,
        }

    def _tell_tools(self) -> None:
        """The tools' versions: each program is asked, which takes a while the first time."""
        try:
            found = self.services.versions(self.app.tools, list(Tools.__dataclass_fields__))
        except Exception:
            logger.exception("Couldn't read the tools' versions")
            return
        self._post({"type": "tools", "versions": {k: v for k, v in found.items() if v}})

    def _tell_usage(self, over: threading.Event) -> None:
        try:
            meter = Meter()
            while not over.wait(USAGE):
                self._post({"type": "usage", **meter.read()})
        except Exception:  # the jobs go on without it
            logger.exception("Couldn't read this computer's usage")

    def _post(self, message: dict[str, Any]) -> None:
        with self._cond:
            if self._ws is not None:
                self._outbox.append(message)
                self._cond.notify_all()

    def _wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def _send(self, ws: ClientConnection, over: threading.Event) -> None:
        try:
            while not over.is_set():
                messages: list[dict[str, Any]] = []
                with self._cond:
                    while not over.is_set() and not self._outbox and not self._waiting():
                        self._cond.wait(5)
                    messages, self._outbox = self._outbox, []
                    for run in self._runs.values():
                        if run.dropped:
                            continue
                        if events := run.spool.take(BATCH):
                            messages.append({"type": "events", "run": run.id, "events": events})
                        if run.live is not None:
                            messages.append({"type": "live", "run": run.id, **run.live})
                            run.live = None
                for message in messages:
                    ws.send(dumps(message))
        except (OSError, WebSocketException):
            pass  # the receiving side sees it too, and what wasn't confirmed goes out again
        finally:
            try:
                ws.close()
            except (OSError, WebSocketException):
                pass

    def _waiting(self) -> bool:
        return any(not r.dropped and (r.spool.waiting or r.live is not None) for r in self._runs.values())

    def _received(self, message: dict[str, Any]) -> None:
        kind, run = message["type"], self._runs.get(str(message.get("run", "")))
        if kind == "start":
            self._start(message)
        elif kind == "request":
            threading.Thread(target=self._answer, args=(message,), name="node-request", daemon=True).start()
        elif run is None:
            return
        elif kind == "control":
            self._control(run, message)
        elif kind == "forget":
            self._forget(run)
        elif kind == "drop":
            self._drop(run.id)

    @staticmethod
    def _control(run: Run, message: dict[str, Any]) -> None:
        run.state.pause_after_pass1 = bool(message.get("pause_after_pass1"))
        priority = message.get("priority")
        wanted = Priority(priority) if priority else None
        if run.token.priority is not wanted:
            run.token.set_priority(wanted)
        if message.get("cancel"):
            run.token.cancel()
        elif message.get("paused"):
            run.token.pause()
        else:
            run.token.resume()

    def _forget(self, run: Run) -> None:
        with self._cond:
            self._runs.pop(run.id, None)
        run.spool.delete()

    def _drop(self, run_id: str) -> None:
        """The hub gave up on a run (taken back, or its job is gone): it stops, and nothing is said about it."""
        with self._cond:
            run = self._runs.get(run_id)
            if run is None:
                return
            run.dropped = True
            done = run.done
        logger.info("Run %s was taken back by the hub", run_id)
        run.token.cancel()
        if done:
            self._forget(run)

    def close(self, timeout: float = 10) -> None:
        """Stop: running tools are ended. The hub starts their jobs again once this node is back."""
        self._closing.set()
        with self._cond:
            runs, ws = list(self._runs.values()), self._ws
        for run in runs:
            run.token.cancel()
        deadline = time.monotonic() + timeout
        while any(not r.done for r in runs) and time.monotonic() < deadline:
            time.sleep(0.05)
        if ws is not None:
            try:
                ws.close()
            except (OSError, WebSocketException):
                pass
        self._wake()

    # --- requests ------------------------------------------------------------------------

    def _answer(self, message: dict[str, Any]) -> None:
        reply: dict[str, Any] = {"type": "reply", "id": message.get("id"), "ok": True}
        try:
            if message.get("what") == "look":
                reply |= _look(Path(str(message["path"])))
            elif message.get("what") == "clean":
                self._clean(message)
            else:
                raise ValueError(f"Unknown request {message.get('what')!r}")
        except Exception as ex:
            reply |= {"ok": False, "error": str(ex) or type(ex).__name__}
        self._post(reply)

    def _clean(self, message: dict[str, Any]) -> None:
        """Delete a source's work folder here (the hub knows that no other job needs it)."""
        if key := message.get("cache"):
            with self._cond:
                if any(r.source == key and not r.done for r in self._runs.values()):
                    raise OSError("A job is using it")
            self.cache.drop(key)
            return
        source, tag = Path(str(message["source"])), str(message["tag"])
        if not tag or not source.is_absolute():
            raise ValueError("Not a node's work folder")
        folders = [work_dir(source, tag=tag)]
        if self.work_root is not None:
            shared = work_dir(source, self.work_root, tag)
            folders += [shared, self.work_root / LOCAL_PROFILE / shared.name]
        for folder in folders:
            if folder.is_dir() and not folder.is_symlink() and not folder.is_junction():
                shutil.rmtree(folder)

    # --- runs ----------------------------------------------------------------------------

    def _start(self, message: dict[str, Any]) -> None:
        run_id = str(message["run"])
        with self._cond:
            if run_id in self._runs or self._closing.is_set():
                return
            given = message.get("options") or {}
            token = CancelToken(
                encoder_priority=Priority(given.get("encoder_priority", self.app.encoder_priority)),
                tool_priority=Priority(given.get("tool_priority", self.app.tool_priority)),
            )
            run = Run(run_id, Spool(self.runs_dir / run_id), token, done=False)
            self._runs[run_id] = run
        self._control(run, message.get("control") or {})
        threading.Thread(target=self._execute, args=(run, message), name=f"run-{run_id}", daemon=True).start()

    def _execute(self, run: Run, message: dict[str, Any]) -> None:
        logger.info("Run %s: %s", run.id, message.get("name"))
        try:
            end = self._job(run, message)
        except Cancelled:
            end = {"status": JobStatus.CANCELLED.value, "error": "Cancelled"}
        except Exception as ex:
            logger.exception("Run %s failed", run.id)
            text = str(ex) or type(ex).__name__
            end = {"status": JobStatus.FAILED.value, "error": text}
        if self._closing.is_set() and end["status"] == JobStatus.CANCELLED.value:
            end = {"status": "lost", "error": "The node stopped during this job"}
        logger.info("Run %s: %s%s", run.id, end["status"], f" ({end['error']})" if end.get("error") else "")
        run.spool.add("finished", **end)
        with self._cond:
            run.done = True
            dropped = run.dropped
            self._cond.notify_all()
        if dropped:
            self._forget(run)

    def _job(self, run: Run, message: dict[str, Any]) -> dict[str, Any]:
        options = message.get("options") or {}
        app = replace(self.app, parallel_audio=int(options.get("parallel_audio", self.app.parallel_audio)))
        # The hub's custom audio encoders. Whether one may run another program is this machine's own setting.
        custom_audio.register(custom_audio.load(message.get("custom_audio")), allow_commands=app.allow_commands)
        get_rule_set = self.services.rule_set
        if get_rule_set is None:
            from videoforge.rule_sets import get_rule_set
        rule_set = get_rule_set(message["rule_set"])

        transfer = message["access"] == Access.TRANSFER.value
        files, key = message.get("inputs") or [], message.get("cache") or ""
        incoming = Incoming()
        if transfer:
            run.source = key
            self.cache.touch(key)
            incoming.inputs = [self.cache.input(key, f["digest"], f["name"]) for f in files]
            incoming.out = self.cache.output(key, message["job"])
        spec = from_json(JobSpec, message["spec"], incoming)
        if self.work_root is not None and not transfer:
            spec.work_location = WorkLocation(self.work_root, LOCAL_PROFILE)
        incoming.job, incoming.work = spec.job_dir, spec.work_dir
        plan = from_json(Plan, message["plan"], incoming)
        run.state.steps = from_json(dict[str, StepRecord], message.get("steps") or {})
        run.state.redo = list(message.get("redo") or [])
        target = incoming(message["target"])

        hub = HubFiles(self.hub, self.key, run.id, run.token) if transfer else None
        try:
            if hub is not None:
                self._fetch(run, hub, files, incoming, message)
            else:
                _check_inputs(files, spec)
            if short := low_space([spec.work_dir, target.parent], app.min_free_gb):
                return {"status": JobStatus.FAILED.value, "error": short}
            reserved = OutputTarget.at(target)
            if hub is None and (reserved.original is not None) != bool(message.get("replaces")):
                seen = "is there" if reserved.original is not None else "isn't there"
                raise OSError(f"The hub and this node see different files: here, {target} {seen}. Check the mapping")
            result = self._run_job(run, spec, plan, rule_set, app, reserved)
            return self._finish(run, hub, spec, plan, rule_set, app, target, result, key)
        finally:
            if hub is not None:
                hub.close()

    def _run_job(self, run: Run, spec: JobSpec, plan: Plan, rule_set: RuleSet, app: AppConfig, target: OutputTarget):
        def log(line: str) -> None:
            self._event(run, "log", line=line)

        def step_log(step: StepRun, line: str) -> None:
            self._event(run, "log", line=line, step=step.id)

        def on_record(_record: StepRecord) -> None:
            self._event(run, "steps", steps=to_json(run.state.steps))

        def on_step(step: StepRun) -> None:
            at = next((i for i, r in enumerate(run.state.run) if r is step), -1)
            self._event(run, "step", index=at, total=len(run.state.run), step=to_json(step))

        def progress(p: StepProgress) -> None:
            shown = {
                k: getattr(p, k) for k in ("index", "total", "fraction", "overall", "reused", "fps", "eta", "rest")
            }
            self._live(run, "progress", id=p.step.id, label=p.step.label, **shown)

        return self.services.run(
            spec,
            plan,
            rule_set,
            app,
            state=run.state,
            log=log,
            cancel=run.token,
            target=target,
            progress=progress,
            on_record=on_record,
            on_step=on_step,
            step_log=step_log,
        )

    def _event(self, run: Run, kind: str, **data: Any) -> None:
        run.spool.add(kind, **data)
        self._wake()

    def _live(self, run: Run, kind: str, **data: Any) -> None:
        with self._cond:
            run.live = {"kind": kind, **data}
            self._cond.notify_all()

    def _fetch(
        self, run: Run, hub: HubFiles, files: list[dict[str, Any]], incoming: Incoming, message: dict[str, Any]
    ) -> None:
        with self._cond:
            busy = {r.source for r in self._runs.values() if not r.done}
        limit = float(message.get("cache_gb") or 0) * GB
        needed = sum(f["size"] for f in files)
        if limit:
            self.cache.trim(max(0, int(limit) - needed), busy)
        missing = sum(f["size"] for f, to in zip(files, incoming.inputs, strict=True) if not to.is_file())
        self.cache.root.mkdir(parents=True, exist_ok=True)
        if missing and shutil.disk_usage(self.cache.root).free < missing + self.app.min_free_gb * GB:
            raise OSError(
                f"Not enough free space for the job's files on the disk of {self.cache.root}: they take "
                f"{missing / GB:.1f} GB, and {self.app.min_free_gb:g} GB has to stay free"
            )
        before = 0
        for n, (f, to) in enumerate(zip(files, incoming.inputs, strict=True)):
            meter = self._meter(run, "download", before, needed)
            hub.download(n, f["size"], f["mtime_ns"], to, meter)
            before += f["size"]

    def _meter(self, run: Run, direction: str, before: int, total: int) -> Callable[[int, int], None]:
        started, first = time.monotonic(), None

        def meter(done: int, _size: int) -> None:
            nonlocal first
            first = done if first is None else first  # what was there already isn't speed
            spent = time.monotonic() - started
            speed = (done - first) / spent if spent > 0.5 else 0.0
            self._live(run, "transfer", direction=direction, done=before + done, total=total, speed=round(speed))

        return meter

    def _finish(
        self,
        run: Run,
        hub: HubFiles | None,
        spec: JobSpec,
        plan: Plan,
        rule_set: RuleSet,
        app: AppConfig,
        target: Path,
        result: JobResult,
        key: str,
    ) -> dict[str, Any]:
        status, error, output = result.status, result.error, None
        if result.output is not None and (hub is None or result.output.is_file()):
            output = {"name": result.output.name, "target": result.output == target}
        if hub is not None and output is not None and result.output is not None:
            path = result.output
            if status in (JobStatus.DONE, JobStatus.INVALID):
                size = path.stat().st_size
                try:
                    kept = hub.upload(
                        path, None if status is JobStatus.DONE else path.name, self._meter(run, "upload", 0, size)
                    )
                except TransferError as ex:
                    return {"status": JobStatus.FAILED.value, "error": f"The output couldn't be uploaded: {ex}"}
                output = {"name": kept["name"], "target": status is JobStatus.DONE and not kept["error"]}
                if kept["error"]:
                    status, error = JobStatus.FAILED, kept["error"]
            else:
                output = None  # it stays here
            if status is JobStatus.DONE:
                path.unlink(missing_ok=True)
                run.state.steps.pop("mux", None)  # its file is the hub's now
                self.cache.touch(key, done=True)
        home, script = spec.job_dir, None
        try:
            script = (home / "video.vpy").read_text(encoding="utf-8") if spec.encodes_video else None
        except OSError:
            pass
        names = used_tools(spec, plan, spec.container(rule_set))
        return {
            "status": status.value,
            "error": error,
            "issues": to_json(result.issues),
            "output": output,
            "encoded_audio": {
                n: "/".join((JOB, *p.relative_to(home).parts))
                for n, p in result.encoded_audio.items()
                if p.is_relative_to(home)
            },
            "script": script,
            "versions": self.services.versions(app.tools, names),
            "steps": to_json(run.state.steps),
        }


def _check_inputs(files: list[dict[str, Any]], spec: JobSpec) -> None:
    """The job's files as the hub saw them: a wrong mapping is found here, not hours in."""
    for f, path in zip(files, dict.fromkeys(spec.inputs.files()), strict=True):
        try:
            size = path.stat().st_size
        except OSError as ex:
            raise OSError(f"This node can't open {path} ({ex.strerror or ex}). Check its path mapping") from None
        if size != f["size"]:
            raise OSError(f"{path} isn't the file the hub sees ({size:,} bytes here, {f['size']:,} there)")


def _look(path: Path) -> dict[str, Any]:
    """What's at a path here, for the hub's test of a mapping."""
    out: dict[str, Any] = {"exists": path.exists(), "folder": path.is_dir(), "writable": None, "names": []}
    if out["folder"]:
        out["names"] = sorted(p.name for p in path.iterdir())[:200]
        probe = path / f".videoforge-{uuid.uuid4().hex[:8]}.tmp"
        try:
            probe.touch(exist_ok=False)
            probe.unlink()
            out["writable"] = True
        except OSError:
            out["writable"] = False
    return out
