"""The test encode (core/pipeline/sample.py): its blocks, script, steps and result; its run in the index lane;
the Video tab's compare stages; its quality score (core/video/metrics.py). The last tests encode for real (x264,
mkvmerge, VapourSynth, vszip) and skip without them.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from fastapi.testclient import TestClient
import pytest
from test_server import APP, FakeScanner, add, fake_probe, interlaced_probe, make_client, make_files, wait_for

from videoforge.core import matroska
from videoforge.core.config import AppConfig, load_app_config
from videoforge.core.execute.process import Cancelled
from videoforge.core.job import JobSpec, JobStatus
from videoforge.core.models import JobInputs, Plan, SourceInfo, VideoInfo
from videoforge.core.pipeline import crfsearch, sample
from videoforge.core.pipeline.build import video_steps
from videoforge.core.video import encoders, info, metrics
from videoforge.core.video.info import ScriptInfo
from videoforge.core.video.settings import Encoder, EncoderSettings, RateControl
from videoforge.server.app import create_app
from videoforge.server.queue import Services
from videoforge.server.settings import ServerSettings

NTSC = Fraction(24000, 1001)


def test_blocks_are_staxrips():
    """2 s blocks, one in every 100 / percent of them; the last cycle gives what's left of a block."""
    sel = sample.selection(ScriptInfo(2400, NTSC), 5)
    assert sel == sample.Selection(cycle=960, length=48)
    assert sel.frames(2400) == 2 * 48 + 48 and sel.frames(1930) == 2 * 48 + 10 and sel.frames(30) == 30
    assert sample.selection(ScriptInfo(100, None), 10, Fraction(25)) == sample.Selection(500, 50)  # VFR: source's
    assert sample.selection(ScriptInfo(100, None), 10) == sample.Selection(480, 48)


def test_quick_takes_a_few_blocks_of_any_length_and_its_check_takes_others():
    def found(frames: int) -> info.ScriptInfo:
        return info.ScriptInfo(frames=frames, fps=Fraction(24))

    def taken(sel: sample.Selection, total: int) -> list[int]:
        return [n for n in range(total) if any(s <= n % sel.cycle < s + sel.length for s in sel.starts)]

    for total in (172_800, 172_811, 130_001, 9_000):
        sel = sample.selection(found(total), sample.QUICK)
        assert sel.frames(total) == len(taken(sel, total)) == sample.QUICK_BLOCKS * 48
        check = sample.check_selection(sel, sample.QUICK)
        assert check is not None and check.frames(total) == len(taken(check, total)) == 27 * 48
        assert not set(taken(sel, total)) & set(taken(check, total))
    for percent in (1, 2, 5, 10):
        sel = sample.selection(found(100_000), percent)
        check = sample.check_selection(sel, percent)
        assert sel.starts == (0,) and check is not None
        assert not set(taken(sel, 100_000)) & set(taken(check, 100_000))
    short = sample.selection(found(500), sample.QUICK)  # all of it: nothing left to check
    assert short.frames(500) == 500 and sample.check_selection(short, sample.QUICK) is None
    sel = sample.Selection(1000, 48, (500, 900))
    assert "offsets=[*range(500, 548), *range(900, 948)]" in sample.script_text("a\nclip.set_output()", sel)


def test_script_selects_before_the_output():
    text = "import vapoursynth as vs\ncore = vs.core\nclip = src\nclip.set_output()\n"
    out = sample.script_text(text, sample.Selection(960, 48)).splitlines()
    assert out[-1] == "clip.set_output()"
    assert out[-2] == ("clip = core.std.SelectEvery(clip, cycle=960, offsets=list(range(48)), modify_duration=False)")


def _plan(tmp_path: Path) -> tuple[JobSpec, Plan]:
    src = tmp_path / "Movie.mkv"
    src.write_bytes(b"x")
    video = VideoInfo(1920, 1080, default_duration_ns=41708333)
    spec = JobSpec(inputs=JobInputs(source=src), rule_set="manual")
    plan = Plan(SourceInfo(path=src, name=src.name, video=video), None, "1080p", "en")
    return spec, plan


def test_two_pass_samples_one_pass_at_its_bitrate(tmp_path):
    _spec, plan = _plan(tmp_path)
    found = ScriptInfo(2400, NTSC)
    crf = EncoderSettings(Encoder.X265, RateControl.CRF, crf=20)
    assert sample.one_pass(crf, plan, "mkv", found) is crf
    two = EncoderSettings(Encoder.X265, RateControl.TWO_PASS, bitrate_kbps=6000)
    assert sample.one_pass(two, plan, "mkv", found) == replace(two, rate_control=RateControl.ABR)
    sized = sample.one_pass(replace(two, target_mb=100), plan, "mkv", found)
    assert sized.rate_control is RateControl.ABR and sized.bitrate_kbps != 6000  # the size's bitrate
    assert sample.describe(crf) == "x265 CRF 20" and sample.describe(two) == "x265 6000 kb/s"


