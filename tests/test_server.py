"""The web server: jobs API, queue worker, events, restart recovery, folder browser, video preview.

Probing and running are faked (Services); the video preview tests use the real
VapourSynth on an ffmpeg-made clip and skip without the tools.
"""

from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import quote

from conftest import audio, source, sub
from fastapi.testclient import TestClient
import pytest
from test_pipeline import fake_tool_files

from videoforge.core.config import PROJECT_ROOT, AppConfig, Tools
from videoforge.core.events import JobFinished
from videoforge.core.execute.control import Priority
from videoforge.core.execute.mux import MuxSettings
from videoforge.core.execute.process import Cancelled, ToolError
from videoforge.core.job import JobResult, JobSpec, JobStatus, StepRecord, StepRun, StepStatus, planned_encode
from videoforge.core.jobs import ProbedInputs, external_tracks
from videoforge.core.models import AudioAction, AudioCodec as C, SubFormat as F, VideoInfo, track_key
from videoforge.core.pipeline.steps import Step, StepProgress
from videoforge.core.plan_io import to_json
from videoforge.core.template import Template
from videoforge.core.video.settings import Crop
from videoforge.core.video.vs import ScriptError
from videoforge.core.workdir import keep_records, note_finished, work_dir
from videoforge.rule_sets.manual import ManualRuleSet
from videoforge.server.app import create_app
from videoforge.server.queue import Services
from videoforge.server.settings import ServerSettings

# Empty files for the muxer and the DDP / ffmpeg encodes (the faked runs never start them); qaac stays missing.
_TOOLS = fake_tool_files("mkvmerge", "deezy", "dee", "truehdd", "ffmpeg")
APP = AppConfig(
    tools=Tools(
        mkvmerge=_TOOLS["mkvmerge"],
        deezy=_TOOLS["deezy"],
        dee=_TOOLS["dee"],
        truehdd=_TOOLS["truehdd"],
        qaac="qaac64",
        ffmpeg=_TOOLS["ffmpeg"],
        vs_plugins=str(PROJECT_ROOT / "tools" / "vs-plugins"),
    ),
    rule_set="manual",
    min_free_gb=0,  # the runs are faked: the test machine's free space doesn't matter (test_low_disk_*)
)


def make_files(root: Path, *episodes: str) -> None:
    (root / "src").mkdir(exist_ok=True)
    for ep in episodes or ("S01E01",):
        for f in (root / "src" / f"Show.{ep}.mkv", root / "src" / f"Show.{ep}.en.srt"):
            f.write_bytes(b"x")


def fake_probe(spec: JobSpec, _app=None) -> ProbedInputs:
    """ja FLAC + en TrueHD, en/de PGS, 1080p 23.976 with black bars."""
    info = source(
        [audio(C.FLAC, "2.0", "ja", index=0), audio(C.TRUEHD, "5.1", "en", index=1)],
        [sub(F.PGS, "en", "English", index=0), sub(F.PGS, "de", "German", index=1)],
        name=spec.inputs.source.name,
    )
    info.path = spec.inputs.source
    info.video = VideoInfo(1920, 1080, default_duration_ns=41708333)
    ext, issues = external_tracks(info, spec.inputs.subtitles, spec.inputs.subtitle_languages)
    return ProbedInputs(spec.inputs, info, planned_encode(spec, info), ext, issues)


class FakeRun:
    """Logs, reports progress, records a step, and finishes DONE (or waits to be cancelled)."""

    def __init__(self, block: bool = False, beside: str = ""):
        self.runs: list[str] = []
        self.block = block
        self.beside = beside  # a step running beside the video (e.g. "audio.1"), until the run ends

    def __call__(
        self, spec, plan, rule_set, app, *, state, log, cancel, progress, on_record, on_step, step_log, **kwargs
    ):
        self.runs.append(spec.name)
        step = Step("video", "Video (x264)", argvs=(("x264", "--crf", "18"),))
        run = step.to_run()
        state.run = [run]
        on_step(run)
        run.status = StepStatus.RUNNING
        if self.beside:
            state.run.insert(0, StepRun(self.beside, self.beside, status=StepStatus.RUNNING))
        on_step(run)
        log("== 1/1 Video (x264)")
        run.log("[x264] [ 50.0%] 1/2 frames")  # as run_steps keeps a step's tail
        step_log(run, "[x264] [ 50.0%] 1/2 frames")
        progress(StepProgress(0, 1, step, 0.5, 0.5, fps=24.0, eta=10))
        if self.block:
            while not cancel.cancelled:
                time.sleep(0.01)
            run.status = StepStatus.CANCELLED
            on_step(run)
            state.status, state.error = JobStatus.CANCELLED, "Cancelled"
            return JobResult(plan, JobStatus.CANCELLED, error="Cancelled")
        state.steps["video"] = StepRecord("video", "abc")
        on_record(state.steps["video"])
        run.status, run.exit_code = StepStatus.DONE, 0
        on_step(run)
        out = spec.output_dir / spec.inputs.source.name
        state.status, state.output = JobStatus.DONE, out
        return JobResult(plan, JobStatus.DONE, out)


def interlaced_probe(spec: JobSpec, _app=None) -> ProbedInputs:
    """fake_probe's, with the video stored as fields (1080i MBAFF, top field first): the lane scans it."""
    probed = fake_probe(spec)
    probed.source.video = VideoInfo(1920, 1080, default_duration_ns=33366667, scan_type="MBAFF", scan_order="TFF")
    return probed


def make_client(tmp_path: Path, run=None, detect_crop=None, runner=None, send=None, probe=None) -> TestClient:
    services = Services(probe=probe or fake_probe, run=run or FakeRun(), detect_crop=detect_crop)
    if runner is not None:
        services.runner = runner
    if send is not None:
        services.send_notification = send
    app = create_app(
        ServerSettings(data_dir=tmp_path / "data", roots=[tmp_path], frontend_dir=tmp_path / "none"),
        APP,
        services=services,
        setup_vapoursynth=False,
    )
    return TestClient(app, base_url="http://127.0.0.1:8765")


def test_health_gives_the_version(tmp_path):
    from videoforge import version

    # TestClient's browser isn't on loopback: Show in folder is off
    assert make_client(tmp_path).get("/api/health").json() == {"ok": True, "version": version(), "local": False}


def test_show_in_folder_is_only_for_a_browser_on_this_computer(tmp_path, monkeypatch):
    from videoforge.server import reveal

    opened: list[Path] = []
    monkeypatch.setattr(reveal, "reveal", opened.append)
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        assert client.post(f"/api/jobs/{job}/reveal", json={"target": "work"}).status_code == 403
        monkeypatch.setattr(reveal, "local", lambda _request: True)
        assert client.get("/api/health").json()["local"] is True
        r = client.post(f"/api/jobs/{job}/reveal", json={"target": "work"})
        assert r.status_code == 200 and opened == [Path(r.json()["path"])]
        assert client.post(f"/api/jobs/{job}/reveal", json={"target": "output"}).status_code == 404  # not run yet
        assert client.post(f"/api/jobs/{job}/reveal", json={"target": "x"}).status_code == 422


