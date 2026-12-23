"""Nodes: a hub served for real, and agents connected to it, with the encodes faked."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import socket
import threading
import time
from typing import Any

import niquests
import pytest
from test_concurrent_jobs import until
from test_server import APP, add, fake_probe, make_files, wait_for
import uvicorn

from videoforge.core.events import NodeOffline
from videoforge.core.execute.control import Priority
from videoforge.core.job import JobResult, JobStatus, OutputPolicy, StepRecord, StepStatus
from videoforge.core.models import Issue, Severity
from videoforge.core.path_map import Access
from videoforge.core.pipeline.steps import Step, StepProgress
from videoforge.core.record import record_path
from videoforge.core.video.settings import Resize
from videoforge.node.agent import Agent, Services as NodeServices
from videoforge.node.cache import Cache, safe_name
from videoforge.node.protocol import split_key
from videoforge.node.spool import Spool, saved_runs
from videoforge.server import remote
from videoforge.server.app import create_app
from videoforge.server.auth import AuthSettings, hash_password
from videoforge.server.events import EventHub
from videoforge.server.nodes import LOCAL, Link, Nodes
from videoforge.server.queue import Services
from videoforge.server.settings import ServerSettings
from videoforge.server.store import Store
from videoforge.server.takes import Takes, output_resolution


class Run:
    """A fake encode: writes the output, and waits first when it's told to."""

    def __init__(self, hold: bool = False, data: bytes = b"encoded", status: JobStatus = JobStatus.DONE) -> None:
        self.go = threading.Event()
        self.hold, self.data, self.status = hold, data, status
        self.calls: list[dict[str, Any]] = []
        self.started = threading.Event()

    def __call__(self, spec, plan, rule_set, app, **kw) -> JobResult:
        cancel, state, target = kw["cancel"], kw["state"], kw["target"]
        self.calls.append(
            {"spec": spec, "plan": plan, "app": app, "target": target, "steps": dict(state.steps), "cancel": cancel}
            | {"inputs": {p.name: p.read_bytes() for p in spec.inputs.files()}}
        )
        step = Step("video", "Video (x264)", argvs=(("x264", str(spec.job_dir)),))
        run = step.to_run()
        state.run = [run]
        kw["on_step"](run)
        run.status = StepStatus.RUNNING
        kw["on_step"](run)
        kw["log"]("== 1/1 Video (x264)")
        kw["step_log"](run, "[x264] frame 1")
        kw["progress"](StepProgress(0, 1, step, 0.5, 0.5, fps=24.0, eta=10))
        self.started.set()
        while self.hold and not self.go.is_set() and not cancel.cancelled:
            time.sleep(0.01)
        if cancel.cancelled:
            run.status = StepStatus.CANCELLED
            kw["on_step"](run)
            state.status = JobStatus.CANCELLED
            return JobResult(plan, JobStatus.CANCELLED, error="Cancelled")
        spec.job_dir.mkdir(parents=True, exist_ok=True)
        video = spec.job_dir / "video.264"
        video.write_bytes(b"video")
        record = StepRecord("video", "abc", [video])
        record.capture_outputs()
        state.steps["video"] = record
        kw["on_record"](record)
        run.status = StepStatus.DONE
        kw["on_step"](run)
        out = target.path if self.status is JobStatus.DONE else target.path.with_name(f"kept{target.path.suffix}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(self.data)
        issues = [] if self.status is JobStatus.DONE else [Issue(Severity.BLOCK, "tracks", "A track is missing")]
        return JobResult(plan, self.status, out, issues, "Failed its checks" if issues else "", spec.job_dir)


class Http:
    """The page's side of the API, as the helpers of test_server call it."""

    def __init__(self, url: str) -> None:
        self.url = url

    def __getattr__(self, method: str) -> Callable[..., niquests.Response]:
        return lambda path, **kw: niquests.request(method.upper(), self.url + path, timeout=20, **kw)


class Hub:
    def __init__(self, root: Path, run: Any = None) -> None:
        self.root, self.run = root, run or Run()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.http = Http(self.url)
        self.start()

    def start(self) -> None:
        settings = ServerSettings(
            data_dir=self.root / "data", roots=[self.root], frontend_dir=self.root / "none", port=self.port
        )
        services = Services(probe=fake_probe, run=self.run, versions=None)
        self.app = create_app(settings, APP, services=services, setup_vapoursynth=False)
        config = uvicorn.Config(
            self.app, host="127.0.0.1", port=self.port, log_config=None, timeout_graceful_shutdown=2
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        until(lambda: self.server.started)
        self.queue, self.nodes = self.app.state.queue, self.app.state.nodes

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(20)
        assert not self.thread.is_alive()

    def add_jobs(self, *episodes: str, **extra: Any) -> list[str]:
        make_files(self.root, *episodes)
        ids = add(self.http, self.root, **extra)  # type: ignore[arg-type]
        for i in ids:
            wait_for(self.http, i, "ready", "warn")  # type: ignore[arg-type]
        return ids

    def go(self, *ids: str) -> None:
        r = self.http.post("/api/queue/start", json={"ids": list(ids)})
        assert r.status_code == 200, r.text

    def job(self, job_id: str) -> dict[str, Any]:
        return self.http.get(f"/api/jobs/{job_id}").json()

    def wait(self, job_id: str, *statuses: str) -> dict[str, Any]:
        return wait_for(self.http, job_id, *statuses, timeout=15)  # type: ignore[arg-type]


class Machine:
    """A node of the hub, as its own machine would be: a data folder, and the encoder it pretends to have."""

    def __init__(self, hub: Hub, name: str = "encoder-1", run: Any = None, access: Access = Access.SAME) -> None:
        self.hub, self.name, self.run = hub, name, run or Run()
        r = hub.http.post("/api/nodes", json={"name": name, "access": access.value})
        assert r.status_code == 200, r.text
        self.id, self.key = r.json()["id"], r.json()["key"]
        self.home = hub.root / f"home-{name}"
        self.work_root: Path | None = None
        self.tools = replace(APP.tools, x264=os.sys.executable, vspipe=os.sys.executable)  # type: ignore[attr-defined]
        self.start()

    @property
    def tag(self) -> str:
        return self.id[:6]

    def start(self) -> None:
        services = NodeServices(self.run, versions=lambda _tools, names: {n: f"{n} 1.0" for n in names})
        self.agent = Agent(
            self.hub.url,
            self.key,
            self.name,
            replace(APP, tools=self.tools),
            self.home,
            work_root=self.work_root,
            services=services,
            reconnect=(0.05, 0.2),
        )
        self.thread = threading.Thread(target=self.agent.serve, daemon=True)
        self.thread.start()
        until(lambda: self.hub.nodes.online(self.id))

    def stop(self) -> None:
        self.agent.close(5)
        self.thread.join(5)
        until(lambda: not self.hub.nodes.online(self.id))

    def crash(self) -> None:
        """Gone without a word: nothing it does after this is kept or sent."""
        self.agent._closing.set()
        for run in self.agent._runs.values():
            run.spool.add = lambda *_a, **_k: None  # type: ignore[method-assign]
            run.token.cancel()
        self.agent.close(5)
        self.thread.join(5)
        until(lambda: not self.hub.nodes.online(self.id))

    def cut(self) -> None:
        """Lose the connection; the agent opens it again by itself."""
        ws = self.agent._ws
        assert ws is not None
        ws.close()


@contextmanager
def _setup(root: Path, hub_run: Any = None):
    hub = Hub(root, hub_run)
    machines: list[Machine] = []

    def node(name: str = "encoder-1", run: Any = None, access: Access = Access.SAME) -> Machine:
        machines.append(Machine(hub, name, run, access))
        return machines[-1]

    try:
        yield hub, node
    finally:
        for m in machines:
            m.agent.close(2)
        hub.stop()


@pytest.fixture
def setup(tmp_path):
    with _setup(tmp_path) as made:
        yield made


def only_nodes(hub: Hub) -> None:
    assert hub.http.patch(f"/api/nodes/{LOCAL}", json={"enabled": False}).status_code == 200


# --- a run on a node ------------------------------------------------------------------------


def test_a_job_runs_on_a_node(setup, tmp_path):
    hub, node = setup
    m = node()
    [job] = hub.add_jobs("S01E01", node=m.id)
    assert hub.job(job)["node"] == m.id
    hub.go(job)
    done = hub.wait(job, "done")
    assert Path(done["output"]).read_bytes() == b"encoded"
    assert done["ran_on"] == "encoder-1" and done["made"]["output_bytes"] == 7
    [call] = m.run.calls
    assert call["spec"].work_dir.name == f"Show.S01E01.mkv.{m.tag}_tmp"  # its own folder, beside the source
    assert (tmp_path / "src" / f"Show.S01E01.mkv.{m.tag}_tmp").is_dir()
    assert not hub.run.calls
    log = [line["line"] if isinstance(line, dict) else line for line in hub.job(job).get("log", [])]
    lines = hub.queue.log_snapshot(hub.queue.get(job))["lines"]
    assert "Runs on encoder-1" in lines and "[x264] frame 1" in lines, log
    record = record_path(hub.queue.get(job).spec.job_dir, Path(done["output"]))
    text = record.read_text(encoding="utf-8")
    assert '"node": "encoder-1"' in text and '"x264": "x264 1.0"' in text
    until(lambda: not saved_runs(m.home / "runs"))  # the hub has it all: the node forgets
    # Its own output: it can run again and replace it, though the job's policy is to stop at a file it finds
    assert hub.queue.get(job).spec.output_policy is OutputPolicy.STOP
    m.run.data = b"again"
    hub.go(job)
    until(lambda: len(m.run.calls) == 2)
    until(lambda: hub.job(job)["status"] == "done")
    assert Path(done["output"]).read_bytes() == b"again"
    assert "video" in m.run.calls[1]["steps"]  # its finished steps came back to it


def test_any_machine_shares_the_queue(tmp_path):
    with _setup(tmp_path, Run(hold=True)) as (hub, node):
        m = node(run=Run(hold=True))
        ids = hub.add_jobs("S01E01", "S01E02", "S01E03")
        hub.go(*ids)
        until(lambda: len(hub.queue.queue_state()["active_ids"]) == 2)
        assert hub.run.started.wait(5) and m.run.started.wait(5)
        assert hub.queue.get(ids[0]).state.remote is None  # this machine is first in the order
        assert hub.queue.get(ids[1]).state.remote.node == m.id
        assert hub.queue.get(ids[2]).queued  # each takes one at a time
        m.run.go.set()
        until(lambda: len(m.run.calls) == 2)
        hub.run.go.set()
        for i in ids:
            hub.wait(i, "done")


def test_order_pins_and_reasons(tmp_path):
    with _setup(tmp_path, Run(hold=True)) as (hub, node):
        a, b = node("a", Run(hold=True)), node("b", Run(hold=True))
        r = hub.http.put("/api/nodes/order", json={"ids": [b.id, a.id, LOCAL]})
        assert [n["id"] for n in r.json()["nodes"]] == [b.id, a.id, LOCAL]
        ids = hub.add_jobs("S01E01", "S01E02", "S01E03", "S01E04")
        hub.http.post("/api/jobs/node", json={"ids": ids[:2], "node": a.id})
        hub.go(*ids)
        until(lambda: len(hub.queue.queue_state()["active_ids"]) == 3)
        on = {i: hub.queue._runs[i].node.name for i in ids if i in hub.queue._runs}
        # The second waits for its own machine, and doesn't hold up the ones after it
        assert on == {ids[0]: "a", ids[2]: "b", ids[3]: "This machine"}
        until(lambda: hub.queue.queue_state()["waiting"].get(ids[1]) == "All job slots are in use")
        a.stop()
        until(lambda: "offline" in hub.queue.queue_state()["waiting"].get(ids[1], ""))
        r = hub.http.post("/api/jobs/node", json={"ids": [ids[1], ids[2]], "node": ""}).json()
        assert r["updated"] == [ids[1]] and "is running" in r["skipped"][ids[2]]


def test_a_node_limit(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    only_nodes(hub)
    limits = {"enabled": True, "total": 2}
    r = hub.http.patch(f"/api/nodes/{m.id}", json={"concurrency": limits})
    assert r.status_code == 200, r.text
    ids = hub.add_jobs("S01E01", "S01E02", "S01E03")
    hub.go(*ids)
    until(lambda: len(m.run.calls) == 2)
    time.sleep(0.1)
    assert len(m.run.calls) == 2  # x264 runs two at a time, and a third waits
    m.run.go.set()
    for i in ids:
        hub.wait(i, "done")
    assert hub.http.patch(f"/api/nodes/{m.id}", json={"concurrency": {"total": 0}}).status_code == 422


def limit(hub: Hub, node_id: str, **takes: Any) -> None:
    r = hub.http.patch(f"/api/nodes/{node_id}", json={"takes": takes})
    assert r.status_code == 200, r.text


def test_machines_take_only_the_jobs_the_user_lets_them(setup):
    hub, node = setup
    a, b = node("a"), node("b")
    limit(hub, LOCAL, encoders=["x265"])
    limit(hub, a.id, min_resolution="2160p")
    limit(hub, b.id, encoders=["x264"], max_resolution="1080p")
    ids = hub.add_jobs("S01E01", "S01E02")  # x264, 1080p
    hub.go(*ids)
    for i in ids:
        assert hub.wait(i, "done")["ran_on"] == "b"
    # Nobody's: it waits and says why, and a changed limit reaches it in the queue
    limit(hub, b.id, max_resolution="720p")
    hub.go(ids[0])
    until(lambda: ids[0] in hub.queue.queue_state()["waiting"])
    assert hub.queue.queue_state()["waiting"][ids[0]] == (
        "This machine only takes x265; a only takes 2160p and up; b only takes up to 720p"
    )
    limit(hub, a.id)
    until(lambda: len(a.run.calls) == 1)
    until(lambda: hub.job(ids[0])["status"] == "done")


def test_run_on_goes_over_a_machines_limits(setup):
    hub, node = setup
    m = node()
    limit(hub, m.id, encoders=["x265"])
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert hub.wait(job, "done")["ran_on"] == "encoder-1"


def test_without_nodes_the_limits_of_this_machine_rest(setup):
    hub, node = setup
    m = node()
    limit(hub, LOCAL, encoders=["x265"])
    m.stop()
    [job] = hub.add_jobs("S01E01")
    hub.go(job)
    until(lambda: "only takes x265" in hub.queue.queue_state()["waiting"].get(job, ""))
    assert hub.http.delete(f"/api/nodes/{m.id}").status_code == 200
    hub.wait(job, "done")
    assert len(hub.run.calls) == 1


def test_what_a_machine_takes():
    everything = ["x264", "x265", "vp8", "vp9", "svtav1", "svtav1hdr", "remux"]
    assert Takes.parse({"encoders": everything}) == Takes()  # and any encoder added later
    some = Takes.parse({"encoders": ["remux", "x264"], "min_resolution": "720p", "max_resolution": "1080p"})
    assert some.encoders == ("x264", "remux")
    assert not some.problem("x264", "720p") and not some.problem("remux", "1080p")
    assert not some.problem("x264", "")  # unknown
    assert some.problem("x265", "720p") == "only takes x264, remux"
    assert some.problem("x264", "2160p") == "only takes 720p to 1080p"
    for bad in (
        None,
        {"encoder": ["x264"]},
        {"encoders": []},
        {"encoders": ["x266"]},
        {"encoders": "x264"},
        {"min_resolution": "4k"},
        {"min_resolution": "1080p", "max_resolution": "720p"},
    ):
        with pytest.raises(ValueError):
            Takes.parse(bad)


def test_the_resolution_a_machine_goes_by(setup):
    hub, _node = setup
    [job] = hub.add_jobs("S01E01")
    e = hub.queue.get(job)
    assert output_resolution(e.spec, None) == ""
    assert output_resolution(e.spec, e.plan) == "1080p"
    small = replace(e.spec, video=replace(e.spec.video, resize=Resize(1280, 720)))
    assert output_resolution(small, e.plan) == "720p"  # the finished video's, not the source's


def test_what_a_node_cant_run(setup):
    hub, node = setup
    m = node()
    m.stop()
    m.tools = replace(m.tools, x264="no-such-x264")
    m.start()
    only_nodes(hub)
    [job] = hub.add_jobs("S01E01")
    hub.go(job)
    until(lambda: "doesn't have x264" in hub.queue.queue_state()["waiting"].get(job, ""))
    assert "This machine is turned off" in hub.queue.queue_state()["waiting"][job]
    hub.http.patch(f"/api/nodes/{LOCAL}", json={"enabled": True})
    hub.wait(job, "done")
    assert len(hub.run.calls) == 1


def test_missing_tools_here_dont_block_a_job_a_node_can_run(setup):
    hub, node = setup
    [job] = hub.add_jobs("S01E01")
    hub.queue.app = replace(hub.queue.app, tools=replace(APP.tools, mkvmerge="no-such-mkvmerge"))
    hub.queue.replan_all()
    assert hub.job(job)["status"] == "blocked"
    m = node()
    hub.queue.replan_all()
    view = hub.wait(job, "ready", "warn")
    assert "MKV" in view["local_problem"] or "mkvmerge" in view["local_problem"]
    hub.go(job)
    hub.wait(job, "done")
    assert len(m.run.calls) == 1 and not hub.run.calls
    hub.http.post("/api/jobs/node", json={"ids": [job], "node": LOCAL})
    assert hub.job(job)["plan"] and any(i["code"] == "tools.missing" for i in hub.job(job)["issues"])


def test_edited_commands_stay_here(setup):
    hub, node = setup
    m = node()
    hub.http.put("/api/nodes/order", json={"ids": [m.id, LOCAL]})
    [job] = hub.add_jobs("S01E01")
    e = hub.queue.get(job)
    from videoforge.core.job import CommandEdit

    e.spec.command_edits["video"] = CommandEdit((("x264",),), (("x264", "--crf", "1"),))
    hub.go(job)
    hub.wait(job, "done")
    assert len(hub.run.calls) == 1 and not m.run.calls


# --- control ----------------------------------------------------------------------------------


def test_cancel_pause_and_priority_reach_the_node(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    token = m.run.calls[0]["cancel"]
    hub.http.post("/api/queue/pause")
    until(lambda: token.paused)
    hub.http.post("/api/queue/resume")
    until(lambda: not token.paused)
    hub.http.post("/api/queue/priority", json={"priority": "idle"})
    until(lambda: token.priority is Priority.IDLE)
    hub.http.post(f"/api/queue/cancel/{job}")
    hub.wait(job, "cancelled")
    until(lambda: not m.agent._runs)


def test_in_use_pauses_this_machine_only(tmp_path):
    with _setup(tmp_path, Run(hold=True)) as (hub, node):
        m = node(run=Run(hold=True))
        ids = hub.add_jobs("S01E01", "S01E02")
        hub.go(*ids)
        assert hub.run.started.wait(5) and m.run.started.wait(5)
        hub.queue.pause(auto=True)
        assert hub.run.calls[0]["cancel"].paused
        time.sleep(0.1)
        assert not m.run.calls[0]["cancel"].paused
        hub.queue.pause()
        until(lambda: m.run.calls[0]["cancel"].paused)


# --- losing the connection ------------------------------------------------------------------------


def test_a_lost_connection_loses_nothing(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    for _ in range(3):
        old = m.agent._ws
        m.cut()
        until(lambda old=old: m.agent._ws not in (None, old))
    m.run.go.set()
    hub.wait(job, "done")
    lines = hub.queue.log_snapshot(hub.queue.get(job))["lines"]
    assert lines.count("[x264] frame 1") == 1 and len(m.run.calls) == 1


def test_a_hub_restart_finds_the_run_again(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    until(lambda: hub.queue.get(job).state.run)
    hub.stop()
    m.run.go.set()  # it's done while the hub is away
    until(lambda: any(r.spool.finished for r in m.agent._runs.values()))
    hub.start()
    done = hub.wait(job, "done")
    assert Path(done["output"]).read_bytes() == b"encoded" and len(m.run.calls) == 1
    assert "Found again on encoder-1" in hub.queue.log_snapshot(hub.queue.get(job))["lines"]
    until(lambda: not m.agent._runs)
    assert not hub.queue.running  # the queue itself isn't started by it


def test_a_restarted_node_goes_on_from_its_finished_steps(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    m.crash()
    assert hub.job(job)["status"] == "running"
    until(lambda: hub.job(job)["offline"])
    m.run = Run()
    m.start()
    hub.wait(job, "done")
    assert len(m.run.calls) == 1
    assert any("queued again" in line for line in hub.queue.log_snapshot(hub.queue.get(job))["lines"])


def test_a_run_that_takes_its_node_down_ends(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    for _ in range(3):
        assert m.run.started.wait(5)
        m.crash()
        m.run = Run(hold=True)
        m.start()
    failed = hub.wait(job, "failed")
    assert "lost this job 3 times" in failed["issue"]


def test_take_back(tmp_path):
    with _setup(tmp_path) as (hub, node):
        m = node(run=Run(hold=True))
        [job] = hub.add_jobs("S01E01", node=m.id)
        assert hub.http.post(f"/api/queue/take-back/{job}").status_code == 409
        hub.go(job)
        assert m.run.started.wait(5)
        assert hub.http.delete(f"/api/nodes/{m.id}").status_code == 409  # it has a job
        assert hub.http.post(f"/api/queue/take-back/{job}").status_code == 200
        hub.wait(job, "done")
        # Not that machine's any more. (It may take it again while it's connected: any machine can.)
        assert hub.queue.get(job).node == ""


def test_take_back_from_a_node_thats_away(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    m.agent.hub = "http://127.0.0.1:9"  # the network's gone; the run goes on
    m.cut()
    until(lambda: hub.job(job)["offline"])
    hub.http.post(f"/api/queue/take-back/{job}")
    hub.wait(job, "done")
    assert len(hub.run.calls) == 1
    assert not m.run.calls[0]["cancel"].cancelled
    m.agent.hub = hub.url
    until(lambda: m.run.calls[0]["cancel"].cancelled)  # it's told once it's back
    until(lambda: not m.agent._runs)


def test_a_node_that_stays_away_is_told_once(setup, monkeypatch):
    hub, node = setup
    m = node(run=Run(hold=True))
    limits = hub.nodes.concurrency(hub.nodes.get(m.id)).model_dump()
    limits["enabled"], limits["encoders"]["x265"]["run_alone"] = True, False
    for kind in limits["encoders"].values():
        kind["cap"] = 2
    assert hub.http.patch(f"/api/nodes/{m.id}", json={"concurrency": limits}).status_code == 200
    told: list[NodeOffline] = []
    hub.queue.bus.subscribe(told.append, NodeOffline)
    jobs = hub.add_jobs("S01E01", "S01E02", node=m.id)
    hub.go(*jobs)
    until(lambda: len(m.run.calls) == 2)

    def away() -> None:
        m.agent.hub = "http://127.0.0.1:9"
        m.cut()
        until(lambda: all(hub.job(j)["offline"] for j in jobs))

    def back() -> None:
        m.agent.hub = hub.url
        until(lambda: not any(hub.job(j)["offline"] for j in jobs))

    away()
    back()  # a short one: nothing is said
    assert told == []
    monkeypatch.setattr(remote, "GONE", 1.0)
    away()
    until(lambda: told)
    time.sleep(1.2)  # the other job's thread has seen it by now too
    assert [(t.node, len(t.specs), t.reason) for t in told] == [("encoder-1", 2, "")]
    back()
    away()  # another time
    until(lambda: len(told) == 2)
    back()
    m.run.go.set()
    for j in jobs:
        hub.wait(j, "done")


def test_cancel_while_the_node_is_away(setup):
    hub, node = setup
    m = node(run=Run(hold=True))
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    m.agent.hub = "http://127.0.0.1:9"
    m.cut()
    until(lambda: hub.job(job)["offline"])
    hub.http.post(f"/api/queue/cancel/{job}")
    hub.wait(job, "cancelled")
    m.agent.hub = hub.url
    until(lambda: not m.agent._runs)


# --- mapped paths ------------------------------------------------------------------------------------


def test_mapped_paths(setup, tmp_path):
    hub, node = setup
    m = node(access=Access.MAPPED)
    there = tmp_path / "there"
    (there / "src").mkdir(parents=True)
    (there / "out").mkdir()
    make_files(tmp_path, "S01E01")
    make_files(there, "S01E01")
    only_nodes(hub)
    ids = hub.add_jobs("S01E01")
    hub.go(*ids)
    until(lambda: "encoder-1" in hub.queue.queue_state()["waiting"].get(ids[0], ""))  # not in a mapped folder
    url = f"/api/nodes/{m.id}"
    assert hub.http.patch(url, json={"rules": [{"hub": "src", "node": str(there)}]}).status_code == 422
    rules = [{"hub": str(tmp_path / d), "node": str(there / d)} for d in ("src", "out")]
    (tmp_path / "out").mkdir(exist_ok=True)
    (there / "out" / "only-there.txt").touch()
    (tmp_path / "out" / "only-here.txt").touch()
    assert hub.http.patch(url, json={"rules": rules}).status_code == 200
    until(lambda: len(m.run.calls) == 1)
    assert m.run.calls[0]["spec"].inputs.source == there / "src" / "Show.S01E01.mkv"
    assert m.run.calls[0]["target"].path.parent == there / "out"
    test = hub.http.post(url + "/test", json={"path": str(tmp_path / "src")}).json()
    assert test == {"ok": True, "node_path": str(there / "src"), "error": ""}
    test = hub.http.post(url + "/test", json={"path": str(tmp_path / "out")}).json()
    assert not test["ok"] and "other files" in test["error"]
    hub.queue.stop_after_current(cancel=True)


def test_a_wrong_mapping_fails_before_the_encode(setup, tmp_path):
    hub, node = setup
    m = node(access=Access.MAPPED)
    empty = tmp_path / "empty"
    empty.mkdir()
    hub.http.patch(f"/api/nodes/{m.id}", json={"rules": [{"hub": str(tmp_path), "node": str(empty)}]})
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    failed = hub.wait(job, "failed")
    assert "Check its path mapping" in failed["issue"] and not m.run.calls


# --- transfers ------------------------------------------------------------------------------------------


@pytest.fixture
def small_pieces(monkeypatch):
    monkeypatch.setattr("videoforge.node.transfer.CHUNK", 1000)


def big_source(root: Path, size: int = 25_500) -> bytes:
    make_files(root, "S01E01")
    data = os.urandom(size)
    (root / "src" / "Show.S01E01.mkv").write_bytes(data)
    return data


def test_transfer(setup, tmp_path, small_pieces):
    hub, node = setup
    out = os.urandom(12_345)
    m = node(run=Run(data=out), access=Access.TRANSFER)
    data = big_source(tmp_path)
    [job] = [i for i in add(hub.http, tmp_path, node=m.id)]
    hub.wait(job, "ready", "warn")
    hub.go(job)
    done = hub.wait(job, "done")
    [call] = m.run.calls
    source = call["spec"].inputs.source
    assert call["inputs"]["Show.S01E01.mkv"] == data and call["inputs"]["Show.S01E01.en.srt"] == b"x"
    assert source.is_relative_to(m.home / "cache") and source.name == "Show.S01E01.mkv"
    assert source.stat().st_mtime_ns == (tmp_path / "src" / source.name).stat().st_mtime_ns
    assert Path(done["output"]).read_bytes() == out
    assert Path(done["output"]).parent == tmp_path / "out"
    assert [p.name for p in (tmp_path / "out").iterdir()] == [Path(done["output"]).name]  # no .partial left
    assert not list((tmp_path / "src").glob(f"*{m.tag}*"))
    # Again: nothing is downloaded twice, and the finished steps are there
    hub.go(job)
    until(lambda: len(m.run.calls) == 2)
    hub.wait(job, "done")
    assert "video" in m.run.calls[1]["steps"] and "mux" not in m.run.calls[1]["steps"]


def test_transfer_goes_on_after_cuts(setup, tmp_path, small_pieces, monkeypatch):
    """Every third request fails, on both sides of the answer, and the hub restarts during the upload."""
    hub, node = setup
    out = os.urandom(20_500)
    m = node(run=Run(data=out), access=Access.TRANSFER)
    data = big_source(tmp_path)
    [job] = add(hub.http, tmp_path, node=m.id)
    hub.wait(job, "ready", "warn")
    real, count, restarted = niquests.Session.request, [0], threading.Event()

    def flaky(self, method, url, **kw):
        if "/runs/" not in url:
            return real(self, method, url, **kw)
        count[0] += 1
        if count[0] % 6 == 0:
            raise niquests.exceptions.ConnectionError("cut before")
        answer = real(self, method, url, **kw)
        if method == "PUT" and kw["params"]["offset"] == "10000" and not restarted.is_set():
            hub.stop()
            hub.start()
            restarted.set()
        if count[0] % 6 == 3:
            raise niquests.exceptions.ConnectionError("cut after")
        return answer

    monkeypatch.setattr(niquests.Session, "request", flaky)
    monkeypatch.setattr("videoforge.node.transfer._RETRY", 0.02)
    monkeypatch.setattr("videoforge.node.transfer._RETRY_MAX", 0.02)
    hub.go(job)
    until(restarted.is_set, timeout=20)
    done = hub.wait(job, "done")
    assert m.run.calls[0]["inputs"]["Show.S01E01.mkv"] == data and len(m.run.calls) == 1
    assert Path(done["output"]).read_bytes() == out


def test_transfer_keeps_a_file_that_appeared(setup, tmp_path):
    hub, node = setup
    m = node(run=Run(hold=True), access=Access.TRANSFER)
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    target = hub.queue.get(job).state.remote.target
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(b"someone else's")
    m.run.go.set()
    failed = hub.wait(job, "failed")
    assert target.read_bytes() == b"someone else's"
    kept = Path(failed["output"])
    assert ".unpublished-" in kept.name and kept.read_bytes() == b"encoded"


def test_transfer_of_an_output_that_failed_its_checks(setup):
    hub, node = setup
    m = node(run=Run(status=JobStatus.INVALID), access=Access.TRANSFER)
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    bad = hub.wait(job, "invalid")
    assert ".unpublished-" in Path(bad["output"]).name and Path(bad["output"]).is_file()
    assert any(i["message"] == "A track is missing" for i in bad["issues"])


def test_a_source_that_changed_fails_the_download(setup, tmp_path, small_pieces, monkeypatch):
    hub, node = setup
    m = node(access=Access.TRANSFER)
    big_source(tmp_path)
    [job] = add(hub.http, tmp_path, node=m.id)
    hub.wait(job, "ready", "warn")
    real = niquests.Session.request

    def change(self, method, url, **kw):
        if "/inputs/" in url and kw["params"]["offset"] == "5000":
            with open(tmp_path / "src" / "Show.S01E01.mkv", "ab") as f:
                f.write(b"more")
        return real(self, method, url, **kw)

    monkeypatch.setattr(niquests.Session, "request", change)
    hub.go(job)
    assert "changed since the job started" in hub.wait(job, "failed")["issue"] and not m.run.calls


def test_a_node_gets_only_its_own_runs_files(setup, tmp_path):
    hub, node = setup
    m, other = node(run=Run(hold=True), access=Access.TRANSFER), node("other", access=Access.TRANSFER)
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    assert m.run.started.wait(5)
    run = hub.queue.get(job).state.remote.run

    def get(path: str, key: str = m.key, **kw: Any) -> niquests.Response:
        return niquests.get(f"{hub.url}/api/nodes/runs/{path}", headers={"Authorization": f"Bearer {key}"}, **kw)

    assert get(f"{run}/inputs/0").content == b"x"
    assert get(f"{run}/inputs/0", other.key).status_code == 410
    assert get(f"{run}/inputs/9").status_code == 404
    assert get(f"{run}/inputs/0", params={"length": "999999999"}).status_code == 422
    assert get(f"{run}/inputs/0", m.key[:-1] + ("a" if m.key[-1] != "a" else "b")).status_code == 401
    assert get("0123456789ab/output").status_code == 410
    headers = {"Authorization": f"Bearer {m.key}"}
    url = f"{hub.url}/api/nodes/runs/{run}/output"
    assert niquests.put(url, params={"offset": "5"}, data=b"abc", headers=headers).status_code == 409  # a gap
    assert niquests.put(url, params={"offset": "0"}, data=b"abc", headers=headers).json() == {"size": 3}
    body = {"size": 3, "sha256": hashlib.sha256(b"abd").hexdigest(), "rejected": None}
    r = niquests.post(url + "/finish", json=body, headers=headers)
    assert r.status_code == 409 and "damaged" in r.json()["detail"]
    m.run.go.set()
    hub.wait(job, "done")


def test_the_cache_limit(tmp_path):
    cache = Cache(tmp_path / "cache")
    for n, (key, done) in enumerate([("old", True), ("failed", False), ("new", True), ("running", False)]):
        cache.touch(key, done=done)
        (cache.source(key) / "file").write_bytes(b"x" * 1000)
        os.utime(cache.source(key) / "used", (n, n))
    (cache.root / "not-ours").mkdir()
    (cache.root / "not-ours" / "file").write_bytes(b"x" * 9000)
    assert cache.trim(10_000, ["running"]) == 0
    cache.trim(3100, ["running"])
    assert {p.name for p in cache.root.iterdir()} == {"failed", "new", "running", "not-ours"}
    cache.trim(0, ["running"])
    assert {p.name for p in cache.root.iterdir()} == {"running", "not-ours"}  # never what's in use, or a stranger's
    for bad in ("..", "", "a/b", "a\\b", "C:", " x"):
        with pytest.raises(ValueError):
            safe_name(bad)


# --- work folders ---------------------------------------------------------------------------------------------


def test_deleting_a_job_cleans_up_on_its_node(setup, tmp_path):
    hub, node = setup
    m = node()
    first, second = hub.add_jobs("S01E01", "S01E02", node=m.id)
    hub.go(first, second)
    for i in (first, second):
        hub.wait(i, "done")
    folders = [tmp_path / "src" / f"Show.S01E0{n}.mkv.{m.tag}_tmp" for n in (1, 2)]
    assert all(f.is_dir() for f in folders)
    hub.http.post("/api/jobs/remove", json={"ids": [first], "work_dirs": True})
    until(lambda: not folders[0].exists())
    m.stop()
    hub.http.post("/api/jobs/remove", json={"ids": [second], "work_dirs": True})
    assert folders[1].is_dir()
    m.start()
    until(lambda: not folders[1].exists())  # done once it's back
    assert (tmp_path / "src" / "Show.S01E01.mkv").is_file()


def test_a_nodes_own_work_folder(setup, tmp_path):
    hub, node = setup
    m = node()
    m.stop()
    m.work_root = tmp_path / "ssd"
    m.start()
    [job] = hub.add_jobs("S01E01", node=m.id)
    hub.go(job)
    hub.wait(job, "done")
    assert m.run.calls[0]["spec"].job_dir.is_relative_to(tmp_path / "ssd")
    assert not list((tmp_path / "src").glob(f"*{m.tag}*"))
    hub.http.post("/api/jobs/remove", json={"ids": [job], "work_dirs": True})
    until(lambda: not any(p.is_file() for p in (tmp_path / "ssd").rglob("*")))


# --- who gets in -------------------------------------------------------------------------------------------------


def test_keys_and_the_login(setup):
    hub, node = setup
    m = node()
    assert m.key not in (hub.root / "data" / "videoforge.db").read_bytes().decode("latin-1")
    assert split_key(m.key) is not None and split_key("x" + m.key) is None
    hub.app.state.auth.save(AuthSettings("u", hash_password("long enough", iterations=1000), "enabled"))
    assert hub.http.get("/api/nodes").status_code == 401  # the page's side needs the login
    assert hub.http.delete(f"/api/nodes/{m.id}").status_code == 401
    assert hub.http.get("/api/jobs", headers={"Authorization": f"Bearer {m.key}"}).status_code == 401
    old = m.agent._ws
    m.cut()  # ... and the node doesn't
    until(lambda: m.agent._ws not in (None, old))
    assert hub.nodes.online(m.id)


def test_a_new_key_ends_the_old_one(setup):
    hub, node = setup
    m = node()
    new = hub.http.post(f"/api/nodes/{m.id}/key").json()["key"]
    assert new != m.key and split_key(new)[0] == m.id  # type: ignore[index]
    until(lambda: not hub.nodes.online(m.id))
    time.sleep(0.5)
    assert not hub.nodes.online(m.id)
    m.agent.close(1)
    m.key = new
    m.start()
    assert hub.nodes.online(m.id)


def test_who_may_connect(tmp_path):
    store = Store(tmp_path / "db")
    nodes = Nodes(store, EventHub())
    node, key = nodes.add("one")
    assert nodes.by_key(key) is node and nodes.by_key(key[:-1] + "-") is None and nodes.by_key("") is None
    with pytest.raises(ValueError, match="already"):
        nodes.add(" ONE ")
    from videoforge import build, version

    def link(**hello: Any) -> tuple[Link, list[dict[str, Any]], list[str]]:
        sent: list[dict[str, Any]] = []
        closed: list[str] = []
        said = {"version": version(), "build": build(), "protocol": 1, "instance": "a", "runs": []} | hello
        return Link(sent.append, closed.append, said), sent, closed

    assert "Both must be the same" in nodes.connect(node.id, link(version="0.0.1")[0])
    assert "Both must be the same" in nodes.view()[1]["problem"]
    for other in ("0123456789ab", None):  # None: from before builds were compared
        assert "another build" in nodes.connect(node.id, link(build=other)[0])
    first, sent, closed = link(runs=["stranger"])
    assert nodes.connect(node.id, first) == ""
    assert sent[0]["drop"] == ["stranger"] and nodes.view()[1]["problem"] == ""
    assert "Another machine" in nodes.connect(node.id, link(instance="b")[0])
    again = link()[0]
    assert nodes.connect(node.id, again) == "" and closed  # the same one, back after a cut
    nodes.disconnected(node.id, first)
    assert nodes.online(node.id)  # the old connection's end isn't the new one's
    nodes.update(LOCAL, {"takes": {"encoders": ["x265"], "min_resolution": "2160p"}})
    assert [n.name for n in Nodes(store, EventHub()).all()] == ["This machine", "one"]
    assert Nodes(store, EventHub()).get(LOCAL).takes == Takes(("x265",), "2160p")
    with pytest.raises(ValueError):
        nodes.remove(LOCAL)
    store.close()


def test_a_rule_set_has_to_be_the_same_one(setup):
    """Its checks and audio settings run on the node: another version would make the job by other rules."""
    hub, node = setup
    m = node()
    [job] = hub.add_jobs("S01E01", node=m.id)
    [rule_set] = [i for i in hub.nodes.link(m.id).rule_sets if i == hub.job(job)["rule_set"]]
    here = hub.nodes.rule_sets[rule_set]
    m.stop()

    def problem(theirs: dict[str, dict[str, str]]) -> str:
        m.agent = Agent(m.hub.url, m.key, m.name, APP, m.home, services=NodeServices(m.run, rule_sets=lambda: theirs))
        m.thread = threading.Thread(target=m.agent.serve, daemon=True)
        m.thread.start()
        until(lambda: hub.nodes.online(m.id))
        found = hub.nodes.rule_set_problem(hub.nodes.get(m.id), hub.nodes.link(m.id), rule_set)
        shown = {r["id"]: r["problem"] for r in hub.nodes.view()[1]["rule_sets"]}
        assert shown.get(rule_set, found) == found
        entry = hub.queue.get(job)
        assert (hub.queue._unable(entry, hub.nodes.get(m.id)) == found) or not found
        m.stop()
        return found

    assert "doesn't have the rule set" in problem({})
    assert "0.0.1, and this machine has" in problem({rule_set: {"version": "0.0.1", "build": here["build"]}})
    assert "another build" in problem({rule_set: here | {"build": "0123456789ab"}})
    assert problem({rule_set: dict(here)}) == ""


def test_an_installed_rule_set_is_known_by_its_code(tmp_path, monkeypatch):
    from videoforge import rule_sets

    def install(folder: str, code: str, version: str = "1.2") -> dict[str, str]:
        root = tmp_path / folder / "mine"
        (root / f"mine_{folder}").mkdir(parents=True)
        (root / f"mine_{folder}" / "__init__.py").write_text(code, encoding="utf-8")
        (root / "videoforge-plugin.toml").write_text(
            f'id = "mine"\nmodule = "mine_{folder}"\nrule_set = "Mine"\nversion = "{version}"\napi_version = 1\n',
            encoding="utf-8",
        )
        rule_sets.use_folder(tmp_path / folder)
        return rule_sets.installed()["mine"]

    monkeypatch.setattr("sys.path", list(os.sys.path))  # type: ignore[attr-defined]
    try:
        one = install("one", "x = 1\n")
        assert one["version"] == "1.2" and one["build"]
        assert install("same", "x = 1\n") == one
        assert install("edited", "x = 2\n")["build"] != one["build"]
        assert install("newer", "x = 1\n", "1.3") == one | {"version": "1.3"}
        assert rule_sets.installed()["manual"]["build"] == ""
    finally:
        rule_sets.use_folder(None)


def test_the_hub_knows_how_busy_its_machines_are(setup, monkeypatch):
    monkeypatch.setattr("videoforge.node.agent.USAGE", 0.05)
    hub, node = setup
    m = node()
    until(lambda: hub.http.get("/api/nodes/usage").json()[m.id])
    usage = hub.http.get("/api/nodes/usage").json()
    for said in (usage[LOCAL], usage[m.id]):
        assert said.keys() == {"cpu", "ram_used", "ram_total", "temperature"}
        assert 0 < said["ram_used"] <= said["ram_total"]
    m.stop()
    assert m.id not in hub.http.get("/api/nodes/usage").json()


def test_a_build_is_the_same_on_every_system(tmp_path):
    from videoforge import fingerprint

    def package(name: str, files: dict[str, bytes]) -> str:
        for path, data in files.items():
            (tmp_path / name / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name / path).write_bytes(data)
        return fingerprint(tmp_path / name)

    files = {"a.py": b"x = 1\ny = 2\n", "core/b.py": b"z = 3\n"}
    linux = package("linux", files)
    windows = {path: data.replace(b"\n", b"\r\n") for path, data in files.items()}
    assert package("windows", windows | {"__pycache__/a.cpython-313.pyc": b"compiled"}) == linux
    assert package("edited", files | {"core/b.py": b"z = 4\n"}) != linux
    assert package("moved", {"a.py": files["a.py"], "b.py": files["core/b.py"]}) != linux


def test_the_default_machine(setup):
    hub, node = setup
    m = node()
    assert hub.http.put("/api/nodes/default", json={"node": "nope"}).status_code == 404
    assert hub.http.put("/api/nodes/default", json={"node": m.id}).json()["default"] == m.id
    [job] = hub.add_jobs("S01E01")
    assert hub.job(job)["node"] == m.id
    assert hub.http.delete(f"/api/nodes/{m.id}").status_code == 200
    assert hub.job(job)["node"] == "" and hub.http.get("/api/nodes").json()["default"] == ""


# --- the node's own notes --------------------------------------------------------------------------------------------


def test_the_spool(tmp_path):
    spool = Spool(tmp_path / "0123456789ab")
    for n in range(5):
        spool.add("log", line=str(n))
    assert [e["seq"] for e in spool.take(3)] == [1, 2, 3]
    spool.resume(1)
    assert [e["seq"] for e in spool.take(10)] == [2, 3, 4, 5]
    with open(spool.folder / "events.jsonl", "a", encoding="utf-8") as f:
        f.write('{"seq": 6, "kind": "lo')  # the machine lost power
    again = saved_runs(tmp_path)["0123456789ab"]
    again.add("finished", status="lost")
    again.resume(0)
    assert [e["seq"] for e in again.take(10)] == [1, 2, 3, 4, 5, 6] and again.finished
    again.delete()
    assert not saved_runs(tmp_path)
