"""PGS preview: display sets -> captions -> images, .sup in and out, Matroska blocks through the Cues, routes."""

from __future__ import annotations

from contextlib import contextmanager
import io
from pathlib import Path
import shutil
import struct
import subprocess
import time

from conftest import source, sub
from PIL import Image
import pytest
from test_server import make_client

from videoforge.core import matroska, pgs
from videoforge.core.config import PROJECT_ROOT
from videoforge.core.jobs import ProbedInputs, external_tracks
from videoforge.core.models import SubFormat as F, VideoInfo
from videoforge.core.pairing import subtitle_label

_BUNDLED = PROJECT_ROOT / "tools" / "MKVToolNix" / "mkvmerge.exe"
MKVMERGE = str(_BUNDLED) if _BUNDLED.exists() else shutil.which("mkvmerge")
needs_mkvmerge = pytest.mark.skipif(MKVMERGE is None, reason="needs mkvmerge")

WHITE = (1, 235, 128, 128, 255)  # index, Y, Cr, Cb, alpha
RED = (2, 63, 240, 102, 255)


rle_encode = pgs.rle_encode


def seg(kind: int, payload: bytes) -> bytes:
    return bytes((kind,)) + len(payload).to_bytes(2, "big") + payload


def display_set(
    objects: list[tuple[int, int, int, bool, list[bytes]]] = (),
    palette: tuple = (WHITE,),
    *,
    epoch: bool = True,
    placed: list[tuple[int, int, int, bool]] | None = None,
    crop: tuple[int, int, int, int] | None = None,
    number: int = 0,
) -> bytes:
    """A display set's segments. objects: (id, x, y, forced, rows), defined and placed; placed: (id, x, y,
    forced) placed without defining them again (carried over)."""
    places = placed if placed is not None else [(o[0], o[1], o[2], o[3]) for o in objects]
    pcs = struct.pack(">HHBHBBBB", 1920, 1080, 0x10, number, 0x80 if epoch else 0, 0, 0, len(places))
    for oid, x, y, forced in places:
        flags = (0x40 if forced else 0) | (0x80 if crop else 0)
        pcs += struct.pack(">HBBHH", oid, 0, flags, x, y) + (struct.pack(">HHHH", *crop) if crop else b"")
    out = seg(pgs.PCS, pcs)
    if places:
        out += seg(pgs.WDS, b"\x01" + struct.pack(">BHHHH", 0, 0, 0, 1920, 1080))
    if palette and places:
        out += seg(pgs.PDS, b"\x00\x00" + b"".join(bytes(e) for e in palette))
    for oid, _x, _y, _forced, rows in objects:
        rle = rle_encode(rows)
        size = (len(rle) + 4).to_bytes(3, "big") + struct.pack(">HH", len(rows[0]), len(rows))
        chunks = [rle[i : i + 60000] for i in range(0, len(rle), 60000)]  # a big object takes more than one
        for i, chunk in enumerate(chunks):
            flags = (0x80 if i == 0 else 0) | (0x40 if i == len(chunks) - 1 else 0)
            out += seg(pgs.ODS, struct.pack(">HBB", oid, 0, flags) + (size if i == 0 else b"") + chunk)
    return out + seg(pgs.END, b"")


def box(w: int, h: int, color: int = 1) -> list[bytes]:
    return [bytes((color,)) * w for _ in range(h)]


def sample_sets() -> list[pgs.DisplaySet]:
    """A forced caption at 1 s, cleared at 2 s; a two-object caption at 3 s, cleared at 4.5 s."""
    return [
        pgs.DisplaySet(90_000, display_set([(0, 100, 900, True, box(40, 10))])),
        pgs.DisplaySet(180_000, display_set(number=1)),
        pgs.DisplaySet(
            270_000, display_set([(0, 200, 800, False, box(30, 5)), (1, 210, 850, False, box(60, 8, 2))], (WHITE, RED))
        ),
        pgs.DisplaySet(405_000, display_set(number=3)),
    ]


