"""Subtitle preview beyond PGS: SRT / ASS text and VobSub images, from files and MKV tracks, and the routes."""

from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import struct
import subprocess

from PIL import Image
import pytest
from test_pgs import MKVMERGE, mkv_sub, needs_mkvmerge, preview_job

from videoforge.core import subpreview, subtext, vobsub
from videoforge.core.models import SubFormat as F

SRT = """1
00:00:01,000 --> 00:00:02,500
<i>Hello</i> {\\an8}there

2
00:00:03,000 --> 00:00:04,000
Second
line
"""

ASS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Arial,20

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:05.00,0:00:06.50,Signs,,0,0,0,,{\\pos(10,10)}Bakery, open
Dialogue: 0,0:00:01.00,0:00:02.00,Default,Kiki,0,0,0,,Hello\\Nworld
Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,{\\p1}m 0 0 l 10 10{\\p0}
"""


def test_srt_text_is_plain():
    cues = subtext.parse_srt(SRT)
    assert [(c.start_ms, c.end_ms, c.text) for c in cues] == [(1000, 2500, "Hello there"), (3000, 4000, "Second\nline")]


def test_ass_reads_its_format_line_in_time_order():
    cues = subtext.parse_ass(ASS)
    assert [(c.start_ms, c.end_ms, c.text, c.style) for c in cues] == [
        (1000, 2000, "Hello\nworld", "Default · Kiki"),
        (3000, 4000, "[drawing]", "Default"),
        (5000, 6500, "Bakery, open", "Signs"),
    ]


def test_text_files_decode_utf16_and_cp1252(tmp_path):
    f = tmp_path / "a.srt"
    f.write_bytes(SRT.replace("Second", "Café").encode("utf-16"))
    assert subtext.read_file(f)[1].text == "Café\nline"
    f.write_bytes(SRT.replace("Second", "Café").encode("cp1252"))
    assert subtext.read_file(f)[1].text == "Café\nline"


# --- VobSub ---


def spu(rows: list[list[int]], *, x=10, y=20, forced=False, start=0, stop=88, colors=(0, 1, 2, 3)) -> bytes:
    """An SPU packet: the rows as 2-bit runs in two fields, shown at `start` and hidden at `stop` (ticks)."""

    def field(lines: list[list[int]]) -> bytes:
        nibbles: list[int] = []
        for line in lines:
            i = 0
            while i < len(line):
                n = 1
                while i + n < len(line) and line[i + n] == line[i] and n < 255:
                    n += 1
                v = n << 2 | line[i]
                width = 1 if n < 4 else 2 if n < 16 else 3 if n < 64 else 4
                nibbles += [(v >> (4 * k)) & 0xF for k in reversed(range(width))]
                i += n
            if len(nibbles) % 2:
                nibbles.append(0)
        return bytes(nibbles[k] << 4 | nibbles[k + 1] for k in range(0, len(nibbles), 2))

    top, bottom = field(rows[0::2]), field(rows[1::2])
    w, h = len(rows[0]), len(rows)
    x2, y2 = x + w - 1, y + h - 1
    c1 = 4 + len(top) + len(bottom)
    area = bytes((x >> 4, (x & 0xF) << 4 | x2 >> 8, x2 & 0xFF, y >> 4, (y & 0xF) << 4 | y2 >> 8, y2 & 0xFF))
    cv = colors[3] << 12 | colors[2] << 8 | colors[1] << 4 | colors[0]
    seq1 = (
        bytes((0x00 if forced else 0x01, 0x03))
        + cv.to_bytes(2, "big")
        + b"\x04\xff\xf0"
        + b"\x05"
        + area
        + b"\x06"
        + struct.pack(">HH", 4, 4 + len(top))
        + b"\xff"
    )
    c2 = c1 + 4 + len(seq1)
    seq2 = b"\x02\xff"
    body = top + bottom + struct.pack(">HH", start, c2) + seq1 + struct.pack(">HH", stop, c2) + seq2
    return struct.pack(">HH", 4 + len(body), c1) + body


ROWS = [[0, 0, 1, 1, 1, 1, 0, 0]] * 2 + [[2] * 3 + [3] * 70] + [[1] * 8] * 3


def rows(width: int) -> list[list[int]]:
    return [(r * width)[:width] for r in ROWS]


HEADER = "size: 720x480\npalette: 000000, ffffff, ff0000, 00ff00" + ", 000000" * 12


def test_spu_decodes_its_times_place_and_bitmap():
    s = vobsub.parse_spu(spu(rows(73), forced=True, start=0, stop=176), 1000)
    assert (s.start_ms, round(s.stop_ms), s.forced, s.x, s.y, s.width, s.height) == (1000, 3002, True, 10, 20, 73, 6)
    assert vobsub.decode_bitmap(s) == b"".join(bytes(r) for r in rows(73))
    image = vobsub.render(s, vobsub.IdxHeader.parse(HEADER))
    assert image.getpixel((0, 0)) == (0, 0, 0, 0)  # value 0: clear
    assert image.getpixel((2, 0)) == (255, 255, 255, 255)  # value 1: palette 1, opaque
    assert image.getpixel((0, 2)) == (255, 0, 0, 255)


def vob_track(tmp_path: Path) -> tuple[Path, list[tuple[float, bytes]]]:
    packets = [(1000.0, spu(rows(73), forced=True)), (5000.0, spu(rows(40), stop=44))]
    track = vobsub.VobSubTrack(vobsub.IdxHeader.parse(HEADER), HEADER, packets, [], 0, "eng")
    idx, sub = vobsub.write(track)
    (tmp_path / "v.idx").write_bytes(idx)
    (tmp_path / "v.sub").write_bytes(sub)
    return tmp_path / "v.idx", packets


def test_idx_sub_round_trip(tmp_path):
    idx, packets = vob_track(tmp_path)
    assert b"id: en, index: 0" in idx.read_bytes()
    assert all(len(idx.with_suffix(".sub").read_bytes()) % vobsub.PACK == 0 for _ in [0])
    back = vobsub.read_idx(idx)
    assert back.packets == packets
    assert [(s.start_ms, s.forced) for s in back.spus] == [(1000, True), (5000, False)]


@needs_mkvmerge
def test_mkv_vobsub_reads_through_the_cues_and_saves_what_mkvextract_writes(tmp_path):
    idx, packets = vob_track(tmp_path)
    mks = tmp_path / "v.mks"
    subprocess.run([MKVMERGE, "-q", "-o", str(mks), "--language", "0:eng", str(idx)], check=True)
    p = subpreview.read(mks, F.VOBSUB, 1)
    assert [(c.start_ms, c.forced, c.box) for c in p.cues] == [
        (1000, True, (10, 20, 73, 6)),
        (5000, False, (10, 20, 40, 6)),
    ]
    assert p.canvas == (720, 480) and Image.open(io.BytesIO(p.image(0))).size == (73, 6)
    files = p.save()
    extract = Path(MKVMERGE).with_name("mkvextract" + Path(MKVMERGE).suffix)
    if shutil.which(str(extract)) or extract.exists():
        subprocess.run([str(extract), "tracks", str(mks), f"0:{tmp_path / 'x.idx'}", "-q"], check=True)
        assert files[".sub"] == (tmp_path / "x.sub").read_bytes()
        assert files[".idx"] == (tmp_path / "x.idx").read_bytes()
    assert p.save_size == len(files[".sub"])
    # the forced SPU alone
    forced = p.save(True)
    assert p.forced_save_size == len(forced[".sub"]) and len(forced[".sub"]) < len(files[".sub"])
    (tmp_path / "f.idx").write_bytes(forced[".idx"])
    (tmp_path / "f.sub").write_bytes(forced[".sub"])
    assert [(s.start_ms, s.forced) for s in vobsub.read_idx(tmp_path / "f.idx").spus] == [(1000, True)]


@needs_mkvmerge
@pytest.mark.parametrize("suffix", [".srt", ".ass"])
def test_mkv_text_tracks(tmp_path, suffix):
    f = tmp_path / f"t{suffix}"
    f.write_text(SRT if suffix == ".srt" else ASS, encoding="utf-8")
    mks = tmp_path / "t.mks"
    subprocess.run([MKVMERGE, "-q", "-o", str(mks), str(f)], check=True)
    p = subpreview.read(mks, F.SRT if suffix == ".srt" else F.ASS, 1)
    assert p.kind == "text" and p.image is None and p.save_suffixes == (suffix,)
    assert [(c.start_ms, c.end_ms, c.text, c.style) for c in p.cues] == [
        (c.start_ms, c.end_ms, c.text, c.style) for c in subtext.read_file(f)
    ]


# A comment (kept in the header), events out of time order (written back in file order), an SSA "Marked=" field
SAVE_ASS = (
    ASS.replace(
        "Dialogue: 0,0:00:03.00", "Comment: 0,0:00:01.50,0:00:02.00,Default,,0,0,0,,a note\nDialogue: 0,0:00:03.00"
    )
    + "Dialogue: 0,1:00:03.07,1:00:04.99,Default,,0,0,0,,Café ♪\n"
)
SAVE_SSA = (
    "[Script Info]\nScriptType: v4.00\n\n[V4 Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n[Events]\n"
    "Format: Marked, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: Marked=1,0:00:01.00,0:00:02.00,Default,Bob,0000,0000,0000,,Hi\r\n"
)
# Events in a Format line's own order
SAVE_ASS_ORDER = (
    "[Script Info]\nScriptType: v4.00+\n\n[Events]\n"
    "Format: Start, End, Layer, Style, Actor, MarginL, MarginR, MarginV, Effect, Text\n"
    "Dialogue: 0:00:01.00,0:00:02.00,3,Default,Bob,0,0,0,,Hi, there\n"
)
SAVE_SRT = SRT + "\n3\n01:02:03,456 --> 01:02:04,999\nCafé ♪\n"


@needs_mkvmerge
@pytest.mark.parametrize(
    ("suffix", "text", "fmt"),
    [
        (".srt", SAVE_SRT, F.SRT),
        (".ass", SAVE_ASS, F.ASS),
        (".ssa", SAVE_SSA, F.ASS),
        (".ass", SAVE_ASS_ORDER, F.ASS),
    ],
)
@pytest.mark.parametrize("sync", [0, 7])  # 7 ms: mkvextract cuts times to its precision, doesn't round
def test_mkv_text_tracks_save_what_mkvextract_writes(tmp_path, suffix, text, fmt, sync):
    extract = Path(MKVMERGE).with_name("mkvextract" + Path(MKVMERGE).suffix)
    if not (shutil.which(str(extract)) or extract.exists()):
        pytest.skip("needs mkvextract")
    f = tmp_path / f"t{suffix}"
    f.write_bytes(text.encode())
    mks = tmp_path / "t.mks"
    subprocess.run([MKVMERGE, "-q", "-o", str(mks), "--sync", f"0:{sync}", str(f)], check=True)
    subprocess.run([str(extract), "tracks", str(mks), f"0:{tmp_path / ('x' + suffix)}", "-q"], check=True)
    p = subpreview.read(mks, fmt, 1)
    files = p.save()
    assert list(files) == [suffix] and p.save_size == len(files[suffix])
    assert files[suffix] == (tmp_path / ("x" + suffix)).read_bytes()


def test_a_file_of_the_wrong_kind_is_refused(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x")
    with pytest.raises(subpreview.PreviewError):
        subpreview.read(f, F.SRT)
    with pytest.raises(subpreview.PreviewError):
        subpreview.read(f, F.TX3G)


@needs_mkvmerge
def test_routes_for_text_vobsub_and_added_files(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    idx, _ = vob_track(src)
    srt = src / "Show.S01E01.en.srt"
    srt.write_text(SRT, encoding="utf-8")
    mks = src / "Show.S01E01.mkv"
    subprocess.run(
        [MKVMERGE, "-q", "-o", str(mks), "--language", "0:eng", str(idx), "--language", "0:eng", str(srt)], check=True
    )
    os.remove(idx.with_suffix(".sub"))
    idx.unlink()
    tracks = [mkv_sub(F.VOBSUB, 1), mkv_sub(F.SRT, 2)]
    with preview_job(tmp_path, mks, tracks, added=[srt]) as (client, base):
        vob = client.get(base, params={"key": "id:0"}).json()
        assert vob["kind"] == "image" and len(vob["cues"]) == 2 and vob["forced"] == 1
        assert [Path(p).name for p in vob["save_paths"]] == [
            "Show.S01E01_track1_[eng].idx",
            "Show.S01E01_track1_[eng].sub",
        ]
        saved = client.post(f"{base}/save", json={"key": "id:0"}).json()
        assert saved["written"] and all(Path(p).is_file() for p in saved["paths"])

        text = client.get(base, params={"key": "id:1"}).json()
        assert text["kind"] == "text" and not text["saved"]
        assert [Path(p).name for p in text["save_paths"]] == ["Show.S01E01_track2_[eng].srt"]
        assert [c["text"] for c in text["cues"]] == ["Hello there", "Second\nline"]
        assert client.get(f"{base}/image", params={"key": "id:1", "n": 0}).status_code == 422
        saved = client.post(f"{base}/save", json={"key": "id:1"}).json()
        assert saved["written"] and Path(saved["paths"][0]).read_bytes().startswith(subtext.BOM + b"1")
        assert client.get(base, params={"key": "id:1"}).json()["saved"]
        assert not client.post(f"{base}/save", json={"key": "id:1"}).json()["written"]  # the same file: left as is
        ocr = tmp_path / "ocr"
        ocr.mkdir()
        elsewhere = client.post(f"{base}/save", json={"key": "id:1", "folder": str(ocr)}).json()
        assert elsewhere["paths"] == [str(ocr / "Show.S01E01_track2_[eng].srt")] and elsewhere["written"]
        assert Path(elsewhere["paths"][0]).read_bytes() == Path(saved["paths"][0]).read_bytes()
        for bad in (str(ocr / "missing"), "relative"):
            assert client.post(f"{base}/save", json={"key": "id:1", "folder": bad}).status_code == 422
        assert text["forced_save_paths"] == []
        assert client.post(f"{base}/save", json={"key": "id:1", "forced": True}).status_code == 422
        assert [Path(p).name for p in vob["forced_save_paths"]] == [
            "Show.S01E01_track1_[eng]_forced.idx",
            "Show.S01E01_track1_[eng]_forced.sub",
        ]

        added = client.get(base, params={"key": f"ext:{srt.name}"}).json()
        assert [c["text"] for c in added["cues"]] == ["Hello there", "Second\nline"] and added["number"] is None
