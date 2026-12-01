"""Tools › Batch index (core/video/batch_index.py, server/index_runner.py): the sources a folder holds, each
source filter's index built where a job finds it, and the queue and the tool keeping off each other's sources."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import threading
import time

from fastapi.testclient import TestClient
import pytest
from test_sample import REAL
from test_server import add, fake_probe, make_client, make_files, wait_for

from videoforge.core.video import batch_index
from videoforge.core.video.script import index_exists
from videoforge.core.video.settings import SourceFilter
from videoforge.core.workdir import work_dir
from videoforge.server.app import create_app
from videoforge.server.queue import Services
from videoforge.server.settings import ServerSettings


class FakeIndexer:
    """The index steps' runner: writes the index each step names (BestSource's from its script), or waits for
    `gate` first."""

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.runs: list[tuple[str, ...]] = []
        self.gate = gate

    def __call__(self, argvs, log, cancel=None) -> None:
        argv = argvs[0]
        self.runs.append(argv)
        if self.gate is not None:
            assert self.gate.wait(5)
        if "--info" in argv:  # BestSource: cachepath + the track + .bsindex
            script = Path(argv[2])
            assert script.is_file()
            source = Path(script.read_text(encoding="utf-8").split("VideoSource(")[1].split("'")[1])
            (work_dir(source) / f"{source.name}.0.bsindex").write_bytes(b"bs")
        else:
            Path(argv[-1]).write_bytes(b"index")
        log("ffms2 index progress 100%")


def wait_idle(client, timeout: float = 5) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        state = client.get("/api/tools/index").json()
        if not state["running"]:
            return state
        time.sleep(0.02)
    raise AssertionError("the batch index kept running")


def test_a_folder_lists_its_sources_and_its_subfolders_but_not_work_folders(tmp_path):
    movies = tmp_path / "movies"
    for name in ("Film 10 (2020)/Film 10.mkv", "Film 2 (2019)/Film 2.m2ts", "Film 2 (2019)/Film 2.mkv_tmp/main/v.mkv"):
        (movies / name).parent.mkdir(parents=True, exist_ok=True)
        (movies / name).write_bytes(b"x")
    (movies / "notes.txt").write_text("x")
    with make_client(tmp_path) as client:
        r = client.post("/api/tools/index/list", json={"paths": [str(movies), str(tmp_path / "nope.mkv")]}).json()
        assert [Path(f["path"]).name for f in r["files"]] == ["Film 2.m2ts", "Film 10.mkv"]  # 2 before 10
        assert r["files"][0]["indexed"] == []
        assert r["left"] == [{"path": str(tmp_path / "nope.mkv"), "reason": "not found"}]


def test_each_filter_is_indexed_where_a_job_looks_and_kept_unless_replaced(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    first, second = tmp_path / "src" / "Show.S01E01.mkv", tmp_path / "src" / "Show.S01E02.mkv"
    work_dir(second).mkdir()
    (work_dir(second) / f"{second.name}.ffindex").write_bytes(b"old")
    indexer = FakeIndexer()
    with make_client(tmp_path, runner=indexer) as client:
        body = {"paths": [str(first), str(second)], "filters": ["ffms2", "bestsource", "lsmash"]}
        assert client.post("/api/tools/index/run", json=body).status_code == 200
        state = wait_idle(client)
        assert [f["status"] for f in state["files"]] == ["done", "done"], state
        assert state["files"][0]["built"] == ["ffms2", "bestsource", "lsmash"]
        assert state["files"][1]["kept"] == ["ffms2"] and state["files"][1]["built"] == ["bestsource", "lsmash"]
        for f in SourceFilter:
            assert batch_index.indexed(first, f) and batch_index.indexed(second, f)
        assert not list(work_dir(first).glob(".batch-index.*"))  # BestSource's script is gone
        listed = client.post("/api/tools/index/list", json={"paths": [str(second)]}).json()["files"][0]
        assert sorted(listed["indexed"]) == ["bestsource", "ffms2", "lsmash"]

        indexer.runs.clear()
        body = {"paths": [str(second)], "filters": ["ffms2"], "replace": True}
        client.post("/api/tools/index/run", json=body)
        assert wait_idle(client)["files"][0]["built"] == ["ffms2"]
        assert len(indexer.runs) == 1 and (work_dir(second) / f"{second.name}.ffindex").read_bytes() == b"index"

        assert client.post("/api/tools/index/run", json=body | {"filters": []}).status_code == 422
        assert client.post("/api/tools/index/run", json=body | {"paths": []}).status_code == 422


def test_a_queued_job_skips_its_source_and_a_job_waits_while_its_source_is_indexed(tmp_path):
    make_files(tmp_path)
    source = tmp_path / "src" / "Show.S01E01.mkv"
    gate = threading.Event()
    with make_client(tmp_path, runner=FakeIndexer(gate)) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        queue = client.app.state.queue

        # a queued job: the tool leaves its source alone
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == [job]
        client.post("/api/tools/index/run", json={"paths": [str(source)], "filters": ["ffms2"]})
        gate.set()
        skipped = wait_idle(client)["files"][0]
        assert skipped["status"] == "skipped" and "is queued or running" in skipped["error"]
        client.post("/api/queue/dequeue", json={"ids": [job]})

        # the tool on the source: the job can't be queued, its preview doesn't open, and the lane holds it back
        gate.clear()
        client.post("/api/tools/index/run", json={"paths": [str(source)], "filters": ["ffms2"]})
        end = time.monotonic() + 5
        while not queue.tool_indexing(queue.get(job)):
            assert time.monotonic() < end
            time.sleep(0.01)
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == []
        r = client.get(f"/api/jobs/{job}/video/info")
        assert r.status_code == 409 and "Batch index" in r.json()["detail"]
        queue.index([job])
        held = wait_for(client, job, "index-queued")
        end = time.monotonic() + 5
        while "Batch index" not in held.get("index_wait_reason", ""):
            assert time.monotonic() < end
            time.sleep(0.02)
            held = client.get(f"/api/jobs/{job}").json()
        queue.stop_indexing([job])

        gate.set()
        assert wait_idle(client)["files"][0]["status"] == "done"
        assert not queue.tool_indexing(queue.get(job))
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == [job]


@pytest.mark.skipif(REAL is None, reason="needs ffmpeg, x264, mkvmerge and tools/vs-plugins")
def test_real_indexes_are_the_ones_a_job_opens(tmp_path):
    """FFMS2, BestSource and L-SMASH on a 5 s clip: each index lands where a job's index step looks for it."""
    from videoforge.core.video import vs as vsx

    assert REAL is not None
    (tmp_path / "src").mkdir()
    clip = tmp_path / "src" / "Movie.mkv"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=duration=5:size=320x180:rate=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(clip)],
        check=True,
    )  # fmt: skip
    vsx.configure(REAL.tools.vs_plugins)
    app = create_app(
        ServerSettings(data_dir=tmp_path / "data", roots=[tmp_path], frontend_dir=tmp_path / "none"),
        REAL,
        services=Services(probe=fake_probe),
        setup_vapoursynth=False,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        body = {"paths": [str(clip)], "filters": ["ffms2", "bestsource", "lsmash"]}
        assert client.post("/api/tools/index/run", json=body).status_code == 200
        state = wait_idle(client, timeout=120)
        assert state["files"][0]["status"] == "done", state
        for f in SourceFilter:
            assert index_exists(clip, f, work_dir(clip)), f
        assert not list(work_dir(clip).glob(".batch-index.*"))


def test_a_waiting_file_can_be_taken_out_of_a_running_batch(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    paths = [str(tmp_path / "src" / f"Show.S01E0{n}.mkv") for n in (1, 2, 3)]
    gate = threading.Event()
    with make_client(tmp_path, runner=FakeIndexer(gate)) as client:
        client.post("/api/tools/index/run", json={"paths": paths, "filters": ["ffms2"]})
        end = time.monotonic() + 5
        while client.get("/api/tools/index").json()["files"][0]["status"] != "running":
            assert time.monotonic() < end
            time.sleep(0.01)
        r = client.post("/api/tools/index/drop", json={"path": paths[2]})
        assert r.status_code == 200 and [f["path"] for f in r.json()["files"]] == paths[:2]
        assert client.post("/api/tools/index/drop", json={"path": paths[0]}).status_code == 409  # started
        gate.set()
        state = wait_idle(client)
        assert [f["status"] for f in state["files"]] == ["done", "done"]
        assert not batch_index.indexed(Path(paths[2]), SourceFilter.FFMS2)