def test_rle_round_trip():
    rows = [bytes([0] * 70 + [1] * 2 + [3] * 200 + [0] * 3 + [5]), bytes([7] * 276), bytes([0] * 276)]
    assert pgs.rle_decode(rle_encode(rows), 276, 3) == b"".join(rows)


def test_captions_have_times_forced_flags_and_boxes():
    caps = pgs.captions(sample_sets())
    assert [(c.start_ms, c.end_ms, c.forced) for c in caps] == [(1000, 2000, True), (3000, 4500, False)]
    assert caps[0].box == (100, 900, 40, 10)
    assert caps[1].box == (200, 800, 70, 58)


def test_render_draws_the_palette_colours_on_a_clear_canvas():
    image = pgs.render(pgs.captions(sample_sets())[1])
    assert image.size == (70, 58)
    assert image.getpixel((0, 0)) == (255, 255, 255, 255)  # white object at (200, 800)
    r, g, b, a = image.getpixel((10, 50))  # red object at (210, 850)
    assert r > 200 and g < 40 and b < 40 and a == 255
    assert image.getpixel((69, 0)) == (0, 0, 0, 0)  # outside both objects
    assert Image.open(io.BytesIO(pgs.png(pgs.captions(sample_sets())[0]))).size == (40, 10)


def test_objects_and_palettes_carry_over_until_the_next_epoch():
    sets = [
        pgs.DisplaySet(0, display_set([(0, 10, 10, False, box(4, 2))])),
        # a later display set in the same epoch places object 0 again with only a palette update
        pgs.DisplaySet(9000, display_set(palette=(RED[:1] + WHITE[1:],), epoch=False, placed=[(0, 10, 10, False)])),
        # a new epoch forgets object 0: placing it shows nothing
        pgs.DisplaySet(18000, display_set(placed=[(0, 10, 10, False)])),
    ]
    caps = pgs.captions(sets)
    assert [c.start_ms for c in caps] == [0, 100]
    assert caps[0].end_ms == 100 and caps[1].end_ms == 200  # the epoch's empty display set still ends it


def test_a_cropped_object_shows_its_crop():
    sets = [pgs.DisplaySet(0, display_set([(0, 0, 0, False, box(20, 10))], crop=(5, 2, 10, 4)))]
    cap = pgs.captions(sets)[0]
    assert cap.box == (0, 0, 10, 4) and pgs.render(cap).size == (10, 4)


def test_forced_captions_are_written_as_display_sets_of_their_own():
    noisy = [bytes((1 + (i + r) % 2,)) * 1 for i in range(1500) for r in range(1)]
    big = [b"".join(noisy[r % 2 :] + noisy[: r % 2]) for r in range(50)]  # RLE past one ODS segment (64 KB)
    sets = [
        # object 0 defined in a caption that isn't forced, then placed forced later in the epoch (not defined
        # again): cutting that display set out alone would lose it
        pgs.DisplaySet(0, display_set([(0, 10, 10, False, box(4, 2))])),
        pgs.DisplaySet(9000, display_set(epoch=False, placed=[(0, 10, 10, True)], number=1)),
        pgs.DisplaySet(18000, display_set(number=2)),
        # forced and not in one caption: only the forced object goes
        pgs.DisplaySet(
            27000, display_set([(0, 0, 0, True, box(8, 4)), (1, 0, 50, False, box(9, 3, 2))], (WHITE, RED), number=3)
        ),
        pgs.DisplaySet(36000, display_set([(0, 5, 5, True, box(20, 10))], crop=(5, 2, 10, 4), number=4)),
        pgs.DisplaySet(45000, display_set([(0, 0, 0, True, big)], number=5)),  # the track's last: no end
    ]
    caps = pgs.captions(sets)
    assert [c.forced for c in caps] == [False, True, True, True, True]
    data = pgs.write_sup(pgs.forced_sets(caps))
    back = pgs.captions(pgs.read_sup(data))
    assert [(c.start_ms, c.end_ms, c.box, c.forced) for c in back] == [
        (100, 200, (10, 10, 4, 2), True),
        (300, 400, (0, 0, 8, 4), True),
        (400, 500, (5, 5, 10, 4), True),
        (500, None, (0, 0, 1500, 50), True),
    ]
    for got, want in zip(back, caps[1:], strict=True):
        only = pgs.Caption(
            want.start_ms, want.end_ms, tuple(o for o in want.objects if o.forced), want.palette, 1920, 1080
        )
        assert pgs.render(got).tobytes() == pgs.render(only).tobytes()
    assert len(next(d for k, d in pgs.segments(pgs.read_sup(data)[-1].data) if k == pgs.ODS)) <= 65535