def test_partial_and_zero_imports_explain_kept_jobs(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        original = add(client, tmp_path)[0]
        wait_for(client, original, "ready", "warn")
        client.post("/api/queue/enqueue", json={"ids": [original]})
        make_files(tmp_path, "S01E02")
        unmatched = tmp_path / "unrelated.en.srt"
        unmatched.write_text("subtitle", encoding="utf-8")
        payload = {
            "sources": [str(tmp_path / "src")],
            "subtitles": [str(unmatched)],
            "output_dir": str(tmp_path / "out"),
        }
        result = client.post("/api/jobs", json=payload).json()
        assert len(result["added"]) == 1
        assert result["kept"][0]["id"] == original
        assert result["kept"][0]["status"] == "queued"
        assert "settings were kept" in result["kept"][0]["reason"]
        assert result["unmatched"] == [str(unmatched)]
        again = client.post("/api/jobs", json=payload).json()
        assert again["added"] == []
        assert len(again["kept"]) == 2


def test_output_beside_source_saves_each_job_in_its_source_folder(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        payload = {"sources": [str(tmp_path / "src")], "output_dir": None, "output_beside_source": True}
        result = client.post("/api/jobs", json=payload).json()
        job = client.get(f"/api/jobs/{result['added'][0]}").json()
        assert Path(job["spec"]["output_dir"]) == tmp_path / "src"
        assert client.post("/api/jobs", json=payload | {"output_beside_source": "yes"}).status_code == 422


def test_match_suggests_sources_and_takes_files_matched_by_hand(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    stray = tmp_path / "English.srt"
    stray.write_text("subtitle", encoding="utf-8")
    e1, e2 = (str(tmp_path / "src" / f"Show.S01E0{n}.mkv") for n in (1, 2))
    near1 = str(tmp_path / "src" / "Show.S01E01.en.srt")
    body = {"sources": [str(tmp_path / "src")], "subtitles": [str(stray)]}
    with make_client(tmp_path) as client:
        preview = client.post("/api/match", json=body).json()
        assert preview["unmatched"] == [str(stray)] and preview["held"] == []
        assert preview["suggestions"] == {str(stray): []}  # nothing in its name to go on
        first = next(j for j in preview["jobs"] if j["source"] == e1)
        assert first["matches"] == {near1: "name"}

        # The stray to E02, and E01's own subtitle (found beside it) to no source.
        matched = client.post("/api/match", json=body | {"assign": {str(stray): e2, near1: None}}).json()
        assert matched["unmatched"] == [near1] and matched["held"] == [near1]
        second = next(j for j in matched["jobs"] if j["source"] == e2)
        assert second["matches"][str(stray)] == "manual"
        assert str(tmp_path / "src" / "Show.S01E02.en.srt") in second["subtitles"]  # its own stay
        assert next(j for j in matched["jobs"] if j["source"] == e1)["subtitles"] == []
        assert client.post("/api/match", json=body | {"assign": [str(stray)]}).status_code == 422

        added = client.post(
            "/api/jobs", json=body | {"assign": {str(stray): e2, near1: None}, "output_dir": str(tmp_path / "out")}
        ).json()
        assert len(added["added"]) == 2 and added["unmatched"] == []  # set to no source on purpose


def test_reuse_video_track_survives_add_and_reprobe(tmp_path, monkeypatch):
    make_files(tmp_path)
    donor = tmp_path / "Donor.mp4"
    donor.touch()
    monkeypatch.setattr(
        "videoforge.server.routes.jobs.mkvmerge_identify",
        lambda *_: {
            "tracks": [
                {"id": 0, "type": "audio"},
                {"id": 1, "type": "video", "codec": "AVC"},
                {"id": 2, "type": "video", "codec": "HEVC", "properties": {"pixel_dimensions": "1920x1080"}},
            ]
        },
    )

    def probe(spec, app):
        found = fake_probe(spec, app)
        found.encode = source(name=spec.inputs.encode.name)
        found.encode.path = spec.inputs.encode
        found.encode.video.id = spec.inputs.encode_track_id if spec.inputs.encode_track_id is not None else 1
        return found

    body = {
        "sources": [str(tmp_path / "src")],
        "encodes": [str(donor)],
        "encode_tracks": {str(donor): 2},
    }
    with make_client(tmp_path, probe=probe) as client:
        tracks = client.get("/api/video-tracks", params={"path": str(donor)}).json()
        assert tracks == [
            {"id": 1, "codec": "AVC", "dimensions": "", "title": ""},
            {"id": 2, "codec": "HEVC", "dimensions": "1920x1080", "title": ""},
        ]
        assert client.post("/api/match", json=body).json()["jobs"][0]["encode_track_id"] == 2
        assert client.post("/api/match", json=body | {"encode_tracks": {str(donor): True}}).status_code == 422
        (job_id,) = add(client, tmp_path, **body)
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["inputs"]["encode_track_id"] == 2
        assert job["plan"]["encode_video"]["id"] == 2

    with make_client(tmp_path, probe=probe) as client:
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["inputs"]["encode_track_id"] == 2
        assert client.patch(f"/api/jobs/{job_id}", json={"inputs": {"encode_track_id": None}}).is_success
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["inputs"]["encode_track_id"] is None
        assert job["plan"]["encode_video"]["id"] == 1


def test_subtitle_languages_from_matching_survive_add_reprobe_and_edit(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    folder = tmp_path / "src"
    unknown, excluded = (folder / f"Show.S01E0{n}.srt" for n in (1, 2))
    for sub_path in (unknown, excluded):
        sub_path.write_text("1\n00:00:01,000 --> 00:00:02,000\nText\n", encoding="utf-8")
    known = folder / "Show.S01E01.en.srt"
    body = {
        "sources": [str(folder)],
        "subtitles": [str(folder)],
        "subtitle_languages": {str(unknown): "es-MX", str(excluded): "fr", str(known): "de"},
        "exclude_subtitles": [str(excluded)],
    }
    with make_client(tmp_path) as client:
        preview = client.post("/api/match", json=body).json()
        first, second = preview["jobs"]
        assert {s["path"]: s["language"] for s in first["subtitle_info"]} == {str(unknown): "es-419", str(known): "en"}
        assert second["subtitle_languages"] == {str(excluded): "fr"}
        assert client.post("/api/match", json=body | {"subtitle_languages": [str(unknown)]}).status_code == 422

        one, two = add(client, tmp_path, **body, auto_index=False, auto_crop=False)
        added = wait_for(client, one, "ready", "warn")
        assert added["spec"]["inputs"]["subtitle_languages"] == {str(unknown): "es-419"}
        assert any(s["language"] == "es-419" for s in added["plan"]["subs"])
        other = wait_for(client, two, "ready", "warn")
        assert other["spec"]["inputs"]["subtitle_languages"] == {}
        assert str(excluded) not in other["spec"]["inputs"]["subtitles"]

    with make_client(tmp_path) as client:
        restored = wait_for(client, one, "ready", "warn")
        assert {s["external_path"]: s["language"] for s in restored["tracks"]["subs"] if s["external_path"]} == {
            str(unknown): "es-419",
            str(known): "en",
        }
        path = f"/api/jobs/{one}"
        edited = client.patch(path, json={"inputs": {"subtitles": [str(unknown)]}}).json()
        assert edited["spec"]["inputs"]["subtitle_languages"] == {str(unknown): "es-419"}
        edited = client.patch(path, json={"inputs": {"subtitles": []}}).json()
        assert edited["spec"]["inputs"]["subtitle_languages"] == {}


def test_match_timing_flags_subtitles_that_dont_fit_their_source(tmp_path, monkeypatch):
    from videoforge.core import sub_timing

    monkeypatch.setattr(sub_timing, "source_length_ms", lambda p, _mkvmerge: {"A.mkv": 24 * 60_000}.get(p.name))

    def srt(name, end):
        p = tmp_path / name
        p.write_text(f"1\n00:00:01,000 --> {end}\nx\n", encoding="utf-8")
        return str(p)

    a = str(tmp_path / "A.mkv")
    fits, late, early = srt("fits.srt", "00:22:30,000"), srt("late.srt", "00:44:00,000"), srt("early.srt", "00:05:00,0")
    forced = srt("early.forced.srt", "00:05:00,000")
    body = {"pairs": {fits: a, late: a, early: a, forced: a, srt("other.srt", "00:01:00,0"): str(tmp_path / "B.mkv")}}
    (tmp_path / "x.sup").write_bytes(b"PG")
    body["pairs"][str(tmp_path / "x.sup")] = a
    with make_client(tmp_path) as client:
        out = client.post("/api/match/timing", json=body).json()
        assert {k: v["verdict"] for k, v in out.items()} == {fits: None, late: "late", early: "early", forced: None}
        assert out[late] == {"verdict": "late", "last_ms": 44 * 60_000, "source_ms": 24 * 60_000}
        assert client.post("/api/match/timing", json={"pairs": [fits]}).status_code == 422


def test_a_set_matched_by_hand_is_remembered_on_add_and_can_be_forgotten(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    subs = [tmp_path / f"t{n}_c{n + 1}.srt" for n in (1, 2, 3)]
    for s in subs:
        s.write_text("subtitle", encoding="utf-8")
    src = [str(tmp_path / "src" / f"Show.S01E0{n}.mkv") for n in (1, 2, 3, 4)]
    body = {"sources": [str(tmp_path / "src")], "subtitles": [str(s) for s in subs]}
    with make_client(tmp_path) as client:
        before = client.post("/api/match", json=body).json()
        assert len(before["unmatched"]) == 3  # two numbers change in step: nothing to go on
        taught = {str(subs[0]): src[1], str(subs[1]): src[2]}
        preview = client.post("/api/match", json=body | {"assign": taught}).json()
        assert preview["suggestions"][str(subs[2])][0] == {
            "source": src[3],
            "why": "pattern",
            "detail": "Named like t1_c2.srt, which you matched",
        }
        client.post("/api/jobs", json=body | {"assign": taught, "output_dir": str(tmp_path / "out")})
        (pattern,) = client.get("/api/match/patterns").json()
        assert pattern["example"] == "t1_c2.srt" and pattern["position"] == 1

        after = client.post("/api/match", json=body).json()  # taught: no assign needed now
        assert after["unmatched"] == []
        last = next(j for j in after["jobs"] if j["source"] == src[3])
        assert last["matches"][str(subs[2])] == "learned"
        assert last["details"][str(subs[2])] == "Named like t1_c2.srt, which you matched before"
        assert last["patterns"] == {str(subs[2]): pattern["shape"]}

        assert client.post("/api/match/patterns/forget", json={"shape": pattern["shape"]}).json() == {"forgotten": 1}
        assert client.get("/api/match/patterns").json() == []
        assert len(client.post("/api/match", json=body).json()["unmatched"]) == 3


def test_a_job_is_added_again_from_its_file_exactly_as_it_was(tmp_path):
    from videoforge.core import job_file

    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        client.patch(f"/api/jobs/{job}", json={"label": "dubbed", "output_name": "Custom Name"})
        saved = client.post("/api/jobs/save-files", json={"ids": [job]}).json()["saved"]
        path = Path(saved[job])
        assert (
            path.name == job_file.FILE_NAME
            and path.parent.name == "dubbed"
            and path.parent.parent.name.endswith("_tmp")
        )
        before = client.get(f"/api/jobs/{job}").json()["spec"]

        client.post("/api/jobs/reorder", json={"ids": [job]})
        same = client.post("/api/jobs/import", json={"paths": [str(path.parent.parent)]}).json()
        assert same["added"] == [] and "already in the queue" in same["skipped"][0]["reason"]

        client.delete(f"/api/jobs/{job}")
        for given in (path, path.parent, path.parent.parent):  # the file, its job folder, the source's work folder
            result = client.post("/api/jobs/import", json={"paths": [str(given)]}).json()
            assert len(result["added"]) == 1 and result["skipped"] == []
            new = result["added"][0]
            spec = client.get(f"/api/jobs/{new}").json()["spec"]
            assert new != job and spec == {**before, "id": new}
            client.delete(f"/api/jobs/{new}")
        bad = client.post("/api/jobs/import", json={"paths": [str(tmp_path / "nowhere"), str(tmp_path)]}).json()
        assert bad["added"] == [] and len(bad["skipped"]) == 2


def test_pause_after_pass_1_is_set_for_two_pass_jobs_only(tmp_path):
    from videoforge.core.video.settings import EncoderSettings, RateControl

    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        one = client.post("/api/queue/pause-after-pass1", json={"ids": [job]}).json()
        assert one["set"] == []  # not a 2-pass encode
        two = EncoderSettings(rate_control=RateControl.TWO_PASS, bitrate_kbps=9000)
        client.patch(f"/api/jobs/{job}", json={"encoder": to_json(two)})
        assert client.post("/api/queue/pause-after-pass1", json={"ids": [job]}).json()["set"] == [job]
        assert client.get("/api/jobs").json()[0]["pause_after_pass1"] is True
        assert client.post("/api/queue/pause-after-pass1", json={"ids": [job], "on": False}).json()["set"] == [job]
        assert client.get("/api/jobs").json()[0]["pause_after_pass1"] is False


def test_pause_after_pass_1_is_refused_once_a_running_job_is_on_pass_2(tmp_path):
    """Set on pass 2, the flag would outlive the run and pause the next one instead: it is left out."""
    from videoforge.core.job import StepRun, StepStatus
    from videoforge.core.video.settings import EncoderSettings, RateControl

    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        two = EncoderSettings(rate_control=RateControl.TWO_PASS, bitrate_kbps=9000)
        client.patch(f"/api/jobs/{job}", json={"encoder": to_json(two)})
        e = client.app.state.queue.get(job)
        e.running = True  # as if running pass 2
        e.state.run = [
            StepRun("video.pass1", "Video pass 1/2", status=StepStatus.DONE),
            StepRun("video.pass2", "Video pass 2/2", status=StepStatus.RUNNING),
        ]
        assert client.get("/api/jobs").json()[0]["past_pass1"] is True
        assert client.post("/api/queue/pause-after-pass1", json={"ids": [job]}).json()["set"] == []
        e.state.run[0].status = StepStatus.RUNNING  # still on pass 1: allowed
        assert client.get("/api/jobs").json()[0]["past_pass1"] is False
        assert client.post("/api/queue/pause-after-pass1", json={"ids": [job]}).json()["set"] == [job]
        e.running = False


def test_output_directory_can_be_cleared_but_omission_keeps_it(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        before = wait_for(client, job, "ready", "warn")
        changed = client.patch(f"/api/jobs/{job}", json={"label": "keep-folder"}).json()
        assert changed["spec"]["output_dir"] == before["spec"]["output_dir"]
        cleared = client.patch(f"/api/jobs/{job}", json={"output_dir": None}).json()
        assert cleared["spec"]["output_dir"] is None
        assert cleared["status"] == "blocked"
        restored = client.patch(f"/api/jobs/{job}", json={"output_dir": str(tmp_path / "out")}).json()
        assert restored["status"] in {"ready", "warn"}


def test_batch_crop_continues_after_busy_and_preserves_other_video_settings(tmp_path):
    from dataclasses import replace

    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    with make_client(tmp_path) as client:
        ids = add(client, tmp_path)
        for job in ids:
            wait_for(client, job, "ready", "warn")
        client.post("/api/queue/enqueue", json={"ids": [ids[0]]})
        imported = client.app.state.queue.get(ids[2])
        imported.spec.inputs = replace(imported.spec.inputs, encode=tmp_path / "encode.mkv")
        before = client.get(f"/api/jobs/{ids[1]}").json()["spec"]["video"]
        result = client.post(
            "/api/jobs/apply-crop", json={"ids": ids + ["missing"], "crop": {"left": 2, "right": 2}}
        ).json()
        assert result["updated"] == [ids[1], ids[3]]
        assert ids[0] in result["skipped"]
        assert result["skipped"][ids[2]] == "Uses an existing encode, so there's nothing to crop"
        assert "missing" in result["failed"]
        after = client.get(f"/api/jobs/{ids[1]}").json()["spec"]["video"]
        assert after["crop"]["left"] == 2
        assert {k: v for k, v in after.items() if k != "crop"} == {k: v for k, v in before.items() if k != "crop"}


def test_batch_filters_keep_each_jobs_crop_and_skip_busy_and_custom(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    chain = [
        {"category": "crop", "name": "Crop"},
        {"category": "resize", "name": "Resize"},
        {"category": "noise", "name": "Test", "script": "clip = clip.std.Median()"},
    ]
    with make_client(tmp_path) as client:
        ids = add(client, tmp_path)
        for n, job in enumerate(ids):
            video = wait_for(client, job, "ready", "warn")["spec"]["video"]
            video["crop"]["top"] = 2 * n
            video["custom"] = "clip = src" if n == 3 else None
            client.patch(f"/api/jobs/{job}", json={"video": video})
        client.post("/api/queue/enqueue", json={"ids": [ids[0]]})
        result = client.post("/api/jobs/apply-filters", json={"ids": ids, "filters": chain}).json()
        assert result["updated"] == ids[1:3]
        assert ids[0] in result["skipped"] and "custom script" in result["skipped"][ids[3]]
        for n in (1, 2):
            video = client.get(f"/api/jobs/{ids[n]}").json()["spec"]["video"]
            assert [s["name"] for s in video["filters"]] == ["Crop", "Resize", "Test"]
            assert video["crop"]["top"] == 2 * n
        q = client.app.state.queue
        assert q.get(ids[1]).spec.video.filters[2] is not q.get(ids[2]).spec.video.filters[2]
        assert client.post("/api/jobs/apply-filters", json={"ids": ids}).status_code == 422


def test_running_log_snapshot_has_steps_lines_and_event_boundary(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path, run=FakeRun(block=True)) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [job]})
        wait_for(client, job, "running")
        q = client.app.state.queue
        entry = q.get(job)
        assert entry is not None
        deadline = time.monotonic() + 5
        while not entry.step_lines.get("video") and time.monotonic() < deadline:
            time.sleep(0.01)
        q._log(entry, "snapshot boundary", step="video")
        snapshot = client.get(f"/api/jobs/{job}/log-snapshot").json()
        assert 0 < snapshot["seq"] <= entry.event_seq
        assert "snapshot boundary" in snapshot["lines"]
        assert snapshot["steps"][0]["status"] == "running"
        assert "snapshot boundary" in snapshot["steps"][0]["lines"]
        q._log(entry, "after snapshot", step="video")
        assert entry.event_seq > snapshot["seq"]
        client.post("/api/queue/cancel")


def wait_for(client: TestClient, job_id: str, *statuses: str, timeout: float = 5) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.02)
    raise AssertionError(f"{job_id} stayed {job['status']}, wanted {statuses}")


def add(client: TestClient, root: Path, **extra) -> list[str]:
    body = {
        "sources": [str(root / "src")],
        "subtitles": [str(root / "src")],
        "rule_set": "manual",
        "original_language": "ja",
        "output_dir": str(root / "out"),
    } | extra
    r = client.post("/api/jobs", json=body)
    assert r.status_code == 200, r.text
    return r.json()["added"]


def test_add_inspect_and_edit(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        preview = client.post("/api/match", json={"sources": [str(tmp_path / "src")]}).json()
        assert [Path(j["source"]).name for j in preview["jobs"]] == ["Show.S01E01.mkv", "Show.S01E02.mkv"]
        label = preview["jobs"][0]["subtitle_info"][0]  # found next to the source
        assert label["language"] == "en" and label["format"] == "srt" and label["path"].endswith("Show.S01E01.en.srt")
        assert label["match"] == "name"

        ids = add(client, tmp_path)
        assert len(ids) == 2
        job = wait_for(client, ids[0], "ready", "warn")
        assert job["encoder"] == "x264 CRF 18"  # the manual rule set's default encode
        # The queue row's facts about the source: the fake probe's 1080p SDR, length not known.
        facts = {"resolution": job["plan"]["resolution"], "duration_ms": None, "hdr": [], "interlaced": False}
        assert job["source_facts"] == facts
        assert job["spec"]["encoder"]["preset"] == "slow"
        assert [a["action"] for a in job["plan"]["audio"]] == ["copy", "copy"]
        assert Path(job["plan"]["encode_path"]).parts[-3:] == ("Show.S01E01.mkv_tmp", "main", "video.264")
        assert [s["key"] for s in job["tracks"]["subs"]][:2] == ["id:10", "id:11"]
        flags = {"default": False, "forced": False, "hearing_impaired": False, "commentary": False, "original": False}
        assert job["tracks"]["subs"][0]["detected"] == flags
        assert job["tracks"]["audio"][0]["detected"] == flags | {"visual_impaired": False}  # audio description

        # Crop the video: the planned encode shrinks, the plan follows (no re-probe).
        video = job["spec"]["video"] | {"crop": {"left": 0, "top": 140, "right": 0, "bottom": 140}}
        edited = client.patch(f"/api/jobs/{ids[0]}", json={"video": video}).json()
        assert edited["crop"] == {"left": 0, "top": 140, "right": 0, "bottom": 140} and not edited["custom_script"]
        # A custom body ignores the crop fields, so the summary names the script instead.
        custom = client.patch(f"/api/jobs/{ids[0]}", json={"video": video | {"custom": "clip = src"}}).json()
        assert custom["crop"] is None and custom["custom_script"]
        edited = client.patch(f"/api/jobs/{ids[0]}", json={"video": video}).json()
        assert edited["crop"] == {"left": 0, "top": 140, "right": 0, "bottom": 140}

        # Track overrides: drop German.
        overrides = edited["spec"]["overrides"] | {"tracks": {"id:11": {"exclude": True}}}
        edited = client.patch(f"/api/jobs/{ids[0]}", json={"overrides": overrides}).json()
        assert "German" not in [s["title"] for s in edited["plan"]["subs"]]

        # A batch edit: one encoder setting for both episodes.
        enc = edited["spec"]["encoder"] | {"rate_control": "crf", "crf": 17}
        assert client.post("/api/jobs/apply", json={"ids": ids, "encoder": enc}).json()["updated"] == ids
        assert [j["encoder"] for j in client.get("/api/jobs").json()] == ["x264 CRF 17", "x264 CRF 17"]
        # One output folder for the batch (Queue's batch panel), and cleared again.
        batch_out = str(tmp_path / "batch-out")
        assert client.post("/api/jobs/apply", json={"ids": ids, "output_dir": batch_out}).json()["updated"] == ids
        assert [client.get(f"/api/jobs/{i}").json()["spec"]["output_dir"] for i in ids] == [batch_out] * 2
        client.post("/api/jobs/apply", json={"ids": ids, "output_dir": None})
        assert client.get(f"/api/jobs/{ids[1]}").json()["spec"]["output_dir"] is None
        client.post("/api/jobs/apply", json={"ids": ids, "output_dir": str(tmp_path / "out")})
        # One original language for the batch (an ISO 639-2 tag is normalized); each job keeps its track edits.
        guessed = client.get(f"/api/jobs/{ids[1]}").json()["plan"]["original_language"]
        assert guessed not in ("fr", "und")
        assert client.post("/api/jobs/apply", json={"ids": ids, "original_language": "fra"}).json()["updated"] == ids
        jobs = [client.get(f"/api/jobs/{i}").json() for i in ids]
        assert [j["spec"]["overrides"]["original_language"] for j in jobs] == ["fr", "fr"]
        assert [j["plan"]["original_language"] for j in jobs] == ["fr", "fr"]
        assert jobs[0]["spec"]["overrides"]["tracks"]["id:11"]["exclude"] is True
        # Cleared, each job reads it from its source again (and pins that).
        client.post("/api/jobs/apply", json={"ids": ids, "original_language": None})
        assert client.get(f"/api/jobs/{ids[1]}").json()["spec"]["overrides"]["original_language"] == guessed

        commands = client.get(f"/api/jobs/{ids[0]}/commands").json()
        steps = ["script", "index", "script.info", "chapters", "video", "mux"]  # audio is copied
        assert [c["id"] for c in commands] == steps
        assert "--crf 17" in commands[4]["command"] and " | " in commands[4]["command"]
        assert client.patch(f"/api/jobs/{ids[0]}", json={"encoder": {"rate_control": "nope"}}).status_code == 422
        assert edited["output_name"] == "Show.S01E01.mkv"
        labelled = client.patch(f"/api/jobs/{ids[0]}", json={"label": ' dubbed? "JA" '}).json()
        assert labelled["spec"]["label"] == "dubbed JA"  # what a file name can't hold is dropped
        assert labelled["output_name"] == "Show.S01E01.dubbed JA.mkv"
        mux = client.get(f"/api/jobs/{ids[0]}/commands").json()[-1]["command"]
        assert "Show.S01E01.dubbed JA.mkv.partial" in mux
        # Its own name in place of the source's; the label still goes after it, the container's extension too.
        named = client.patch(f"/api/jobs/{ids[0]}", json={"output_name": " My Show: Pilot.MKV "}).json()
        assert named["spec"]["output_name"] == "My Show Pilot"
        assert named["output_name"] == "My Show Pilot.dubbed JA.mkv"
        client.post("/api/jobs/apply", json={"ids": ids, "output_name": "Same"})  # per job: a batch leaves it
        assert client.get(f"/api/jobs/{ids[1]}").json()["spec"]["output_name"] == ""
        assert client.patch(f"/api/jobs/{ids[0]}", json={"output_name": ""}).json()["output_name"] == (
            "Show.S01E01.dubbed JA.mkv"
        )
        assert client.get("/api/jobs/nope").status_code == 404
        (manual,) = client.get("/api/rule-sets").json()
        assert manual["id"] == "manual" and manual["default"] and manual["defaults"]["encoder"]["crf"] == 18


def test_two_jobs_writing_one_file_block_and_an_existing_file_warns(tmp_path):
    """As StaxRip's assistant: a target file that's already there warns; two jobs with one output block."""
    make_files(tmp_path, "S01E01", "S01E02")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "Show.S01E01.mkv").write_bytes(b"old")
    with make_client(tmp_path) as client:
        one, two = add(client, tmp_path)
        job = wait_for(client, one, "warn")
        assert [(i["code"], i["tab"]) for i in job["issues"]] == [("outfile.exists", "output")]  # where it's fixed
        assert wait_for(client, two, "ready", "warn")["issues"] == []
        # the queue row counts them
        counts = {j["id"]: j["issue_counts"] for j in client.get("/api/jobs").json()}
        assert counts == {one: {"block": 0, "warn": 1}, two: {"block": 0, "warn": 0}}

        client.patch(f"/api/jobs/{two}", json={"output_name": "Show.S01E01"})
        for job_id, other in ((one, "Show.S01E02.mkv"), (two, "Show.S01E01.mkv")):
            job = client.get(f"/api/jobs/{job_id}").json()
            assert job["status"] == "blocked" and job["issues"][0]["code"] == "outfile.shared"
            assert other in job["issues"][0]["message"]
            assert job["issue_counts"]["block"] == 1
        assert client.post("/api/queue/enqueue", json={"ids": [one, two]}).json()["enqueued"] == []

        client.patch(f"/api/jobs/{two}", json={"label": "dubbed"})  # Show.S01E01.dubbed.mkv
        assert client.get(f"/api/jobs/{two}").json()["issues"] == []
        assert [i["code"] for i in client.get(f"/api/jobs/{one}").json()["issues"]] == ["outfile.exists"]

        client.patch(f"/api/jobs/{two}", json={"label": ""})
        client.post("/api/jobs/remove", json={"ids": [two]})
        assert [i["code"] for i in client.get(f"/api/jobs/{one}").json()["issues"]] == ["outfile.exists"]
        client.post("/api/queue/start", json={"ids": [one]})
        wait_for(client, one, "done")
        client.patch(f"/api/jobs/{one}", json={"label": ""})  # back to ready: its own output is no warning
        assert client.get(f"/api/jobs/{one}").json()["issues"] == []


class WritesOutput(FakeRun):
    """FakeRun that also writes its output file (3000 bytes)."""

    def __call__(self, spec, plan, *args, **kwargs):
        result = super().__call__(spec, plan, *args, **kwargs)
        result.output.parent.mkdir(parents=True, exist_ok=True)
        result.output.write_bytes(b"x" * 3000)
        return result


def test_a_done_job_shows_what_its_run_made_after_a_restart_and_a_move(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path, run=WritesOutput()) as client:
        [job] = add(client, tmp_path)
        assert wait_for(client, job, "ready", "warn")["made"] is None
        client.post("/api/queue/start", json={"ids": [job]})
        made = wait_for(client, job, "done")["made"]
        assert {k: v for k, v in made.items() if k != "seconds"} == {
            "output_bytes": 3000,
            "source_bytes": 1,
            "reused": 0,
            "kbps": None,  # the faked probe gives no duration
        }
        assert made["seconds"] >= 0
    (tmp_path / "out" / "Show.S01E01.mkv").unlink()  # as a move action leaves it: the summary was taken at the end
    with make_client(tmp_path) as client:
        assert wait_for(client, job, "done")["made"]["output_bytes"] == 3000


def test_low_disk_fails_the_run_before_any_step_and_the_queue_goes_on(tmp_path, monkeypatch):
    from videoforge.server import queue as queue_module

    make_files(tmp_path, "S01E01", "S01E02")
    run = FakeRun()
    monkeypatch.setattr(queue_module, "low_space", lambda folders, gb: "Only 1.0 GB free" if gb else "")
    with make_client(tmp_path, run=run) as client:
        client.app.state.queue.app = replace(client.app.state.queue.app, min_free_gb=20)
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/start", json={"ids": ids})
        for i in ids:
            job = wait_for(client, i, "failed")
            assert job["issues"][0]["message"] == "Only 1.0 GB free"
        assert run.runs == []
        assert "Only 1.0 GB free" in client.get(f"/api/jobs/{ids[0]}/log").json()["lines"]


def test_audio_sync_reaches_the_plan_and_the_mux(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        key = job["tracks"]["audio"][1]["key"]
        overrides = job["spec"]["overrides"] | {"tracks": {key: {"sync_ms": -250}}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert [a["sync_ms"] for a in job["plan"]["audio"]] == [0, -250]
        mux = client.get(f"/api/jobs/{job_id}/commands").json()[-1]["command"]
        assert f"--sync {key.removeprefix('id:')}:-250" in mux


def test_files_added_to_a_job(tmp_path):
    make_files(tmp_path)
    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / "Signs.ass").write_text("[Script Info]\n", encoding="utf-8")  # no language in the name
    (extra / "Show.fr.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nSalut\n", encoding="utf-8")
    (extra / "notes.txt").write_text("x", encoding="utf-8")
    chapters = tmp_path / "chapters.xml"
    chapters.write_text("<Chapters/>", encoding="utf-8")
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        en = job["spec"]["inputs"]["subtitles"]
        subs = en + [str(extra)]  # a folder adds its subtitle files

        job = client.patch(
            f"/api/jobs/{job_id}", json={"inputs": {"subtitles": subs, "chapters": str(chapters)}}
        ).json()
        assert job["status"] in ("ready", "warn")  # read at once, no re-probe
        added = [s for s in job["tracks"]["subs"] if s["external_path"]]
        assert [(Path(s["external_path"]).name, s["format"], s["language"]) for s in added] == [
            ("Show.S01E01.en.srt", "srt", "en"),
            ("Show.fr.srt", "srt", "fr"),
            ("Signs.ass", "ass", "und"),
        ]
        assert job["plan"]["chapters_path"] == str(chapters)
        assert [i["code"] for i in job["issues"]] == ["subs.language"]  # the manual rule set asks for a language

        key = next(s["key"] for s in added if s["language"] == "und")
        overrides = job["spec"]["overrides"] | {"tracks": {key: {"language": "en", "flags": {"forced": True}}}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert not job["issues"] and ("en", True) in [(s["language"], s["forced"]) for s in job["plan"]["subs"]]

        job = client.patch(f"/api/jobs/{job_id}", json={"inputs": {"subtitles": en, "chapters": None}}).json()
        assert len([s for s in job["tracks"]["subs"] if s["external_path"]]) == 1
        assert job["plan"]["chapters_path"].endswith("chapters_chapters.txt")  # back to AutoQPF's
        bad = client.patch(f"/api/jobs/{job_id}", json={"inputs": {"subtitles": [str(extra / "gone.srt")]}})
        assert bad.status_code == 422


def test_progress_guesses_the_jobs_time_left(tmp_path, monkeypatch):
    import videoforge.server.queue as queue_module

    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        queue = client.app.state.queue
        entry = queue.get(job_id)
        clock = [100.0]
        monkeypatch.setattr(queue_module, "_now", lambda: clock[0])
        progress = queue._progress(entry, None)
        step = Step("video", "Video (x264)")
        progress(StepProgress(0, 3, step, 1.0, 0.4, reused=True))  # done in an earlier run: no time spent
        progress(StepProgress(1, 3, step, 0.0, 0.4))
        assert entry.progress["left"] is None
        clock[0] = 130.0
        progress(StepProgress(1, 3, step, 0.0, 0.4, eta=50, rest=0.3))
        assert entry.progress["left"] is None  # the eta, but no pace yet for the rest
        clock[0] = 130.0
        progress(StepProgress(1, 3, step, 0.5, 0.6))  # 0.2 in 30 s: 0.4 left takes 60 s
        assert (entry.progress["elapsed"], entry.progress["left"]) == (30, 60)
        clock[0] = 160.0
        # a slower step with an eta: its eta, plus the 0.2 after it at the pace so far (0.3 in 60 s), not 0.3 by pace
        progress(StepProgress(1, 3, step, 0.75, 0.7, eta=90, rest=0.2))
        assert entry.progress["left"] == 90 + 40


def test_queue_runs_jobs_and_streams_events(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        with client.websocket_connect("ws://127.0.0.1:8765/api/events") as ws:
            assert ws.receive_json()["type"] == "hello"
            assert client.post("/api/queue/start", json={"ids": ids}).json()["running"] in (True, False)
            seen, events = set(), []
            end = time.monotonic() + 5
            while not {"progress", "log", "step"} <= seen and time.monotonic() < end:
                events.append(ws.receive_json())
                seen.add(events[-1]["type"])
            assert {"progress", "log", "step"} <= seen
            step_event = next(ev for ev in events if ev["type"] == "step")
            assert step_event["step"]["id"] == "video" and "tail" not in step_event["step"]
            assert (step_event["index"], step_event["total"], step_event["step"]["status"]) == (0, 1, "pending")
            tool_line = next(ev for ev in events if ev["type"] == "log" and ev["line"].startswith("[x264]"))
            assert tool_line["step"] == "video"
            p = next(ev for ev in events if ev["type"] == "progress")
            assert (p["step"], p["overall"], p["fps"], p["eta"], p["elapsed"]) == ("Video (x264)", 0.5, 24.0, 10, 0)
            assert p["left"] == 10  # too soon for a pace, but the encoder's eta and nothing after it
            # The worker's last queue event says the queue stopped (it once said running until a reload).
            while not ((ev := ws.receive_json())["type"] == "queue" and ev["queued"] == 0 and ev["current"] is None):
                pass
            assert ev["running"] is False
            # Then what it ran, for the page's toast and desktop notification.
            while (ev := ws.receive_json())["type"] != "queue.finished":
                pass
            assert ev["statuses"] == ["done", "done"] and ev["left"] == 0 and ev["seconds"] >= 0
        for i in ids:
            job = wait_for(client, i, "done")
            assert job["steps"]["video"]["fingerprint"] == "abc"
        log = client.get(f"/api/jobs/{ids[0]}/log").json()["lines"]
        assert "[x264] [ 50.0%] 1/2 frames" in log
        (step,) = client.get(f"/api/jobs/{ids[0]}/steps").json()
        assert (step["status"], step["command"], step["exit_code"]) == ("done", "x264 --crf 18", 0)
        assert step["lines"] == ["[x264] [ 50.0%] 1/2 frames"] and not step["partial"]  # not the header
        text_log = (tmp_path / "src" / "Show.S01E01.mkv_tmp" / "main" / "videoforge.log").read_text(encoding="utf-8")
        last = text_log.splitlines()[-1]
        assert last[:9].count(":") == 2 and last[9:] == f"Job complete: {tmp_path / 'out' / 'Show.S01E01.mkv'}"
        work = tmp_path / "src" / "Show.S01E01.mkv_tmp" / "main"
        record = json.loads((work / "Show.S01E01.mkv.videoforge.json").read_text(encoding="utf-8"))
        assert record["run"]["status"] == "done" and record["job"]["id"] == ids[0]
        assert [s["id"] for s in record["steps"]] == ["video"]
        assert f"Job record: {work / 'Show.S01E01.mkv.videoforge.json'}" in text_log
        stream = (tmp_path / "data" / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        kinds = [(e["job"], e["event"]) for e in map(json.loads, stream)]
        for i in ids:
            assert [k for j, k in kinds if j == i] == ["run.started", "step.started", "step.finished", "run.finished"]

        # Editing a finished job clears its outcome (but keeps its finished steps).
        job = client.get(f"/api/jobs/{ids[0]}").json()
        client.patch(f"/api/jobs/{ids[0]}", json={"qpf": False})
        job = client.get(f"/api/jobs/{ids[0]}").json()
        assert job["status"] in ("ready", "warn") and "video" in job["steps"]


def test_busy_jobs_cant_change_and_cancel_stops(tmp_path):
    make_files(tmp_path)
    run = FakeRun(block=True)
    with make_client(tmp_path, run=run) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [job_id]})
        wait_for(client, job_id, "running")
        assert client.patch(f"/api/jobs/{job_id}", json={"qpf": False}).status_code == 409
        assert client.delete(f"/api/jobs/{job_id}").status_code == 409
        client.post("/api/queue/cancel")
        wait_for(client, job_id, "cancelled")
        client.app.state.queue.wait(5)
        assert client.get("/api/queue").json()["running"] is False


def test_pause_resume_and_priority_reach_the_running_job(tmp_path):
    make_files(tmp_path)
    tokens = []

    class Run(FakeRun):
        def __call__(self, spec, plan, rule_set, app, *, cancel, **kw):
            tokens.append(cancel)
            return super().__call__(spec, plan, rule_set, app, cancel=cancel, **kw)

    with make_client(tmp_path, run=Run(block=True)) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [job_id]})
        wait_for(client, job_id, "running")
        end = time.monotonic() + 5
        while not tokens and time.monotonic() < end:  # it shows running just before the run begins
            time.sleep(0.01)
        (token,) = tokens
        assert client.post("/api/queue/pause").json()["paused"] is True and token.paused
        assert client.post("/api/queue/resume").json()["paused"] is False and not token.paused
        assert client.post("/api/queue/priority", json={"priority": "idle"}).json()["priority"] == "idle"
        assert token.priority == "idle"
        assert client.post("/api/queue/priority", json={"priority": "turbo"}).status_code == 422
        assert client.post("/api/queue/priority", json={"priority": None}).json()["priority"] is None
        client.post("/api/queue/pause")
        client.post("/api/queue/cancel")  # a paused job cancels
        wait_for(client, job_id, "cancelled")
        client.app.state.queue.wait(5)
        assert client.get("/api/queue").json()["paused"] is False  # nothing runs: nothing is paused
        assert client.post("/api/queue/pause").json()["paused"] is False


def test_notifications(tmp_path):
    """Destinations are saved with the events they want; a run tells the ones that want its job's end and
    the queue's; a failed send is retried; the Test button reports Apprise's reason."""
    make_files(tmp_path, "S01E01", "S01E02")
    sent: list[tuple[str, str, str]] = []
    failing = {"json://down"}

    def send(url, message):
        sent.append((url, message.event.value, message.title))
        return "Connection refused" if url in failing else None

    with make_client(tmp_path, send=send) as client:
        assert client.get("/api/config").json()["notifications"] == []
        assert {e["id"] for e in client.get("/api/config").json()["notification_events"]} >= {"job_done"}
        destinations = [
            {"name": "Phone", "url": "ntfy://videoforge", "events": ["queue_finished"]},
            {"url": "discord://1/abc"},  # no name, no events: its scheme, and the default events
            {"name": "Off", "url": "json://localhost", "enabled": False},
            {"name": "Down", "url": "json://down", "events": ["job_done"]},
        ]
        saved = client.put("/api/config", json={"notifications": destinations}).json()["notifications"]
        assert [d["name"] for d in saved] == ["Phone", "discord", "Off", "Down"]
        assert saved[1]["events"] == ["job_done", "job_failed", "queue_finished", "node_offline"]
        bad = client.put("/api/config", json={"notifications": [{"url": "nope"}]})
        assert bad.status_code == 422 and "recognize" in bad.json()["detail"]
        assert (
            client.put("/api/config", json={"notifications": [{"url": "json://x", "events": ["x"]}]}).status_code == 422
        )

        client.app.state.notifier.retry_wait = 0
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/start", json={"ids": ids})
        for i in ids:
            wait_for(client, i, "done")
        client.app.state.queue.wait(5)
        client.app.state.notifier.wait()
        assert sorted(sent) == sorted(
            [
                ("discord://1/abc", "job_done", "Done: Show.S01E01.mkv"),
                ("discord://1/abc", "job_done", "Done: Show.S01E02.mkv"),
            ]
            + [("json://down", "job_done", f"Done: Show.S01E0{n}.mkv") for n in (1, 2) for _ in range(3)]
            + [(u, "queue_finished", "Queue finished") for u in ("ntfy://videoforge", "discord://1/abc")]
        )

        sent.clear()
        assert client.post("/api/config/notifications/test", json={"url": "ntfy://videoforge"}).json() == {"ok": True}
        down = client.post("/api/config/notifications/test", json={"url": "json://down"})
        assert down.status_code == 400 and down.json()["detail"] == "Connection refused"
        assert [s[0] for s in sent] == ["ntfy://videoforge", "json://down"]  # no retry for a test
    with make_client(tmp_path) as client:  # kept across a restart
        assert [d["name"] for d in client.get("/api/config").json()["notifications"]] == [
            "Phone",
            "discord",
            "Off",
            "Down",
        ]


class WritingRun(FakeRun):
    """FakeRun that also writes the output file (for actions that move it)."""

    def __call__(self, spec, plan, rule_set, app, **kw):
        result = super().__call__(spec, plan, rule_set, app, **kw)
        if result.output is not None:
            result.output.parent.mkdir(parents=True, exist_ok=True)
            result.output.write_bytes(b"mkv")
        return result


def test_actions_and_plugins(tmp_path):
    """Actions are saved and run after each job (a move shows in the job's log and events.jsonl); a plugin
    in the data folder hears the run; switching one off is saved and asks for a restart."""
    make_files(tmp_path)
    plugin = tmp_path / "data" / "plugins" / "spy"
    plugin.mkdir(parents=True)
    (plugin / "videoforge-plugin.toml").write_text('id = "spy"\nmodule = "vf_spy_plugin"\n', encoding="utf-8")
    (plugin / "vf_spy_plugin.py").write_text(
        "from videoforge.plugins import Plugin\n"
        "seen = []\n"
        "def done(event, ctx):\n"
        "    seen.append((event.status.value, event.output.name))\n"
        "    ctx.job_log(event.spec.id, 'spy saw it')\n"
        "plugin = Plugin(name='Spy', version='0.1', on_job_finished=done)\n",
        encoding="utf-8",
    )
    with make_client(tmp_path, run=WritingRun()) as client:
        state = client.get("/api/config").json()
        assert state["actions"] == [] and state["allow_commands"] is False
        assert {k["id"] for k in state["action_kinds"]} == {"command", "move", "copy", "webhook", "shutdown", "sleep"}
        assert [p["id"] for p in state["plugins"]["loaded"]] == ["spy"]
        assert state["plugins"]["folder"] == str(tmp_path / "data" / "plugins")

        bad = client.put("/api/config", json={"actions": [{"kind": "command", "target": "x {nope}"}]})
        assert bad.status_code == 422 and "Unknown token {nope}" in bad.json()["detail"]
        library = tmp_path / "library"
        saved = client.put(
            "/api/config", json={"actions": [{"name": "To library", "kind": "move", "target": str(library)}]}
        ).json()["actions"]
        assert saved == [
            {
                "name": "To library",
                "kind": "move",
                "target": str(library),
                "enabled": True,
                "events": ["job_done"],
                "overwrite": False,
            }
        ]

        [job] = add(client, tmp_path)
        wait_for(client, job, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [job]})
        wait_for(client, job, "done")
        client.app.state.queue.wait(5)
        client.app.state.actions.wait()
        client.app.state.plugins.wait()
        assert (library / "Show.S01E01.mkv").read_bytes() == b"mkv"
        assert not (tmp_path / "out" / "Show.S01E01.mkv").exists()
        lines = client.get(f"/api/jobs/{job}/log").json()["lines"]
        assert f"Action 'To library': moved to {library / 'Show.S01E01.mkv'}" in lines
        assert "spy saw it" in lines
        assert sys.modules["vf_spy_plugin"].seen == [("done", "Show.S01E01.mkv")]
        events = [json.loads(x) for x in (tmp_path / "data" / "logs" / "events.jsonl").read_text("utf-8").splitlines()]
        moved = next(e for e in events if e["event"] == "action.finished")
        assert moved["action"] == "To library" and moved["type"] == "move" and moved["error"] is None

        off = client.put("/api/config", json={"disabled_plugins": ["spy"]}).json()
        assert off["plugins"]["loaded"][0]["enabled"] is False and len(off["restart"]) == 1
        assert client.put("/api/config", json={"disabled_plugins": []}).json()["restart"] == []
        client.put("/api/config", json={"disabled_plugins": ["spy"]})
    with make_client(tmp_path) as client:  # kept across a restart; the plugin is found but not loaded
        state = client.get("/api/config").json()
        assert [a["name"] for a in state["actions"]] == ["To library"]
        assert state["plugins"]["loaded"] == [] and [p["id"] for p in state["plugins"]["disabled"]] == ["spy"]
        assert state["restart"] == []


class EncodingRun(WritingRun):
    """WritingRun that leaves an encode in the work folder, as a real run does."""

    def __call__(self, spec, plan, rule_set, app, **kw):
        spec.job_dir.mkdir(parents=True, exist_ok=True)
        (spec.job_dir / "video.264").write_bytes(b"264")
        return super().__call__(spec, plan, rule_set, app, **kw)


class KeepSpyRun(EncodingRun):
    """EncodingRun that notes what each run was told to keep and which step records it started with."""

    def __init__(self):
        super().__init__()
        self.seen: list[tuple[list[str], set[str]]] = []

    def __call__(self, spec, plan, rule_set, app, **kw):
        self.seen.append((list(kw["state"].keep), set(kw["state"].steps)))
        return super().__call__(spec, plan, rule_set, app, **kw)


def test_reuse_question(tmp_path):
    """/reuse lists what a start's jobs could reuse (a file another run finished counts, with other settings
    too); /start's `reuse` keeps the chosen sections and drops the records of the others."""
    make_files(tmp_path, "S01E01", "S01E02")
    run = KeepSpyRun()
    with make_client(tmp_path, run=run) as client:
        one, two = add(client, tmp_path)
        for job in (one, two):
            wait_for(client, job, "ready", "warn")
        q = client.app.state.queue
        assert client.post("/api/queue/reuse", json={"ids": [one]}).json() == {"jobs": []}

        video = q.get(one).spec.video_output
        video.parent.mkdir(parents=True)
        video.write_bytes(b"264")
        note_finished(video.parent, "video", "made with other settings", [video], 12.0)
        assert client.post("/api/queue/reuse", json={}).json() == {"jobs": []}  # Start queue: nothing queued
        client.post("/api/queue/enqueue", json={"ids": [one]})
        jobs = client.post("/api/queue/reuse", json={}).json()["jobs"]  # Start queue: the queued jobs
        assert [(j["id"], j["name"]) for j in jobs] == [(one, "Show.S01E01.mkv")]
        (offer,) = jobs[0]["offers"]
        assert (offer["id"], offer["file"], offer["size"], offer["seconds"]) == ("video", str(video), 3, 12.0)
        assert offer["current"] is False and offer["label"] == "Video (x264)"

        client.post("/api/queue/start", json={"ids": [one], "reuse": {one: ["video"]}})
        q.wait(5)
        assert run.seen[-1][0] == ["video"]

        q.get(one).state.steps["video"] = StepRecord("video", "old", [video])
        q.get(one).state.steps["video"].capture_outputs()
        client.post("/api/queue/start", json={"ids": [one], "reuse": {one: []}})  # made again
        q.wait(5)
        assert run.seen[-1] == ([], set())
        assert client.post("/api/queue/reuse", json={"ids": [two]}).json() == {"jobs": []}


def test_reuse_answered_on_queue(tmp_path):
    """A running queue takes a job as soon as it's queued, so /enqueue takes the reuse answer too. Start queue
    doesn't ask about it again; unqueued, it's asked again."""
    make_files(tmp_path, "S01E01")
    with make_client(tmp_path, run=KeepSpyRun()) as client:
        (one,) = add(client, tmp_path)
        wait_for(client, one, "ready", "warn")
        q = client.app.state.queue
        video = q.get(one).spec.video_output
        video.parent.mkdir(parents=True)
        video.write_bytes(b"264")
        note_finished(video.parent, "video", "made with other settings", [video], 12.0)
        assert [j["id"] for j in client.post("/api/queue/reuse", json={"ids": [one]}).json()["jobs"]] == [one]

        assert client.post("/api/queue/enqueue", json={"ids": [one], "reuse": {one: ["video"]}}).json()["enqueued"]
        assert q.get(one).state.keep == ["video"]
        assert client.post("/api/queue/reuse", json={}).json() == {"jobs": []}  # answered on Queue

        client.post("/api/queue/dequeue", json={"ids": [one]})
        assert q.get(one).state.keep == []
        client.post("/api/queue/enqueue", json={"ids": [one]})
        assert [j["id"] for j in client.post("/api/queue/reuse", json={}).json()["jobs"]] == [one]


def test_work_folders(tmp_path):
    """Off by default: a done job keeps its work folder. On: it's deleted after its record and log are copied
    to <data dir>/records, and the record path actions get is the copy. Removing jobs can delete theirs."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    records = tmp_path / "data" / "records"
    finished = []
    with make_client(tmp_path, run=EncodingRun()) as client:
        client.app.state.queue.bus.subscribe(finished.append, JobFinished, name="spy")
        cfg = client.get("/api/config").json()
        assert (cfg["delete_work_dir"], cfg["delete_work_dir_default"]) == (False, False)
        assert cfg["records_dir"] == str(records)
        one, two, three = add(client, tmp_path)
        work = {i: tmp_path / "src" / f"Show.S01E0{n}.mkv_tmp" for n, i in enumerate((one, two, three), 1)}
        for job in (one, two, three):
            wait_for(client, job, "ready", "warn")

        client.post("/api/queue/start", json={"ids": [one]})
        wait_for(client, one, "done")
        client.app.state.queue.wait(5)
        assert (work[one] / "main" / "video.264").is_file() and not records.exists()

        assert client.put("/api/config", json={"delete_work_dir": "yes"}).status_code == 422
        assert client.put("/api/config", json={"delete_work_dir": True}).json()["delete_work_dir"] is True
        client.post("/api/queue/start", json={"ids": [two]})
        wait_for(client, two, "done")
        client.app.state.queue.wait(5)
        assert not work[two].exists()
        record = records / "Show.S01E02.mkv.videoforge.json"
        assert json.loads(record.read_text("utf-8"))["output"]["path"].endswith("Show.S01E02.mkv")
        assert "Job complete:" in (records / "Show.S01E02.mkv.videoforge.log").read_text("utf-8")
        assert finished[-1].record == record
        assert any(
            line.startswith("Work folder deleted: ") for line in client.get(f"/api/jobs/{two}/log").json()["lines"]
        )
        client.app.state.queue.job_log(two, "an action's line")  # doesn't make the folder again
        assert not work[two].exists()

        r = client.post("/api/jobs/remove", json={"ids": [one, three], "work_dirs": True}).json()
        assert r == {"removed": [one, three], "deleted": [str(work[one])], "kept": {}}  # three never had one
        assert not work[one].exists()
        assert (records / "Show.S01E01.mkv.videoforge.json").is_file()
        assert "Job complete:" in (records / "Show.S01E01.mkv.videoforge.log").read_text("utf-8")
        assert client.post("/api/jobs/remove", json={"ids": [two]}).json()["deleted"] == []
    with make_client(tmp_path) as client:  # kept across a restart
        assert client.get("/api/config").json()["delete_work_dir"] is True


def test_priority_settings(tmp_path):
    """StaxRip's defaults, changed on the Settings page and kept across a restart; the next run's tokens get them."""
    with make_client(tmp_path) as client:
        cfg = client.get("/api/config").json()
        assert (cfg["encoder_priority"], cfg["encoder_priority_default"]) == ("below_normal", "below_normal")
        assert (cfg["tool_priority"], cfg["tool_priority_default"]) == ("normal", "normal")
        assert "idle" in cfg["priorities"]
        assert client.put("/api/config", json={"tool_priority": "turbo"}).status_code == 422
        cfg = client.put("/api/config", json={"encoder_priority": "idle", "tool_priority": "high"}).json()
        assert (cfg["encoder_priority"], cfg["tool_priority"]) == ("idle", "high")
        queue = client.app.state.queue
        with queue._lock:
            token = queue._token()
        assert token._priorities == (Priority.HIGH, Priority.IDLE)
    with make_client(tmp_path) as client:
        assert client.get("/api/config").json()["encoder_priority"] == "idle"
        cfg = client.put("/api/config", json={"encoder_priority": None}).json()
        assert cfg["encoder_priority"] == "below_normal"


def test_keep_records_keeps_the_newest(tmp_path):
    dest = tmp_path / "records"
    for n in range(3):
        source = tmp_path / f"s{n}.mkv"
        work_dir(source).mkdir()
        (work_dir(source) / "videoforge.log").write_text("log", encoding="utf-8")
        (work_dir(source) / f"s{n}.mkv.videoforge.json").write_text("{}", encoding="utf-8")
        copied = keep_records(source, dest, keep=2)
        for path in copied.values():
            os.utime(path, (n + 1, n + 1))  # the earlier copies are older
    assert copied == {
        work_dir(source) / "s2.mkv.videoforge.json": dest / "s2.mkv.videoforge.json",
        work_dir(source) / "videoforge.log": dest / "s2.mkv.videoforge.log",
    }
    assert sorted(p.name for p in dest.iterdir()) == [
        "s1.mkv.videoforge.json",
        "s1.mkv.videoforge.log",
        "s2.mkv.videoforge.json",
        "s2.mkv.videoforge.log",
    ]


def test_keep_records_takes_every_jobs_folder(tmp_path):
    """Each job's records by their own names, and its log by its label (main's as the source's)."""
    source, dest = tmp_path / "s.mkv", tmp_path / "records"
    for label, output in (("main", "s.mkv"), ("dubbed", "s.dubbed.mkv")):
        (work_dir(source) / label).mkdir(parents=True)
        (work_dir(source) / label / "videoforge.log").write_text(label, encoding="utf-8")
        (work_dir(source) / label / f"{output}.videoforge.json").write_text("{}", encoding="utf-8")
    copied = keep_records(source, dest)
    assert sorted(p.name for p in copied.values()) == [
        "s.dubbed.mkv.videoforge.json",
        "s.mkv.dubbed.videoforge.log",
        "s.mkv.videoforge.json",
        "s.mkv.videoforge.log",
    ]
    assert (dest / "s.mkv.dubbed.videoforge.log").read_text(encoding="utf-8") == "dubbed"


def test_restart_requeues_an_interrupted_job(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        q = client.app.state.queue
        e = q.get(job_id)
        e.running = True  # as if the server died mid-run
        q._save(e)
    with make_client(tmp_path) as client:
        job = wait_for(client, job_id, "queued")
        assert "Interrupted" in job["issue"]
        client.post("/api/queue/start")
        wait_for(client, job_id, "done")
    with make_client(tmp_path) as client:  # after a restart the steps come from the saved state
        (step,) = client.get(f"/api/jobs/{job_id}/steps").json()
        assert step["status"] == "done" and step["lines"] == ["[x264] [ 50.0%] 1/2 frames"]


def test_shutdown_cancels_a_job_that_starts_as_it_begins(tmp_path):
    """A job claimed just before shutdown receives its cancellation even if its thread starts late."""
    make_files(tmp_path)
    with make_client(tmp_path, run=FakeRun(block=True)) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        q = client.app.state.queue
        taken, go_on = threading.Event(), threading.Event()
        execute = q._execute

        def held_execute(run):
            taken.set()
            go_on.wait(5)
            execute(run)

        q._execute = held_execute
        client.post("/api/queue/start", json={"ids": [job_id]})
        assert taken.wait(5)
        stopper = threading.Thread(target=q.shutdown, kwargs={"timeout": 5})
        t0 = time.monotonic()
        stopper.start()
        time.sleep(0.2)  # shutdown sees the token even before the worker starts
        go_on.set()
        stopper.join()
        assert time.monotonic() - t0 < 2
        assert q.get(job_id).state.status is JobStatus.CANCELLED


def test_a_job_that_wont_stop_is_requeued_after_shutdown(tmp_path):
    """shutdown() stops waiting; the store closes; the job's later saves are dropped, so the store still says
    running and the next start queues it again, as after a crash."""
    make_files(tmp_path)
    release = threading.Event()

    class Stubborn(FakeRun):
        def __call__(
            self, spec, plan, rule_set, app, *, state, log, cancel, progress, on_record, on_step, step_log, **kwargs
        ):
            run = Step("video", "Video (x264)", argvs=(("x264",),)).to_run()
            state.run = [run]
            run.status = StepStatus.RUNNING
            on_step(run)
            release.wait(5)  # ignores the cancel
            run.status = StepStatus.CANCELLED
            on_step(run)  # saves into the closed store
            return JobResult(plan, JobStatus.CANCELLED, error="Cancelled")

    errors = []
    old_hook, threading.excepthook = threading.excepthook, lambda a: errors.append(a.exc_value)
    try:
        with make_client(tmp_path, run=Stubborn()) as client:
            (job_id,) = add(client, tmp_path)
            wait_for(client, job_id, "ready", "warn")
            q = client.app.state.queue
            client.post("/api/queue/start", json={"ids": [job_id]})
            wait_for(client, job_id, "running")
            q.shutdown(timeout=0.3)
            client.app.state.store.close()
            release.set()
            q.wait(5)
    finally:
        threading.excepthook = old_hook
    assert errors == []
    with make_client(tmp_path) as client:
        job = wait_for(client, job_id, "queued")
        assert "Interrupted" in job["issue"]


def test_missing_encoder_tools_block_until_set(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:  # APP's qaac64 doesn't exist
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        missing = {e["id"]: e["missing"] for e in client.get("/api/config/encoders").json()}
        assert missing["aac"] and missing["flac"] == missing["ddp"] == []  # qaac is missing
        job = client.get(f"/api/jobs/{job_id}").json()
        key = f"id:{job['plan']['audio'][0]['source']['id']}"
        overrides = job["spec"]["overrides"] | {"tracks": {key: {"action": "aac"}}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert job["status"] == "blocked"
        assert any(i["code"] == "tools.missing" and "AAC (qaac) needs" in i["message"] for i in job["issues"])

        client.put("/api/config", json={"tools": {"qaac": sys.executable, "ffmpeg": sys.executable}})
        assert {e["id"]: e["missing"] for e in client.get("/api/config/encoders").json()}["aac"] == []
        job = client.get(f"/api/jobs/{job_id}").json()  # replanned when the tools changed
        assert not any(i["code"] == "tools.missing" for i in job["issues"]) and job["status"] != "blocked"


def test_settings_page_config(tmp_path):
    folder = tmp_path / "media"
    folder.mkdir()
    with make_client(tmp_path) as client:
        cfg = client.get("/api/config").json()
        tools = {t["name"]: t for t in cfg["tools"]}
        assert tools["x264"]["path"] == "x264" and tools["x264"]["custom"] is None
        assert cfg["rule_set"] == "manual" and not cfg["roots_custom"] and cfg["restart"] == []
        assert cfg["data_dir"] == str(tmp_path / "data")  # shown under Settings › Files & folders

        changed = client.put("/api/config", json={"tools": {"x264": sys.executable}, "roots": [str(folder)]}).json()
        assert {t["name"]: t for t in changed["tools"]}["x264"]["path"] == sys.executable
        assert client.app.state.queue.app.tools.x264 == sys.executable  # new runs use it
        assert client.get("/api/fs/roots").json() == [str(folder)] and changed["roots_custom"]
        assert client.get("/api/fs/list", params={"path": str(tmp_path)}).status_code == 403

        checked = client.post("/api/config/tools/check", json={"name": "x264", "path": sys.executable}).json()
        assert checked["found"] == sys.executable and checked["status"] in ("ok", "unknown")
        assert len(client.get("/api/config/tools").json()) == len(cfg["tools"])

        assert client.put("/api/config", json={"tools": {"nope": "x"}}).status_code == 422
        assert client.put("/api/config", json={"roots": [str(tmp_path / "missing")]}).status_code == 422
        assert client.put("/api/config", json={"rule_set": "not-installed"}).status_code == 422
        changed = client.put("/api/config", json={"tools": {"vs_plugins": str(folder)}}).json()
        assert not changed["restart"]  # the preview worker restarts with the new folder

        assert (cfg["parallel_audio"], cfg["parallel_audio_default"]) == (2, 2)
        assert client.put("/api/config", json={"parallel_audio": 0}).json()["parallel_audio"] == 0
        assert client.app.state.queue.app.parallel_audio == 0  # new runs use it
        for bad in (-1, 9, 1.5, "2", True):
            assert client.put("/api/config", json={"parallel_audio": bad}).status_code == 422

    with make_client(tmp_path) as client:  # kept across a restart
        cfg = client.get("/api/config").json()
        assert {t["name"]: t for t in cfg["tools"]}["x264"]["custom"] == sys.executable
        assert cfg["roots"] == [str(folder)] and cfg["parallel_audio"] == 0
        assert client.app.state.queue.app.parallel_audio == 0
        reset = client.put(
            "/api/config", json={"tools": {"x264": None}, "roots": None, "rule_set": None, "parallel_audio": None}
        ).json()
        assert {t["name"]: t for t in reset["tools"]}["x264"]["path"] == "x264" and not reset["roots_custom"]
        assert reset["parallel_audio"] == 2


def test_presets(tmp_path):
    with make_client(tmp_path) as client:
        listed = client.get("/api/presets").json()
        starters = listed.pop("encoder_starters")
        assert [s["name"] for s in starters] == [
            "x265-sdr",
            "x265-hdr10",
            "x265-dv",
            "svtav1-10bit",
            "svtav1hdr-vq",
            "svtav1hdr-grain",
        ]
        assert starters[2]["data"]["options"] == {"level-idc": "5.1"} and starters[2]["data"]["dolby_vision"]
        assert listed == {
            "video": [],
            "encoder": [],
            "audio": [],
            "template": [],
            "template_defaults": {},
            "subs_default": None,
            "plugin_stale": [],
        }
        saved = client.put(
            "/api/presets/encoder/Fast x265", json={"encoder": "x265", "crf": 20, "preset": "fast"}
        ).json()
        (enc,) = saved["encoder"]
        assert enc["name"] == "Fast x265" and enc["data"]["crf"] == 20 and enc["data"]["depth"] == 8  # filled in
        video = {
            "source_filter": "lsmash",
            "crop": {"left": 2, "top": 0, "right": 0, "bottom": 0},
            "resize": {"width": 1280, "height": 720},
            "filters": "clip = clip",
        }
        (vid,) = client.put("/api/presets/video/720p", json=video).json()["video"]
        assert "crop" not in vid["data"] and vid["data"]["resize"]["kernel"] == "Spline36"
        assert [f["category"] for f in vid["data"]["filters"]] == ["crop", "resize", "custom"]  # the old text, upgraded

        assert client.put("/api/presets/unknown/x", json={}).status_code == 404
        assert client.put("/api/presets/encoder/%20", json={}).status_code == 422
        assert client.put("/api/presets/encoder/bad", json={"rate_control": "nope"}).status_code == 422

    with make_client(tmp_path) as client:  # kept across a restart
        assert [p["name"] for p in client.get("/api/presets").json()["encoder"]] == ["Fast x265"]
        assert client.delete("/api/presets/encoder/Fast x265").json()["encoder"] == []


def test_grouped_encoder_presets(tmp_path):
    """Folders and display names are separate from settings and stable storage identities."""
    settings = {"encoder": "x264", "tune": "grain", "extra": "--deblock -1:-1", "options": {"aq-strength": "0.8"}}
    with make_client(tmp_path) as client:
        legacy = client.put("/api/presets/encoder/Old grain", json=settings).json()["encoder"][0]
        assert "group" not in legacy and "label" not in legacy
        first = {"label": "Film", "group": ["1080p", "SDR"], "data": settings}
        listed = client.post("/api/presets/encoder", json=first).json()["encoder"]
        film = next(p for p in listed if p.get("label") == "Film")
        assert film["group"] == ["1080p", "SDR"] and film["name"] != "Film"
        assert film["data"] == legacy["data"]  # metadata never enters encoder settings

        # The same leaf name can occur in other folders and under other encoders.
        assert client.post("/api/presets/encoder", json=first | {"group": ["2160p", "HDR10"]}).status_code == 200
        assert (
            client.post("/api/presets/encoder", json=first | {"data": settings | {"encoder": "x265"}}).status_code
            == 200
        )
        assert client.post("/api/presets/encoder", json=first).status_code == 409

        # Moving/renaming keeps its identity; a collision does not overwrite either entry.
        moved = first | {"name": film["name"], "label": " Grain ", "group": [" 1080p ", " SDR "]}
        listed = client.post("/api/presets/encoder", json=moved).json()["encoder"]
        grain = next(p for p in listed if p["name"] == film["name"])
        assert grain["label"] == "Grain" and grain["group"] == first["group"] and grain["data"] == film["data"]
        assert (
            client.post("/api/presets/encoder", json=moved | {"label": "Film", "group": ["2160p", "HDR10"]}).status_code
            == 409
        )

        # Old clients can update settings without discarding the new organization.
        listed = client.put(f"/api/presets/encoder/{grain['name']}", json=settings | {"crf": 21}).json()["encoder"]
        grain = next(p for p in listed if p["name"] == grain["name"])
        assert grain["label"] == "Grain" and grain["group"] == first["group"] and grain["data"]["crf"] == 21
        # Existing flat presets can be moved into folders without replacing their identity.
        listed = client.post(
            "/api/presets/encoder",
            json={"name": "Old grain", "label": "Animation", "group": ["1080p", "SDR"], "data": settings},
        ).json()["encoder"]
        assert next(p for p in listed if p["name"] == "Old grain")["label"] == "Animation"

    with make_client(tmp_path) as client:
        saved = client.get("/api/presets").json()["encoder"]
        assert len(saved) == 4
        assert next(p for p in saved if p["name"] == grain["name"]) == grain
        renamed = client.post(f"/api/presets/encoder/{grain['name']}/rename", json={"to": "Renamed"})
        assert renamed.status_code == 200
        entry = next(p for p in renamed.json()["encoder"] if p["name"] == "Renamed")
        assert entry["label"] == "Renamed" and entry["group"] == first["group"]
        assert len(client.delete("/api/presets/encoder/Renamed").json()["encoder"]) == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"label": " "},
        {"label": "x" * 81},
        {"group": [""]},
        {"group": [" "]},
        {"group": ["x" * 81]},
        {"group": ["1080p/SDR"]},
        {"group": ["nested"] * 9},
        {"group": "1080p"},
        {"data": {"encoder": "unknown"}},
        {"data": {"rate_control": "unknown"}},
    ],
)
def test_grouped_encoder_preset_validation(tmp_path, changes):
    with make_client(tmp_path) as client:
        body = {"label": "Film", "group": [], "data": {"encoder": "x264"}}
        assert client.post("/api/presets/encoder", json=body | changes).status_code == 422
        assert client.get("/api/presets").json()["encoder"] == []
        assert client.post("/api/presets/encoder", json=body | {"name": "missing"}).status_code == 404


def test_encoder_preset_settings_are_snapshots(tmp_path):
    """New jobs and saved templates retain settings when a preset is edited or deleted."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        body = {
            "label": "Grain",
            "group": ["1080p", "SDR"],
            "data": {"encoder": "x264", "crf": 17, "tune": "grain", "options": {"aq-strength": "0.8"}},
        }
        (preset,) = client.post("/api/presets/encoder", json=body).json()["encoder"]
        template = {
            "video": {"resize": {"width": 1280, "height": 720}},
            "encoder": preset["data"],
            "mux": {"container": "mkv", "extra": "--disable-track-statistics-tags"},
            "qpf": False,
        }
        (saved,) = client.put("/api/presets/template/Group", json=template).json()["template"]
        (job_id,) = add(client, tmp_path, template=saved["data"])
        before = wait_for(client, job_id, "ready", "warn")["spec"]
        assert before["encoder"] == preset["data"]
        assert before["video"]["resize"]["width"] == 1280 and not before["qpf"]

        client.post("/api/presets/encoder", json=body | {"name": preset["name"], "data": {"crf": 25}})
        client.delete(f"/api/presets/encoder/{preset['name']}")
        assert client.get(f"/api/jobs/{job_id}").json()["spec"]["encoder"] == before["encoder"]
        assert client.get("/api/presets").json()["template"][0] == saved

        # Applying a different encoder configuration changes no other part of the job.
        settings = before["encoder"] | {"crf": 20, "tune": "animation", "extra": "--deblock 1:1"}
        assert client.patch(f"/api/jobs/{job_id}", json={"encoder": settings}).status_code == 200
        after = client.get(f"/api/jobs/{job_id}").json()["spec"]
        assert after == before | {"encoder": settings}


def test_a_template_in_a_folder_is_saved_renamed_starred_and_deleted(tmp_path):
    """A template's folder is part of its name ("a / b / Film"): the / goes through the routes encoded."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        name, moved = "Group / 1080p / Film", "Group / Archive / Film"
        url = f"/api/presets/template/{quote(name, safe='')}"
        assert client.put(url, json={"qpf": False}).status_code == 200
        assert client.put("/api/presets/template-default/manual", json={"name": name}).json()["template_defaults"] == {
            "manual": name
        }
        presets = client.post(f"{url}/rename", json={"to": moved}).json()
        assert [t["name"] for t in presets["template"]] == [moved] and presets["template_defaults"] == {"manual": moved}
        assert client.delete(f"/api/presets/template/{quote(moved, safe='')}").json()["template"] == []


def test_keep_ar_resize_is_fitted_on_the_server(tmp_path):
    """A keep-AR resize's height follows each crop change (and the probe), whatever height was sent."""
    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        video = wait_for(client, job_id, "ready", "warn")["spec"]["video"]
        resize = {"width": 1280, "height": 720, "kernel": "Spline36", "keep_ar": True, "mod": 2}
        bars = {"left": 0, "top": 140, "right": 0, "bottom": 140}
        client.patch(f"/api/jobs/{job_id}", json={"video": video | {"crop": bars, "resize": resize}})
        job = client.get(f"/api/jobs/{job_id}").json()
        assert job["spec"]["video"]["resize"]["height"] == 534
        client.patch(
            f"/api/jobs/{job_id}",
            json={"video": job["spec"]["video"] | {"crop": {"left": 0, "top": 0, "right": 0, "bottom": 0}}},
        )
        video = client.get(f"/api/jobs/{job_id}").json()["spec"]["video"]
        assert video["resize"]["height"] == 720
        # its src_height argument is the picture's height; a bad argument is refused and changes nothing
        part = video | {"resize": video["resize"] | {"args": "src_top=140, src_height=800"}}
        client.patch(f"/api/jobs/{job_id}", json={"video": part})
        bad = client.patch(
            f"/api/jobs/{job_id}", json={"video": video | {"resize": video["resize"] | {"args": "width=2"}}}
        )
        assert 400 <= bad.status_code < 500 and "can't set width" in bad.text
        saved = client.get(f"/api/jobs/{job_id}").json()["spec"]["video"]["resize"]
        assert (saved["height"], saved["args"]) == (534, "src_top=140, src_height=800")


def test_templates(tmp_path):
    """A template sets the whole run when jobs are added or on a batch; its auto crop is detected per
    job afterwards, on the index lane after the index (the job can't be queued meanwhile), and a crop set
    by hand meanwhile wins."""
    make_files(tmp_path, "S01E01", "S01E02")
    indexer = FakeIndexer()
    gate = threading.Event()
    gate.set()

    def detect_crop(spec):
        assert gate.wait(5)
        return Crop(0, 20, 0, 22)

    template = {
        "video": {"filters": "clip = clip", "crop": {"left": 4, "top": 0, "right": 4, "bottom": 0}},
        "encoder": {"encoder": "x265", "crf": 16},
        "mux": {"container": "mkv", "extra": "-x"},
        "qpf": False,
        "crop_mode": "auto",
    }
    with make_client(tmp_path, detect_crop=detect_crop, runner=indexer) as client:
        ids = add(client, tmp_path, template=template)
        for job_id in ids:
            job = wait_for(client, job_id, "ready", "warn", "blocked")
            assert job["status"] != "blocked", job["issues"] if "issues" in job else job["plan"]["issues"]
            spec = job["spec"]
            assert spec["encoder"]["encoder"] == "x265" and spec["encoder"]["crf"] == 16
            assert spec["mux"] == to_json(MuxSettings(container="mkv", extra="-x")) and spec["qpf"] is False
            assert [(f["category"], f["script"]) for f in spec["video"]["filters"]] == [  # the old text, upgraded
                ("crop", ""),
                ("resize", ""),
                ("custom", "clip = clip"),
            ]
            assert spec["video"]["crop"] == {"left": 0, "top": 20, "right": 0, "bottom": 22} and not spec["autocrop"]
            assert job["indexed"]  # the lane indexed it first, one job at a time
            lines = client.get(f"/api/jobs/{job_id}/log").json()["lines"]
            assert any(line.endswith("bottom 22, from detected black borders") for line in lines)
        assert len(indexer.calls) == 2

        # A batch: fixed crop on both; then the container alone keeps each job's extra arguments.
        fixed = template | {"crop_mode": "fixed"}
        assert client.post("/api/jobs/apply", json={"ids": ids, "template": fixed}).json()["updated"] == ids
        assert {client.get(f"/api/jobs/{i}").json()["spec"]["video"]["crop"]["left"] for i in ids} == {4}
        client.patch(f"/api/jobs/{ids[0]}", json={"mux": {"container": "mp4", "extra": "-y"}})
        client.post("/api/jobs/apply", json={"ids": ids, "container": "mkv"})
        assert [client.get(f"/api/jobs/{i}").json()["spec"]["mux"] for i in ids] == [
            to_json(MuxSettings(container="mkv", extra="-y", extra_container="mp4")),  # typed for MP4: warns
            to_json(MuxSettings(container="mkv", extra="-x")),
        ]

        # Auto again, held: the job shows it, queueing it waits for the crop, and a hand crop meanwhile wins.
        gate.clear()
        client.patch(f"/api/jobs/{ids[0]}", json={"template": template})
        job = wait_for(client, ids[0], "cropping")
        state = client.post("/api/queue/enqueue", json={"ids": [ids[0]]}).json()
        assert state["enqueued"] == [ids[0]] and state["queued"] == 0  # queued once it's cropped
        job = client.get(f"/api/jobs/{ids[0]}").json()
        assert job["status"] == "cropping" and job["queue_after_crop"]
        hand = job["spec"]["video"] | {"crop": {"left": 0, "top": 8, "right": 0, "bottom": 8}}
        client.patch(f"/api/jobs/{ids[0]}", json={"video": hand})
        gate.set()
        job = wait_for(client, ids[0], "queued")
        assert job["spec"]["video"]["crop"]["top"] == 8 and not job["spec"]["autocrop"]
        assert client.get("/api/queue").json()["queued"] == 1
        client.post("/api/queue/dequeue", json={"ids": [ids[0]]})

        saved = client.put("/api/presets/template/Show", json=fixed).json()["template"]
        assert saved[0]["data"]["video"]["crop"]["left"] == 4  # a template keeps its crop
        assert client.get("/api/rule-sets").json()[0]["defaults"]["template"]["crop_mode"] == "keep"

        # The rule set's default template: jobs added with no settings of their own get it; it follows a
        # rename and falls back to the rule set's own defaults when deleted.
        assert client.put("/api/presets/template-default/manual", json={"name": "Nope"}).status_code == 404
        assert client.put("/api/presets/template-default/other", json={"name": "Show"}).status_code == 404
        listed = client.put("/api/presets/template-default/manual", json={"name": "Show"}).json()
        assert listed["template_defaults"] == {"manual": "Show"}
        listed = client.post("/api/presets/template/Show/rename", json={"to": "Show 1080p"}).json()
        assert [t["name"] for t in listed["template"]] == ["Show 1080p"] and listed["template_defaults"] == {
            "manual": "Show 1080p"
        }
        client.post("/api/jobs/remove", json={"ids": ids})
        (new,) = add(client, tmp_path, sources=[str(tmp_path / "src" / "Show.S01E01.mkv")])
        spec = client.get(f"/api/jobs/{new}").json()["spec"]
        assert spec["encoder"]["encoder"] == "x265" and spec["video"]["crop"]["left"] == 4
        (own,) = add(
            client,
            tmp_path,
            sources=[str(tmp_path / "src" / "Show.S01E01.mkv")],
            encoder={"crf": 20},
            replace_existing=[new],
        )
        assert client.get(f"/api/jobs/{own}").json()["spec"]["encoder"]["encoder"] == "x264"  # its own settings
        assert client.delete("/api/presets/template/Show 1080p").json()["template_defaults"] == {}


def test_template_audio(tmp_path):
    """A template's audio slots become each job's track overrides once its tracks are known: when added
    (after the probe) and on a batch (at once). The job's earlier audio choices are replaced."""
    make_files(tmp_path, "S01E01")
    template = {
        "audio": {
            "slots": [
                {"track": {"title": "Japanese"}},
                {"track": {}, "extra": [{"action": "ddp", "layout": "5.1", "bitrate_kbps": 640, "title": "DDP 5.1"}]},
                {"track": {"action": "aac"}},  # no third track: ignored
            ]
        }
    }
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, template=template)
        job = wait_for(client, job_id, "ready", "warn")
        assert [(a["action"], a["title"]) for a in job["plan"]["audio"]] == [
            ("copy", "Japanese"),
            ("copy", ""),
            ("ddp", "DDP 5.1"),
        ]
        assert job["spec"]["audio_template"] is None and job["spec"]["overrides"]["copies"] == ["id:2+1"]
        # What the template set stays on the job, for the track editor (both source tracks and the copy).
        chosen = job["spec"]["audio_from_template"]
        assert sorted(chosen["tracks"]) == ["id:1", "id:2", "id:2+1"] and chosen["copies"] == ["id:2+1"]
        assert chosen["tracks"]["id:1"]["title"] == "Japanese" and chosen["tracks"]["id:2"]["action"] is None
        assert chosen["tracks"]["id:2+1"]["action"] == "ddp" and job["spec"]["subs_from_template"] is None

        overrides = job["spec"]["overrides"] | {"tracks": {"id:1": {"title": "Mine"}}}
        client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides})
        others = {"audio": {"slots": [{"track": {"action": "flac"}}], "others": "exclude"}}
        client.post("/api/jobs/apply", json={"ids": [job_id], "template": others})
        job = client.get(f"/api/jobs/{job_id}").json()
        assert [(a["action"], a["title"]) for a in job["plan"]["audio"]] == [("flac", "")]  # "Mine" replaced
        chosen = job["spec"]["audio_from_template"]
        assert (
            chosen["copies"] == []
            and chosen["tracks"]["id:2"]["exclude"]
            and chosen["tracks"]["id:1"]["action"] == "flac"
        )