def test_steps_encode_the_sample_and_mux_it(tmp_path):
    spec, plan = _plan(tmp_path)
    spec.job_dir.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    steps = sample.sample_steps(spec, plan, APP, "mkv", 5)
    assert [s.id for s in steps] == ["sample.script", "sample.video", "sample.mux"]
    home = sample.sample_dir(spec)
    pipe, encode = steps[1].argvs
    assert pipe[-2:] == (str(home / "sample.vpy"), "-") and encode[encode.index("--output") + 1] == str(
        home / "video.264"
    )
    assert "--qpfile" not in encode  # the chapters' keyframes are the whole video's
    assert steps[2].argvs[0][1:] == (
        "--output",
        str(home / "sample.mkv"),
        "--default-duration",
        "0:24000/1001p",
        str(home / "video.264"),
    )
    steps[0].call(print)
    assert "SelectEvery(clip, cycle=960, offsets=list(range(48))" in (home / "sample.vpy").read_text()
    (home / "sample.mkv.ffindex").write_bytes(b"the last MKV's")
    assert steps[2].finalize is not None
    steps[2].finalize()
    assert not (home / "sample.mkv.ffindex").exists()  # FFMS2 won't open a new MKV by it

    av1 = replace(spec, encoder=EncoderSettings(Encoder.SVTAV1, RateControl.CRF, crf=30))
    video = sample.sample_steps(av1, plan, APP, "mkv", 5)[1].argvs[1]
    assert video[video.index("--frames") + 1] == "144"  # SvtAv1EncApp doesn't know a pipe's length
    assert "--default-duration" not in sample.sample_steps(av1, plan, APP, "mkv", 5)[2].argvs[0]  # an IVF's timed


def test_result_and_its_estimates(tmp_path):
    spec, plan = _plan(tmp_path)
    home = sample.sample_dir(spec)
    home.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    (home / "video.264").write_bytes(b"\0" * 300_000)
    assert sample.read_result(spec) is None  # no MKV
    from videoforge.core.job import StepRecord

    result = sample.finish(spec, plan, "mkv", 5, {"sample.video": StepRecord("sample.video", "f", seconds=12.0)})
    assert (result.frames, result.total_frames, result.encoder) == (144, 2400, "x264 CRF 18")
    assert result.kbps == pytest.approx(300_000 * 8 / 1000 / (144 / float(NTSC)))
    assert result.estimate_mb == pytest.approx(result.kbps * 2400 / float(NTSC) / 8 / 1000)
    assert result.estimate_seconds == pytest.approx(200.0) and result.encode_fps == pytest.approx(12.0)
    (home / "sample.mkv").write_bytes(b"mkv")
    assert sample.read_result(spec) == result
    assert result.key == sample.sample_key(spec, plan)
    spec.encoder = replace(spec.encoder, crf=20)
    assert result.key != sample.sample_key(spec, plan)  # out of date


def test_x265_preference_reaches_full_and_sample_encodes_without_editing_the_job(tmp_path, monkeypatch):
    spec, plan = _plan(tmp_path)
    spec.encoder = EncoderSettings(Encoder.X265, RateControl.CRF, crf=20)
    spec.qpf = False
    spec.job_dir.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    app = replace(APP, x265_avx512=True)
    monkeypatch.setattr(encoders, "x265_avx512", lambda _: True)

    full = next(s for s in video_steps(spec, plan, app) if s.id == "video")
    for step in (
        full,
        sample.sample_steps(spec, plan, app, "mkv", 5)[1],
        crfsearch.try_steps(spec, plan, app, "mkv", 5, 20)[1],
    ):
        argv = step.argvs[-1]
        assert argv[argv.index("--asm") + 1] == "avx512"
    assert spec.encoder.options == {} and spec.encoder.extra == ""
    assert sample.sample_key(spec, plan, app) != sample.sample_key(spec, plan, APP)
    assert crfsearch.search_key(spec, plan, app) != crfsearch.search_key(spec, plan, APP)

    for explicit in (
        replace(spec.encoder, options={"--asm": "avx2"}),
        replace(spec.encoder, extra="--asm=avx2"),
        replace(spec.encoder, extra="--no-asm"),
    ):
        assert encoders.effective_encoder(explicit, app) is explicit
    assert encoders.effective_encoder(EncoderSettings(Encoder.SVTAV1), app).options == {}

    monkeypatch.setattr(encoders, "x265_avx512", lambda _: False)
    assert "--asm" not in sample.sample_steps(spec, plan, app, "mkv", 5)[1].argvs[-1]
    assert sample.sample_key(spec, plan, app) == sample.sample_key(spec, plan, APP)


