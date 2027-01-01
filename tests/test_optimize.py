"""The settings optimizer (core/pipeline/optimize.py): what it reads from a stream, which changes it keeps, and its run
in the index lane. The last test optimizes for real (x264, mkvmerge, VapourSynth, vszip) and skips without them.
"""

from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path
import re
import subprocess
import sys

import pytest
from test_crfsearch import _plan
from test_sample import REAL
from test_server import APP, add, make_client, make_files, wait_for

from videoforge.core.pipeline import crfsearch, optimize
from videoforge.core.pipeline.crfsearch import Metric, Target, Try
from videoforge.core.tools import locate
from videoforge.core.video import metrics
from videoforge.core.video.settings import Encoder, EncoderSettings, RateControl

X264 = (
    "options: cabac=1 ref=4 deblock=1:-2:-2 analyse=0x3:0x133 me=umh subme=10 psy=1 psy_rd=1.10:0.00 mixed_ref=1 "
    "8x8dct=1 cqm=0 deadzone=21,11 bframes=3 b_pyramid=2 b_adapt=2 b_bias=0 rc_lookahead=60 rc=crf mbtree=0 crf=18.0 "
    "qcomp=0.60 aq=3:0.90"
)
X265 = (
    "options: cpuid=1111039 wpp no-pmode bframes=4 b-adapt=2 b-pyramid bframe-bias=0 rc-lookahead=20 deblock=0:0 sao "
    "psy-rd=2.00 psy-rdoq=0.00 rc=crf crf=18.0 qcomp=0.60 aq-mode=2 aq-strength=1.00 cutree no-hevc-aq"
)


def _head(text: str) -> bytes:
    return b"\0\0\1\x06\x05\xff" + text.encode() + b"\x80\0\0\1" + b"\xfe" * 50


def test_settings_are_read_from_the_stream():
    assert optimize.stream_settings(_head(X264)) == {
        "bframes": "3",
        "b-adapt": "2",
        "rc-lookahead": "60",
        "qcomp": "0.6",
        "mbtree": "0",
        "aq-mode": "3",
        "aq-strength": "0.9",
        "psy-rd": "1.1:0",
        "deblock": "-2:-2",
    }
    x265 = optimize.stream_settings(_head(X265))
    assert (x265["cutree"], x265["aq-mode"], x265["aq-strength"], x265["psy-rd"], x265["deblock"]) == (
        "1",
        "2",
        "1",
        "2",
        "0:0",
    )
    assert optimize.stream_settings(b"\0" * 100) == {}


def test_b_frame_limit_comes_from_the_runs_used():
    """After the peak, the first length under 5%: exactly 5% is still too many, and none means looking higher."""
    assert optimize.limit_of([1, 2, 40, 30, 15, 5.0, 4.9, 2]) == 6
    assert optimize.limit_of([50, 4, 30, 16]) == 1
    assert optimize.limit_of([4, 4, 20, 72]) is None and optimize.limit_of([]) is None
    # A run counts with the I or P it leads to, as x264 and x265 count them.
    assert metrics.bframe_shares("IBBPBP") == pytest.approx([100 / 6, 200 / 6, 300 / 6])


def test_a_change_replaces_the_option_and_what_else_sets_it():
    enc = EncoderSettings(Encoder.X265, options={"no-cutree": "", "ref": "4", "aq-mode": "2"})
    _, strength, _, cutree, _ = optimize.SETTINGS[Encoder.X265]
    assert optimize.changed(enc.options, cutree, "1") == {"cutree": "", "ref": "4", "aq-mode": "2"}
    assert optimize.changed(enc.options, strength, "0.8")["aq-strength"] == "0.8"
    for extra in ("--no-cutree", "--cutree --ref 4"):
        assert optimize.locked(cutree, replace(enc, extra=extra))
    assert not optimize.locked(cutree, replace(enc, extra="--aq-mode 1"))
    assert optimize.locked(strength, replace(enc, extra='--aq-strength="1'))  # unreadable: nothing is touched