def test_template_audio_rules(tmp_path):
    """Audio by rules once the tracks are known: "original" is the rule set's guess (the first track's
    language, ja), pinned before the rules run; output in rule order, one default."""
    make_files(tmp_path, "S01E01")  # ja FLAC 2.0, en TrueHD 5.1
    template = {
        "audio": {
            "mode": "rules",
            "others": "exclude",
            "rules": [
                {
                    "original": False,
                    "min_channels": 6,
                    "track": {"action": "ddp", "title": "English", "flags": {"default": True}},
                },
                {"original": True, "first_only": True, "track": {"title": "Japanese", "flags": {"default": True}}},
            ],
        }
    }
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, template=template, original_language=None)
        job = wait_for(client, job_id, "ready", "warn")
        assert [(a["action"], a["title"], a["default"]) for a in job["plan"]["audio"]] == [
            ("ddp", "English", True),
            ("copy", "Japanese", False),
        ]
        spec = job["spec"]
        assert spec["overrides"]["original_language"] == "ja" and spec["audio_template"] is None
        assert spec["overrides"]["order"] == ["id:2", "id:1"] and sorted(spec["audio_from_template"]["tracks"]) == [
            "id:1",
            "id:2",
        ]


def test_template_audio_fits_each_track(tmp_path):
    """One template suits sources with less audio: a slot asking for more than its track has is fitted
    to it instead of blocking the job. The same settings set by hand still block."""
    make_files(tmp_path, "S01E01")  # FLAC 2.0, TrueHD 5.1 without Atmos
    ddp51 = {"action": "ddp", "layout": "5.1", "bitrate_kbps": 640}
    template = {"audio": {"slots": [{"track": ddp51}, {"track": {"action": "atmos", "bitrate_kbps": 768}}]}}
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, template=template)
        job = wait_for(client, job_id, "ready", "warn", "blocked")
        assert job["status"] != "blocked", job["issues"]
        assert [(a["action"], a["out_layout"], a["bitrate_kbps"]) for a in job["plan"]["audio"]] == [
            ("ddp", "2.0", 256),
            ("ddp", "5.1", 640),
        ]

        overrides = job["spec"]["overrides"] | {"tracks": {"id:1": ddp51}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert job["status"] == "blocked" and any(i["code"] == "audio.upmix" for i in job["issues"])


def test_template_subs(tmp_path):
    """A template's subtitle rules set each job's subtitles once its tracks are known, added files too:
    first matching rule wins, rule order, one default. A batch apply replaces the earlier choices."""
    make_files(tmp_path, "S01E01")  # en PGS, de PGS, and an added Show.S01E01.en.srt
    template = {
        "subs": {
            "rules": [
                {"languages": ["en"], "formats": ["srt"], "track": {"title": "Added", "flags": {"default": True}}},
                {"languages": ["en"], "track": {"flags": {"default": True}}},
            ],
            "others": "exclude",
        }
    }
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, template=template)
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["subs_template"] is None
        assert [(s["language"], s["title"], s["default"]) for s in job["plan"]["subs"]] == [
            ("en", "Added", True),
            ("en", "English", False),
        ]  # German left out
        chosen = job["spec"]["subs_from_template"]
        assert chosen["order"] == ["ext:Show.S01E01.en.srt", "id:10"] and chosen["tracks"]["id:11"]["exclude"]

        overrides = job["spec"]["overrides"] | {"tracks": {"id:11": {"title": "Mine"}}}
        client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides})
        keep = {"subs": {"rules": [{"languages": ["de"]}], "others": "keep"}}
        client.post("/api/jobs/apply", json={"ids": [job_id], "template": keep})
        job = client.get(f"/api/jobs/{job_id}").json()
        assert [(s["language"], s["title"]) for s in job["plan"]["subs"]] == [
            ("de", "German"),
            ("en", "English"),
            ("en", ""),
        ]  # "Mine" replaced; German first by rule


