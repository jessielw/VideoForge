"""The built-in FrameForge plugin: which jobs get indexes, where they go, and the index helper."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from videoforge.core.job import JobStatus
from videoforge.core.video import lwindex
from videoforge.plugins.builtin import frameforge
from videoforge.plugins.loader import load_plugins


def _touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"x")


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, "off"), ("first", "first"), ("ALL", "all"), ("nonsense", "off"), ("off", "off")],
)
def test_mode(value, expected) -> None:
    assert frameforge.mode({} if value is None else {"index": value}) == expected


def test_first_of_season(tmp_path: Path) -> None:
    _touch(
        tmp_path,
        "Show.S01E00.Special.mkv",
        "Show.S01E01.mkv",
        "Show.S01E02.mkv",
        "Show.S02E03.mkv",
        "Show.S02E04.mkv",
        "Show.S02E02.srt",  # not a video: doesn't count
    )
    assert frameforge.first_of_season(tmp_path / "Show.S01E01.mkv", "S01E01")
    assert not frameforge.first_of_season(tmp_path / "Show.S01E02.mkv", "S01E02")
    assert frameforge.first_of_season(tmp_path / "Show.S02E03.mkv", "S02E03")  # the pack has no S02E01/E02
    assert not frameforge.first_of_season(tmp_path / "Show.S02E04.mkv", None)  # falls back to the name
    assert frameforge.first_of_season(tmp_path / "Movie.2020.mkv", None)


def _job(tmp_path: Path, episode: str | None, *, work_dir: bool = True) -> tuple[SimpleNamespace, Path, Path]:
    source_dir, encodes = tmp_path / "downloads", tmp_path / "encodes"
    name = f"Show.{episode}.mkv" if episode else "Movie.mkv"
    _touch(source_dir, name, "Show.S01E01.mkv", "Show.S01E02.mkv")
    source = source_dir / name
    output = encodes / f"Encode.{name}"
    _touch(encodes, output.name)
    work = source_dir / f"{name}_tmp"
    job_dir = work / "main"
    record_path = tmp_path / "record.videoforge.json"
    if work_dir:
        job_dir.mkdir(parents=True)
        record_path = job_dir / f"{output.name}.videoforge.json"
    record = {
        "job": {"episode": episode},
        "source": {"path": str(source)},
        "output": {"path": str(output)},
        "work_dir": str(work),
        "job_dir": str(job_dir),
    }
    record_path.write_text(json.dumps(record), encoding="utf-8")
    event = SimpleNamespace(
        status=JobStatus.DONE, record=record_path, spec=SimpleNamespace(id="job1"), result=None, seconds=1.0
    )
    return event, source, output


def _ctx(index: str | None) -> tuple[SimpleNamespace, list[str]]:
    lines: list[str] = []
    settings = {} if index is None else {"index": index}
    return (
        SimpleNamespace(settings=settings, job_log=lambda _job, line: lines.append(line), log=SimpleNamespace()),
        lines,
    )


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, Path]]:
    calls: list[tuple[Path, Path]] = []

    def fake_build(media: Path, index: Path) -> tuple[bool, str]:
        calls.append((media, index))
        return True, "lsmas index: 100 frames"

    monkeypatch.setattr(frameforge, "build_index", fake_build)
    return calls


def test_off_by_default(tmp_path: Path, built) -> None:
    event, _, _ = _job(tmp_path, "S01E01")
    ctx, lines = _ctx(None)
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    assert built == [] and lines == []


def test_first_episode_gets_both_indexes_where_frameforge_looks(tmp_path: Path, built) -> None:
    event, source, output = _job(tmp_path, "S01E01")
    ctx, lines = _ctx("first")
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    work = source.parent / f"{source.name}_tmp"
    assert built == [(source, work / f"{source.name}.lwi"), (output, work / "main" / f"{output.name}.lwi")]
    assert len(lines) == 2 and all("FrameForge" in line for line in lines)


def test_later_episode_is_skipped_in_first_mode_but_not_in_all(tmp_path: Path, built) -> None:
    event, _, _ = _job(tmp_path, "S01E02")
    ctx, lines = _ctx("first")
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    assert built == [] and "skipped" in lines[0]

    ctx, _ = _ctx("all")
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    assert len(built) == 2


def test_failed_job_and_deleted_work_folder(tmp_path: Path, built) -> None:
    event, _, _ = _job(tmp_path, "S01E01")
    event.status = JobStatus.FAILED
    ctx, _ = _ctx("all")
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    assert built == []

    event, _, _ = _job(tmp_path / "gone", "S01E01", work_dir=False)
    ctx, lines = _ctx("all")
    frameforge.finished(event, ctx)  # type: ignore[arg-type]
    assert built == [] and all("is gone" in line for line in lines)


@pytest.mark.builtin_plugins
def test_builtin_loads_and_a_folder_plugin_can_take_its_id(tmp_path: Path) -> None:
    report = load_plugins(tmp_path / "plugins")
    assert [p.id for p in report.loaded] == ["frameforge"]
    assert report.loaded[0].source.startswith("built-in ")

    folder = tmp_path / "plugins2" / "frameforge"
    folder.mkdir(parents=True)
    (folder / "videoforge-plugin.toml").write_text('id = "frameforge"\nmodule = "my_frameforge"\n', encoding="utf-8")
    (folder / "my_frameforge.py").write_text(
        "from videoforge.plugins import Plugin\nplugin = Plugin(name='Mine')\n", encoding="utf-8"
    )
    report = load_plugins(tmp_path / "plugins2")
    assert [(p.id, p.plugin.name) for p in report.loaded] == [("frameforge", "Mine")]
    assert report.failures[0].id == "frameforge"  # the built-in, refused: its id is taken


def test_size_matches(tmp_path: Path) -> None:
    media = tmp_path / "a.mkv"
    media.write_bytes(b"0123456789")
    index = tmp_path / "a.mkv.lwi"
    index.write_bytes(b"<LSMASHWorksIndexVersion=0.0.3.0>\n<FileSize=10>\n")
    assert lwindex.size_matches(index, media)
    index.write_bytes(b"<LSMASHWorksIndexVersion=0.0.3.0>\n<FileSize=11>\n")
    assert not lwindex.size_matches(index, media)
    assert not lwindex.size_matches(tmp_path / "missing.lwi", media)


def _has_lsmas() -> bool:
    try:
        import vapoursynth as vs

        return hasattr(vs.core, "lsmas")
    except Exception:
        return False


@pytest.mark.skipif(not _has_lsmas(), reason="needs VapourSynth with L-SMASH Works")
def test_lwindex_builds_and_then_keeps_an_index(tmp_path: Path) -> None:
    width, height, frames = 64, 48, 24
    media = tmp_path / "clip.y4m"
    with media.open("wb") as f:
        f.write(f"YUV4MPEG2 W{width} H{height} F24:1 Ip A1:1 C420jpeg\n".encode())
        for n in range(frames):
            f.write(b"FRAME\n" + bytes([n * 8 % 256]) * (width * height) + b"\x80" * (width * height // 2))
    index = tmp_path / "work" / "clip.y4m.lwi"
    index.parent.mkdir()
    command = [sys.executable, "-m", "videoforge.core.video.lwindex", str(media), str(index)]

    first = subprocess.run(command, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    assert f"{frames} frames" in first.stdout
    assert lwindex.size_matches(index, media)
    assert not list(index.parent.glob("*.partial"))

    second = subprocess.run(command, capture_output=True, text=True, check=False)
    assert "already there" in second.stdout


@pytest.mark.builtin_plugins
def test_settings_page_has_a_form_for_it(tmp_path: Path) -> None:
    from dataclasses import replace

    from test_server import APP, make_client

    with make_client(tmp_path) as client:
        item = next(i for i in client.get("/api/plugins").json()["items"] if i["id"] == "frameforge")
        assert [(s["key"], s["type"], s["choices"]) for s in item["settings"]] == [
            ("index", "choice", ["off", "first", "all"])
        ]
        assert item["values"] == {"index": "off"}

        client.app.state.base_config = replace(APP, plugins={"frameforge": {"index": "all"}})  # videoforge.toml's
        item = next(i for i in client.get("/api/plugins").json()["items"] if i["id"] == "frameforge")
        assert item["values"] == {"index": "all"}

        assert client.put("/api/plugins/frameforge/settings", json={"values": {"index": "most"}}).status_code == 422
        saved = client.put("/api/plugins/frameforge/settings", json={"values": {"index": "first"}})
        assert saved.status_code == 200, saved.text
        assert client.app.state.saved.plugin_settings["frameforge"] == {"index": "first"}
    with make_client(tmp_path) as client:  # the next start hands the plugin the saved value
        client.app.state.plugins.wait()
        assert client.app.state.plugin_manager.effective_settings({}, client.app.state.saved.plugin_settings)[
            "frameforge"
        ] == {"index": "first"}


@pytest.mark.parametrize(
    ("code", "stdout", "stderr", "expected"),
    [
        (
            0,
            "lsmas index: 2177 frames\n",
            "Warning: Plugin x.dll already loaded (com.vapoursynth.bestsource)\n",
            (True, "2177 frames"),
        ),
        (0, "lsmas index: already there\n", "", (True, "already there")),
        (
            1,
            "Creating lwi index file 50%\n",
            "Failed to open file\nWarning: Plugin x.dll already loaded\n",
            (False, "Failed to open file"),
        ),
    ],
)
def test_build_index_reports_the_helpers_line(monkeypatch: pytest.MonkeyPatch, code, stdout, stderr, expected) -> None:
    done = subprocess.CompletedProcess([], code, stdout, stderr)
    monkeypatch.setattr(frameforge.subprocess, "run", lambda *_a, **_k: done)
    assert frameforge.build_index(Path("a.mkv"), Path("a.mkv.lwi")) == expected