def test_placing_moves_captions_by_the_crop_and_in_from_the_bars():
    # 1920x1080 cropped 140 top and bottom: a 1920x800 picture, a 16 px margin (2%)
    sets = [
        pgs.DisplaySet(0, display_set([(0, 100, 500, False, box(40, 10))])),  # in the picture: only the crop
        pgs.DisplaySet(9000, display_set([(0, 100, 1000, False, box(40, 10))], number=1)),  # in the bottom bar
        pgs.DisplaySet(18000, display_set([(0, 100, 20, True, box(40, 10))], number=2)),  # in the top bar
        # two lines in two objects, the second in the bar: they move together
        pgs.DisplaySet(
            27000, display_set([(0, 300, 900, False, box(30, 20)), (1, 300, 930, False, box(60, 20))], number=3)
        ),
        # a sign at the top and dialogue at the bottom, both in the bars: too far apart to move as one
        pgs.DisplaySet(
            36000, display_set([(0, 10, 0, False, box(30, 20)), (1, 10, 1050, False, box(60, 20))], number=4)
        ),
        pgs.DisplaySet(
            45000, display_set([(0, 0, 0, False, box(10, 900))], number=5)
        ),  # taller than the picture: scaled
        pgs.DisplaySet(54000, display_set(number=6)),
    ]
    placed = pgs.place(sets, (0, 140, 0, 140))
    assert (placed.width, placed.height, placed.moved, placed.split, placed.scaled) == (1920, 800, 5, 0, 1)
    back = pgs.captions(pgs.read_sup(pgs.write_sup(placed.sets)))
    assert [[(o.x, o.y) for o in c.objects] for c in back] == [
        [(100, 360)],
        [(100, 774)],
        [(100, 16)],
        [(300, 734), (300, 764)],
        [(10, 16), (10, 764)],
        [(1, 16)],  # 8x768: 900 lines into 800 less the margins, centred
    ]
    assert [(c.start_ms, c.end_ms) for c in back] == [
        (0, 100),
        (100, 200),
        (200, 300),
        (300, 400),
        (400, 500),
        (500, 600),
    ]
    assert {(c.video_width, c.video_height) for c in back} == {(1920, 800)}
    assert [c.forced for c in back] == [False, False, True, False, False, False]
    # back to back: no clear between captions, the last one's clear at its end
    assert len(placed.sets) == len(back) + 1
    # the bitmaps are kept (the sign and dialogue apart, so their box isn't the original's)
    for i, (got, want) in enumerate(zip(back, pgs.captions(sets), strict=True)):
        if i not in (4, 5):
            assert pgs.render(got).tobytes() == pgs.render(want).tobytes()
    assert [o.rle for o in back[4].objects] == [o.rle for o in pgs.captions(sets)[4].objects]


INK = (0, 235, 128, 128, 255)  # index 0 draws: it isn't clear as such
CLEAR = (5, 16, 128, 128, 0)


def full_frame(lines: dict[int, int], spine: bool = False) -> list[bytes]:
    """A 40x1080 object drawn in index 0 on clear index 5: lines {first row: rows}; spine draws a column through
    every row, so no row is clear."""
    rows = []
    for r in range(1080):
        inked = any(first <= r < first + n for first, n in lines.items())
        row = bytearray(b"\x00" * 40 if inked else b"\x05" * 40)
        if spine:
            row[0] = 0
        rows.append(bytes(row))
    return rows


