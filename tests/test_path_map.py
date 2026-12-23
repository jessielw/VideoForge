"""A job's paths on another machine: mapping them, and every path of a job surviving the trip."""

from __future__ import annotations

from dataclasses import replace
import errno
import json
import os
from pathlib import Path

from conftest import audio, plan_for, source, sub
import pytest

from videoforge.core.execute.mux import MuxSettings
from videoforge.core.execute.process import CancelToken
from videoforge.core.job import JobSpec, JobStatus, OutputPolicy, StepRecord
from videoforge.core.models import AudioCodec, JobInputs, Plan, SubFormat
from videoforge.core.path_map import Access, Incoming, Outgoing, PathMap, PathRule, Unreachable
from videoforge.core.pipeline import run
from videoforge.core.pipeline.run import OutputTarget, existing_output, place
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.video.settings import VideoSettings
from videoforge.core.workdir import WorkLocation, job_dir, work_dir


def mapped(*rules: tuple[str, str], hub_windows: bool, node_windows: bool) -> PathMap:
    return PathMap(Access.MAPPED, tuple(PathRule(*r) for r in rules), node_windows, hub_windows)


@pytest.mark.parametrize(
    ("rules", "hub_windows", "node_windows", "path", "expected"),
    [
        ([("Z:\\media", "/mnt/media")], True, False, "Z:\\media\\tv\\A b.mkv", "/mnt/media/tv/A b.mkv"),
        ([("Z:\\media", "/mnt/media")], True, False, "z:/MEDIA/tv/A.mkv", "/mnt/media/tv/A.mkv"),
        ([("Z:\\", "/mnt/z")], True, False, "Z:\\A.mkv", "/mnt/z/A.mkv"),
        ([("\\\\nas\\media", "/mnt/m")], True, False, "\\\\NAS\\media\\A.mkv", "/mnt/m/A.mkv"),
        ([("/media", "Y:\\")], False, True, "/media/tv/A.mkv", "Y:\\tv\\A.mkv"),
        ([("/media", "\\\\nas\\media")], False, True, "/media/tv/A.mkv", "\\\\nas\\media\\tv\\A.mkv"),
        ([("/media/", "/data")], False, False, "/media/A.mkv", "/data/A.mkv"),
        # the longest rule wins, whatever its place
        ([("Z:\\", "/z"), ("Z:\\tv", "/tv")], True, False, "Z:\\tv\\A.mkv", "/tv/A.mkv"),
        ([("Z:\\tv", "/tv"), ("Z:\\", "/z")], True, False, "Z:\\tv\\A.mkv", "/tv/A.mkv"),
    ],
)
def test_mapped_paths(rules, hub_windows, node_windows, path, expected):
    assert mapped(*rules, hub_windows=hub_windows, node_windows=node_windows).to_node(path) == expected


@pytest.mark.parametrize("path", ["Z:\\mediaplus\\A.mkv", "C:\\A.mkv", "Z:\\media\\..\\A.mkv"])
def test_a_path_outside_the_rules_is_unreachable(path):
    with pytest.raises(Unreachable, match="outside the folders"):
        mapped(("Z:\\media", "/m"), hub_windows=True, node_windows=False).to_node(path)


def test_a_posix_folder_is_case_sensitive():
    with pytest.raises(Unreachable):
        mapped(("/media", "/m"), hub_windows=False, node_windows=False).to_node("/Media/A.mkv")


def test_same_paths_need_the_same_system():
    assert PathMap(Access.SAME, (), True, True).to_node("Z:\\A.mkv") == "Z:\\A.mkv"
    with pytest.raises(Unreachable, match="another system"):
        PathMap(Access.SAME, (), False, True).to_node("Z:\\A.mkv")


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("clip = core.std.Invert(clip)  # a/b", ""),
        ("core.lsmas.LWLibavSource(r'D:\\x\\y.mkv')", "D:\\x\\y.mkv"),
        ('--csv "\\\\nas\\logs\\a.csv"', "\\\\nas\\logs\\a.csv"),
        ("--qpfile C:/x.qpf", "C:/x.qpf"),
        ("--deblock -1:-1 --psy-rd 1.0:0.0", ""),
        ("--zones 0,100,crf=10/200,300,q=20", ""),
    ],
)
def test_a_path_in_text(text, found):
    assert mapped(("Z:\\", "/z"), hub_windows=True, node_windows=False).mentioned(text) == found
    assert PathMap(Access.SAME, (), True, True).mentioned(text) == ""


