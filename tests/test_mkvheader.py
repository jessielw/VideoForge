"""Header edit (core/mkvheader.py, Tools page): an MKV's title and track names, languages and flags, read with
mkvmerge -J and written in place by mkvpropedit; the routes."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from test_extract import TOOLS, make_mkv
from test_pgs import MKVMERGE, needs_mkvmerge
from test_server import make_client

from videoforge.core import mkvheader
from videoforge.core.mkvheader import FileEdit, HeaderError, TrackEdit

HEADER_TOOLS = replace(
    TOOLS,
    mkvpropedit=str(Path(MKVMERGE).with_name("mkvpropedit" + Path(MKVMERGE).suffix)) if MKVMERGE else "mkvpropedit",
)


def log(_: str) -> None:
    pass


@needs_mkvmerge
def test_read_gives_title_names_languages_and_every_flag(tmp_path):
    h = mkvheader.read(make_mkv(tmp_path), HEADER_TOOLS.mkvmerge)
    assert h.title == ""
    srt, ass = h.tracks
    assert (srt.number, srt.kind, srt.language, srt.name) == (1, "subtitles", "en", "Full")
    assert (ass.number, ass.language, ass.name) == (2, "ja", "")
    assert srt.flags == {
        "default": True,
        "forced": False,
        "enabled": True,
        "hearing_impaired": False,
        "visual_impaired": False,
        "text_descriptions": False,
        "original": False,
        "commentary": False,
    }


@needs_mkvmerge
def test_write_changes_title_names_languages_and_flags_in_place(tmp_path):
    mkv = make_mkv(tmp_path)
    size = mkv.stat().st_size
    edit = FileEdit(
        title="Show - 01",
        tracks=[
            TrackEdit(1, "subtitles", name="", language="es-419", flags={"forced": True, "hearing_impaired": True}),
            TrackEdit(2, "subtitles", name="Signs & Songs", flags={"default": False, "commentary": True}),
        ],
    )
    h = mkvheader.write(mkv, edit, HEADER_TOOLS, log)
    assert h.title == "Show - 01"
    srt, ass = h.tracks
    assert (srt.name, srt.language, srt.flags["forced"], srt.flags["hearing_impaired"]) == ("", "es-419", True, True)
    assert (ass.name, ass.flags["default"], ass.flags["commentary"]) == ("Signs & Songs", False, True)
    # mkvpropedit sets the legacy language from the IETF tag
    out = subprocess.run([HEADER_TOOLS.mkvmerge, "-J", str(mkv)], capture_output=True, text=True, check=True).stdout
    assert '"language": "spa"' in out
    assert abs(mkv.stat().st_size - size) < 4096  # the header rewritten, not the file remuxed
    # and taken away again
    h = mkvheader.write(mkv, FileEdit(title=""), HEADER_TOOLS, log)
    assert h.title == ""


@needs_mkvmerge
def test_an_edit_that_changes_nothing_runs_nothing(tmp_path):
    h = mkvheader.read(make_mkv(tmp_path), HEADER_TOOLS.mkvmerge)
    same = FileEdit(title="", tracks=[TrackEdit(1, "subtitles", name="Full", language="EN", flags={"default": True})])
    assert mkvheader.argv("mkvpropedit", h, same) == []
    changed = FileEdit(tracks=[TrackEdit(2, "subtitles", flags={"default": False, "forced": False})])
    assert mkvheader.argv("mkvpropedit", h, changed)[-4:] == ["--edit", "track:@2", "--set", "flag-default=0"]


@needs_mkvmerge
def test_an_edit_for_a_file_remuxed_since_is_refused(tmp_path):
    h = mkvheader.read(make_mkv(tmp_path), HEADER_TOOLS.mkvmerge)
    with pytest.raises(HeaderError, match="no audio track 1 any more"):
        mkvheader.check(h, FileEdit(tracks=[TrackEdit(1, "audio", name="x")]))
    with pytest.raises(HeaderError, match="no subtitles track 9"):
        mkvheader.check(h, FileEdit(tracks=[TrackEdit(9, "subtitles", name="x")]))
    with pytest.raises(HeaderError, match="isn't a language tag"):
        mkvheader.check(h, FileEdit(tracks=[TrackEdit(1, "subtitles", language="english please")]))
    with pytest.raises(HeaderError, match="no flag loud"):
        mkvheader.check(h, FileEdit(tracks=[TrackEdit(1, "subtitles", flags={"loud": True})]))


def test_read_refuses_other_containers(tmp_path):
    mp4 = tmp_path / "a.mp4"
    mp4.write_bytes(b"x")
    with pytest.raises(HeaderError, match="Matroska files only"):
        mkvheader.read(mp4, "mkvmerge")


@needs_mkvmerge
def test_routes_read_and_write_and_wait_for_a_job_reading_the_file(tmp_path):
    folder = tmp_path / "season"
    make_mkv(folder, "Show.S01E02.mkv")
    mkv = make_mkv(folder, "Show.S01E01.mkv")
    with make_client(tmp_path) as client:
        cfg = client.app.state.config
        client.app.state.config = replace(
            cfg, tools=replace(cfg.tools, mkvmerge=HEADER_TOOLS.mkvmerge, mkvpropedit=HEADER_TOOLS.mkvpropedit)
        )
        r = client.post("/api/tools/header/read", json={"paths": [str(folder)]}).json()
        assert [Path(f["path"]).name for f in r["files"]] == ["Show.S01E01.mkv", "Show.S01E02.mkv"]
        assert r["files"][0]["tracks"][0]["flags"]["default"] is True

        body = {"path": str(mkv), "title": "Episode 1", "tracks": [{"number": 2, "kind": "subtitles", "name": "Signs"}]}
        written = client.post("/api/tools/header/write", json=body).json()
        assert written["title"] == "Episode 1" and written["tracks"][1]["name"] == "Signs"

        bad = body | {"tracks": [{"number": 2, "kind": "audio", "name": "x"}]}
        assert client.post("/api/tools/header/write", json=bad).status_code == 422

        # a job indexing this file: its header is left alone until that's done
        busy = SimpleNamespace(
            spec=SimpleNamespace(inputs=SimpleNamespace(source=mkv), name="Show S01E01"),
            running=False,
            indexing=True,
            scanning=False,
            sampling=False,
            cropping=False,
            probing=False,
        )
        queue = client.app.state.queue
        client.app.state.queue = SimpleNamespace(entries=lambda: [busy])
        try:
            r = client.post("/api/tools/header/write", json=body)
            assert r.status_code == 409 and "Show S01E01 is reading this file" in r.json()["detail"]
        finally:
            client.app.state.queue = queue