def test_values_are_tried_outward():
    strength = optimize.SETTINGS[Encoder.X264][1]
    assert list(optimize.directions(strength, "0.9")) == [["1", "1.1", "1.2"], ["0.8", "0.7", "0.6", "0.5"]]
    assert list(optimize.directions(strength, "0.95"))[1][0] == "0.9"
    assert list(optimize.directions(optimize.SETTINGS[Encoder.X264][0], "2")) == [["1", "3"]]


def _try(crf: float, kbps: float, score: float) -> Try:
    return Try(crf, 1000, 1.0, kbps, 10.0, score, score - 8, 40.0)


def test_settings_are_compared_where_they_reach_the_target():
    tries = [_try(18, 1000, 82), _try(20, 800, 80), _try(24, 500, 70)]
    found = optimize.curves(tries, Target(Metric.SSIMULACRA2, 80))
    assert found is not None and found.each[0].score_per_crf == -1
    assert found.rate(tries[0]) == pytest.approx(800)
    # 10% fewer bits for a score a CRF lower is what a CRF higher gives anyway.
    assert found.gain(_try(20, 800 * math.sqrt(0.8), 79), tries[1]) == pytest.approx(0)
    assert found.gain(_try(20, 760, 80), tries[1]) == pytest.approx(0.05)
    assert found.crf(_try(20, 760, 81.2), 0.5) == 21
    assert optimize.curves(tries[:1], Target(Metric.SSIMULACRA2, 80)) is None


def test_the_minimum_that_needs_the_most_bits_decides():
    """A setting that raises the main score gains nothing when it's the other one that limits the CRF."""
    tries = [replace(_try(crf, 1000 * 0.9 ** (crf - 18), 90 - crf), cvvdp=10 - crf / 50) for crf in (18, 20, 22)]
    both = optimize.curves(tries, Target(Metric.CVVDP, 9, ((Metric.SSIMULACRA2, 70),)))
    assert both is not None and both.crf(tries[1], 0.5) == 20 and both.rate(tries[1]) == pytest.approx(810)
    assert both.gain(replace(tries[1], cvvdp=9.9), tries[1]) == pytest.approx(0)
    assert both.gain(replace(tries[1], ssimulacra2=69), tries[1]) < -0.05


