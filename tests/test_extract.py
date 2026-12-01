"""Batch extract (core/extract.py, Tools page): what an MKV holds, subtitle tracks through the Cues byte for byte
as mkvextract writes them, the rest through one mkvextract call, the fallback, and the routes."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
import time

import pytest
from test_pgs import MKVMERGE, needs_mkvmerge
from test_server import make_client
from test_subpreview import ASS, SRT

from videoforge.core import extract, matroska
from videoforge.core.config import Tools
from videoforge.core.extract import ChapterFormat, Kind, Options

MKVEXTRACT = str(Path(MKVMERGE).with_name("mkvextract" + Path(MKVMERGE).suffix)) if MKVMERGE else None
TOOLS = Tools(
    mkvmerge=MKVMERGE or "mkvmerge",
    mkvextract=MKVEXTRACT or "mkvextract",
    deezy="",
    dee="",
    truehdd="",
    qaac="",
    ffmpeg="",
)

# Lines that start together (signs): each its own block, all three kept
SAME_START = ASS + (
    "Dialogue: 0,0:00:07.00,0:00:08.00,Signs,,0,0,0,,One\n"
    "Dialogue: 0,0:00:07.00,0:00:08.00,Signs,,0,0,0,,Two\n"
    "Dialogue: 0,0:00:07.00,0:00:09.00,Default,,0,0,0,,Three\n"
)
CHAPTERS = "CHAPTER01=00:00:00.000\nCHAPTER01NAME=Intro\nCHAPTER02=00:00:05.000\nCHAPTER02NAME=Part A\n"
TAGS = '<?xml version="1.0"?><Tags><Tag><Simple><Name>COMMENT</Name><String>x</String></Simple></Tag></Tags>'


def make_mkv(folder: Path, name: str = "Show.S01E01.mkv", *, cues: bool = True) -> Path:
    """English SRT ("Full"), Japanese ASS with lines that start together, a font, chapters and tags."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.srt").write_text(SRT, encoding="utf-8")
    (folder / "a.ass").write_text(SAME_START, encoding="utf-8")
    (folder / "ch.txt").write_text(CHAPTERS, encoding="utf-8")
    (folder / "tags.xml").write_text(TAGS, encoding="utf-8")
    (folder / "font.ttf").write_bytes(b"not really a font")
    out = folder / name
    no_cues = [] if cues else ["--cues", "0:none"]
    subprocess.run(
        [MKVMERGE, "-q", "-o", str(out)]
        + ["--language", "0:eng", "--track-name", "0:Full", *no_cues, str(folder / "a.srt")]
        + ["--language", "0:jpn", str(folder / "a.ass")]
        + ["--chapters", str(folder / "ch.txt"), "--global-tags", str(folder / "tags.xml")]
        + ["--attachment-mime-type", "font/ttf", "--attach-file", str(folder / "font.ttf")],
        check=True,
    )
    for f in ("a.srt", "a.ass", "ch.txt", "tags.xml", "font.ttf"):
        (folder / f).unlink()
    return out


def mkvextract(*args: str) -> None:
    subprocess.run([MKVEXTRACT, *args, "-q"], check=True)


def run(source: extract.Source, keys, opts: Options | None = None) -> extract.Result:
    return extract.extract(source, keys, TOOLS, opts or Options(), log=lambda _: None)


@needs_mkvmerge
def test_identify_lists_tracks_attachments_chapters_and_tags(tmp_path):
    src = extract.identify(make_mkv(tmp_path), TOOLS.mkvmerge)
    by = {i.key: i for i in src.items}
    assert list(by) == ["track:0", "track:1", "attachment:1", "chapters", "tags"]
    srt, ass = by["track:0"], by["track:1"]
    assert (srt.kind, srt.number, srt.codec, srt.language, srt.name, srt.suffix) == (
        Kind.SUBTITLES,
        1,
        "S_TEXT/UTF8",
        "eng",
        "Full",
        ".srt",
    )
    assert srt.fast and ass.fast and not srt.full_read
    assert (ass.language, ass.suffix, ass.frames) == ("jpn", ".ass", 6)
    font = by["attachment:1"]
    assert (font.name, font.codec, font.size) == ("font.ttf", "font/ttf", 17)
    assert by["chapters"].entries == 2 and by["tags"].entries >= 1