def test_quality_step_only_when_asked(tmp_path):
    """Off (the default): the encode, its MKV and nothing after; on: the scores of the MKV against the script,
    measured again when either changes."""
    spec, plan = _plan(tmp_path)
    spec.job_dir.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    assert [s.id for s in sample.sample_steps(spec, plan, APP, "mkv", 5)][-1] == "sample.mux"
    steps = sample.sample_steps(spec, plan, APP, "mkv", 5, quality=True)
    assert [s.id for s in steps] == ["sample.script", "sample.video", "sample.mux", "sample.quality"]
    home, step = sample.sample_dir(spec), steps[-1]
    assert step.argvs[0][1:] == (
        "-m",
        "videoforge.core.video.metrics",
        "--scenes",
        "48",
        str(home / "sample.vpy"),
        str(home / "sample.mkv"),
        str(home / "sample.quality.json"),
    )
    assert step.inputs == (home / "sample.vpy", home / "sample.mkv") and step.outputs == (home / "sample.quality.json",)
    home.mkdir()
    (home / "sample.vpy").write_text("script")
    (home / "sample.mkv").write_bytes(b"mkv")
    before = step.fingerprint()
    (home / "sample.mkv").write_bytes(b"another encode")
    assert step.fingerprint() != before


def test_quality_step_measures_cvvdp_with_a_gpu(tmp_path):
    """With a GPU the step asks for CVVDP, and scores from before it are measured again; so are ones whose CVVDP
    failed, and only those."""
    spec, plan = _plan(tmp_path)
    home = sample.sample_dir(spec)
    home.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    scores = home / "sample.quality.json"

    def quality(cvvdp: bool, gpu: int = 0):
        return sample.sample_steps(
            spec, plan, APP, "mkv", 5, quality=True, cvvdp=metrics.Gpu("A GPU", id=gpu) if cvvdp else metrics.NO_GPU
        )[-1]

    step = quality(True)
    argv, other = step.argvs[0], quality(True, gpu=1).argvs[0]
    at = argv.index("--cvvdp")
    assert argv[1:3] == ("-m", "videoforge.core.video.metrics") and argv[at + 1] == "48" and "CVVDP" in step.label
    assert "--on" not in argv and other[at + 1 : at + 4] == ("48", "--on", "1")
    assert step.argvs[0][-1] == str(scores) and step.key != quality(False).key
    old = {"frames": 144, "ssimulacra2": 82.4, "ssimulacra2_p5": 74.1, "xpsnr": 44.1}
    scores.write_text(json.dumps(old | {"cvvdp": 9.4, "cvvdp_worst": 9.1, "cvvdp_error": ""}))
    quality(True)
    assert metrics.read(scores) == metrics.Scores(144, 82.4, 74.1, 44.1, 9.4, 9.1)
    scores.write_text(json.dumps(old | {"cvvdp": None, "cvvdp_error": "OutOfVRAM"}))
    quality(False)
    assert scores.is_file()
    quality(True)
    assert not scores.exists()


def test_the_tv_has_the_pictures_pixels_without_the_black_bars():
    for size, screen in (((1920, 1080), [1920, 1080]), ((1920, 820), [1920, 1080]), ((1440, 1080), [1920, 1080]),
                         ((3840, 1608), [3840, 2160])):  # fmt: skip
        assert metrics.tv(1, *size)["resolution"] == screen
    sdr, hdr = metrics.tv(1, 1920, 1080), metrics.tv(16, 3840, 2160)
    assert (sdr["colorspace"], sdr["max_luminance"]) == ("sRGB", 100)
    assert (hdr["colorspace"], hdr["max_luminance"]) == ("BT.2020-PQ", 1000)


def test_cvvdp_reads_the_colour_and_picks_the_display():
    hdr10 = {"_Matrix": 9, "_Transfer": 16, "_Primaries": 9}
    assert metrics.colour(hdr10, 3840, 1608) == hdr10
    assert metrics.colour({"_Transfer": 18}, 3840, 2160) == {"_Matrix": 9, "_Transfer": 18, "_Primaries": 9}
    assert metrics.colour({}, 1920, 800) == {"_Matrix": 1, "_Transfer": 1, "_Primaries": 1}
    assert metrics.colour({"_Matrix": 2}, 720, 480) == {"_Matrix": 6, "_Transfer": 6, "_Primaries": 6}
    assert metrics.colour({}, 1920, 1080, rgb=True)["_Matrix"] == 0
    for unclear in ({"_Matrix": 9}, {"_Primaries": 9, "_Transfer": 2}):
        with pytest.raises(ValueError, match="PQ, HLG or SDR"):
            metrics.colour(unclear, 3840, 2160)
    assert [metrics.display(*a) for a in ((16, 1920, 1080), (18, 3840, 2160), (1, 3840, 1608), (1, 1920, 1080))] == [
        "standard_hdr_pq",
        "standard_hdr_hlg",
        "standard_4k",
        "standard_fhd",
    ]