def a_job(folder: Path, tag: str = "") -> tuple[JobSpec, Plan]:
    src = replace(
        source([audio(AudioCodec.FLAC, "2.0", "ja")], [sub(SubFormat.PGS)], name="Show.S01E01.mkv"),
        path=folder / "in" / "Show.S01E01.mkv",
    )
    ext = sub(SubFormat.SRT, external=str(folder / "in" / "subs" / "Show.S01E01.en.srt"))
    spec = JobSpec(
        inputs=JobInputs(src.path, subtitles=[ext.external_path]),  # type: ignore[list-item, arg-type]
        rule_set="manual",
        output_dir=folder / "out",
        work_tag=tag,
    )
    encode = replace(source(name="video.h264"), path=spec.video_output)
    plan = plan_for(src, encode, external_subs=[ext], chapters=spec.job_dir / "chapters.txt")
    return spec, plan


def travel(spec: JobSpec, plan: Plan, out: Outgoing, into: Incoming) -> tuple[JobSpec, Plan]:
    doc = json.loads(json.dumps({"spec": to_json(out.job("abc123"), out), "plan": to_json(plan, out)}))
    spec = from_json(JobSpec, doc["spec"], into)
    into.job, into.work = spec.job_dir, spec.work_dir
    return spec, from_json(Plan, doc["plan"], into)


def test_a_shared_job_arrives_with_every_path_mapped(tmp_path):
    here, there = tmp_path / "here", tmp_path / "there"
    windows = os.name == "nt"
    out = Outgoing(mapped((str(here), str(there)), hub_windows=windows, node_windows=windows), a_job(here)[0])
    assert out.problems(here / "out" / "Show.S01E01.mkv") == ""
    spec, plan = travel(*a_job(here), out, Incoming())
    want_spec, want_plan = a_job(there, "abc123")
    assert spec == replace(want_spec, id=spec.id)
    assert plan == want_plan
    assert str(here) not in json.dumps(to_json(plan)) + json.dumps(to_json(spec))
    assert spec.work_dir == there / "in" / "Show.S01E01.mkv.abc123_tmp"


def test_a_transferred_job_arrives_in_the_nodes_own_folders(tmp_path):
    here, cache = tmp_path / "here", tmp_path / "cache"
    out = Outgoing(PathMap(Access.TRANSFER), a_job(here)[0])
    assert out.problems(here / "out" / "Show.S01E01.mkv") == ""
    inputs = [cache / "0" / "Show.S01E01.mkv", cache / "1" / "Show.S01E01.en.srt"]
    spec, plan = travel(*a_job(here), out, Incoming(inputs, cache / "out"))
    assert (spec.inputs.source, spec.inputs.subtitles) == (inputs[0], [inputs[1]])
    assert spec.output_dir == cache / "out"
    assert plan.subs[-1].source.external_path == inputs[1]
    assert plan.encode_path == spec.video_output and plan.chapters_path == spec.job_dir / "chapters.txt"
    assert str(here).replace("\\", "\\\\") not in json.dumps(to_json(plan)) + json.dumps(to_json(spec))


