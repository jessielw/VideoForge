"""The CRF search (core/pipeline/crfsearch.py): the CRFs it tries, its tries' steps and files, its run in the index
lane, and its result on the job. The last test searches for real (x264, mkvmerge, VapourSynth, vszip) and skips
without them.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from fractions import Fraction
import json
from pathlib import Path
import re
import shutil
import subprocess

from fastapi.testclient import TestClient
import pytest
from test_sample import REAL, _plan
from test_server import APP, add, fake_probe, make_client, make_files, wait_for

from videoforge.core.pipeline import crfsearch, sample
from videoforge.core.pipeline.crfsearch import Metric, Target, Try
from videoforge.core.video.info import ScriptInfo
from videoforge.core.video.metrics import Gpu
from videoforge.core.video.settings import Encoder, EncoderSettings, RateControl
from videoforge.server.app import create_app
from videoforge.server.queue import Services
from videoforge.server.settings import ServerSettings


def _score(crf: float) -> float:
    return 100 - 2 * crf  # SSIMULACRA2 falling 2 a CRF: 70 at CRF 15


def _try(crf: float, score: float | None = None) -> Try:
    s = _score(crf) if score is None else score
    return Try(crf, 1000, 1.0, 100.0, 10.0, s, s - 8, 40.0)


def _walk(target: Target, start: float, encoder: Encoder = Encoder.X265, score=_score) -> list[float]:
    tries: list[Try] = []
    while (crf := crfsearch.next_crf(tries, target, start, encoder)) is not None:
        assert crf not in [t.crf for t in tries]
        tries.append(_try(crf, score(crf)))
    return [t.crf for t in tries]


def test_search_brackets_then_interpolates():
    """From the job's CRF: a failure goes down JUMP, then the line between the pass and the failure; it ends with
    the two half a CRF apart (one for VP9, whose CRFs are whole)."""
    goal = Target(Metric.SSIMULACRA2, 70)
    assert _walk(goal, 18) == [18, 14, 15, 15.5]
    assert crfsearch.answer([_try(c) for c in (18, 14, 15, 15.5)], goal) == 15
    assert _walk(goal, 10) == [10, 14, 18, 15, 15.5]  # passes go up
    assert _walk(goal, 15.1) == [15, 19, 15.5]
    assert _walk(Target(Metric.SSIMULACRA2, 69), 15) == [15, 19, 15.5, 16]  # a half one is found
    assert _walk(goal, 18, Encoder.VP9) == [18, 12, 15, 16]


def test_every_minimum_has_to_be_reached():
    """The one that falls short first decides, and a score that isn't there can't pass."""
    goal = Target(Metric.SSIMULACRA2, 70, ((Metric.SSIMULACRA2_P5, 70),))  # the worst 5% are 8 lower: CRF 11
    assert _walk(goal, 10) == [10, 14, 11, 11.5]
    assert str(goal) == "SSIMULACRA2 70, SSIMULACRA2 (worst 5%) 70"
    assert not crfsearch.passes(_try(5), Target(Metric.SSIMULACRA2, 70, ((Metric.CVVDP, 9),)))
    cvvdp = Target(Metric.CVVDP, 9.6, ((Metric.SSIMULACRA2, 70),))
    assert cvvdp.needs_gpu and cvvdp.thin
    assert not Target(Metric.CVVDP, 9.6, ((Metric.XPSNR, 40),)).thin and not goal.thin
    assert Target(Metric.SSIMULACRA2, 70, ((Metric.CVVDP, 9),)).needs_gpu


def test_a_failed_check_goes_down_by_what_it_lacks():
    goal = Target(Metric.SSIMULACRA2, 70)
    tries = [_try(c) for c in (18, 14, 15, 15.5)]  # 2 a CRF
    lower = crfsearch.lower_crf
    assert lower(_try(15, 69.9), tries, goal, Encoder.X265) == 14.5
    assert lower(_try(15, 67.0), tries, goal, Encoder.X265) == 13.5
    assert lower(_try(15, 20.0), tries, goal, Encoder.X265) == 11  # never further than a jump
    assert lower(_try(0, 20.0), tries, goal, Encoder.X265) is None
    assert lower(_try(15, 69.9), tries[:1], goal, Encoder.X265) == 14.5  # one try has no slope


def test_search_ends_at_the_range():
    goal = Target(Metric.SSIMULACRA2, 70)
    assert _walk(goal, 49, score=lambda c: 90.0) == [49, 51]  # every CRF passes: the highest
    assert _walk(goal, 3, score=lambda c: 10.0) == [3, 0]  # none does
    assert crfsearch.answer([_try(3, 10.0), _try(0, 10.0)], goal) is None
    assert _walk(goal, 30, Encoder.SVTAV1, score=lambda c: 10.0) == [30, 24, 18, 12, 6, 1]  # SVT-AV1: from 1
    assert len(_walk(goal, 0, score=lambda c: 100.0 - c / 100)) == crfsearch.MAX_TRIES  # gives up


def test_a_try_without_the_metric_halves():
    goal = Target(Metric.XPSNR, 40)
    tries = [replace(_try(10), xpsnr=45.0), replace(_try(20), xpsnr=None)]
    assert crfsearch.next_crf(tries, goal, 10, Encoder.X264) == 15


def test_tries_share_a_script_and_keep_their_own_files(tmp_path):
    spec, plan = _plan(tmp_path)
    spec.encoder = EncoderSettings(Encoder.X265, RateControl.CRF, crf=18)
    spec.job_dir.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    home = crfsearch.search_dir(spec)
    a, b = (crfsearch.try_steps(spec, plan, APP, "mkv", 5, crf) for crf in (18, 22))
    assert [s.id for s in a] == ["search.script", "search.crf18.video", "search.crf18.mux", "search.crf18.quality"]
    assert a[0].key == b[0].key and a[0].outputs == b[0].outputs == (home / "sample.vpy",)
    encode = b[1].argvs[1]
    assert encode[encode.index("--crf") + 1] == "22" and encode[encode.index("--output") + 1] == str(
        home / "crf-22" / "video.hevc"
    )
    assert b[3].outputs == (home / "crf-22" / "sample.quality.json",)
    a[0].call(print)
    assert (home / "crf-18").is_dir() and (home / "sample.vpy").is_file()
    # The key leaves the CRF out (applying the one found keeps the result current); other settings don't.
    key = crfsearch.search_key(spec, plan)
    assert crfsearch.search_key(replace(spec, encoder=replace(spec.encoder, crf=30)), plan) == key
    assert crfsearch.search_key(replace(spec, encoder=replace(spec.encoder, preset="slow")), plan) != key
    with pytest.raises(ValueError, match="rate control set to CRF"):
        crfsearch.check(replace(spec, encoder=replace(spec.encoder, rate_control=RateControl.ABR)))


def test_quick_takes_as_many_scenes_as_asked():
    film = ScriptInfo(172_800, Fraction(24))
    for blocks in (6, 18, 60):
        sel = sample.selection(film, sample.QUICK, blocks=blocks)
        unseen = sample.check_selection(sel, sample.QUICK)
        assert sel.frames(film.frames) == blocks * 48
        assert unseen is not None and unseen.frames(film.frames) == blocks * 3 // 2 * 48


class FakeSearcher:
    """The index lane's runner for a CRF search: the index, the script info (2400 frames), each try's encode
    (a size falling with the CRF), its MKV and scores (_score)."""

    def __init__(self):
        self.calls: list[str] = []
        self.scored: list[list[str]] = []  # the quality steps' commands
        self.cvvdp_fails = False
        self.unseen = 0.0  # what the blocks a check takes score less

    def __call__(self, argvs, log, cancel=None):
        argv = [str(a) for a in argvs[-1]]
        if len(argvs) == 2:  # vspipe | encoder
            crf, out = float(argv[argv.index("--crf") + 1]), argv[argv.index("--output") + 1]
            self.calls.append(f"{'check' if 'check-' in out else 'encode'} {crf:g}")
            Path(out).write_bytes(b"\0" * (100_000 - int(crf * 1000)))
        elif "videoforge.core.video.metrics" in argv:
            self.scored.append(argv)
            kind, number = re.search(r"(crf|check)-([\d.]+)", argv[-1]).groups()
            crf = float(number)
            s = _score(crf) - (self.unseen if kind == "check" else 0)
            scores = {"frames": 144, "ssimulacra2": s, "ssimulacra2_p5": s - 8, "xpsnr": 50 - crf / 2}
            if "--cvvdp" in argv:
                failed = {"cvvdp": None, "cvvdp_worst": None, "cvvdp_error": "OutOfVRAM"}
                good = {"cvvdp": 10 - crf / 20, "cvvdp_worst": 9.8 - crf / 20, "cvvdp_error": ""}
                scores |= failed if self.cvvdp_fails else good
            Path(argv[-1]).write_text(json.dumps(scores))
        elif "--info" in argv:
            self.calls.append("info")
            Path(argv[-1]).write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
        elif "--output" in argv:
            Path(argv[argv.index("--output") + 1]).write_bytes(b"mkv")
        else:
            self.calls.append("index")
            Path(argv[-1]).write_bytes(b"index")


def test_crf_search_runs_in_the_index_lane(tmp_path):
    """POST /api/queue/search indexes the job, then tries CRFs beside the queue (the job is sampling meanwhile);
    the job shows each try and the CRF found. Applying it keeps the result current, and another target reuses
    the CRFs already tried."""
    make_files(tmp_path)
    runner = FakeSearcher()
    with make_client(tmp_path, runner=runner) as client:
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        body = {"id": job, "percent": 5, "metric": "ssimulacra2", "target": 70}
        assert client.post("/api/queue/search", json=body | {"metric": "vmaf"}).status_code == 422
        assert client.post("/api/queue/search", json=body | {"target": "x"}).status_code == 422
        assert client.post("/api/queue/search", json=body).json()["taken"]
        wait_for(client, job, "sampling", "ready", "warn")
        done = wait_for(client, job, "ready", "warn")
        assert not done["search_error"] and not done["searching"] and not done["sample_error"]
        assert runner.calls == ["index", "info", "encode 18", "encode 14", "encode 15", "encode 15.5", "check 15"]
        found = done["search"]
        assert (found["done"], found["crf"], found["exact"], found["current"]) == (True, 15, True, True)
        assert [t["crf"] for t in found["tries"]] == [18, 14, 15, 15.5]
        assert found["checked"] and [t["crf"] for t in found["checks"]] == [15] and found["check_frames"] == 96
        assert found["tries"][0]["kbps"] == pytest.approx(82_000 * 8 / 1000 / (144 / (24000 / 1001)))
        assert done["sample"] is None  # the test encode's own result is apart
        e = client.app.state.queue.get(job)
        assert any("CRF 15 is the highest that reaches SSIMULACRA2 70" in line for line in e.log)

        encoder = done["spec"]["encoder"] | {"crf": 15}
        client.patch(f"/api/jobs/{job}", json={"encoder": encoder})
        assert client.get(f"/api/jobs/{job}").json()["search"]["current"]

        # A stricter target from CRF 15: 15 is reused, 11 and 12 are new.
        client.post("/api/queue/search", json=body | {"target": 76})
        wait_for(client, job, "sampling", "ready", "warn")
        again = wait_for(client, job, "ready", "warn")["search"]
        assert [t["crf"] for t in again["tries"]] == [15, 11, 12, 12.5]
        assert runner.calls[7:] == ["encode 11", "encode 12", "encode 12.5", "check 12"] and again["crf"] == 12

        # The blocks it didn't see score 3 less: 15 falls short there, and 13.5 is as much lower as that asks for.
        runner.unseen = 3
        client.app.state.queue.get(job).state.steps.pop("search.check15.quality")
        client.post("/api/queue/search", json=body | {"also": {"ssimulacra2_p5": 50}})
        wait_for(client, job, "sampling", "ready", "warn")
        lower = wait_for(client, job, "ready", "warn")["search"]
        assert lower["crf"] == 13.5 and lower["checked"] and lower["also"] == {"ssimulacra2_p5": 50}
        assert [t["crf"] for t in lower["checks"]] == [15, 13.5]
        for bad in ({"also": {"vmaf": 1}}, {"also": [1]}, {"also": {"xpsnr": "x"}}, {"target": "nan"}, {"percent": 3}):
            assert client.post("/api/queue/search", json=body | bad).status_code == 422
        assert client.post("/api/queue/sample", json={"id": job, "percent": 0}).status_code == 422

        abr = encoder | {"rate_control": "abr"}
        client.patch(f"/api/jobs/{job}", json={"encoder": abr})
        r = client.post("/api/queue/search", json=body)
        assert r.status_code == 422 and "rate control set to CRF" in r.json()["detail"]


def test_crf_search_for_cvvdp_needs_a_gpu(tmp_path):
    """Without a GPU it's refused, with the reason; with one it searches by CVVDP. A try whose CVVDP fails ends the
    search with why, and is measured again the next time (its encode reused)."""
    make_files(tmp_path)
    runner = FakeSearcher()
    with make_client(tmp_path, runner=runner) as client:
        q = client.app.state.queue
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        body = {"id": job, "percent": 5, "metric": "cvvdp", "target": 9.2}
        q.services.find_gpu = lambda _folder, _wanted: Gpu(error="Vship found no GPU")
        assert client.get("/api/config/cvvdp").json() == {
            "gpu": "",
            "error": "Vship found no GPU",
            "gpus": [],
            "screen": "monitor",
        }
        r = client.post("/api/queue/search", json=body)
        assert r.status_code == 422 and "Vship found no GPU" in r.json()["detail"]

        def search() -> dict:
            assert client.post("/api/queue/search", json=body).json()["taken"]
            wait_for(client, job, "sampling", "ready", "warn")
            return wait_for(client, job, "ready", "warn")

        q.services.find_gpu = lambda _folder, _wanted: Gpu("A GPU")
        assert client.get("/api/config/cvvdp").json() == {"gpu": "A GPU", "error": "", "gpus": [], "screen": "monitor"}
        runner.cvvdp_fails = True
        assert "CVVDP can't be measured: OutOfVRAM" in search()["search_error"]
        runner.cvvdp_fails = False
        done = search()
        assert not done["search_error"] and done["search"]["crf"] == 16  # 10 - 16 / 20 = 9.2
        assert done["search"]["tries"][0]["cvvdp"] == pytest.approx(9.1)
        assert runner.calls.count("encode 18") == 1
        assert done["search"]["screen"] == "monitor" and not any("--screen" in c for c in runner.scored)
        # The TV scores the same encodes again, and the result says what it was
        assert client.put("/api/config", json={"cvvdp_screen": "cinema"}).status_code == 422
        assert client.put("/api/config", json={"cvvdp_screen": "tv"}).json()["cvvdp_screen"] == "tv"
        encodes, scored = [c for c in runner.calls if c.startswith("encode")], len(runner.scored)
        assert search()["search"]["screen"] == "tv"
        assert [c for c in runner.calls if c.startswith("encode")] == encodes
        assert all(c[c.index("--screen") + 1] == "tv" for c in runner.scored[scored:]) and len(runner.scored) > scored
        client.put("/api/config", json={"cvvdp_screen": "monitor"})
        body["metric"] = "cvvdp_worst"  # the same target for the worst block needs a lower CRF
        done = search()
        assert not done["search_error"] and done["search"]["crf"] == 12  # 9.8 - 12 / 20 = 9.2
        q.services.find_gpu = lambda _folder, _wanted: Gpu(error="Vship found no GPU")
        assert client.post("/api/queue/search", json=body).status_code == 422


def test_a_result_larger_than_the_source_says_so(tmp_path):
    _, plan = _plan(tmp_path)
    assert plan.source.video is not None
    t = replace(_try(18), estimate_mb=20_000)
    assert crfsearch.over_source(t, plan) == ""  # the source's size isn't known
    plan.source.video.size_bytes = 21_000_000_000
    assert crfsearch.over_source(t, plan) == ""
    plan.source.video.size_bytes = 13_700_000_000
    assert "20.0 GB" in crfsearch.over_source(t, plan) and "13.7 GB" in crfsearch.over_source(t, plan)


def test_the_gpu_picked_in_settings_measures_cvvdp(tmp_path):
    gpus = (Gpu("Fast"), Gpu("Slow", id=1), Gpu("llvmpipe (LLVM 19)", id=2))
    with make_client(tmp_path) as client:
        q = client.app.state.queue
        q.services.list_gpus = lambda _folder: (gpus, "")
        q.services.find_gpu = lambda _folder, wanted: next((g for g in gpus if g.name == wanted), gpus[0])
        found = client.get("/api/config/cvvdp").json()
        assert found["gpu"] == "Fast" and [g["software"] for g in found["gpus"]] == [False, False, True]
        assert client.put("/api/config", json={"cvvdp_gpu": "Slow"}).json()["cvvdp_gpu"] == "Slow"
        assert q.cvvdp_gpu().id == 1 and client.get("/api/config/cvvdp").json()["gpu"] == "Slow"
        assert client.put("/api/config", json={"cvvdp_gpu": 5}).status_code == 422
        assert client.put("/api/config", json={"cvvdp_gpu": None}).json()["cvvdp_gpu"] == ""
        assert q.cvvdp_gpu().name == "Fast"


def test_a_search_from_before_cvvdp_still_reads(tmp_path):
    spec, _ = _plan(tmp_path)
    home = crfsearch.search_dir(spec)
    home.mkdir(parents=True)
    old = {k: v for k, v in asdict(_try(18)).items() if not k.startswith("cvvdp")}
    result = {"percent": 5, "metric": "ssimulacra2", "target": 70, "start": 18, "encoder": "x265", "frames": 144,
              "total_frames": 2400, "key": "k", "started": "2026-12-01T00:00:00", "tries": [old]}  # fmt: skip
    (home / "search.json").write_text(json.dumps(result))
    found = crfsearch.read_result(spec)
    assert found is not None and found.tries == [_try(18)]


@pytest.mark.skipif(
    REAL is None or not (Path(REAL.tools.vs_plugins) / "vszip").is_dir(),
    reason="needs ffmpeg, x264, mkvmerge and tools/vs-plugins with vszip",
)
def test_a_real_crf_search_finds_a_crf_that_reaches_its_target(tmp_path):
    """x264 on 10% of a 20 s clip: the CRF found reaches the target, the one above it doesn't, and scores fall
    as the CRF rises."""
    from videoforge.core.video import vs as vsx

    assert REAL is not None
    (tmp_path / "src").mkdir()
    clip = tmp_path / "src" / "Movie.mkv"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=duration=20:size=320x180:rate=24", "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", "-y",
         str(clip)],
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
        (job,) = add(client, tmp_path, sources=[str(clip)], subtitles=[])
        wait_for(client, job, "ready", "warn")
        body = {"id": job, "percent": 10, "metric": "ssimulacra2", "target": 80}
        assert client.post("/api/queue/search", json=body).json()["taken"]
        wait_for(client, job, "sampling", timeout=60)
        done = wait_for(client, job, "ready", "warn", timeout=300)
        assert not done["search_error"], done["search_error"]
        found = done["search"]
        tries = {t["crf"]: t for t in found["tries"]}
        assert found["done"] and found["crf"] is not None, found
        best = max(c for c, t in tries.items() if t["ssimulacra2"] >= 80)
        assert found["checks"][0]["crf"] == best and found["crf"] <= best
        if found["exact"]:
            assert tries[best + 0.5]["ssimulacra2"] < 80
        ordered = [tries[c]["ssimulacra2"] for c in sorted(tries)]
        assert ordered[0] > ordered[-1]