def test_cvvdp_scores_each_block_but_a_short_last_one():
    assert metrics.blocks(144, 48) == [(0, 48), (48, 96), (96, 144)]
    assert metrics.blocks(120, 48) == [(0, 48), (48, 96), (96, 120)]  # half a block counts
    assert metrics.blocks(119, 48) == [(0, 48), (48, 96)]
    assert metrics.blocks(10, 48) == [(0, 10)]  # all there is


def test_a_cvvdp_process_that_dies_is_an_error_not_a_crash():
    assert metrics._answer(["Warning", '{"cvvdp": 9.1}'], 0) == {"cvvdp": 9.1}
    assert "exit code -5" in metrics._answer([], -5)["error"]
    assert "exit code 1" in metrics._answer(["not json"], 1)["error"]
    vship = "VshipException\nOutOfVRAM: Not enough memory\n - At line 9 of a.hpp\nDetail: 4 GB asked"
    assert metrics._plain(RuntimeError(vship)) == "OutOfVRAM: Not enough memory Detail: 4 GB asked"


def test_without_vship_there_is_no_gpu(tmp_path):
    found = metrics.find_gpu(str(tmp_path))
    assert found or "Vship" in found.error  # a VapourSynth folder of the user's own may have it


@pytest.fixture
def gpus(monkeypatch):
    """What Vship's children answer: gpus' names, and each one's speed (None: its driver crashes)."""
    metrics.list_gpus.cache_clear()
    metrics._fastest.cache_clear()
    asked: list[tuple[str, ...]] = []

    def use(names: list[str], speeds: tuple[float | None, ...] = ()) -> list[tuple[str, ...]]:
        def ask(_folder: str, *args: str) -> dict:
            asked.append(args)
            if args == ("--gpus",):
                return {"gpus": {str(n): name for n, name in enumerate(names)}}
            fps = speeds[int(args[1])]
            return {"error": "crashed"} if fps is None else {"fps": fps}

        monkeypatch.setattr(metrics, "_ask", ask)
        return asked

    yield use
    metrics.list_gpus.cache_clear()
    metrics._fastest.cache_clear()


def test_the_fastest_gpu_measures_cvvdp_unless_one_is_picked(gpus):
    asked = gpus(["Intel UHD", "RTX", "llvmpipe (LLVM 19)"], (9, 70))
    assert (metrics.find_gpu("p").name, metrics.find_gpu("p").id) == ("RTX", 1)
    assert asked == [("--gpus",), ("--speed", "0"), ("--speed", "1")]  # once, and never the CPU
    assert metrics.find_gpu("p", "Intel UHD").id == 0
    assert metrics.find_gpu("p", "llvmpipe (LLVM 19)").id == 2  # the CPU when it's picked
    assert metrics.find_gpu("p", "Sold").name == "RTX"


def test_a_near_tie_takes_the_first_gpu(gpus):
    gpus(["A", "B"], (70, 75))
    assert metrics.find_gpu("p").name == "A"


def test_a_gpu_that_crashes_is_passed_over(gpus):
    gpus(["Intel UHD", "RTX"], (None, 70))
    assert metrics.find_gpu("p").name == "RTX"


def test_no_gpu_that_works_says_why(gpus):
    gpus(["Intel UHD", "Arc"], (None, None))
    assert "crashed" in metrics.find_gpu("p").error


def test_one_gpu_is_not_timed_and_the_cpu_alone_is_not_taken(gpus):
    asked = gpus(["RTX"])
    assert metrics.find_gpu("one").name == "RTX" and asked == [("--gpus",)]
    gpus(["llvmpipe (LLVM 19)"])
    assert not metrics.find_gpu("cpu") and "only a software one" in metrics.find_gpu("cpu").error


def test_vships_gpu_list_is_read():
    assert metrics._names("GPU 0: NVIDIA GeForce RTX 4080 SUPER\nGPU 1: Intel(R) UHD: 770 \n") == {
        0: "NVIDIA GeForce RTX 4080 SUPER",
        1: "Intel(R) UHD: 770",
    }