def test_default_subtitle_rules_apply_to_new_jobs_without_their_own(tmp_path):
    """Settings' subtitle rules: every new job gets them unless its template sets subtitles; name_untitled
    titles the kept tracks that have no title."""
    make_files(tmp_path, "S01E01", "S01E02")  # en PGS, de PGS, and an added .en.srt
    rules = {"rules": [{"languages": ["en"], "formats": ["srt"]}], "others": "exclude", "name_untitled": True}
    with make_client(tmp_path) as client:
        assert client.put("/api/presets/subs-default", json={"rules": [], "others": "nope"}).status_code == 422
        assert client.put("/api/presets/subs-default", json=rules).json()["subs_default"]["name_untitled"] is True
        assert client.get("/api/presets").json()["subs_default"]["rules"][0]["formats"] == ["srt"]
        first, second = add(client, tmp_path)
        plan = wait_for(client, first, "ready", "warn")["plan"]
        # only the added English SRT, untitled, so named
        assert [(s["source"]["format"], s["title"]) for s in plan["subs"]] == [("srt", "English")]
        own = {"subs": {"rules": [{"languages": ["de"]}], "others": "exclude"}}
        client.delete(f"/api/jobs/{second}")
        (third,) = add(client, tmp_path, template=own)
        third_plan = wait_for(client, third, "ready", "warn")["plan"]
        assert [s["language"] for s in third_plan["subs"]] == ["de"]  # the template's own rules win
        assert client.put("/api/presets/subs-default", json=None).json()["subs_default"] is None