class FakeEncoders:
    """The index lane's runner: bitrate and SSIMULACRA2 from the CRF and the options. aq-mode 3 saves 6%, a lower
    aq-strength saves bits only by its score, B-frames up to 5 save 2% each, the rest does nothing."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.useless = False

    def __call__(self, argvs, log, cancel=None):
        argv = [str(a) for a in argvs[-1]]
        if len(argvs) == 2:  # vspipe | encoder
            out = Path(argv[argv.index("--output") + 1])

            def option(name, default):
                return argv[argv.index(f"--{name}") + 1] if f"--{name}" in argv else default

            crf = float(option("crf", "0"))
            aq, strength, b = option("aq-mode", "2"), float(option("aq-strength", "1")), int(option("bframes", "4"))
            rate, score = 200_000 * math.exp(-0.1 * crf), 100 - 2 * crf
            if not self.useless:
                rate *= 0.94 if aq == "3" else 1.0
                rate *= 0.98 ** (min(b, 5) - 4)
            score -= 2 * (1 - strength)
            rate *= math.exp(-0.1 * (1 - strength))
            self.calls.append(f"{out.parent.name} aq {aq}:{strength:g} b {b}")
            head = _head(
                f"options: bframes={b} b-adapt=2 qcomp=0.60 aq-mode={aq} aq-strength={strength:.2f} cutree rc-lookahead=20"
            )
            out.write_bytes(head + b"\0" * (int(rate) - len(head)))
            (out.parent / "score").write_text(str(score))
        elif "--bframes" in argv:
            b = int(re.search(r"b (\d+)$", self.calls[-1]).group(1))
            Path(argv[-1]).write_text(json.dumps({"shares": ([2, 10, 40, 25, 15, 5.0, 2, 1, 0][: b + 1])}))
        elif "videoforge.core.video.metrics" in argv:
            s = float((Path(argv[-1]).parent / "score").read_text())
            Path(argv[-1]).write_text(
                json.dumps({"frames": 144, "ssimulacra2": s, "ssimulacra2_p5": s - 8, "xpsnr": 40})
            )
        elif "--info" in argv:
            Path(argv[-1]).write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
        elif "--output" in argv:
            Path(argv[argv.index("--output") + 1]).write_bytes(b"mkv")
        else:
            Path(argv[-1]).write_bytes(b"index")


def test_optimizer_runs_in_the_index_lane(tmp_path):
    """POST /api/queue/optimize keeps the changes that save bits at the same score, and only those; putting its
    settings on the job keeps the result current, and the same run again encodes nothing."""
    make_files(tmp_path)
    runner = FakeEncoders()
    with make_client(tmp_path, runner=runner) as client:
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        body = {"id": job, "percent": 5, "metric": "ssimulacra2", "target": 70, "budget": 24}
        for bad in (
            {"budget": 7},
            {"budget": "x"},
            {"metric": "vmaf"},
            {"min_saving": 0},
            {"scenes": 5},
            {"settings": []},
            {"settings": ["cutree"]},
            {"settings": "bframes"},
        ):
            assert client.post("/api/queue/optimize", json=body | bad).status_code == 422
        assert client.post("/api/queue/optimize", json=body | {"id": "nope"}).status_code == 404
        assert client.post("/api/queue/optimize", json=body).json()["taken"]
        wait_for(client, job, "sampling", "ready", "warn")
        done = wait_for(client, job, "ready", "warn")
        assert not done["optimize_error"] and not done["optimizing"] and not done["search_error"]
        found = done["optimized"]
        assert found["done"] and found["current"] and found["checked"] and found["unseen"]
        kept = [v["label"] for v in found["variants"] if v["kept"]]
        assert "aq-mode 3" in kept and not [k for k in kept if not k.startswith(("aq-mode 3", "bframes"))]
        assert found["changes"] == {"bframes": "6", "aq-mode": "3"}
        assert found["was"]["aq-mode"] == "2" and found["was"]["bframes"] == "4"
        assert found["saving"] == pytest.approx(1 - 0.94 * 0.98, abs=0.01)
        assert found["crf"] == 15 and found["options"]["aq-mode"] == "3"
        assert done["search"]["crf"] == 15  # the baseline is the CRF search

        calls = len(runner.calls)
        encoder = done["spec"]["encoder"] | {"options": found["options"], "crf": found["crf"]}
        assert client.patch(f"/api/jobs/{job}", json={"encoder": encoder}).status_code == 200
        again = wait_for(client, job, "ready", "warn")
        assert again["spec"]["encoder"]["options"] == found["options"] and again["spec"]["encoder"]["crf"] == 15
        assert again["optimized"]["current"]
        encoder = done["spec"]["encoder"]
        client.patch(f"/api/jobs/{job}", json={"encoder": encoder})
        wait_for(client, job, "ready", "warn")
        client.post("/api/queue/optimize", json=body)
        wait_for(client, job, "sampling", "ready", "warn")
        wait_for(client, job, "ready", "warn")
        assert len(runner.calls) == calls


def test_a_run_can_be_tuned(tmp_path):
    """Only the settings asked for are tried, a change has to save what was asked, and without the check the saving is
    the sample's."""
    make_files(tmp_path)
    runner = FakeEncoders()
    with make_client(tmp_path, runner=runner) as client:
        (job,) = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        body = {
            "id": job,
            "percent": 5,
            "metric": "ssimulacra2",
            "target": 70,
            "verify": False,
            "settings": ["aq-mode"],
        }

        def run(**more):
            assert client.post("/api/queue/optimize", json=body | more).json()["taken"]
            wait_for(client, job, "sampling", "ready", "warn")
            return wait_for(client, job, "ready", "warn")["optimized"]

        found = run(min_saving=3)
        assert {v["label"].split()[0] for v in found["variants"]} == {"aq-mode"} and found["changes"] == {
            "aq-mode": "3"
        }
        assert found["settings"] == ["aq-mode"] and not found["unseen"] and found["checked"] is None
        assert run(min_saving=8)["options"] is None  # it saves 6%