def test_problems_name_what_the_node_cant_have(tmp_path):
    spec, _ = a_job(tmp_path)
    windows = os.name == "nt"
    rules = mapped((str(tmp_path / "in"), "/in"), hub_windows=windows, node_windows=False)
    assert "outside the folders" in Outgoing(rules, spec).problems()  # the output folder
    spec.output_dir = tmp_path / "in"
    assert Outgoing(rules, spec).problems() == ""
    spec.video = VideoSettings(custom=f"clip = core.lsmas.LWLibavSource(r'{tmp_path / 'in' / 'x.mkv'}')")
    assert Outgoing(rules, spec).problems().startswith("The custom script names a path")
    spec.video = VideoSettings()
    spec.mux = MuxSettings(extra=f'--attach-file "{tmp_path / "in" / "font.ttf"}"')
    assert Outgoing(rules, spec).problems().startswith("The muxer's extra arguments")


@pytest.mark.parametrize("text", ["<job>/../x", "<out>/a\\..\\b", "<work>/C:x", "<out>//x"])
def test_a_named_path_stays_in_its_folder(tmp_path, text):
    with pytest.raises(ValueError, match="Unexpected path"):
        Incoming((), tmp_path, tmp_path, tmp_path)(text)


# --- the rest of the groundwork for nodes ---------------------------------------------


def test_tagged_work_folders(tmp_path):
    src = tmp_path / "Movie.mkv"
    assert work_dir(src).name == "Movie.mkv_tmp"
    assert work_dir(src, tag="k3x9ab").name == "Movie.mkv.k3x9ab_tmp"
    assert job_dir(src, "", tag="k3x9ab") == work_dir(src, tag="k3x9ab") / "main"
    root = WorkLocation(tmp_path / "work", "Default")
    assert job_dir(src, "", root, "k3x9ab").parent.name == work_dir(src, root.root, "k3x9ab").name
    assert work_dir(src, root.root, "k3x9ab") != work_dir(src, root.root)
    with pytest.raises(ValueError, match="tag"):
        work_dir(src, tag="../x")


def test_a_token_tells_its_listeners():
    token, heard = CancelToken(), []
    token.listen(lambda: heard.append((token.paused, token.cancelled)))
    token.pause()
    token.resume()
    token.set_priority(None)
    token.cancel()
    assert heard == [(True, False), (False, False), (False, False), (False, True)]


def test_existing_output_choices(tmp_path):
    out = tmp_path / "Movie.mkv"
    assert existing_output(OutputPolicy.STOP, OutputTarget(out, None), None) is None
    out.write_bytes(b"x")
    target = OutputTarget(out, run._identity(out))
    stopped, skipped = (existing_output(p, target, None) for p in (OutputPolicy.STOP, OutputPolicy.SKIP))
    assert stopped is not None and stopped[0] is JobStatus.FAILED
    assert skipped is not None and skipped[0] is JobStatus.SKIPPED
    assert existing_output(OutputPolicy.REPLACE, target, None) is None
    own = StepRecord("mux", "", [out])
    own.capture_outputs()
    assert existing_output(OutputPolicy.STOP, target, own) is None


def test_place_never_overwrites_an_unknown_file(tmp_path):
    new, out = tmp_path / "new", tmp_path / "Movie.mkv"
    new.write_bytes(b"new")
    target = OutputTarget(out, None)
    out.write_bytes(b"someone else's")
    with pytest.raises(OSError, match="appeared or changed"):
        place(new, target)
    assert out.read_bytes() == b"someone else's" and new.exists()
    place(new, OutputTarget(out, run._identity(out)))
    assert out.read_bytes() == b"new" and not new.exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows renames")
def test_place_without_hard_links(tmp_path, monkeypatch):
    def refuse(*_a, **_k):
        raise OSError(errno.EOPNOTSUPP, "no links here")

    monkeypatch.setattr(run.os, "link", refuse)
    new, out = tmp_path / "new", tmp_path / "Movie.mkv"
    new.write_bytes(b"new")
    place(new, OutputTarget(out, None))
    assert out.read_bytes() == b"new" and not new.exists()
    new.write_bytes(b"newer")
    monkeypatch.setattr(run, "_identity", lambda _p: None)  # it appeared right after the check
    with pytest.raises(FileExistsError):
        place(new, OutputTarget(out, None))
    assert out.read_bytes() == b"new" and new.exists()