def test_result_carries_the_scores_when_asked(tmp_path):
    from videoforge.core.job import StepRecord

    spec, plan = _plan(tmp_path)
    home = sample.sample_dir(spec)
    home.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    (home / "video.264").write_bytes(b"\0" * 300_000)
    (home / "sample.mkv").write_bytes(b"mkv")
    scores = {"frames": 144, "ssimulacra2": 82.4, "ssimulacra2_p5": 74.1, "xpsnr": 44.1}
    (home / "sample.quality.json").write_text(json.dumps(scores))
    records = {"sample.video": StepRecord("sample.video", "f", seconds=12.0)}
    off = sample.finish(spec, plan, "mkv", 5, records)
    assert (off.ssimulacra2, off.ssimulacra2_p5, off.xpsnr) == (None, None, None)  # a left-over score isn't read
    on = sample.finish(spec, plan, "mkv", 5, records, quality=True)
    assert (on.ssimulacra2, on.ssimulacra2_p5, on.xpsnr) == (82.4, 74.1, 44.1)
    assert sample.read_result(spec) == on

    # A sample.json from before the scores still reads, without them.
    old = json.loads((home / "sample.json").read_text())
    for key in ("ssimulacra2", "ssimulacra2_p5", "xpsnr", "cvvdp", "cvvdp_worst", "cvvdp_error"):
        del old[key]
    (home / "sample.json").write_text(json.dumps(old))
    assert sample.read_result(spec) == off.__class__(**old)
    del old["bytes"]  # but not one without a field it always had
    (home / "sample.json").write_text(json.dumps(old))
    assert sample.read_result(spec) is None


def test_xpsnr_averages_distortion_as_ffmpeg_does():
    assert metrics.xpsnr_average([40.0, 40.0]) == pytest.approx(40.0)
    assert metrics.xpsnr_average([30.0, 50.0]) == pytest.approx(-20 * math.log10((10**-1.5 + 10**-2.5) / 2))
    assert metrics.xpsnr_average([40.0, math.inf]) == pytest.approx(40 + 20 * math.log10(2))  # identical: none
    assert metrics.xpsnr_average([math.inf]) is None and metrics.xpsnr_average([]) is None
    assert metrics.percentile([float(n) for n in range(1, 101)], 5) == 5.0
    assert metrics.percentile([7.0, 3.0], 5) == 3.0


class FakeSampler:
    """The index lane's runner for a test encode: the FFMS2 index, the script info (2400 frames, 23.976 fps),
    the encode (300 kB; it waits for `gate` or a cancel), the MKV and its quality score."""

    def __init__(self):
        self.calls: list[str] = []
        self.gate = threading.Event()

    def __call__(self, argvs, log, cancel=None):
        argv = [str(a) for a in argvs[-1]]
        if len(argvs) == 2:  # vspipe | encoder
            self.calls.append("encode")
            log("[x264] [50.0%] 72/144 frames")
            while not self.gate.is_set():
                if cancel is not None and cancel.cancelled:
                    raise Cancelled()
                time.sleep(0.01)
            Path(argv[argv.index("--output") + 1]).write_bytes(b"\0" * 300_000)
        elif "videoforge.core.video.metrics" in argv:
            self.calls.append("quality")
            scores = {"frames": 144, "ssimulacra2": 82.4, "ssimulacra2_p5": 74.1, "xpsnr": 44.1}
            Path(argv[-1]).write_text(json.dumps(scores))
        elif "--info" in argv:
            self.calls.append("info")
            Path(argv[-1]).write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
        elif "--output" in argv:
            self.calls.append("mux")
            Path(argv[argv.index("--output") + 1]).write_bytes(b"mkv")
        else:
            self.calls.append("index")
            Path(argv[-1]).write_bytes(b"index")


def test_test_encode_runs_in_the_index_lane(tmp_path):
    """POST /api/queue/sample indexes the job if it has to, then encodes the sample beside the queue. The job is
    locked meanwhile (sampling), and its result shows on the job; the same sample again reuses its steps."""
    make_files(tmp_path)
    runner = FakeSampler()
    with make_client(tmp_path, runner=runner) as client:
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        assert client.post("/api/queue/sample", json={"id": job, "percent": 3}).status_code == 422
        r = client.post("/api/queue/sample", json={"id": job, "percent": 5}).json()
        assert r["taken"]
        running = wait_for(client, job, "sampling")
        assert running["indexed"] and client.get("/api/queue").json()["sampling"] == job
        assert client.patch(f"/api/jobs/{job}", json={"qpf": False}).status_code == 409
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == []
        assert not client.post("/api/queue/sample", json={"id": job, "percent": 5}).json()["taken"]
        runner.gate.set()
        done = wait_for(client, job, "ready", "warn")
        assert not done["sample_error"] and not done["sample_waiting"]
        assert runner.calls == ["index", "info", "encode", "mux"]
        found = done["sample"]
        assert (found["percent"], found["frames"], found["total_frames"], found["current"]) == (5, 144, 2400, True)
        assert found["estimate_mb"] == pytest.approx(found["kbps"] * 2400 / float(NTSC) / 8000)
        assert done["compare"] == {"encode": False, "sample": True, "filters": False}
        e = client.app.state.queue.get(job)
        assert e.state.status is None  # a test encode is no run
        assert any("Test encode: 144 frames of 2400" in line for line in e.log)

        client.post("/api/queue/sample", json={"id": job, "percent": 5})
        wait_for(client, job, "sampling", "ready", "warn")
        wait_for(client, job, "ready", "warn")
        assert runner.calls == ["index", "info", "encode", "mux"]  # all reused

        # An edit puts the sample out of date; stopping the lane cancels a test encode, which says nothing.
        video = client.get(f"/api/jobs/{job}").json()["spec"]["encoder"] | {"crf": 20}
        client.patch(f"/api/jobs/{job}", json={"encoder": video})
        assert not client.get(f"/api/jobs/{job}").json()["sample"]["current"]
        runner.gate.clear()
        client.post("/api/queue/sample", json={"id": job, "percent": 5})
        wait_for(client, job, "sampling")
        for _ in range(500):  # stop only once the encode is running, not while it is still queued behind the lane
            if runner.calls[-1] == "encode":
                break
            time.sleep(0.01)
        client.post("/api/queue/index/stop", json={"ids": [job]})
        stopped = wait_for(client, job, "ready", "warn")
        assert not stopped["sample_error"] and runner.calls[-1] == "encode"