def test_default_subtitle_rules_leave_a_rule_set_that_picks_its_tracks(tmp_path, monkeypatch):
    monkeypatch.setattr(ManualRuleSet, "picks_tracks", True)
    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        client.put("/api/presets/subs-default", json={"rules": [], "others": "exclude"})
        assert client.get("/api/rule-sets").json()[0]["picks_tracks"] is True
        (job_id,) = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["overrides"]["tracks"] == {} and len(job["plan"]["subs"]) == 3


def test_new_jobs_start_on_the_rule_sets_mux_defaults(tmp_path, monkeypatch):
    mux = MuxSettings(extra="--chapter-language und", pgs_zlib=True)
    monkeypatch.setattr(ManualRuleSet, "mux_defaults", lambda self: replace(mux))
    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        defaults = client.get("/api/rule-sets").json()[0]["defaults"]["template"]["mux"]
        assert defaults == to_json(MuxSettings(extra="--chapter-language und", pgs_zlib=True))
        (job_id,) = add(client, tmp_path)
        assert client.get(f"/api/jobs/{job_id}").json()["spec"]["mux"] == defaults


def test_tracks_carry_the_rule_sets_own_choice(tmp_path):
    """The track editor's starting values: each track as the rule set plans it with no hand edit, so a
    track left out by hand is still one the rule set keeps."""
    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        sub = job["tracks"]["subs"][0]
        overrides = job["spec"]["overrides"] | {"tracks": {sub["key"]: {"exclude": True, "title": "Mine"}}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert sub["key"] not in [f"id:{s['source']['id']}" for s in job["plan"]["subs"]]
        assert job["tracks"]["subs"][0]["auto"] == {
            "kept": True,
            "title": sub["title"],
            "language": sub["language"],
            "default": False,
        }
        audio = job["tracks"]["audio"][0]
        assert audio["auto"] | {"title": None} == {
            "kept": True,
            "title": None,
            "language": audio["language"],
            "action": "copy",
            "layout": audio["layout"],
            "bitrate_kbps": None,
            "default": True,  # the first audio track when the source has none
        }


def test_a_track_kept_by_hand_shows_the_rule_sets_encode(tmp_path, monkeypatch):
    """A track the rule set leaves out is auto kept False, but with what the rule set makes of it once it's kept
    by hand: the editor shows that encode and title from the moment it's ticked, not a copy under the source's
    title, and choosing Copy then saves an override."""
    plan = ManualRuleSet.plan

    def picky(self, probed, original_language=None, overrides=None):
        out = plan(self, probed, original_language, overrides)
        hand = overrides.tracks if overrides else {}
        out.audio = [
            replace(a, action=AudioAction.AC3, title="AC-3 5.1") if a.source.language == "en" else a
            for a in out.audio
            if a.source.language == "ja" or (k := hand.get(track_key(a.source))) is not None and k.exclude is False
        ]
        return out

    monkeypatch.setattr(ManualRuleSet, "plan", picky)
    make_files(tmp_path, "S01E01")  # ja FLAC 2.0, en TrueHD 5.1
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        ja, en = job["tracks"]["audio"]
        assert ja["auto"]["kept"] is True and [a["source"]["language"] for a in job["plan"]["audio"]] == ["ja"]
        assert en["auto"] == {
            "kept": False,
            "title": "AC-3 5.1",
            "language": "en",
            "action": "ac3",
            "layout": "5.1",
            "bitrate_kbps": en["auto"]["bitrate_kbps"],
        }
        overrides = job["spec"]["overrides"] | {"tracks": {en["key"]: {"exclude": False}}}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        kept = job["plan"]["audio"][-1]
        assert (kept["action"], kept["title"]) == ("ac3", "AC-3 5.1")
        assert job["tracks"]["audio"][1]["auto"]["action"] == "ac3"  # still what the editor shows


def test_template_audio_is_dropped_without_a_track_editor(tmp_path, monkeypatch):
    """A rule set whose rules choose the tracks keeps its own picks: the template's audio and subtitles are dropped."""
    monkeypatch.setattr(ManualRuleSet, "track_editor", False)
    make_files(tmp_path, "S01E01")
    template = {
        "audio": {"slots": [{"track": {"exclude": True}}], "others": "exclude"},
        "subs": {"rules": [], "others": "exclude"},
    }
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, template=template)
        job = wait_for(client, job_id, "ready", "warn")
        assert job["spec"]["audio_template"] is None and job["spec"]["subs_template"] is None
        assert job["spec"]["overrides"]["tracks"] == {}
        assert job["spec"]["audio_from_template"] is None and job["spec"]["subs_from_template"] is None


class FakeIndexer:
    """The index lane's tool runner: logs vspipe's progress and writes the FFMS2 index. A job named in
    `hold` waits for its gate (or a cancel); one in `fail` fails."""

    def __init__(self, hold=(), fail=()):
        self.calls: list[tuple[str, ...]] = []
        self.gates = {name: threading.Event() for name in hold}
        self.fail = set(fail)

    def __call__(self, argvs, log, cancel=None):
        argv = argvs[0]
        self.calls.append(tuple(argv))
        work = Path(argv[-1]).parent  # FFMS2 (the default): ffindex <source> <cachefile>
        name = work.name.removesuffix("_tmp")
        log("[vspipe] Creating lwi index file 50%")
        gate = self.gates.get(name)
        while gate is not None and not gate.is_set():
            if cancel is not None and cancel.cancelled:
                raise Cancelled()
            time.sleep(0.01)
        if name in self.fail:
            raise ToolError("vspipe exited with code 1")
        Path(argv[-1]).write_bytes(b"index")

    def wait(self, calls: int, timeout: float = 5) -> None:
        end = time.monotonic() + timeout
        while len(self.calls) < calls:
            assert time.monotonic() < end, f"{len(self.calls)} index runs, wanted {calls}"
            time.sleep(0.01)


def test_preview_clips_are_released_before_the_index_lane_and_on_remove(tmp_path):
    """The index lane may write a file a preview clip holds open (a FEL's enhancement layer), and a removed
    job's work folder may be deleted next: the jobs' clips are freed first."""
    make_files(tmp_path, "S01E01")
    indexer = FakeIndexer()
    released = []
    with make_client(tmp_path, runner=indexer) as client:
        client.app.state.queue.services.release_preview = released.append
        [one] = add(client, tmp_path)
        wait_for(client, one, "ready", "warn")
        client.post("/api/queue/index", json={"ids": [one]})
        indexer.wait(1)
        assert wait_for(client, one, "ready", "warn")["indexed"]
        assert released == [[one]]
        client.post("/api/jobs/remove", json={"ids": [one], "work_dirs": True})
        assert released == [[one], [one]]