def drawn_rows(cap: pgs.Caption) -> list[int]:
    alpha = pgs.render(cap).getchannel("A")
    return [y for y in range(alpha.height) if alpha.crop((0, y, alpha.width, y + 1)).getextrema()[1] > 0]


def test_one_full_frame_object_is_cut_apart_at_clear_rows_and_each_part_moved_in():
    # text at the top and bottom, both in the bars, and an intertitle in the middle: one object
    lines = {10: 20, 530: 20, 1050: 20}
    sets = [pgs.DisplaySet(0, display_set([(0, 100, 0, False, full_frame(lines))], (INK, CLEAR)))]
    placed = pgs.place(sets, (0, 140, 0, 140))
    assert (placed.moved, placed.split, placed.scaled) == (1, 1, 0)
    [cap] = pgs.captions(placed.sets)
    assert len(cap.objects) == 1 and cap.box == (100, 16, 40, 768)  # one object: FFmpeg draws two at most
    runs = drawn_rows(cap)
    # the top text moved down to the margin, the intertitle kept its place (390 - 16), the bottom text moved up
    assert (runs[0], runs[19], runs[20], runs[39], runs[40], runs[-1]) == (0, 19, 374, 393, 748, 767)
    assert len(runs) == 60  # every drawn row is there


def test_a_caption_nothing_else_fits_is_scaled_down_whole():
    # a column through every row: no clear row to cut at, so the whole 1080 lines are scaled into 768
    lines = {10: 20, 1050: 20}
    sets = [pgs.DisplaySet(0, display_set([(0, 100, 0, False, full_frame(lines, spine=True))], (INK, CLEAR)))]
    placed = pgs.place(sets, (0, 140, 0, 140))
    assert (placed.moved, placed.split, placed.scaled) == (1, 0, 1)
    [cap] = pgs.captions(pgs.read_sup(pgs.write_sup(placed.sets)))
    x, y, w, h = cap.box
    assert (y, h) == (16, 768) and w == int(40 * 768 / 1080) and 0 <= x and x + w <= 1920
    image = pgs.render(cap)
    wide = [y for y in range(h) if sum(1 for x in range(w) if image.getpixel((x, y))[3] > 128) > w // 2]
    assert wide and wide[0] < 30 and wide[-1] > h - 30  # the top and bottom text are both there, shrunk


def test_only_what_an_object_draws_decides_whether_it_moves():
    # 1080x1920-padded: a full-frame object whose only text (rows 500-519) is inside the picture, and a
    # 40x100 object at 900 whose text is its top 20 rows (760-779 once cropped) and the rest clear padding
    sets = [
        pgs.DisplaySet(0, display_set([(0, 100, 0, False, full_frame({500: 20}))], (INK, CLEAR))),
        pgs.DisplaySet(9000, display_set([(0, 100, 900, False, full_frame({0: 20})[:100])], (INK, CLEAR), number=1)),
        pgs.DisplaySet(18000, display_set([(0, 0, 0, False, full_frame({}))], (INK, CLEAR), number=2)),  # nothing
        pgs.DisplaySet(27000, display_set(number=3)),
    ]
    placed = pgs.place(sets, (0, 140, 0, 140))
    assert (placed.captions, placed.moved, placed.split, placed.scaled) == (3, 0, 0, 0)
    back = pgs.captions(placed.sets)
    assert [c.box for c in back] == [(100, 360, 40, 20), (100, 760, 40, 20)]  # trimmed, where they were
    assert back[1].end_ms == 200  # the caption that draws nothing isn't written: the one before is cleared at its end


def test_a_captions_display_sets_are_placed_together_so_nothing_jumps():
    line1 = (0, 300, 880, False, box(60, 20))  # 740-759 once cropped: inside on its own
    line2 = (1, 300, 930, False, box(60, 20))  # 790-809: in the bar
    sets = [
        pgs.DisplaySet(0, display_set([line1])),
        pgs.DisplaySet(9000, display_set([line1, line2], epoch=False, number=1)),  # the second line added
        pgs.DisplaySet(18000, display_set(number=2)),
        # another caption alone, after a gap, at the first line's place: placed on its own, so it stays
        pgs.DisplaySet(27000, display_set([line1], number=3)),
        pgs.DisplaySet(36000, display_set(number=4)),
    ]
    placed = pgs.place(sets, (0, 140, 0, 140))
    back = pgs.captions(placed.sets)
    # together: 740-809 moved up to end at the margin (800 - 70 - 16 = 714), the first line too, before the
    # second one comes
    assert [[o.y for o in c.objects] for c in back] == [[714], [714, 764], [740]]
    assert placed.moved == 2


def test_placing_without_a_crop_moves_nothing_and_a_crop_too_big_says_so():
    sets = sample_sets()
    placed = pgs.place(sets, (0, 0, 0, 0))
    assert placed.moved == placed.split == placed.scaled == 0
    assert [c.box for c in pgs.captions(placed.sets)] == [c.box for c in pgs.captions(sets)]
    assert pgs.place([], (0, 140, 0, 140)).sets == []
    with pytest.raises(pgs.PgsError):
        pgs.place(sets, (1000, 0, 1000, 0))


def test_a_track_made_for_another_size_has_the_crop_scaled_to_its_frame():
    # a UHD disc's 1080p PGS on a 3840x2160 source cropped 280 top and bottom: 140 in the track's frame
    sets = [pgs.DisplaySet(0, display_set([(0, 100, 1000, False, box(40, 10))]))]
    placed = pgs.place(sets, (0, 280, 0, 280), source=(3840, 2160))
    assert (placed.width, placed.height, placed.moved) == (1920, 800, 1)
    assert [(o.x, o.y) for o in pgs.captions(placed.sets)[0].objects] == [(100, 774)]


def test_sup_round_trip():
    sets = sample_sets()
    data = pgs.write_sup(sets)
    assert pgs.read_sup(data) == sets
    assert pgs.PgsTrack(sets, [], 0).sup_size == len(data)
    with pytest.raises(pgs.PgsError):
        pgs.read_sup(b"XX" + data[2:])


# --- Matroska ---


def make_mks(tmp_path: Path, *args: str, name: str = "subs.mks") -> tuple[Path, bytes]:
    sup = pgs.write_sup(sample_sets())
    src = tmp_path / "in.sup"
    src.write_bytes(sup)
    out = tmp_path / name
    r = subprocess.run([MKVMERGE, "-q", "-o", str(out), *args, str(src)], capture_output=True, text=True)
    assert r.returncode in (0, 1), r.stdout + r.stderr
    return out, sup


@needs_mkvmerge
@pytest.mark.parametrize(
    "args",
    [(), ("--compression", "0:none"), ("--engage", "no_cue_relative_position")],
    ids=["zlib", "uncompressed", "no-relative-position"],
)
def test_matroska_track_through_its_cues_matches_the_sup(tmp_path, args):
    mks, sup = make_mks(tmp_path, *args)
    track = pgs.read_track(mks, 1)
    assert track.sup() == sup  # mkvextract's .sup, byte for byte
    assert track.language == "und" and len(track.captions) == 2
    with matroska.MatroskaFile(mks) as mkv:
        assert [t.codec for t in mkv.tracks] == [pgs.CODEC]
        assert len(mkv.cues(1)) == 4


@needs_mkvmerge
def test_a_track_without_cues_says_so(tmp_path):
    mks, _ = make_mks(tmp_path, "--cues", "0:none")
    with pytest.raises(matroska.NoCues):
        pgs.read_track(mks, 1)


def test_not_matroska(tmp_path):
    f = tmp_path / "x.mkv"
    f.write_bytes(b"not a matroska file at all")
    with pytest.raises(matroska.MatroskaError):
        pgs.read_track(f, 1)


# --- routes ---


@contextmanager
def preview_job(tmp_path: Path, mks: Path, subs: list, added: list[Path] = ()):
    """A client with one job on mks whose probe gives these subtitle tracks (and the added files'), and the
    job's preview URL."""

    def probe(spec, _app=None):
        info = source([], subs, name=mks.name)
        info.path = spec.inputs.source
        info.video = VideoInfo(1920, 1080, default_duration_ns=41708333)
        ext, issues = external_tracks(info, spec.inputs.subtitles)
        return ProbedInputs(spec.inputs, info, None, ext, issues)

    with make_client(tmp_path, probe=probe) as client:
        body = {"sources": [str(mks)], "subtitles": [str(a) for a in added], "rule_set": "manual"}
        r = client.post("/api/jobs", json=body | {"output_dir": str(tmp_path)})
        job = r.json()["added"][0]
        for _ in range(200):
            if client.get(f"/api/jobs/{job}").json().get("tracks"):
                break
            time.sleep(0.02)
        yield client, f"/api/jobs/{job}/subtitle-preview"


def mkv_sub(fmt, number: int, title: str = ""):
    t = sub(fmt, "en", title, index=number)
    t.id, t.number = number - 1, number
    return t


@needs_mkvmerge
def test_preview_routes(tmp_path):
    (tmp_path / "src").mkdir()
    mks, sup = make_mks(tmp_path / "src", "--language", "0:eng", name="Show.S01E01.mkv")
    with preview_job(tmp_path, mks, [mkv_sub(F.PGS, 1, "English"), mkv_sub(F.SRT, 2)]) as (client, base):
        info = client.get(base, params={"key": "id:0"}).json()
        assert [(c["start_ms"], c["end_ms"], c["forced"]) for c in info["cues"]] == [
            (1000, 2000, True),
            (3000, 4500, False),
        ]
        assert info["kind"] == "image" and info["format"] == "pgs"
        assert info["forced"] == 1 and info["packets"] == 4 and info["save_bytes"] == len(sup)
        assert info["save_paths"] == [str(mks.with_name("Show.S01E01_track1_[eng].sup"))] and not info["saved"]

        png = client.get(f"{base}/image", params={"key": "id:0", "n": 1})
        assert png.headers["content-type"] == "image/png"
        assert Image.open(io.BytesIO(png.content)).size == (70, 58)
        assert client.get(f"{base}/image", params={"key": "id:0", "n": 2}).status_code == 404
        assert client.get(base, params={"key": "id:1"}).status_code == 422  # the MKV has no track 2

        saved = client.post(f"{base}/save", json={"key": "id:0"}).json()
        assert saved["written"] and Path(saved["paths"][0]).read_bytes() == sup
        assert client.post(f"{base}/save", json={"key": "id:0"}).json()["written"] is False  # same file there
        Path(saved["paths"][0]).write_bytes(b"other")
        assert client.post(f"{base}/save", json={"key": "id:0"}).status_code == 409

        # the forced caption alone, named so pairing reads it as forced and from track 1
        forced = mks.with_name("Show.S01E01_track1_[eng]_forced.sup")
        assert info["forced_save_paths"] == [str(forced)] and info["forced_save_bytes"] > 0
        saved = client.post(f"{base}/save", json={"key": "id:0", "forced": True}).json()
        assert saved["paths"] == [str(forced)] and saved["bytes"] == info["forced_save_bytes"]
        back = pgs.captions(pgs.read_sup(forced.read_bytes()))
        assert [(c.start_ms, c.end_ms, c.forced) for c in back] == [(1000, 2000, True)]
        assert client.get(base, params={"key": "id:0"}).json()["forced_saved"]
        label = subtitle_label(forced)
        assert label["tags"] == ["forced"] and label["track"] == 1 and label["language"] == "en"