def test_a_test_encode_asked_for_during_the_field_scan_follows_it(tmp_path):
    """The job can be edited during its field scan (scanning), so Test encode is offered: it's taken, and the
    lane encodes the sample once the scan is done, without indexing again."""
    make_files(tmp_path)
    scanner, sampler = FakeScanner(), FakeSampler()
    calls: list[str] = []

    def runner(argvs, log, cancel=None):
        scans = "videoforge.core.video.fieldscan" in [str(a) for a in argvs[-1]]
        (scanner if scans else sampler)(argvs, log, cancel)
        calls.append((scanner if scans else sampler).calls[-1])

    with make_client(tmp_path, runner=runner, probe=interlaced_probe) as client:
        (job,) = add(client, tmp_path, auto_index=True)
        wait_for(client, job, "scanning")
        assert client.post("/api/queue/sample", json={"id": job, "percent": 5}).json()["taken"]
        assert client.get(f"/api/jobs/{job}").json()["status"] == "scanning"
        scanner.gate.set()
        wait_for(client, job, "sampling")
        sampler.gate.set()
        done = wait_for(client, job, "ready", "warn")
        assert calls == ["index", "scan", "info", "encode", "mux"]
        assert done["sample"]["percent"] == 5 and done["field_scan"]["report"]["verdict"] == "telecine"


def test_quality_score_is_opt_in(tmp_path):
    """Settings' quality score: off, a test encode ends at its MKV; turned on, the same sample again only adds
    the score (the encode is reused), which shows on the job."""
    make_files(tmp_path)
    runner = FakeSampler()
    runner.gate.set()
    with make_client(tmp_path, runner=runner) as client:
        assert client.get("/api/config").json()["sample_quality"] is False
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        client.post("/api/queue/sample", json={"id": job, "percent": 5})
        wait_for(client, job, "sampling", "ready", "warn")
        found = wait_for(client, job, "ready", "warn")["sample"]
        assert "quality" not in runner.calls and found["ssimulacra2"] is None and found["xpsnr"] is None

        assert client.put("/api/config", json={"sample_quality": True}).json()["sample_quality"] is True
        assert client.app.state.queue.sample_quality is True
        client.post("/api/queue/sample", json={"id": job, "percent": 5})
        wait_for(client, job, "sampling", "ready", "warn")
        done = wait_for(client, job, "ready", "warn")
        assert not done["sample_error"]
        assert runner.calls == ["index", "info", "encode", "mux", "quality"]
        assert (done["sample"]["ssimulacra2"], done["sample"]["ssimulacra2_p5"], done["sample"]["xpsnr"]) == (
            82.4,
            74.1,
            44.1,
        )
        e = client.app.state.queue.get(job)
        assert any("SSIMULACRA2 82.40, XPSNR 44.10 dB" in line for line in e.log)
    with make_client(tmp_path, runner=runner) as client:
        assert client.app.state.queue.sample_quality is True  # kept