@needs_mkvmerge
def test_identify_refuses_what_mkvextract_cant_read(tmp_path):
    mp4 = tmp_path / "a.mp4"
    mp4.write_bytes(b"x")
    with pytest.raises(extract.ExtractError, match="Matroska files only"):
        extract.identify(mp4, TOOLS.mkvmerge)
    fake = tmp_path / "b.mkv"
    fake.write_bytes(b"not a matroska file")
    with pytest.raises(extract.ExtractError):
        extract.identify(fake, TOOLS.mkvmerge)


@needs_mkvmerge
def test_blocks_that_start_together_are_each_read(tmp_path):
    mkv = make_mkv(tmp_path)
    with matroska.MatroskaFile(mkv) as m:
        assert [b.timestamp_ns // 1_000_000 for b in m.blocks(2)] == [1000, 3000, 5000, 7000, 7000, 7000]


@needs_mkvmerge
def test_subtitles_through_the_index_are_what_mkvextract_writes(tmp_path):
    mkv = make_mkv(tmp_path)
    src = extract.identify(mkv, TOOLS.mkvmerge)
    result = run(src, ["track:0", "track:1"])
    names = [p.name for p in result.written]
    assert names == ["Show.S01E01_track1_[eng].srt", "Show.S01E01_track2_[jpn].ass"]
    assert not result.full_read and not result.fell_back
    mkvextract(str(mkv), "tracks", f"0:{tmp_path / 'x.srt'}", f"1:{tmp_path / 'x.ass'}")
    assert result.written[0].read_bytes() == (tmp_path / "x.srt").read_bytes()
    assert result.written[1].read_bytes() == (tmp_path / "x.ass").read_bytes()
    assert not list(tmp_path.glob(".videoforge-extract-*"))  # the staging folder is gone


@needs_mkvmerge
def test_attachments_chapters_and_tags_through_mkvextract(tmp_path):
    mkv = make_mkv(tmp_path / "src")
    out = tmp_path / "out"
    out.mkdir()
    src = extract.identify(mkv, TOOLS.mkvmerge)
    result = run(src, ["attachment:1", "chapters", "tags"], Options(folder=out))
    assert [p.relative_to(out).as_posix() for p in result.written] == [
        "Show.S01E01_attachments/font.ttf",
        "Show.S01E01_chapters.xml",
        "Show.S01E01_tags.xml",
    ]
    assert (out / "Show.S01E01_attachments" / "font.ttf").read_bytes() == b"not really a font"
    assert b"<Chapters>" in (out / "Show.S01E01_chapters.xml").read_bytes()
    assert not result.full_read  # header reads only
    ogm = run(src, ["chapters"], Options(folder=out, chapters=ChapterFormat.OGM))
    assert ogm.written[0].name == "Show.S01E01_chapters.txt"
    assert "CHAPTER02NAME=Part A" in ogm.written[0].read_text(encoding="utf-8-sig")


@needs_mkvmerge
def test_files_already_there_are_kept_unless_replaced(tmp_path):
    mkv = make_mkv(tmp_path)
    src = extract.identify(mkv, TOOLS.mkvmerge)
    first = run(src, ["track:0"])
    first.written[0].write_bytes(b"edited")
    again = run(src, ["track:0"])
    assert again.kept == first.written and not again.written
    assert first.written[0].read_bytes() == b"edited"
    replaced = run(src, ["track:0"], Options(overwrite=True))
    assert replaced.written == first.written and first.written[0].read_bytes() != b"edited"


@needs_mkvmerge
def test_a_track_without_cue_points_goes_to_mkvextract(tmp_path):
    mkv = make_mkv(tmp_path, cues=False)
    src = extract.identify(mkv, TOOLS.mkvmerge)
    srt = src.item("track:0")
    assert not srt.fast and srt.full_read
    result = run(src, ["track:0"])
    assert result.full_read and not result.fell_back
    mkvextract(str(mkv), "tracks", f"0:{tmp_path / 'x.srt'}")
    assert result.written[0].read_bytes() == (tmp_path / "x.srt").read_bytes()


@needs_mkvmerge
def test_a_fast_read_that_misses_blocks_falls_back(tmp_path):
    mkv = make_mkv(tmp_path)
    src = extract.identify(mkv, TOOLS.mkvmerge)
    # mkvmerge's statistics say more blocks than the Cues find: the index can't be trusted for it
    src = replace(src, items=[replace(i, frames=99) if i.key == "track:1" else i for i in src.items])
    result = run(src, ["track:1"])
    assert result.fell_back == ["track 1: the index finds 6 of the track's 99 blocks"]
    assert result.full_read
    mkvextract(str(mkv), "tracks", f"1:{tmp_path / 'x.ass'}")
    assert result.written[0].read_bytes() == (tmp_path / "x.ass").read_bytes()


@needs_mkvmerge
def test_a_failed_mkvextract_leaves_nothing(tmp_path):
    mkv = make_mkv(tmp_path)
    src = extract.identify(mkv, TOOLS.mkvmerge)
    broken = replace(TOOLS, mkvextract=str(tmp_path / "missing.exe"))
    with pytest.raises(OSError):
        extract.extract(src, ["track:0", "chapters"], broken, Options(), log=lambda _: None)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Show.S01E01.mkv"]


def test_names_and_suffixes():
    item = extract.Item(key="attachment:3", kind=Kind.ATTACHMENT, id=3, name="a/b:c?.ttf. ")
    assert extract.attachment_name(item) == "a_b_c_.ttf"
    assert extract.attachment_name(replace(item, name="")) == "attachment3"
    assert extract.suffix("A_AAC/MPEG4/LC/SBR") == ".aac" and extract.suffix("A_TRUEHD") == ".thd"
    assert extract.suffix("V_UNKNOWN") == ""
    vob = extract.Item(key="track:2", kind=Kind.SUBTITLES, id=2, number=3, codec="S_VOBSUB", suffix=".idx")
    assert [p.name for p in extract.outputs(Path("D:/x/Ep.mkv"), vob, Options())] == [
        "Ep_track3_[und].idx",
        "Ep_track3_[und].sub",
    ]


@needs_mkvmerge
def test_routes_identify_run_and_report(tmp_path):
    folder = tmp_path / "season"
    make_mkv(folder, "Show.S01E10.mkv")
    make_mkv(folder, "Show.S01E02.mkv")
    (folder / "notes.txt").write_text("x")
    with make_client(tmp_path) as client:
        cfg = client.app.state.config
        client.app.state.config = replace(
            cfg, tools=replace(cfg.tools, mkvmerge=TOOLS.mkvmerge, mkvextract=TOOLS.mkvextract)
        )
        r = client.post("/api/tools/extract/identify", json={"paths": [str(folder), str(tmp_path / "nope.mkv")]}).json()
        assert [Path(f["path"]).name for f in r["files"]] == ["Show.S01E02.mkv", "Show.S01E10.mkv"]  # E2 before E10
        assert r["left"] == [{"path": str(tmp_path / "nope.mkv"), "reason": "not found"}]
        first = r["files"][0]["items"][0]
        assert first["key"] == "track:0" and first["fast"] and not first["full_read"]

        out = tmp_path / "out"
        out.mkdir()
        body = {
            "files": [{"path": f["path"], "keys": ["track:1", "chapters"]} for f in r["files"]],
            "folder": str(out),
        }
        assert client.post("/api/tools/extract/run", json=body).status_code == 200
        for _ in range(500):
            state = client.get("/api/tools/extract").json()
            if not state["running"]:
                break
            time.sleep(0.02)
        assert [f["status"] for f in state["files"]] == ["done", "done"], state
        assert sorted(p.name for p in out.iterdir()) == [
            "Show.S01E02_chapters.xml",
            "Show.S01E02_track2_[jpn].ass",
            "Show.S01E10_chapters.xml",
            "Show.S01E10_track2_[jpn].ass",
        ]
        assert client.post("/api/tools/extract/run", json=body | {"files": []}).status_code == 422
        assert client.post("/api/tools/extract/run", json=body | {"folder": str(out / "x")}).status_code == 422
