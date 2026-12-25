"""A reused video's history: the record of the job that encoded it (core/original.py)."""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
from typing import Any

from videoforge.core.job import JobSpec
from videoforge.core.models import JobInputs
from videoforge.core.original import find_original
from videoforge.core.workdir import WorkLocation

SUMMARY = ["x265 [INFO]: frame I: 19, Avg QP:23.50", "encoded 48 frames in 15.49s"]
T0 = 1_790_000_000.0  # when the encode was written; its run finished 60 s later


def stamp(t: float) -> str:
    return datetime.fromtimestamp(t).astimezone().isoformat()


def write(path: Path, data: bytes, t: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (t, t))
    return path


def made(home: Path, job: Path | None = None, t: float = T0, summary: list[str] | None = SUMMARY) -> tuple[Path, Path]:
    """A finished VideoForge encode: (the raw encode, the muxed output), with its record in the job's folder."""
    job = job or home / "Show.mkv_tmp" / "main"
    raw = write(job / "video.265", b"raw", t)
    output = write(home / "out" / "Show.mkv", b"muxed video", t + 50)
    record(job, output, {"encoded": True, "encode": str(raw), "encoder_summary": summary}, t + 60)
    return raw, output


def record(job: Path, output: Path, video: dict[str, Any], finished: float) -> Path:
    st = output.stat()
    doc = {
        "v": 1,
        "run": {"status": "done", "finished": stamp(finished)},
        "source": {"path": "Show.mkv", "name": "Show.mkv", "size": 5},
        "output": {"path": str(output), "name": output.name, "size": st.st_size, "modified": stamp(st.st_mtime)},
        "video": video,
    }
    job.mkdir(parents=True, exist_ok=True)
    path = job / f"{output.name}.videoforge.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def reuse(home: Path, encode: Path, location: WorkLocation | None = None) -> JobSpec:
    return JobSpec(inputs=JobInputs(home / "Show.mkv", encode, []), rule_set="manual", work_location=location)


def test_a_raw_encode_is_found_by_the_record_in_its_folder(tmp_path):
    raw, _ = made(tmp_path)
    found = find_original(reuse(tmp_path / "elsewhere", raw))
    assert found is not None
    assert found["encoded"] is True and found["encoder_summary"] == SUMMARY
    assert found["source"]["name"] == "Show.mkv" and found["finished"] == stamp(T0 + 60)
    assert found["record"] == str(raw.parent / "Show.mkv.videoforge.json")


def test_a_moved_work_folder_still_knows_its_encode(tmp_path):
    raw, _ = made(tmp_path / "old")
    (tmp_path / "old").rename(tmp_path / "new")
    raw = tmp_path / "new" / raw.relative_to(tmp_path / "old")
    assert find_original(reuse(tmp_path, raw)) is not None


def test_a_raw_encode_written_since_is_another_one(tmp_path):
    raw, _ = made(tmp_path)
    os.utime(raw, (T0 + 3600, T0 + 3600))
    assert find_original(reuse(tmp_path, raw)) is None


def test_a_muxed_file_is_found_by_size_and_name_or_time(tmp_path):
    _, output = made(tmp_path)
    assert find_original(reuse(tmp_path, output)) is not None
    renamed = output.rename(tmp_path / "Release.mkv")
    assert find_original(reuse(tmp_path, renamed)) is not None  # its time stays
    os.utime(renamed, (T0 + 9000, T0 + 9000))
    assert find_original(reuse(tmp_path, renamed)) is None  # the size alone is not enough
    other = write(output, b"another file's bytes", T0 + 50)
    assert find_original(reuse(tmp_path, other)) is None  # nor the name


def test_the_kept_records_and_the_global_work_folder_are_searched(tmp_path):
    raw, output = made(tmp_path)
    kept = tmp_path / "data" / "records"
    kept.mkdir(parents=True)
    shutil.copy(raw.parent / "Show.mkv.videoforge.json", kept)
    shutil.rmtree(tmp_path / "Show.mkv_tmp")
    assert find_original(reuse(tmp_path, output)) is None
    assert find_original(reuse(tmp_path, output), kept) is not None

    root = tmp_path / "work"
    for depth in ("Default", "Default/Films"):
        _, output = made(tmp_path / depth, root / depth / "Show.mkv-0123_tmp" / "main")
        assert find_original(reuse(tmp_path / "x", output, WorkLocation(root, "Other"))) is not None
        shutil.rmtree(root)


def test_a_video_reused_again_keeps_its_first_history(tmp_path):
    raw, _ = made(tmp_path)
    first = find_original(reuse(tmp_path, raw))
    second = write(tmp_path / "second" / "Remux.mkv", b"a remux of it", T0 + 500)
    job = tmp_path / "second" / "Audio.mkv_tmp" / "main"
    record(job, second, {"encoded": False, "encode": str(raw), "original": first}, T0 + 510)
    shutil.rmtree(tmp_path / "Show.mkv_tmp")
    assert find_original(reuse(tmp_path, second)) == first


def test_a_reused_video_of_unknown_making_has_no_history(tmp_path):
    encode = write(tmp_path / "video.265", b"raw", T0)
    assert find_original(reuse(tmp_path, encode)) is None
    output = write(tmp_path / "Remux.mkv", b"a remux of it", T0)
    record(tmp_path / "Show.mkv_tmp" / "main", output, {"encoded": False, "encode": str(encode)}, T0 + 10)
    assert find_original(reuse(tmp_path, output)) is None  # nor from a record without the field
    assert find_original(reuse(tmp_path, tmp_path / "gone.265")) is None


def test_records_that_disagree_count_as_none(tmp_path):
    raw, output = made(tmp_path)
    again = {"encoded": True, "encode": str(raw), "encoder_summary": None}
    record(raw.parent, write(tmp_path / "out" / "Show.mp4", b"mp4", T0), again, T0 + 10)
    found = find_original(reuse(tmp_path, raw))
    assert found is not None and found["encoder_summary"] == SUMMARY  # one without statistics doesn't disagree
    again["encoder_summary"] = ["encoded 1 frames"]
    record(raw.parent, tmp_path / "out" / "Show.mp4", again, T0 + 10)
    assert find_original(reuse(tmp_path, raw)) is None