@pytest.mark.parametrize("extra", ["", "--aq-mode 2 --bframes 4"])
def test_nothing_worth_changing_keeps_the_settings(tmp_path, extra):
    """Nothing saves 1%, or what would is in the extra arguments: no settings to use, and the budget holds."""
    spec, plan = _plan(tmp_path)
    spec.encoder = EncoderSettings(Encoder.X265, RateControl.CRF, crf=18, extra=extra)
    spec.job_dir.mkdir(parents=True)
    (spec.job_dir / "video.info.txt").write_text("Frames: 2400\nFPS: 24000/1001 (23.976 fps)\n")
    runner = FakeEncoders()
    runner.useless = not extra

    def run(steps, number):
        for step in steps:
            if step.call is not None:
                step.call(print)
            else:
                runner(step.argvs, print)

    goal = optimize.Goal(Target(Metric.SSIMULACRA2, 70), 12)
    result = optimize.optimize(spec, plan, APP, "mkv", 5, goal, {}, run, print)
    assert result.done and result.options is None and result.saving is None and not result.changes
    assert result.skipped == (["bframes", "aq-mode"] if extra else [])
    assert len(runner.calls) <= 12
    assert optimize.read_result(spec) == result
    with pytest.raises(ValueError, match="x264 and x265"):
        optimize.check(replace(spec, encoder=EncoderSettings(Encoder.SVTAV1, RateControl.CRF, crf=30)), goal)


@pytest.mark.skipif(REAL is None, reason="needs ffmpeg, x264, mkvmerge and tools/vs-plugins")
def test_real_b_frames_are_counted(tmp_path):
    """The shares counted from an MKV are the ones x264 prints."""
    x264, mkvmerge = locate(REAL.tools.x264), locate(REAL.tools.mkvmerge)
    assert x264 and mkvmerge
    w, h, n = 128, 64, 90
    raw = b"".join(
        b"YUV4MPEG2 W128 H64 F24:1 Ip C420\n"
        if i < 0
        else b"FRAME\n" + bytes((x // 4 + i // 7 * 40) % 220 + 16 for x in range(w)) * h + b"\x80" * (w * h // 2)
        for i in range(-1, n)
    )
    out, mkv = tmp_path / "v.264", tmp_path / "v.mkv"
    done = subprocess.run(
        [x264, "--demuxer", "y4m", "--bframes", "5", "--output", str(out), "-"],
        input=raw,
        capture_output=True,
        check=True,
    )
    printed = re.search(rb"consecutive B-frames: (.*)", done.stderr)
    assert printed is not None
    subprocess.run([mkvmerge, "-q", "-o", str(mkv), str(out)], check=True)
    subprocess.run(
        [sys.executable, "-m", "videoforge.core.video.metrics", "--bframes", str(mkv), str(tmp_path / "b.json")],
        check=True,
    )
    shares = json.loads((tmp_path / "b.json").read_text())["shares"]
    theirs = [float(x) for x in re.findall(rb"[\d.]+", printed.group(1))]
    assert shares == pytest.approx(theirs[: len(shares)], abs=0.1) and not any(theirs[len(shares) :])
    assert optimize.stream_settings(out.read_bytes()[:65536])["bframes"] == "5"
    assert crfsearch.step_of(Encoder.X264) == 0.5