def test_index_lane(tmp_path):
    """Index runs the script and index steps only, one job at a time, next to the encode queue; the job's
    encode then reuses them. Its video opens at once afterwards (the summary's `indexed`)."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    indexer = FakeIndexer(hold=["Show.S01E01.mkv"], fail=["Show.S01E03.mkv"])
    with make_client(tmp_path, runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            assert not wait_for(client, i, "ready", "warn")["indexed"]
        r = client.post("/api/queue/index", json={"ids": ids}).json()
        assert r["taken"] == ids
        indexer.wait(1)
        first = wait_for(client, ids[0], "indexing")
        assert first["progress"]["step"] == "Index the source"
        assert client.get(f"/api/jobs/{ids[1]}").json()["status"] == "index-queued"
        state = client.get("/api/queue").json()
        assert state["indexing"] == ids[0] and state["index_queued"] == 2
        assert client.post("/api/queue/index", json={"ids": ids}).json()["taken"] == []  # in the lane already

        # The encode queue runs meanwhile: a job waiting in the lane leaves it (its run indexes first);
        # the one being indexed can't be queued until it's done.
        client.post("/api/queue/start", json={"ids": [ids[1], ids[0]]})
        client.app.state.queue.wait(5)
        assert wait_for(client, ids[1], "done")
        assert client.get(f"/api/jobs/{ids[0]}").json()["status"] == "indexing"

        # Its video opens once it's indexed (only the lane indexes); its script shows meanwhile. It's locked.
        assert client.get(f"/api/jobs/{ids[0]}/video/script").status_code == 200
        assert client.get(f"/api/jobs/{ids[0]}/video/check").status_code == 409
        assert client.get(f"/api/jobs/{ids[2]}/video/frame").status_code == 409  # not indexed yet
        r = client.patch(f"/api/jobs/{ids[0]}", json={"qpf": False})
        assert r.status_code == 409 and "being indexed" in r.text
        indexer.gates["Show.S01E01.mkv"].set()
        done = wait_for(client, ids[0], "ready", "warn")
        checked = client.get(f"/api/jobs/{ids[0]}/video/check")
        assert checked.status_code == 200 and not checked.json()["ok"]  # opened (the test's source isn't a video)
        assert done["indexed"] and not done["index_error"]
        third = wait_for(client, ids[2], "ready", "warn")
        assert not third["indexed"] and "vspipe exited with code 1" in third["index_error"]
        assert client.get("/api/queue").json()["indexing"] is None

        q = client.app.state.queue
        e = q.get(ids[0])
        assert set(e.state.steps) == {"script", "index"} and e.state.status is None  # no run, no outcome
        assert (e.spec.job_dir / "video.vpy").is_file() and (e.spec.job_dir / "videoforge.log").is_file()
        assert [c[1:] for c in indexer.calls] == [
            (
                "-m",
                "videoforge.core.video.ffindex",
                str(q.get(i).spec.inputs.source),
                str(q.get(i).spec.work_dir / (q.get(i).spec.inputs.source.name + ".ffindex")),
            )
            for i in (ids[0], ids[2])
        ]
        assert any("index done" in line for line in e.log)
        stream = (tmp_path / "data" / "logs" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        indexed = [
            (e["event"], e["job"], e.get("error")) for e in map(json.loads, stream) if e["event"].startswith("index.")
        ]
        assert indexed[:2] == [("index.started", ids[0], None), ("index.finished", ids[0], None)]
        assert indexed[-1][1] == ids[2] and "vspipe exited with code 1" in indexed[-1][2]

        # Indexing again reuses the steps while the index is there, and builds it again once it's gone.
        client.post("/api/queue/index", json={"ids": [ids[0]]})
        wait_for(client, ids[0], "ready", "warn")
        assert len(indexer.calls) == 2 and sum("index done" in line for line in e.log) == 2
        (e.spec.work_dir / "Show.S01E01.mkv.ffindex").unlink()
        assert not client.get(f"/api/jobs/{ids[0]}").json()["indexed"]
        client.post("/api/queue/index", json={"ids": [ids[0]]})
        indexer.wait(3)
        assert wait_for(client, ids[0], "ready", "warn")["indexed"]


def test_index_lane_stop(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    indexer = FakeIndexer(hold=["Show.S01E01.mkv"])
    with make_client(tmp_path, runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/index", json={"ids": ids})
        indexer.wait(1)
        wait_for(client, ids[0], "indexing")
        assert client.post("/api/jobs/remove", json={"ids": [ids[0]]}).json()["removed"] == []  # busy indexing
        client.post("/api/queue/index/stop")
        for i in ids:
            job = wait_for(client, i, "ready", "warn")
            assert not job["indexed"] and not job["index_error"]  # cancelled: nothing to report
        assert len(indexer.calls) == 1
        assert client.get("/api/queue").json() | {"running": False} == {
            "running": False,
            "active_ids": [],
            "waiting": {},
            "current": None,
            "stop_after_current": False,
            "scheduled_start": None,
            "missed_start": None,
            "idle_start": {
                "enabled": False,
                "minutes": 60,
                "start_from": None,
                "until": None,
                "pause_in_use": True,
            },
            "idle_supported": client.app.state.queue.idle_supported,
            "idle_paused": False,
            "paused": False,
            "priority": None,
            "queued": 0,
            "indexing": None,
            "sampling": None,
            "scanning": None,
            "index_queued": 0,
            "index_held": 0,
        }


def test_a_pending_auto_crop_is_never_skipped(tmp_path):
    """A job whose index was stopped keeps its auto crop pending: queueing it sends it through the lane (index,
    crop) and it's queued after; undo after removing it puts it back in the lane; a stop meanwhile doesn't queue it."""
    make_files(tmp_path, "S01E01", "S01E02")
    indexer = FakeIndexer(hold=["Show.S01E01.mkv", "Show.S01E02.mkv"])
    with make_client(tmp_path, detect_crop=lambda spec: Crop(0, 20, 0, 22), runner=indexer) as client:
        a, b = add(client, tmp_path, auto_crop=True, auto_index=True)
        indexer.wait(1)
        wait_for(client, a, "indexing")
        client.post("/api/queue/index/stop")
        for i in (a, b):
            job = wait_for(client, i, "ready", "warn")
            assert job["spec"]["autocrop"] and job["spec"]["video"]["crop"]["top"] == 0

        # Queued with its crop pending: the lane first, then the encode queue.
        assert client.post("/api/queue/enqueue", json={"ids": [a]}).json()["enqueued"] == [a]
        assert wait_for(client, a, "indexing")["queue_after_crop"]
        indexer.gates["Show.S01E01.mkv"].set()
        job = wait_for(client, a, "queued")
        assert job["spec"]["video"]["crop"] == {"left": 0, "top": 20, "right": 0, "bottom": 22}
        assert not job["spec"]["autocrop"] and not job["queue_after_crop"]
        client.post("/api/queue/dequeue", json={"ids": [a]})

        # Stopped again while it waits for the lane: not queued, the crop still pending.
        client.post("/api/queue/enqueue", json={"ids": [b]})
        wait_for(client, b, "indexing")
        client.post("/api/queue/index/stop")
        job = wait_for(client, b, "ready", "warn")
        assert job["spec"]["autocrop"] and not job["queue_after_crop"]

        # Removed and brought back: in the lane again, as when it was added.
        assert client.post("/api/jobs/remove", json={"ids": [b]}).json()["removed"] == [b]
        indexer.gates["Show.S01E02.mkv"].set()
        client.post("/api/jobs/restore", json={"ids": [b]})
        job = wait_for(client, b, "ready", "warn", timeout=10)
        while job["spec"]["autocrop"]:
            job = wait_for(client, b, "ready", "warn")
        assert job["indexed"] and job["spec"]["video"]["crop"]["top"] == 20


def test_an_auto_crop_stopped_or_failed_says_so(tmp_path):
    """Stopped while its crop is detected, a job keeps its auto crop pending; a failed detection shows on the job
    until a crop is set."""
    make_files(tmp_path, "S01E01")
    started, gate, fail = threading.Event(), threading.Event(), [True]

    def detect(_spec):
        started.set()
        assert gate.wait(5)
        if fail[0]:
            raise RuntimeError("The preview process has stopped")
        return Crop(0, 20, 0, 22)

    with make_client(tmp_path, detect_crop=detect, runner=FakeIndexer()) as client:
        [a] = add(client, tmp_path, auto_crop=True, auto_index=True)
        assert started.wait(5)
        client.post("/api/queue/index/stop")
        gate.set()
        job = wait_for(client, a, "ready", "warn")
        assert job["spec"]["autocrop"] and not job["crop_error"]

        client.post("/api/queue/enqueue", json={"ids": [a]})  # detected again: it fails, so it isn't queued
        end = time.monotonic() + 5
        while (job := client.get(f"/api/jobs/{a}").json())["spec"]["autocrop"] and time.monotonic() < end:
            time.sleep(0.02)
        job = wait_for(client, a, "ready", "warn")
        assert job["crop_error"] == "The preview process has stopped" and not job["spec"]["autocrop"]
        job["spec"]["video"]["crop"]["top"] = 20
        assert not client.patch(f"/api/jobs/{a}", json={"video": job["spec"]["video"]}).json()["crop_error"]


def test_start_waits_for_a_job_cropped_first(tmp_path):
    """Start on a job whose auto crop is pending: the worker waits for the lane, then runs it cropped."""
    make_files(tmp_path, "S01E01")
    indexer = FakeIndexer(hold=["Show.S01E01.mkv"])
    run = FakeRun()
    with make_client(tmp_path, run=run, detect_crop=lambda spec: Crop(0, 20, 0, 22), runner=indexer) as client:
        [a] = add(client, tmp_path, auto_crop=True, auto_index=True)
        indexer.wait(1)
        wait_for(client, a, "indexing")
        client.post("/api/queue/index/stop")
        wait_for(client, a, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [a]})
        wait_for(client, a, "indexing")
        indexer.gates["Show.S01E01.mkv"].set()
        job = wait_for(client, a, "done", timeout=10)
        assert job["spec"]["video"]["crop"]["top"] == 20


def test_index_now_goes_first(tmp_path):
    """The editor's Index (first): ahead of the jobs waiting in the lane, also one already waiting."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    indexer = FakeIndexer(hold=["Show.S01E01.mkv"])
    with make_client(tmp_path, runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/index", json={"ids": ids[:3]})
        indexer.wait(1)
        assert client.post("/api/queue/index", json={"ids": [ids[3]], "first": True}).json()["taken"] == [ids[3]]
        assert client.post("/api/queue/index", json={"ids": [ids[2]], "first": True}).json()["taken"] == [ids[2]]
        indexer.gates["Show.S01E01.mkv"].set()
        indexer.wait(4)
        order = [Path(c[-1]).name.removesuffix(".mkv.ffindex") for c in indexer.calls]
        assert order == ["Show.S01E01", "Show.S01E03", "Show.S01E04", "Show.S01E02"]


def test_auto_index_goes_top_to_bottom_when_probes_finish_out_of_order(tmp_path):
    """New jobs indexed once probed: a slow probe at the top doesn't let the jobs below it go first, and they
    enter the lane at their queue places, not in the order their probes finished."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    gate = threading.Event()

    def probe(spec, app=None):
        if spec.inputs.source.name == "Show.S01E01.mkv":
            assert gate.wait(5)
        return fake_probe(spec, app)

    indexer = FakeIndexer()
    with make_client(tmp_path, runner=indexer, probe=probe) as client:
        ids = add(client, tmp_path, auto_index=True, auto_crop=False)
        for i in ids[1:]:
            wait_for(client, i, "index-queued")
        time.sleep(0.3)
        assert indexer.calls == []  # waiting for S01E01's probe
        gate.set()
        indexer.wait(4)
        order = [Path(c[-1]).name.removesuffix(".mkv.ffindex") for c in indexer.calls]
        assert order == ["Show.S01E01", "Show.S01E02", "Show.S01E03", "Show.S01E04"]


def test_index_lane_waits_for_the_preview(tmp_path):
    """A job opened in the editor while it waits in the lane: the preview loading its clip holds the job's source
    lock, so the lane waits (it can still be stopped) and then finds the index there."""
    make_files(tmp_path, "S01E01", "S01E02")
    indexer = FakeIndexer()
    with make_client(tmp_path, runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        q = client.app.state.queue
        first, second = q.get(ids[0]), q.get(ids[1])
        first.source_lock.acquire()  # the preview is indexing both
        second.source_lock.acquire()
        client.post("/api/queue/index", json={"ids": ids})
        wait_for(client, ids[0], "indexing")
        time.sleep(0.3)
        assert indexer.calls == [] and any("Waiting for the preview" in line for line in first.log)
        first.source_lock.release()
        indexer.wait(1)
        wait_for(client, ids[1], "indexing")
        client.post("/api/queue/index/stop")  # stops the wait
        assert not wait_for(client, ids[1], "ready", "warn")["index_error"]
        assert len(indexer.calls) == 1 and wait_for(client, ids[0], "ready", "warn")["indexed"]
        second.source_lock.release()


def test_index_lane_survives_a_restart(tmp_path):
    """The lane's jobs and order are kept: after a restart the job stopped mid-index goes again first, then the
    rest in order. Stopping the lane by hand empties it for good; a shutdown doesn't."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    indexer = FakeIndexer(hold=["Show.S01E03.mkv"])
    with make_client(tmp_path, runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/index", json={"ids": [ids[2]]})
        indexer.wait(1)
        wait_for(client, ids[2], "indexing")
        client.post("/api/queue/index", json={"ids": ids[:2]})
    assert not (tmp_path / "src" / "Show.S01E03.mkv_tmp" / "Show.S01E03.mkv.ffindex").exists()  # cancelled

    indexer = FakeIndexer()
    with make_client(tmp_path, runner=indexer) as client:
        store = client.app.state.store
        indexer.wait(3)  # (jobs still probing let the others go first, so the order isn't checked)
        for i in ids:
            assert wait_for(client, i, "ready", "warn")["indexed"]
        assert store.get_global("index_lane") == []

        indexer.gates["Show.S01E01.mkv"] = threading.Event()
        (tmp_path / "src" / "Show.S01E01.mkv_tmp" / "Show.S01E01.mkv.ffindex").unlink()
        client.post("/api/queue/index", json={"ids": [ids[0]]})
        wait_for(client, ids[0], "indexing")
        assert store.get_global("index_lane") == [ids[0]]
        client.post("/api/queue/index/stop")
        wait_for(client, ids[0], "ready", "warn")
        assert store.get_global("index_lane") == []


def test_index_lane_waits_for_an_encode_on_its_disk(tmp_path, monkeypatch):
    """While an encode runs, a job whose source is on the encode's disk is held back (a job on another disk goes
    ahead); Index now doesn't wait; the setting turns it off; the encode ending lets the job go."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03", "S01E04")
    monkeypatch.setattr("videoforge.server.queue.disks", lambda p: frozenset({"y" if "S01E03" in str(p) else "x"}))
    indexer = FakeIndexer()
    with make_client(tmp_path, run=FakeRun(block=True, beside="audio.1"), runner=indexer) as client:
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [ids[0]]})
        wait_for(client, ids[0], "running")
        client.post("/api/queue/index", json={"ids": ids[1:3]})
        indexer.wait(1)
        assert "S01E03" in indexer.calls[0][-1]  # another disk: it goes first
        wait_for(client, ids[1], "index-queued")
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{ids[1]}").json()["index_held"] and len(indexer.calls) == 1

        client.post("/api/queue/index", json={"ids": [ids[3]], "first": True})  # Index now: no wait
        indexer.wait(2)
        assert "S01E04" in indexer.calls[1][-1]
        assert client.get(f"/api/jobs/{ids[1]}").json()["index_held"]

        assert client.put("/api/config", json={"index_waits_for_disk": False}).json()["index_waits_for_disk"] is False
        indexer.wait(3)
        assert not wait_for(client, ids[1], "ready", "warn")["index_held"]

        client.put("/api/config", json={"index_waits_for_disk": True})
        (tmp_path / "src" / "Show.S01E02.mkv_tmp" / "Show.S01E02.mkv.ffindex").unlink()
        client.post("/api/queue/index", json={"ids": [ids[1]]})
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{ids[1]}").json()["index_held"] and len(indexer.calls) == 3
        client.post("/api/queue/cancel")
        indexer.wait(4)
        assert not wait_for(client, ids[1], "ready", "warn")["index_held"]


def test_a_batch_with_the_running_source_indexes_the_rest(tmp_path, monkeypatch):
    """A batch that takes in the encoding job's source skips that one (busy) and indexes the others meanwhile:
    one on another disk at once, one on the encode's disk once the encode ends."""
    make_files(tmp_path, "S01E01")
    monkeypatch.setattr("videoforge.server.queue.disks", lambda p: frozenset({"y" if "S01E03" in str(p) else "x"}))
    indexer = FakeIndexer()
    with make_client(tmp_path, run=FakeRun(block=True, beside="audio.1"), runner=indexer) as client:
        (first,) = add(client, tmp_path)
        wait_for(client, first, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [first]})
        wait_for(client, first, "running")

        make_files(tmp_path, "S01E02", "S01E03")
        r = client.post(
            "/api/jobs",
            json={"sources": [str(tmp_path / "src")], "rule_set": "manual", "auto_index": True, "auto_crop": True},
        )
        assert r.status_code == 200, r.text
        new = r.json()["added"]
        assert len(new) == 2 and first not in new
        e2, e3 = sorted(new, key=lambda i: client.get(f"/api/jobs/{i}").json()["spec"]["inputs"]["source"])
        indexer.wait(1)
        assert "S01E03" in indexer.calls[0][-1]  # another disk: indexed while the encode runs
        assert wait_for(client, e3, "ready", "warn", "blocked")["indexed"]
        time.sleep(0.3)
        held = client.get(f"/api/jobs/{e2}").json()
        assert held["status"] == "index-queued" and held["index_held"] and len(indexer.calls) == 1
        lane = client.get("/api/queue").json()
        assert lane["indexing"] is None and lane["index_queued"] == lane["index_held"] == 1  # it only waits

        client.post("/api/queue/cancel")
        indexer.wait(2)
        assert wait_for(client, e2, "ready", "warn", "blocked")["indexed"]
        assert not any("S01E01" in " ".join(c) for c in indexer.calls)  # the running job was never indexed


class PhasedRun(FakeRun):
    """An encode whose audio runs beside the video until `audio_done` is set, then only the video."""

    def __init__(self):
        super().__init__(block=True)
        self.audio_done = threading.Event()

    def __call__(self, spec, plan, rule_set, app, *, state, log, cancel, progress, on_step, **rest):
        audio = StepRun("audio.1", "Encode audio 1", status=StepStatus.RUNNING)

        def video_phase(run):
            if run.status is StepStatus.RUNNING and audio not in state.run:  # (before the lane hears of the video)
                state.run.insert(0, audio)
                threading.Thread(target=finish_audio, daemon=True).start()
            on_step(run)

        def finish_audio():
            self.audio_done.wait()
            audio.status = StepStatus.DONE
            on_step(audio)

        return super().__call__(
            spec,
            plan,
            rule_set,
            app,
            state=state,
            log=log,
            cancel=cancel,
            progress=progress,
            on_step=video_phase,
            **rest,
        )


def test_video_only_needs_the_steps_before_the_video_finished():
    from types import SimpleNamespace

    from videoforge.server.queue import _video_only

    S = StepStatus

    def phase(*runs):
        return _video_only(SimpleNamespace(state=SimpleNamespace(run=[StepRun(i, i, status=s) for i, s in runs])))

    assert phase(("index", S.DONE), ("audio.1", S.REUSED), ("video", S.RUNNING), ("mux", S.PENDING))
    assert phase(("video.pass1", S.DONE), ("video.pass2", S.RUNNING))
    assert not phase(("audio.1", S.PENDING), ("video", S.RUNNING))  # its thread hasn't started it yet
    assert not phase(("audio.1", S.RUNNING), ("video", S.RUNNING))
    assert not phase(("index", S.RUNNING), ("video", S.PENDING))
    assert not phase(("video", S.DONE), ("mux", S.RUNNING))
    assert not phase()


def test_index_lane_goes_beside_an_encode_that_only_encodes_video(tmp_path, monkeypatch):
    """index_during_video (the default): a job on the encode's disk waits while the encode also encodes audio, and
    goes once only the video is left. Turned off, it waits for the whole encode."""
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    monkeypatch.setattr("videoforge.server.queue.disks", lambda p: frozenset({"x"}))
    indexer = FakeIndexer()
    run = PhasedRun()
    with make_client(tmp_path, run=run, runner=indexer) as client:
        assert client.get("/api/config").json()["index_during_video"] is True
        ids = add(client, tmp_path)
        for i in ids:
            wait_for(client, i, "ready", "warn")
        client.post("/api/queue/start", json={"ids": [ids[0]]})
        wait_for(client, ids[0], "running")
        client.post("/api/queue/index", json={"ids": [ids[1]]})
        wait_for(client, ids[1], "index-queued")
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{ids[1]}").json()["index_held"] and indexer.calls == []  # audio: it waits

        run.audio_done.set()
        indexer.wait(1)  # only the video now: it goes
        assert wait_for(client, ids[1], "ready", "warn")["indexed"]

        assert client.put("/api/config", json={"index_during_video": False}).json()["index_during_video"] is False
        client.post("/api/queue/index", json={"ids": [ids[2]]})
        wait_for(client, ids[2], "index-queued")
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{ids[2]}").json()["index_held"] and len(indexer.calls) == 1
        client.post("/api/queue/cancel")
        indexer.wait(2)
        assert wait_for(client, ids[2], "ready", "warn")["indexed"]


def test_folder_browser(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        listing = client.get("/api/fs/list", params={"path": str(tmp_path / "src"), "extensions": ".mkv"}).json()
        assert [f["name"] for f in listing["files"]] == ["Show.S01E01.mkv"]
        assert listing["parent"] == str(tmp_path)
        top = client.get("/api/fs/list", params={"path": str(tmp_path)}).json()
        assert top["dirs"] and all(isinstance(d["mtime"], float) for d in top["dirs"])  # for sorting by date
        # Programs: by extension on Windows; elsewhere runnable, or without an extension (execute bit lost).
        tools_dir = tmp_path / "tools"
        tools_dir.mkdir()
        for name in ("dee", "dee.exe", "lib.so", "run.sh"):
            (tools_dir / name).write_bytes(b"")
        (tools_dir / "run.sh").chmod(0o755)
        listing = client.get("/api/fs/list", params={"path": str(tools_dir), "programs": "true"}).json()
        want = ["dee.exe"] if os.name == "nt" else ["dee", "run.sh"]
        assert [f["name"] for f in listing["files"]] == want
        outside = str(tmp_path.parent)  # a real folder, outside the one root
        assert client.get("/api/fs/list", params={"path": outside}).status_code == 403
        assert client.get("/api/fs/roots").json() == [str(tmp_path)]
        paths = [
            str(tmp_path / "src"),
            str(tmp_path / "src" / "Show.S01E01.mkv"),
            str(tmp_path / "nope.mkv"),
            outside,
            "relative.mkv",
        ]
        kinds = client.post("/api/fs/kinds", json={"paths": paths}).json()
        assert [k["kind"] for k in kinds] == ["folder", "file", "missing", "outside", "missing"]

        # New folders, and deleting them: only an empty one, whatever the request asks.
        made = client.post("/api/fs/mkdir", json={"path": str(tmp_path), "name": " out "}).json()["path"]
        assert made == str(tmp_path / "out") and (tmp_path / "out").is_dir()
        assert client.post("/api/fs/mkdir", json={"path": str(tmp_path), "name": "out"}).status_code == 409
        for bad in ("", "..", "a/b", "a:b"):
            assert client.post("/api/fs/mkdir", json={"path": str(tmp_path), "name": bad}).status_code == 422
        assert client.post("/api/fs/mkdir", json={"path": outside, "name": "x"}).status_code == 403
        (tmp_path / "out" / "sub").mkdir()
        (tmp_path / "out" / "sub" / "a.mkv").write_bytes(b"12345")
        assert client.get("/api/fs/contents", params={"path": made}).status_code == 404  # removed
        for body in ({"path": made}, {"path": made, "recursive": True}):
            r = client.post("/api/fs/rmdir", json=body)
            assert r.status_code == 409
            assert (
                r.json()["detail"]
                == "out has files in it, so VideoForge won't delete it. To delete it, use your file manager."
            )
        assert (tmp_path / "out" / "sub" / "a.mkv").exists()
        (tmp_path / "empty").mkdir()
        assert client.post("/api/fs/rmdir", json={"path": str(tmp_path / "empty")}).status_code == 200
        assert not (tmp_path / "empty").exists()
        # Never a browsable root (or what holds one), never outside them.
        assert client.post("/api/fs/rmdir", json={"path": str(tmp_path), "recursive": True}).status_code == 403
        assert client.post("/api/fs/rmdir", json={"path": outside, "recursive": True}).status_code == 403
        assert (tmp_path / "src").is_dir()


# --- real VapourSynth preview --------------------------------------------------------

FFMPEG = shutil.which("ffmpeg")


@pytest.mark.skipif(
    FFMPEG is None or not (PROJECT_ROOT / "tools" / "vs-plugins" / "ffms2.dll").exists(),
    reason="needs ffmpeg and tools/vs-plugins",
)
def test_video_preview_endpoints(tmp_path):
    (tmp_path / "src").mkdir()
    clip = tmp_path / "src" / "Movie.mkv"
    subprocess.run(
        [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=duration=2:size=320x136:rate=24",
         "-vf", "pad=320:180:0:22:black", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-y", str(clip)],
        check=True,
    )  # fmt: skip
    from videoforge.core.video import vs as vsx

    vsx.configure(APP.tools.vs_plugins)
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path, sources=[str(clip)], subtitles=[])
        base = f"/api/jobs/{job_id}/video"
        wait_for(client, job_id, "ready", "warn")
        assert client.get(f"{base}/info", params={"stage": "source"}).status_code == 409  # not indexed
        client.post("/api/queue/index", json={"ids": [job_id], "first": True})  # FFMS2, through ffindex
        assert wait_for(client, job_id, "ready", "warn", timeout=60)["indexed"]
        assert client.get(f"{base}/info", params={"stage": "source"}).json()["height"] == 180
        crop = client.post(f"{base}/autocrop", params={"samples": 5}).json()
        assert crop.pop("origin") == "detected black borders"  # no Dolby Vision
        assert crop["top"] in (20, 22) and crop["left"] == 0
        video = client.get(f"/api/jobs/{job_id}").json()["spec"]["video"] | {"crop": crop}
        client.patch(f"/api/jobs/{job_id}", json={"video": video})
        info = client.get(f"{base}/info").json()
        assert (info["width"], info["height"], info["frames"]) == (320, 180 - crop["top"] - crop["bottom"], 48)
        frame = client.get(f"{base}/frame", params={"n": 10})
        assert frame.headers["content-type"] == "image/jpeg" and frame.content[:2] == b"\xff\xd8"
        assert frame.headers["x-frame-count"] == "48"
        parts = client.get(f"{base}/script").json()
        assert "core.std.Crop" in parts["script"] and parts["body"][0].startswith("clip = core.std.Crop")
        assert (
            not parts["custom"] and parts["script"] == "\n".join(parts["head"] + parts["body"] + parts["tail"]) + "\n"
        )
        checked = client.get(f"{base}/check").json()
        assert checked["ok"] and checked["info"]["frames"] == 48 and checked["info"]["format"] == "YUV420P8"

        def run(custom):
            video = client.get(f"/api/jobs/{job_id}").json()["spec"]["video"] | {"custom": custom}
            client.patch(f"/api/jobs/{job_id}", json={"video": video})
            return client.get(f"{base}/check").json()

        head = len(parts["head"])
        bad = run("clip = src\nclip = core.std.Crop(clip, left=1000)")  # wider than the clip
        assert not bad["ok"] and bad["line"] == head + 2 and "Crop" in bad["error"]
        assert client.get(f"{base}/info").status_code == 422
        assert client.get(f"{base}/info").json()["detail"].startswith(f"Line {head + 2}: ")
        assert run("clip = src[:10]\nclip = (")["line"] == head + 2  # a syntax error
        not_a_clip = run("clip = 1")  # fails in the generated tail (the depth conversion)
        assert not_a_clip["line"] > head + 1 and "the body must leave a video clip" in not_a_clip["error"]
        assert client.get(f"{base}/script").json()["custom"]
        assert run("clip = src[5:15]")["info"]["frames"] == 10


def test_the_page_is_never_served_stale(tmp_path):
    """index.html says no-cache, so a desktop window shows a new build on its next load."""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html>", encoding="utf-8")
    app = create_app(
        ServerSettings(data_dir=tmp_path / "data", roots=[tmp_path], frontend_dir=dist),
        APP,
        services=Services(probe=fake_probe, run=FakeRun()),
        setup_vapoursynth=False,
    )
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        for path in ("/", "/queue"):
            r = client.get(path)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_extra_muxer_arguments_warn_once_the_container_changes(tmp_path):
    """The server saves the container a job's extra muxer arguments were typed for (mux.extra_container, never the
    client's); a job whose container then changes warns, until the arguments change or the container goes back."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        get = lambda: client.get(f"/api/jobs/{job}").json()
        warned = lambda: [i for i in get()["issues"] if i["code"] == "mux.extra_container"]
        mux = get()["spec"]["mux"]
        client.patch(
            f"/api/jobs/{job}", json={"mux": mux | {"extra": "--split parts:00:10:00", "extra_container": "mp4"}}
        )
        assert get()["spec"]["mux"]["extra_container"] == mux["container"] and warned() == []
        client.post("/api/jobs/apply", json={"ids": [job], "container": "mp4"})  # the batch panel
        [issue] = warned()
        assert (issue["severity"], issue["tab"]) == ("warn", "output")
        assert issue["message"] == (
            "The extra arguments were typed for MKV (mkvmerge), but the container is now MP4 (MP4Box). Change or clear them"
        )
        client.patch(f"/api/jobs/{job}", json={"container": "mkv"})  # back
        assert warned() == []
        client.patch(f"/api/jobs/{job}", json={"mux": get()["spec"]["mux"] | {"container": "mp4"}})  # the Output tab
        assert warned()
        client.patch(f"/api/jobs/{job}", json={"mux": get()["spec"]["mux"] | {"extra": "-split 600"}})  # typed again
        assert get()["spec"]["mux"]["extra_container"] == "mp4" and warned() == []
        client.patch(f"/api/jobs/{job}", json={"mux": get()["spec"]["mux"] | {"extra": ""}})
        assert get()["spec"]["mux"]["extra_container"] is None

        # saved before the container was kept: never warns
        client.patch(f"/api/jobs/{job}", json={"mux": get()["spec"]["mux"] | {"extra": "-x"}})
        entry = client.app.state.queue.get(job)
        entry.spec.mux = replace(entry.spec.mux, extra_container=None)
        client.patch(f"/api/jobs/{job}", json={"container": "mkv"})
        assert warned() == []


def test_a_template_brings_the_container_its_extra_arguments_were_typed_for(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        typed = to_json(Template(mux=MuxSettings(container="mp4", extra="-x", extra_container="mkv")))
        job = add(client, tmp_path, template=typed)[0]
        job = wait_for(client, job, "ready", "warn", "blocked")  # blocked: the source's PGS can't go into MP4
        assert job["spec"]["mux"]["extra_container"] == "mkv"
        assert "mux.extra_container" in [i["code"] for i in job["issues"]]


def test_saving_a_template_keeps_the_container_its_extra_arguments_were_typed_for(tmp_path):
    with make_client(tmp_path) as client:
        data = to_json(Template(mux=MuxSettings(container="mp4", extra="-inter 500", extra_container="mkv")))

        def save(**mux):
            client.put("/api/presets/template/T", json=data | {"mux": data["mux"] | mux})
            [saved] = [t["data"]["mux"] for t in client.get("/api/presets").json()["template"] if t["name"] == "T"]
            return saved["extra_container"]

        assert save() == "mp4"  # new: typed for its container (the client's value is ignored)
        assert save(container="mkv", extra_container=None) == "mp4"  # the same arguments: kept
        assert save(container="mkv", extra="-split 600") == "mkv"  # typed again
        assert save(extra="") is None


class MissingPlugin:
    """A preview whose scripts fail on a source filter plugin that isn't installed (FFMS2, the default)."""

    def has(self, *_args, **_kwargs) -> bool:
        return True  # loaded: no index needed

    def check(self, *_args, **_kwargs):
        raise ScriptError(
            "AttributeError: No attribute with the name ffms2 exists. Did you mistype a plugin namespace or forget to "
            "install a plugin?",
            3,
        )

    frame = info = check


def test_the_video_tab_names_a_missing_plugin_above_the_raw_error(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        client.app.state.preview = MissingPlugin()
        checked = client.get(f"/api/jobs/{job}/video/check").json()
        assert checked["hint"] == (
            "VapourSynth can't find the FFMS2 plugin, which the Source filter needs. Install it, or choose another "
            "Source filter."
        )
        assert checked["error"].startswith("AttributeError: No attribute with the name ffms2") and checked["line"] == 3
        frame = client.get(f"/api/jobs/{job}/video/frame")
        assert frame.status_code == 422
        assert frame.json()["detail"] == f"{checked['hint']}\n\nLine 3: {checked['error']}"


def test_removal_preview_marks_each_job_remove_keeps(tmp_path):
    """A queued job and one running a test encode or CRF search are kept by remove(), so the preview says so."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        entry = client.app.state.queue.get(job)
        kept = (
            "Kept with its work folder: the job is queued or running, indexing, or running a test encode or CRF search"
        )
        preview = lambda: client.post("/api/jobs/removal-preview", json={"ids": [job]}).json()["folders"][0]
        assert preview()["error"] == ""
        entry.sampling = True
        try:
            assert preview()["error"] == kept
            assert client.post("/api/jobs/remove", json={"ids": [job]}).json()["removed"] == []
        finally:
            entry.sampling = False
        entry.queued = True
        try:
            assert preview()["error"] == kept
        finally:
            entry.queued = False


def test_manual_cleanup_keeps_work_on_archive_failure(tmp_path, monkeypatch):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        folder = work_dir(tmp_path / "src/Show.S01E01.mkv")
        folder.mkdir(exist_ok=True)
        (folder / "videoforge.log").write_text("keep me")
        preview = client.post("/api/jobs/removal-preview", json={"ids": [job]}).json()["folders"]
        assert preview == [{"id": job, "path": str(folder), "bytes": 7, "error": ""}]

        def fail(*args):
            raise OSError("archive unavailable")

        monkeypatch.setattr("videoforge.core.workdir.keep_records", fail)
        response = client.post("/api/jobs/remove", json={"ids": [job], "work_dirs": True}).json()
        assert response["deleted"] == []
        assert "archive unavailable" in response["kept"][str(folder)]
        assert (folder / "videoforge.log").read_text() == "keep me"


def test_undo_removal_restores_edits_and_order(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02", "S01E03")
    with make_client(tmp_path) as client:
        ids = add(client, tmp_path)
        for job in ids:
            wait_for(client, job, "ready", "warn")
        client.patch(f"/api/jobs/{ids[1]}", json={"label": "custom"})
        client.post("/api/jobs/remove", json={"ids": ids[:2]})
        response = client.post("/api/jobs/restore", json={"ids": ids[:2]})
        assert set(response.json()["restored"]) == set(ids[:2])
        assert [j["id"] for j in client.get("/api/jobs").json()] == ids
        assert client.get(f"/api/jobs/{ids[1]}").json()["spec"]["label"] == "custom"
        assert client.post("/api/jobs/restore", json={"ids": ids[:2]}).json() == {"restored": []}


def test_default_start_runs_only_queued_jobs(tmp_path):
    make_files(tmp_path)
    runner = FakeRun()
    with make_client(tmp_path, run=runner) as client:
        first = add(client, tmp_path)[0]
        wait_for(client, first, "ready", "warn")
        q = client.app.state.queue
        assert q.start_targets() == []
        client.post("/api/queue/start", json={})  # nothing queued: nothing runs
        q.wait(5)
        assert runner.runs == []
        client.post("/api/queue/enqueue", json={"ids": [first]})
        client.post("/api/queue/start", json={})
        q.wait(5)
        wait_for(client, first, "done")
        client.post("/api/queue/enqueue", json={"ids": [first]})
        wait_for(client, first, "queued")
        client.post("/api/queue/dequeue", json={"ids": [first]})
        wait_for(client, first, "done")  # unqueued again, it shows its last result
        make_files(tmp_path, "S01E02")
        second = add(client, tmp_path, sources=[str(tmp_path / "src/Show.S01E02.mkv")])[0]
        wait_for(client, second, "ready", "warn")
        assert q.start_targets() == [] and q.start_targets([]) == []
        client.post("/api/queue/enqueue", json={"ids": [second]})
        assert [e.id for e in q.start_targets()] == [second]
        client.post("/api/queue/start", json={})
        q.wait(5)
        assert runner.runs == ["Show.S01E01.mkv", "Show.S01E02.mkv"]
        client.post("/api/queue/start", json={"ids": [first]})
        q.wait(5)
        assert runner.runs[-1] == "Show.S01E01.mkv" and len(runner.runs) == 3
        for status in (JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.INVALID):
            q.get(first).state.status = status
            assert q.start_targets() == []
            assert q.enqueue() == []
            assert q.start_targets([first]) == [q.get(first)]


def test_reimport_preserves_existing_job_unless_explicitly_replaced(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        client.patch(f"/api/jobs/{job}", json={"label": "custom"})
        preview = client.post("/api/match", json={"sources": [str(tmp_path / "src")]}).json()
        assert preview["jobs"][0]["existing_id"] == job
        assert add(client, tmp_path) == []
        assert client.get(f"/api/jobs/{job}").json()["spec"]["label"] == "custom"
        client.post("/api/queue/enqueue", json={"ids": [job]})
        assert add(client, tmp_path, replace_existing=[job]) == []
        client.post("/api/queue/dequeue", json={"ids": [job]})
        replacement = add(client, tmp_path, replace_existing=[job])[0]
        assert replacement != job
        assert client.get(f"/api/jobs/{job}").status_code == 404
        assert client.get(f"/api/jobs/{replacement}").json()["spec"]["label"] == ""
        assert add(client, tmp_path, replace_existing=[job]) == []  # stale preview cannot replace new edits


def test_duplicate_makes_a_variant_of_the_job(tmp_path):
    """A copy right after the job, with its settings and finished steps and a label of its own, so the two write
    different files and share one source lock. Copies get v2, v3...; a labelled job's get its label -2, -3..."""
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        one, two = add(client, tmp_path)
        for job in (one, two):
            wait_for(client, job, "ready", "warn")
        q = client.app.state.queue
        encoder = client.get(f"/api/jobs/{one}").json()["spec"]["encoder"] | {"crf": 20}
        client.patch(f"/api/jobs/{one}", json={"encoder": encoder})
        q.get(one).state.steps["script"] = StepRecord("script", "abc")
        [copy] = client.post("/api/jobs/duplicate", json={"ids": [one]}).json()["added"]
        assert [j["id"] for j in client.get("/api/jobs").json()] == [one, copy, two]
        job = wait_for(client, copy, "ready", "warn")
        original = client.get(f"/api/jobs/{one}").json()
        assert job["spec"]["label"] == "v2" and job["spec"]["encoder"] == original["spec"]["encoder"]
        assert job["spec"]["inputs"] == original["spec"]["inputs"]
        assert set(q.get(copy).state.steps) == {"script"} and q.get(copy).state.steps is not q.get(one).state.steps
        assert q.get(copy).source_lock is q.get(one).source_lock
        assert q.get(copy).source_lock is not q.get(two).source_lock

        [third] = client.post("/api/jobs/duplicate", json={"ids": [copy]}).json()["added"]
        assert client.get(f"/api/jobs/{third}").json()["spec"]["label"] == "v3"
        client.patch(f"/api/jobs/{two}", json={"label": "dubbed"})
        [dub] = client.post("/api/jobs/duplicate", json={"ids": [two]}).json()["added"]
        assert client.get(f"/api/jobs/{dub}").json()["spec"]["label"] == "dubbed-2"
        assert wait_for(client, dub, "ready", "warn")["status"] != "blocked"
    with make_client(tmp_path) as client:  # kept across a restart, still sharing the lock
        q = client.app.state.queue
        assert [e.id for e in q.entries()] == [one, copy, third, two, dub]
        assert q.get(one).source_lock is q.get(copy).source_lock is q.get(third).source_lock


def test_undo_removal_beside_a_variant(tmp_path):
    """A removed job comes back beside another job on its source; writing the same file blocks it."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        [one] = add(client, tmp_path)
        wait_for(client, one, "ready", "warn")
        [copy] = client.post("/api/jobs/duplicate", json={"ids": [one]}).json()["added"]
        wait_for(client, copy, "ready", "warn")
        client.post("/api/jobs/remove", json={"ids": [copy]})
        client.patch(f"/api/jobs/{one}", json={"label": "v2"})
        assert client.post("/api/jobs/restore", json={"ids": [copy]}).json()["restored"] == [copy]
        assert wait_for(client, copy, "blocked")
        assert client.app.state.queue.get(copy).source_lock is client.app.state.queue.get(one).source_lock


def test_variants_never_index_while_one_runs(tmp_path):
    """The jobs on one source share its work folder: the lane holds a variant back while another runs (Index now
    too), and a run waits for a variant's index to finish before it starts."""
    make_files(tmp_path)
    indexer = FakeIndexer(hold=["Show.S01E01.mkv"])
    run = FakeRun(block=True)
    with make_client(tmp_path, run=run, runner=indexer) as client:
        [one] = add(client, tmp_path)
        wait_for(client, one, "ready", "warn")
        [copy] = client.post("/api/jobs/duplicate", json={"ids": [one]}).json()["added"]
        wait_for(client, copy, "ready", "warn")

        client.post("/api/queue/start", json={"ids": [one]})
        wait_for(client, one, "running")
        client.post("/api/queue/index", json={"ids": [copy], "first": True})
        time.sleep(0.3)
        assert client.get(f"/api/jobs/{copy}").json()["index_held"] and indexer.calls == []
        client.post("/api/queue/cancel")
        indexer.wait(1)
        wait_for(client, copy, "indexing")

        client.post("/api/queue/start", json={"ids": [one]})
        wait_for(client, one, "running")
        time.sleep(0.3)
        assert run.runs == ["Show.S01E01.mkv"]  # the second run waits for the index
        assert any("Waiting for Show.S01E01.mkv (v2)" in line for line in client.app.state.queue.get(one).log)
        indexer.gates["Show.S01E01.mkv"].set()
        wait_for(client, copy, "ready", "warn")
        end = time.monotonic() + 5
        while len(run.runs) < 2:
            assert time.monotonic() < end, "the run never started"
            time.sleep(0.01)
        client.post("/api/queue/cancel")
        wait_for(client, one, "cancelled")


def test_a_done_job_keeps_the_work_folder_a_variant_uses(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path, run=EncodingRun()) as client:
        [one] = add(client, tmp_path)
        wait_for(client, one, "ready", "warn")
        [copy] = client.post("/api/jobs/duplicate", json={"ids": [one]}).json()["added"]
        wait_for(client, copy, "ready", "warn")
        client.put("/api/config", json={"delete_work_dir": True})
        client.post("/api/queue/start", json={"ids": [one]})
        wait_for(client, one, "done")
        client.app.state.queue.wait(5)
        assert (tmp_path / "src" / "Show.S01E01.mkv_tmp" / "main" / "video.264").is_file()
        lines = client.get(f"/api/jobs/{one}/log").json()["lines"]
        assert "Work folder kept: Show.S01E01.mkv (v2) uses it too" in lines


def test_output_folders(tmp_path):
    """New jobs remembers the folders used (newest first), keeps pinned ones, and the default must stay pinned."""
    with make_client(tmp_path) as client:
        s = client.get("/api/settings").json()
        assert s["output_folders"] == [] and s["output_default"] == ""

        put = client.put(
            "/api/settings",
            json={
                "output_folders": [
                    {"path": "/out/1080p", "pinned": True},
                    {"path": "/OUT/1080P", "pinned": False},  # a duplicate by case
                    {"path": "/out/2160p", "pinned": True},
                    {"path": "", "pinned": True},
                    "junk",
                ],
                "output_default": "/out/2160p",
            },
        ).json()
        assert [f["path"] for f in put["output_folders"]] == ["/out/1080p", "/out/2160p"]
        assert put["output_default"] == "/out/2160p"

        # Unpinning the default drops it.
        unpinned = client.put(
            "/api/settings",
            json={"output_folders": [{"path": "/out/1080p", "pinned": True}, {"path": "/out/2160p"}]},
        ).json()
        assert unpinned["output_default"] == ""

        assert client.put("/api/settings", json={"output_folders": "x"}).status_code == 422
        assert client.put("/api/settings", json={"output_default": 3}).status_code == 422


def test_where_new_files_go_is_kept_per_profile(tmp_path):
    extract = {"where": "folder", "folder": "/out", "chapters": "ogm", "overwrite": True}
    with make_client(tmp_path) as client:
        first = client.get("/api/profiles").json()["active"]
        s = client.get("/api/settings").json()
        assert s["output_beside_source"] is None and s["extract_options"] is None  # until chosen
        client.put("/api/settings", json={"output_beside_source": True})
        s = client.put("/api/settings", json={"extract_options": extract}).json()
        assert s["output_beside_source"] is True and s["extract_options"] == extract
        for bad in (
            {"output_beside_source": "yes"},
            {"extract_options": None},
            {"extract_options": extract | {"where": "elsewhere"}},
            {"extract_options": extract | {"extra": 1}},
        ):
            assert client.put("/api/settings", json=bad).status_code == 422
        other = client.post("/api/profiles", json={"name": "Other"}).json()["profiles"][1]["id"]
        client.post(f"/api/profiles/{other}/activate")
        s = client.get("/api/settings").json()
        assert s["output_beside_source"] is None and s["extract_options"] is None
        client.post(f"/api/profiles/{first}/activate")
        assert client.get("/api/settings").json()["extract_options"] == extract


def test_recent_dirs_keep_the_newest_folders_picked_from(tmp_path):
    from videoforge.server import recent_dirs

    with make_client(tmp_path) as client:
        assert client.get("/api/settings").json()["recent_dirs"] == []
        client.put("/api/settings", json={"recent_dir": "/media"})
        client.put("/api/settings", json={"recent_dir": "/out"})
        assert client.put("/api/settings", json={"recent_dir": "/MEDIA"}).json()["recent_dirs"] == ["/MEDIA", "/out"]
        for i in range(recent_dirs.MAX + 3):
            client.put("/api/settings", json={"recent_dir": f"/d{i}"})
        got = client.get("/api/settings").json()["recent_dirs"]
        assert len(got) == recent_dirs.MAX and got[0] == f"/d{recent_dirs.MAX + 2}"
        assert client.put("/api/settings", json={"recent_dirs": ["/a", "/A", "", 3]}).json()["recent_dirs"] == ["/a"]
        for bad in ({"recent_dir": ""}, {"recent_dir": 3}, {"recent_dirs": "x"}):
            assert client.put("/api/settings", json=bad).status_code == 422


def test_an_output_folder_set_in_the_queue_is_remembered(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn")
        one, two = str(tmp_path / "encodes"), str(tmp_path / "other")
        client.patch(f"/api/jobs/{job}", json={"output_dir": one})
        client.post("/api/jobs/apply", json={"ids": [job], "output_dir": two})
        paths = [f["path"] for f in client.get("/api/settings").json()["output_folders"]]
        assert paths[:2] == [two, one]
        client.patch(f"/api/jobs/{job}", json={"output_dir": None})  # clearing it remembers nothing
        assert [f["path"] for f in client.get("/api/settings").json()["output_folders"]][:2] == [two, one]


def test_each_browse_remembers_its_own_folder(tmp_path):
    """last_dirs keeps a folder per kind of Browse (New jobs' Sources, Output folder...); a PUT changes only the kinds
    it names, and last_dir stays the shared one."""
    with make_client(tmp_path) as client:
        assert client.get("/api/settings").json()["last_dirs"] == {}
        client.put("/api/settings", json={"last_dir": "/media", "last_dirs": {"sources": "/media"}})
        s = client.put("/api/settings", json={"last_dir": "/out", "last_dirs": {"output": "/out"}}).json()
        assert s["last_dirs"] == {"sources": "/media", "output": "/out"}
        assert s["last_dir"] == "/out"
        for bad in ("x", {"sources": 3}, ["sources"]):
            assert client.put("/api/settings", json={"last_dirs": bad}).status_code == 422
        assert client.get("/api/settings").json()["last_dirs"] == {"sources": "/media", "output": "/out"}


def test_output_folders_remember():
    from videoforge.server.output_folders import MAX_RECENT, clean, remember

    folders = clean([{"path": "P", "pinned": True}])
    for i in range(MAX_RECENT + 3):
        folders = remember(folders, f"R{i}")
    recent = [f["path"] for f in folders if not f["pinned"]]
    assert len(recent) == MAX_RECENT and recent[0] == f"R{MAX_RECENT + 2}"
    assert remember(folders, "p") == folders  # a pinned folder stays where it is
    again = remember(folders, recent[-1].lower())
    assert [f["path"] for f in again if not f["pinned"]][0].lower() == recent[-1].lower()


def test_a_batch_overrides_auto_index_and_auto_crop(tmp_path):
    indexer = FakeIndexer()
    with make_client(tmp_path, detect_crop=lambda spec: Crop(0, 20, 0, 22), runner=indexer) as client:
        assert client.get("/api/config").json()["auto_index"] is False  # the setting stays off throughout

        def added(name, **extra):
            make_files(tmp_path, name)
            ids = add(client, tmp_path, **extra)
            return wait_for(client, ids[-1], "ready", "warn", "blocked")

        job = added("S01E01", auto_index=True)
        assert job["indexed"] and job["spec"]["video"]["crop"]["top"] == 0
        job = added("S01E02", auto_index=True, auto_crop=True)
        assert job["indexed"] and job["spec"]["video"]["crop"]["top"] == 20
        job = added("S01E03")  # absent: the setting (off)
        assert not job["indexed"] and job["spec"]["video"]["crop"]["top"] == 0
        r = client.post(
            "/api/jobs", json={"sources": [str(tmp_path / "src")], "rule_set": "manual", "auto_crop": "yes"}
        )
        assert r.status_code == 422


def test_auto_index_and_auto_crop_are_separate_options(tmp_path):
    indexer = FakeIndexer()
    with make_client(tmp_path, detect_crop=lambda spec: Crop(0, 20, 0, 22), runner=indexer) as client:
        config = client.get("/api/config").json()
        assert config["auto_index"] is False and config["auto_crop"] is False  # the tests' default; the app's is on

        def added(name):
            make_files(tmp_path, name)
            ids = add(client, tmp_path)
            return wait_for(client, ids[-1], "ready", "warn", "blocked")

        job = added("S01E01")
        assert not job["indexed"] and job["spec"]["video"]["crop"]["top"] == 0
        assert client.put("/api/config", json={"auto_index": True}).json()["auto_index"] is True
        job = added("S01E02")
        assert job["indexed"] and job["spec"]["video"]["crop"]["top"] == 0  # indexed, not cropped
        assert client.put("/api/config", json={"auto_index": False, "auto_crop": True}).json()["auto_crop"] is True
        job = added("S01E03")
        assert job["indexed"] and job["spec"]["video"]["crop"] == {"left": 0, "top": 20, "right": 0, "bottom": 22}


def test_mediainfo_reports_on_the_jobs_own_files_only(tmp_path, monkeypatch):
    from videoforge.server.routes import jobs as job_routes

    monkeypatch.setattr(job_routes, "mediainfo_report", lambda path: f"General\nComplete name : {path.name}")
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        [job_id] = add(client, tmp_path)
        source = str(tmp_path / "src" / "Show.S01E01.mkv")
        subs = str(tmp_path / "src" / "Show.S01E01.en.srt")

        report = client.get(f"/api/jobs/{job_id}/mediainfo").json()  # no path: the source
        assert report == {"path": source, "text": "General\nComplete name : Show.S01E01.mkv"}
        assert client.get(f"/api/jobs/{job_id}/mediainfo", params={"path": subs}).json()["path"] == subs
        # Only the job's inputs: not any file the server can see.
        stranger = tmp_path / "other.mkv"
        stranger.write_bytes(b"x")
        assert client.get(f"/api/jobs/{job_id}/mediainfo", params={"path": str(stranger)}).status_code == 404
        assert client.get("/api/jobs/nope/mediainfo").status_code == 404

        # The output a run made is one of its files too.
        client.post("/api/queue/start", json={"ids": [job_id]})
        output = wait_for(client, job_id, "done")["output"]
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_bytes(b"x")
        assert client.get(f"/api/jobs/{job_id}/mediainfo", params={"path": output}).json()["path"] == output

        Path(source).unlink()
        gone = client.get(f"/api/jobs/{job_id}/mediainfo")
        assert gone.status_code == 404 and "Can't find" in gone.json()["detail"]


def test_an_invalid_jobs_issues_say_each_check_once():
    """The failed checks first (the queue row shows the first), then the run's summary of where the file went; a
    job saved before the summary has the checks joined as its error, which isn't shown a second time."""
    from types import SimpleNamespace

    from videoforge.core.job import JobState
    from videoforge.core.models import Issue, Severity
    from videoforge.server.views import issues

    checks = [Issue(Severity.BLOCK, "name.dual", "Name must not mention dual audio: X"), Issue(Severity.WARN, "a", "w")]

    def shown(error: str) -> list[str]:
        state = JobState(status=JobStatus.INVALID, error=error, issues=checks)
        return [i.code for i in issues(SimpleNamespace(probe_error="", state=state, plan=None))]

    assert shown("1 output check failed. The file is kept as X.unpublished-1a2b3c4d.mkv instead of X.mkv") == [
        "output.name.dual",
        "run.invalid",
        "output.a",
    ]
    assert shown("Name must not mention dual audio: X") == ["output.name.dual", "output.a"]  # saved before


@pytest.mark.parametrize(
    ("code", "tab"),
    [
        ("audio.none", "audio"),
        ("audio.delay", "audio"),
        ("tools.dee_split", "audio"),
        ("subs.language", "subs"),
        ("subs.burn_many", "subs"),
        ("video.interlaced", "video"),
        ("video.field", "video"),
        ("video.field_kind", "video"),
        ("video.field_order", "video"),
        ("video.field_unneeded", "video"),
        ("video.pulldown_filter", "video"),
        ("hdr.dv_bake_bs", "video"),
        ("hdr.dv_custom", "video"),
        ("video.option_unknown", "encoder"),
        ("video.target_small", "encoder"),
        ("hdr.depth", "encoder"),
        ("hdr.dv_x264", "encoder"),
        ("hdr.hdr10plus_depth", "encoder"),
        ("tools.missing", "tools"),
        ("hdr.dv_second_track", "tools"),
        ("hdr.dv_el", "tools"),
        ("hdr.svt_build", "tools"),
        ("mux.mp4_subs", "output"),
        ("name.token", "output"),
        ("outfile.exists", "output"),
        ("run.failed", "log"),
        ("run.interrupted", "log"),
        ("probe", None),
        ("input.no_video", None),
        ("sync.video_start", None),
        ("pair.encoding", None),
        ("output.name.dual", None),  # an output check: the run's, not a setting's
        ("output.hdr.dv_missing", None),
        ("house.track_count", None),  # a plugin rule set's own
    ],
)
def test_each_issue_names_the_tab_where_it_is_fixed(code, tab):
    from videoforge.server.views import issue_tab

    assert issue_tab(code) == tab


def test_add_leaves_out_unticked_subtitles(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        drop = str(tmp_path / "src" / "Show.S01E01.en.srt")
        first, second = add(client, tmp_path, exclude_subtitles=[drop])
        assert client.get(f"/api/jobs/{first}").json()["spec"]["inputs"]["subtitles"] == []
        assert client.get(f"/api/jobs/{second}").json()["spec"]["inputs"]["subtitles"] == [
            str(tmp_path / "src" / "Show.S01E02.en.srt")
        ]
        bad = client.post("/api/jobs", json={"sources": [str(tmp_path / "src")], "exclude_subtitles": "x"})
        assert bad.status_code == 422


def test_adding_never_resolves_a_path(tmp_path, monkeypatch):
    """Finding a source's queued job compared every queued source resolved, for every new one: seconds on a share."""
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        add(client, tmp_path)
        monkeypatch.setattr(Path, "resolve", lambda self, strict=False: pytest.fail(f"resolved {self}"))
        preview = client.post("/api/match", json={"sources": [str(tmp_path / "src")]}).json()
        assert all(j["existing_id"] for j in preview["jobs"])  # still found, by text
        assert client.post("/api/jobs", json={"sources": [str(tmp_path / "src")]}).json()["added"] == []


def test_the_job_view_carries_the_field_scan(tmp_path):
    """A source stored as fields: no report until the index lane has scanned it; then its verdict, the issue it
    gives (in place of MediaInfo's) and what Apply sets."""
    from videoforge.core.video import fieldscan as fs

    make_files(tmp_path, "S01E01", "S01E02")
    work = tmp_path / "src" / "Show.S01E02.mkv_tmp"
    work.mkdir()
    report = fs.FieldScan(
        verdict=fs.Verdict.TELECINE, order="tff", stream_order="tff", frames=43038, fps_num=30000, fps_den=1001,
        moving=19954, combed=7291, left_tff=0, left_bff=7115, fallback=0, cadence=0.99, jitter=None, strip="TT.T",
    )  # fmt: skip
    (work / fs.REPORT).write_text(fs.to_json(report), encoding="utf-8")
    with make_client(tmp_path, probe=interlaced_probe) as client:
        first, second = add(client, tmp_path, auto_index=False)
        unscanned = wait_for(client, first, "ready", "warn")
        assert unscanned["field_scan"] == {"report": None}
        assert "video.interlaced" in [i["code"] for i in unscanned["issues"]]
        job = wait_for(client, second, "ready", "warn")
        scan = job["field_scan"]
        assert scan["report"]["verdict"] == "telecine" and scan["summary"] == "Telecined film, top field first"
        assert scan["fix"]["step"]["name"] == "Field scan: IVTC" and not scan["fix"]["applied"]
        assert (scan["fix"]["pulldown"], scan["fix"]["source_filter"]) == (False, "ffms2")
        codes = {i["code"]: i["tab"] for i in job["issues"]}
        assert codes.get("video.field") == "video" and "video.interlaced" not in codes
        video = job["spec"]["video"]
        video["filters"] = [scan["fix"]["step"], *video["filters"]]
        saved = client.patch(f"/api/jobs/{second}", json={"video": video})
        assert saved.status_code == 200, saved.text
        job = wait_for(client, second, "ready", "warn")
        assert job["field_scan"]["fix"]["applied"] and "video.field" not in [i["code"] for i in job["issues"]]


class FakeScanner:
    """The index lane's runner for a source stored as fields: the index, then the field scan, which waits for
    `gate` (or a cancel) and writes a telecine report."""

    def __init__(self):
        self.calls: list[str] = []
        self.gate = threading.Event()

    def __call__(self, argvs, log, cancel=None):
        from videoforge.core.video import fieldscan as fs

        argv = [str(a) for a in argvs[-1]]
        if "videoforge.core.video.fieldscan" in argv:
            self.calls.append("scan")
            while not self.gate.is_set():
                if cancel is not None and cancel.cancelled:
                    raise Cancelled()
                time.sleep(0.01)
            report = fs.FieldScan(
                verdict=fs.Verdict.TELECINE, order="tff", stream_order="tff", frames=43038, fps_num=30000,
                fps_den=1001, moving=19954, combed=7291, left_tff=0, left_bff=7115, fallback=0, cadence=0.99,
                jitter=None, strip="TT.T",
            )  # fmt: skip
            Path(argv[-1]).write_text(fs.to_json(report), encoding="utf-8")
        else:
            self.calls.append("index")
            Path(argv[-1]).write_bytes(b"index")


def test_the_field_scan_runs_after_the_index_with_the_job_open(tmp_path):
    """The lane indexes the source, then scans its fields as a status of its own (scanning): indexed by then, so
    the preview opens and the job can be edited, but it isn't queued until the scan is done. Stop cancels it."""
    from videoforge.core.video import fieldscan as fs

    make_files(tmp_path)
    runner = FakeScanner()
    with make_client(tmp_path, runner=runner, probe=interlaced_probe) as client:
        (job,) = add(client, tmp_path, auto_index=True)
        scanning = wait_for(client, job, "scanning")
        assert scanning["indexed"] and scanning["field_scan"] == {"report": None}
        queue = client.get("/api/queue").json()
        assert (queue["scanning"], queue["indexing"]) == (job, None)
        saved = client.patch(f"/api/jobs/{job}", json={"qpf": True})
        assert saved.status_code == 200, saved.text
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == []
        runner.gate.set()
        done = wait_for(client, job, "ready", "warn")
        assert done["field_scan"]["report"]["verdict"] == "telecine" and done["spec"]["qpf"]
        assert "video.field" in [i["code"] for i in done["issues"]]
        assert runner.calls == ["index", "scan"]
        e = client.app.state.queue.get(job)
        assert "fieldscan" in e.state.steps and any("index done" in line for line in e.log)

        # Scanned again (the report gone): the index is reused; Stop cancels the scan and says nothing.
        runner.gate.clear()
        (e.spec.work_dir / fs.REPORT).unlink()
        client.post("/api/queue/index", json={"ids": [job], "first": True})
        wait_for(client, job, "scanning")
        for _ in range(500):  # stop once the scan runs
            if runner.calls[-1] == "scan" and len(runner.calls) == 3:
                break
            time.sleep(0.01)
        client.post("/api/queue/index/stop", json={"ids": [job]})
        stopped = wait_for(client, job, "ready", "warn")
        assert runner.calls == ["index", "scan", "scan"]
        assert not stopped["index_error"] and stopped["field_scan"] == {"report": None}


def test_a_templates_field_auto_sets_each_jobs_field_step_from_its_scan(tmp_path):
    """Field: Auto puts the job in the index lane (no auto index needed); it's blocked until the scan is done,
    then the scan's chain is its Field step and the log says so. Applied again with the scan there, it's set at
    once. A Field step chosen by hand while it waits wins."""
    from videoforge.core.video import fieldscan as fs

    make_files(tmp_path)
    runner = FakeScanner()
    template = {"field_mode": "auto", "video": {"filters": [{"category": "field", "name": "Bwdif", "script": "x"}]}}
    with make_client(tmp_path, runner=runner, probe=interlaced_probe) as client:
        (job,) = add(client, tmp_path, template=template)
        waiting = wait_for(client, job, "scanning")
        assert waiting["spec"]["autofield"] and "video.field_auto" in [i["code"] for i in waiting["issues"]]
        assert [f["category"] for f in waiting["spec"]["video"]["filters"]] == ["crop", "resize"]  # not the template's
        assert client.post("/api/queue/enqueue", json={"ids": [job]}).json()["enqueued"] == []
        runner.gate.set()
        done = wait_for(client, job, "ready", "warn")
        assert not done["spec"]["autofield"] and done["field_scan"]["fix"]["applied"]
        assert [f["name"] for f in done["spec"]["video"]["filters"]][0] == "Field scan: IVTC"
        assert not {"video.field", "video.field_auto"} & {i["code"] for i in done["issues"]}
        lines = client.get(f"/api/jobs/{job}/log").json()["lines"]
        assert "Field: Auto: Telecined film, top field first: the Field scan: IVTC step" in lines
        assert runner.calls == ["index", "scan"]

        # Again, with the scan there: set at once, no lane.
        client.patch(f"/api/jobs/{job}", json={"template": {"field_mode": "manual"}})
        assert client.get(f"/api/jobs/{job}").json()["spec"]["video"]["filters"][0]["category"] == "crop"
        again = client.patch(f"/api/jobs/{job}", json={"template": template}).json()
        assert not again["spec"]["autofield"] and again["spec"]["video"]["filters"][0]["name"] == "Field scan: IVTC"
        assert runner.calls == ["index", "scan"]

        # Waiting for a new scan: a Field step by hand meanwhile wins.
        runner.gate.clear()
        (client.app.state.queue.get(job).spec.work_dir / fs.REPORT).unlink()
        client.patch(f"/api/jobs/{job}", json={"template": template})
        waiting = wait_for(client, job, "scanning")
        assert waiting["spec"]["autofield"]
        video = waiting["spec"]["video"]
        video["filters"] = [{"category": "field", "name": "Bwdif", "script": "clip = clip"}, *video["filters"]]
        assert not client.patch(f"/api/jobs/{job}", json={"video": video}).json()["spec"]["autofield"]
        runner.gate.set()
        done = wait_for(client, job, "ready", "warn")
        assert [f["name"] for f in done["spec"]["video"]["filters"]][0] == "Bwdif"
        assert "video.field_kind" in [i["code"] for i in done["issues"]]  # deinterlacing film, as the scan says


def test_clock_reports_this_computers_time_and_offset(tmp_path):
    import time

    body = make_client(tmp_path).get("/api/clock").json()
    assert abs(body["now"] - time.time()) < 5
    assert isinstance(body["utc_offset"], int) and -14 * 60 <= body["utc_offset"] <= 14 * 60
    assert isinstance(body["zone"], str)


def test_ticking_burn_in_on_an_indexed_job_puts_its_extract_in_the_index_lane(tmp_path, monkeypatch):
    import videoforge.server.queue as queue_module

    make_files(tmp_path, "S01E01")
    # the source is indexed; a subtitle to burn isn't extracted until the lane runs
    monkeypatch.setattr(queue_module, "indexed", lambda spec, video, burn: burn is None)
    with make_client(tmp_path) as client:
        [job_id] = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        q = client.app.state.queue
        lane: list[tuple[list[str], bool]] = []
        monkeypatch.setattr(q, "index", lambda ids, first=False, in_order=False: lane.append((list(ids), first)))
        overrides = job["spec"]["overrides"] | {"tracks": {"id:10": {"burn": True}}}
        q.auto_index = False
        client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides})
        assert lane == []  # Settings' auto index off: the preview asks for Index as before
        q.auto_index = True
        client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides})
        assert lane == [([job_id], True)]
        lane.clear()
        client.patch(f"/api/jobs/{job_id}", json={"overrides": job["spec"]["overrides"]})  # untick: nothing to run
        assert lane == []


def test_the_queue_says_which_placed_subtitles_its_work_reads(tmp_path):
    from videoforge.core.video import burn as burn_in
    from videoforge.core.video.settings import Crop

    make_files(tmp_path, "S01E01")
    with make_client(tmp_path) as client:
        [job_id] = add(client, tmp_path)
        job = wait_for(client, job_id, "ready", "warn")
        q = client.app.state.queue
        assert burn_in.in_use == q._placed_in_use
        overrides = job["spec"]["overrides"] | {"tracks": {"id:10": {"burn": True}}}
        client.patch(
            f"/api/jobs/{job_id}",
            json={
                "overrides": overrides,
                "video": job["spec"]["video"] | {"crop": {"left": 0, "top": 140, "right": 0, "bottom": 140}},
            },
        )
        e = q.get(job_id)
        assert e.burn is not None and e.spec.video.crop == Crop(0, 140, 0, 140)
        assert q._placed_in_use() == set()  # idle: free to prune
        e.index_queued = True
        assert q._placed_in_use() == {burn_in.placed(e.burn, e.spec.work_dir, e.spec.video.crop)}


def test_custom_audio_encoders(tmp_path):
    """Saved in Settings, offered with the built-in encodes, encoded by their templates; deleting one blocks the
    jobs that use it; another program than a tool needs [actions] commands."""
    from videoforge.core.custom_audio import register

    make_files(tmp_path)
    flac24 = {
        "id": "flac24",
        "label": "FLAC 24-bit",
        "codec": "flac",
        "suffix": ".flac",
        "commands": ["%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 %output%"],
        "options": [{"key": "level", "label": "Level", "default": "8", "choices": ["5", "8"]}],
    }
    try:
        with make_client(tmp_path) as client:
            cfg = client.get("/api/config").json()
            assert cfg["custom_audio"] == [] and "%filters%" in [m["token"] for m in cfg["audio_macros"]]
            preview = client.post("/api/config/custom-audio/preview", json=flac24).json()
            assert preview["problems"] == [] and "-sample_fmt s32" in preview["commands"][0]
            assert "-i <source>.mkv" in preview["commands"][0] and "-map 0:a:1" in preview["commands"][0]
            other = flac24 | {"commands": ["C:/sox.exe %source% %output%"]}
            assert client.post("/api/config/custom-audio/preview", json=other).json()["problems"]
            bad = client.put("/api/config", json={"custom_audio": [other]})
            assert bad.status_code == 422 and "must start with a tool" in bad.json()["detail"]

            saved = client.put("/api/config", json={"custom_audio": [flac24]}).json()["custom_audio"]
            assert saved[0]["id"] == "flac24" and saved[0]["layouts"][-1] == "7.1"
            listed = {e["id"]: e for e in client.get("/api/config/encoders").json()}
            assert listed["custom:flac24"]["label"] == "FLAC 24-bit" and listed["custom:flac24"]["missing"] == []

            (job_id,) = add(client, tmp_path)
            wait_for(client, job_id, "ready", "warn")
            job = client.get(f"/api/jobs/{job_id}").json()
            key = f"id:{job['plan']['audio'][0]['source']['id']}"
            overrides = job["spec"]["overrides"] | {"tracks": {key: {"action": "custom:flac24"}}}
            job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
            assert job["plan"]["audio"][0]["action"] == "custom:flac24" and job["status"] != "blocked"
            commands = {c["id"]: c["command"] for c in client.get(f"/api/jobs/{job_id}/commands").json()}
            assert "-sample_fmt s32" in commands["audio.1"] and ".flac" in commands["audio.1"]

            client.put("/api/config", json={"custom_audio": []})  # deleted: the job is replanned and blocked
            job = client.get(f"/api/jobs/{job_id}").json()
            assert job["status"] == "blocked" and any(i["code"] == "audio.encoder" for i in job["issues"])
            client.put("/api/config", json={"custom_audio": [flac24]})
        with make_client(tmp_path) as client:  # kept across a restart
            assert [e["id"] for e in client.get("/api/config").json()["custom_audio"]] == ["flac24"]
            assert client.get(f"/api/jobs/{job_id}").json()["status"] != "blocked"
    finally:
        register([])


def test_command_edits(tmp_path):
    """An audio step's command edited before the run; a settings change that alters it drops the edit and the
    job says so."""
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        (job_id,) = add(client, tmp_path)
        wait_for(client, job_id, "ready", "warn")
        job = client.get(f"/api/jobs/{job_id}").json()
        key = f"id:{job['plan']['audio'][0]['source']['id']}"
        overrides = job["spec"]["overrides"] | {"tracks": {key: {"action": "flac"}}}
        client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides})
        commands = {c["id"]: c for c in client.get(f"/api/jobs/{job_id}/commands").json()}
        step = commands["audio.1"]
        assert step["editable"] and step["generated"] is None and len(step["lines"]) == 1
        assert not commands["mux"]["editable"] and "after the video encode" in commands["mux"]["reason"]

        line = step["lines"][0].replace("-compression_level 8", "-compression_level 5")
        bad = client.put(f"/api/jobs/{job_id}/commands/audio.1", json={"lines": ["sox" + line[line.index(" ") :]]})
        assert bad.status_code == 422 and "must still run" in bad.json()["detail"]
        assert client.put(f"/api/jobs/{job_id}/commands/mux", json={"lines": ["x"]}).status_code == 422
        assert client.put(f"/api/jobs/{job_id}/commands/nope", json={"lines": ["x"]}).status_code == 404
        saved = client.put(f"/api/jobs/{job_id}/commands/audio.1", json={"lines": [line]})
        assert saved.status_code == 200 and saved.json()["warnings"] == []
        step = {c["id"]: c for c in client.get(f"/api/jobs/{job_id}/commands").json()}["audio.1"]
        assert "-compression_level 5" in step["command"] and "-compression_level 8" in step["generated"][0]
        assert client.get(f"/api/jobs/{job_id}").json()["spec"]["command_edits"]["audio.1"]["argvs"]

        # the settings change the command: the edit is dropped and the job notes it
        overrides["tracks"][key]["options"] = {"level": "12"}
        job = client.patch(f"/api/jobs/{job_id}", json={"overrides": overrides}).json()
        assert job["spec"]["command_edits"] == {} and job["edits_reset"] == [
            "Encode audio 1: " + job["plan"]["audio"][0]["title"]
        ]
        step = {c["id"]: c for c in client.get(f"/api/jobs/{job_id}/commands").json()}["audio.1"]
        assert "-compression_level 12" in step["command"] and step["generated"] is None
        client.delete(f"/api/jobs/{job_id}/edits-reset")
        assert client.get(f"/api/jobs/{job_id}").json()["edits_reset"] == []

        # a settings change that leaves the command alone keeps it; Reset goes back to VideoForge's
        client.put(f"/api/jobs/{job_id}/commands/audio.1", json={"lines": [step["lines"][0] + " -cutoff 20000"]})
        job = client.patch(f"/api/jobs/{job_id}", json={"output_name": "Renamed"}).json()  # the mux alone
        assert "audio.1" in job["spec"]["command_edits"]
        client.delete(f"/api/jobs/{job_id}/commands/audio.1")
        assert client.get(f"/api/jobs/{job_id}").json()["spec"]["command_edits"] == {}