def test_compare_stages_need_their_encodes(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        (job,) = add(client, tmp_path)
        ready = wait_for(client, job, "ready", "warn")
        assert ready["compare"] == {"encode": False, "sample": False, "filters": False}
        e = client.app.state.queue.get(job)
        e.spec.work_dir.mkdir(exist_ok=True)
        (e.spec.work_dir / "Show.S01E01.mkv.ffindex").write_bytes(b"index")  # indexed
        for stage in ("sample-in", "sample", "encode", "unfiltered"):  # unfiltered: the chain has no filters
            r = client.get(f"/api/jobs/{job}/video/info", params={"stage": stage})
            assert r.status_code == 409, stage


def test_a_run_drops_the_compare_index_of_the_output_it_replaces(tmp_path):
    """A done job's compare indexes its output in the job's folder; running it again writes a new file under the
    same name, which FFMS2 won't open by the old index, so the run drops it. The source's index stays."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        (job,) = add(client, tmp_path)
        ready = wait_for(client, job, "ready", "warn")
        e = client.app.state.queue.get(job)
        e.spec.job_dir.mkdir(parents=True)
        compare = e.spec.job_dir / (ready["output_name"] + ".ffindex")
        source = e.spec.work_dir / "Show.S01E01.mkv.ffindex"
        compare.write_bytes(b"the last output's")
        source.write_bytes(b"the source's")
        client.post("/api/queue/start", json={"ids": [job]})
        wait_for(client, job, "done")
        assert not compare.exists() and source.exists()


def _real_app() -> AppConfig | None:
    app = load_app_config()
    t = app.tools
    if shutil.which("ffmpeg") is None or not all(
        Path(p).is_file() for p in (t.x264, t.mkvmerge, Path(t.vs_plugins) / "ffms2.dll")
    ):
        return None
    return replace(app, rule_set="manual")


REAL = _real_app()


@pytest.mark.skipif(REAL is None, reason="needs ffmpeg, x264, mkvmerge and tools/vs-plugins")
def test_a_real_test_encode_compares_frame_for_frame(tmp_path):
    """x264 on 10% of a 30 s clip: two blocks (frames 0-47 and 480-527); the sample's frames are the script's
    selected ones, so frame n of `sample` is frame n of `sample-in`, encoded. A done run's output compares the
    same way (`encode` against `output`)."""
    from PIL import Image, ImageChops, ImageStat

    from videoforge.core.video import vs as vsx

    assert REAL is not None
    (tmp_path / "src").mkdir()
    clip = tmp_path / "src" / "Movie.mkv"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
         "testsrc2=duration=30:size=320x180:rate=24", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(clip)],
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
        assert client.post("/api/queue/sample", json={"id": job, "percent": 10}).json()["taken"]
        wait_for(client, job, "sampling", timeout=60)
        done = wait_for(client, job, "ready", "warn", timeout=120)
        assert not done["sample_error"], done["sample_error"]
        found = done["sample"]
        assert (found["frames"], found["total_frames"], found["length"], found["cycle"]) == (96, 720, 48, 480)
        assert found["kbps"] > 0 and Path(found["file"]).is_file()
        base = f"/api/jobs/{job}/video"
        for stage in ("sample-in", "sample"):
            assert client.get(f"{base}/info", params={"stage": stage}).json()["frames"] == 96

        def frame(stage: str, n: int) -> Image.Image:
            r = client.get(f"{base}/frame", params={"n": n, "stage": stage, "fmt": "png"})
            assert r.status_code == 200, r.text
            return Image.open(io.BytesIO(r.content)).convert("RGB")

        def diff(a: Image.Image, b: Image.Image) -> float:
            return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean)

        encoded = frame("sample", 60)  # the second block: script frame 492
        assert diff(encoded, frame("sample-in", 60)) < diff(encoded, frame("sample-in", 20))
        assert diff(encoded, frame("sample-in", 60)) == pytest.approx(diff(encoded, frame("output", 492)))

        # A done run's output: its frames against the script's.
        e = client.app.state.queue.get(job)
        e.state.status, e.state.output = JobStatus.DONE, Path(found["file"])
        assert client.get(f"/api/jobs/{job}").json()["compare"]["encode"]
        assert client.get(f"{base}/info", params={"stage": "encode"}).json()["frames"] == 96
        assert diff(frame("encode", 60), frame("sample-in", 60)) < 30


@pytest.mark.skipif(
    REAL is None or not (Path(REAL.tools.vs_plugins) / "vszip").is_dir(),
    reason="needs ffmpeg, x264, mkvmerge and tools/vs-plugins with vszip",
)
def test_a_real_quality_score_ranks_crf_18_above_crf_40(tmp_path):
    """The quality step on a real test encode (x264, 10% of a 20 s clip): crf 18 scores higher than crf 40 on
    both metrics, and a rerun with the same settings reuses the score."""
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
        client.put("/api/config", json={"sample_quality": True})
        (job,) = add(client, tmp_path, sources=[str(clip)], subtitles=[])
        wait_for(client, job, "ready", "warn")

        def scores(crf: int, reused: bool = False) -> dict:
            encoder = client.get(f"/api/jobs/{job}").json()["spec"]["encoder"] | {"crf": crf}
            client.patch(f"/api/jobs/{job}", json={"encoder": encoder})
            assert client.post("/api/queue/sample", json={"id": job, "percent": 10}).json()["taken"]
            wait_for(client, job, "sampling", *(("ready", "warn") if reused else ()), timeout=60)
            done = wait_for(client, job, "ready", "warn", timeout=120)
            assert not done["sample_error"], done["sample_error"]
            return done["sample"]

        good, bad = scores(18), scores(40)
        home = sample.sample_dir(client.app.state.queue.get(job).spec)
        found = metrics.read(home / sample.QUALITY)
        with matroska.MatroskaFile(home / sample.MKV) as mkv:
            sizes = mkv.frame_sizes(1)
        assert found is not None and len(sizes) == found.frames and len(found.scenes) == math.ceil(len(sizes) / 48)
        assert sum(s.bytes for s in found.scenes) == sum(sizes)
        every = [x for s in found.scenes for x in s.ssimulacra2]
        assert sum(every) / len(every) == pytest.approx(found.ssimulacra2, abs=1e-3)
        assert good["ssimulacra2"] > bad["ssimulacra2"] and good["xpsnr"] > bad["xpsnr"]
        assert good["ssimulacra2_p5"] <= good["ssimulacra2"] <= 100
        quality = client.app.state.queue.get(job).state.steps["sample.quality"]
        again = scores(40, reused=True)
        assert (again["ssimulacra2"], again["xpsnr"]) == (bad["ssimulacra2"], bad["xpsnr"])
        assert client.app.state.queue.get(job).state.steps["sample.quality"] == quality  # reused


VSHIP = REAL is not None and (Path(REAL.tools.vs_plugins) / "vship" / "libvship.gpu").is_file()


@pytest.mark.skipif(not VSHIP, reason="needs tools/vs-plugins with Vship")
def test_real_cvvdp_ranks_a_light_and_a_heavy_change(tmp_path):
    """On the GPU: identical clips score 10, a stronger pattern scores lower, and a rerun gives the same score. A variable
    frame rate and float RGB, which Vship itself would misread, get a score too."""
    assert REAL is not None
    if not metrics.find_gpu(str(REAL.tools.vs_plugins)):
        pytest.skip("no GPU for Vship")
    code = """
import json, vapoursynth as vs
from videoforge.core.video import metrics
core = vs.core
def clip(add, fmt=vs.YUV420P10):  # stripes, every other one brighter by add
    a, b = (core.std.BlankClip(format=vs.YUV420P10, width=16, height=360, length=24, fpsnum=24, color=[400 + n, 512, 512])
            for n in (0, add))
    c = core.std.StackHorizontal([a, b] * 20).std.SetFrameProps(_Matrix=9, _Transfer=16, _Primaries=9)
    return c if fmt == vs.YUV420P10 else c.resize.Bicubic(format=fmt)
def both(a, b, block=24, screen=metrics.Screen.MONITOR):
    score = metrics._block_scorer(a, b, 0, screen)
    found = [score(first, end, lambda frames: None)[0] for first, end in metrics.blocks(a.num_frames, block)]
    return sum(found) / len(found), min(found)
def score(a, b): return both(a, b)[0]
def tv(a, b): return both(a, b, screen=metrics.Screen.TV)[0]
def tagged(c, transfer): return c.std.SetFrameProps(_Matrix=1 if transfer == 1 else 9, _Transfer=transfer, _Primaries=1 if transfer == 1 else 9)
vfr = lambda c: core.std.Splice([c[:12], c[12:].std.AssumeFPS(fpsnum=30)], mismatch=True)
print(json.dumps({
    "same": score(clip(0), clip(0)), "light": score(clip(0), clip(20)), "heavy": score(clip(0), clip(90)),
    "again": score(clip(0), clip(90)), "vfr": score(vfr(clip(0)), vfr(clip(90))),
    "rgbs": score(clip(0, vs.RGBS), clip(90, vs.RGBS)),
    "tv": [[tv(tagged(clip(0), t), tagged(clip(add), t)) for add in (0, 20, 90)] for t in (1, 16, 18)],
    "blocks": both(clip(0) * 3, clip(20) + clip(90) + clip(20)),
}))
"""
    env = dict(os.environ) | {"VAPOURSYNTH_EXTRA_PLUGIN_PATH": str(Path(REAL.tools.vs_plugins).resolve())}
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    assert done.returncode == 0, done.stderr
    s = json.loads(done.stdout.splitlines()[-1])
    assert s["same"] == pytest.approx(10, abs=0.01)
    assert s["same"] > s["light"] > s["heavy"] == s["again"]
    mean, worst = s["blocks"]  # one bad block of three: scored alone, its cuts not seen
    assert worst == pytest.approx(s["heavy"], abs=1e-3)
    assert mean == pytest.approx((2 * s["light"] + s["heavy"]) / 3, abs=1e-3)
    for same, light, heavy in s["tv"]:  # SDR, PQ and HLG
        assert same == pytest.approx(10, abs=0.01) and same > light > heavy
    assert s["vfr"] < s["light"] and s["rgbs"] == pytest.approx(s["heavy"], abs=0.3)
