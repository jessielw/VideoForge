"""A source's Dolby Vision / HDR10+ layers (MediaInfo; FEL or MEL from the RPU)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from videoforge.core.models import VideoHdr, VideoInfo
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.video import hdr
from videoforge.core.video.color import SVT_DV5_ARGS, effective_container_color
from videoforge.core.video.encoders import encoder_command, level_vbv
from videoforge.core.video.hdr import from_mediainfo, hdr10plus_frames, l5_offsets, rpu_edit, video_stream_argv
from videoforge.core.video.settings import (
    Crop,
    Encoder,
    EncoderSettings,
    FilterCategory,
    FilterStep,
    Resize,
    VideoSettings,
)
from videoforge.core.video.starters import starters

# The FEL test file (a UHD Blu-ray remux), as MediaInfo 25 reads it
P7_FEL = SimpleNamespace(
    hdr_format="Dolby Vision / SMPTE ST 2086",
    hdr_format_commercial="Blu-ray / HDR10",
    hdr_format_level="06 / ",
    hdr_format_profile="dvhe.07 / ",
    hdr_format_settings="BL+EL+RPU / ",
    other_hdr_format=[
        "Dolby Vision, Version 1.0, Profile 7.6, dvhe.07.06, BL+EL+RPU, no metadata compression, Blu-ray "
        "compatible / SMPTE ST 2086, Version HDR10, HDR10 compatible"
    ],
)


def test_profile_7_from_mediainfo():
    hdr = from_mediainfo(P7_FEL)
    assert hdr == VideoHdr(dv_profile=7, dv_compat=6, dv_level=6, dv_layers="BL+EL+RPU")
    assert hdr.dv_name == "7.6"  # FEL or MEL comes from the RPU (probe_inputs)


@pytest.mark.parametrize("el", ["FEL", "MEL"])
def test_profile_7_el_type_from_mediainfo_26_12(el):
    """MediaInfo 26.12+ reads the RPU's el_type: "BL+FEL+RPU" / "BL+MEL+RPU" (the FEL and MEL test files)."""
    mi = SimpleNamespace(
        **{
            **vars(P7_FEL),
            "hdr_format_settings": f"BL+{el}+RPU / ",
            "other_hdr_format": [
                f"Dolby Vision, Version 1.0, Profile 7.6, dvhe.07.06, BL+{el}+RPU, no metadata compression, "
                "Blu-ray compatible / SMPTE ST 2086, HDR10 compatible"
            ],
        }
    )
    hdr = from_mediainfo(mi)
    assert hdr == VideoHdr(dv_profile=7, dv_compat=6, dv_level=6, dv_layers=f"BL+{el}+RPU", dv_el=el)
    assert hdr.dv_name == f"7.6 {el}"


def test_profile_8_with_hdr10plus():
    mi = SimpleNamespace(
        hdr_format="Dolby Vision / SMPTE ST 2094 App 4",
        hdr_format_commercial="HDR10 / HDR10+",
        hdr_format_level="06 / ",
        hdr_format_profile="dvhe.08 / ",
        hdr_format_settings="BL+RPU / ",
        other_hdr_format=["Dolby Vision, Version 1.0, Profile 8.1, dvhe.08.06, BL+RPU / SMPTE ST 2094 App 4"],
    )
    assert from_mediainfo(mi) == VideoHdr(8, 1, 6, "BL+RPU", hdr10plus=True)


def test_hdr10plus_only_and_none():
    assert from_mediainfo(SimpleNamespace(hdr_format="SMPTE ST 2094 App 4")) == VideoHdr(hdr10plus=True)
    assert from_mediainfo(SimpleNamespace(hdr_format_commercial="HDR10+ Profile B")) == VideoHdr(hdr10plus=True)
    assert from_mediainfo(SimpleNamespace(hdr_format="SMPTE ST 2086")) == VideoHdr()
    assert from_mediainfo(None) == VideoHdr()
    assert VideoHdr().dv_name == ""


def test_profile_without_the_long_name():
    """Only the codec string: the rule set, no compatibility id."""
    mi = SimpleNamespace(hdr_format="Dolby Vision", hdr_format_profile="dvhe.05", hdr_format_settings="BL+RPU")
    assert from_mediainfo(mi) == VideoHdr(dv_profile=5, dv_layers="BL+RPU")
    assert VideoHdr(7, 6, dv_el="FEL").dv_name == "7.6 FEL"


def test_old_probes_load_without_hdr():
    data = to_json(VideoInfo(3840, 2160))
    del data["hdr"]
    assert from_json(VideoInfo, data).hdr == VideoHdr()


def test_video_stream_argv():
    argv = video_stream_argv("ffmpeg", Path("a.mkv"), start_s=10, seconds=1)
    assert argv[argv.index("-ss") + 1] == "10" and argv[argv.index("-t") + 1] == "1"
    assert argv.index("-ss") < argv.index("-i") < argv.index("-t")
    assert argv[-9:] == ["-map", "0:v:0", "-c:v:0", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-"]
    assert "-ss" not in video_stream_argv("ffmpeg", Path("a.mkv"))
    assert "0:v:1" in video_stream_argv("ffmpeg", Path("a.m2ts"), stream=1)


# A UHD Blu-ray M2TS (Godzilla Minus One's 00035.m2ts), as MediaInfo 25 reads it: the base layer and its
# enhancement layer, each HDR10 only
_BL = SimpleNamespace(track_type="Video", track_id=4113, format="HEVC", width=3840, hdr_format="SMPTE ST 2086")
_EL = SimpleNamespace(track_type="Video", track_id=4117, format="HEVC", width=1920, hdr_format="SMPTE ST 2086")


def test_a_second_hevc_track_is_noted():
    from videoforge.core.probe import _second_hevc

    general = SimpleNamespace(track_type="General", format="BDAV")
    assert _second_hevc([general, _BL, _EL], _BL)
    assert not _second_hevc([general, _BL], _BL)
    mvc = SimpleNamespace(track_type="Video", track_id=4114, format="AVC")  # a 3D disc's second view
    avc = SimpleNamespace(track_type="Video", track_id=4113, format="AVC")
    assert not _second_hevc([general, avc, mvc], avc)
    assert from_mediainfo(_BL) == VideoHdr()  # MediaInfo doesn't see the Dolby Vision


@pytest.mark.parametrize(
    ("sample", "expected"),
    [
        ((7, "FEL"), VideoHdr(7, 6, 0, "BL+EL+RPU", dv_el="FEL", dv_stream=1, hdr10plus=True)),
        ((7, "MEL"), VideoHdr(7, 6, 0, "BL+EL+RPU", dv_el="MEL", dv_stream=1, hdr10plus=True)),
        ((0, ""), VideoHdr(hdr10plus=True)),  # no RPU in the second track: MediaInfo's, as it is
    ],
)
def test_dual_layer_reads_the_second_track(monkeypatch, tmp_path, sample, expected):
    source = tmp_path / "00035.m2ts"
    source.write_bytes(b"ts")
    streams = []

    def fake_sample(_source, _size, _mtime, _ffmpeg, _dovi, stream):
        streams.append(stream)
        return sample

    monkeypatch.setattr(hdr, "_sample", fake_sample)
    tools = SimpleNamespace(ffmpeg="ffmpeg", dovi_tool="dovi_tool")
    assert hdr.dual_layer(source, tools, VideoHdr(hdr10plus=True)) == expected
    assert streams == [1]


def test_the_second_track_gives_the_rpu_and_the_enhancement_layer():
    tools = SimpleNamespace(ffmpeg="ffmpeg", dovi_tool="dovi_tool")
    src, rpu, el = Path("00035.m2ts"), Path("rpu.bin"), Path("el.hevc")
    assert "0:v:1" in hdr.rpu_argvs(tools, src, rpu, 1)[0]
    assert "0:v:0" in hdr.rpu_argvs(tools, src, rpu)[0]
    # the track is the enhancement layer already: ffmpeg copies it out, no demux
    (copy,) = hdr.el_argvs(tools, src, el, 1)
    assert copy[0] == "ffmpeg" and "0:v:1" in copy and copy[-3:] == ("hevc", "-y", str(el))
    assert hdr.el_argvs(tools, src, el)[1][:3] == ("dovi_tool", "demux", "--el-only")


def test_an_unread_second_track_warns(tmp_path):
    video = VideoInfo(3840, 2160, second_hevc=True)
    settings = EncoderSettings(encoder=Encoder.X265, depth=10)
    nope = str(tmp_path / "nope.exe")
    missing = SimpleNamespace(ffmpeg=nope, dovi_tool=nope, mkvmerge=nope, hdr10plus_tool=nope)
    assert [i.code for i in hdr.issues(video, settings, missing)] == ["hdr.dv_second_track"]
    assert hdr.issues(video, settings, None) == []
    found = VideoInfo(3840, 2160, second_hevc=True, hdr=VideoHdr(7, 6, dv_el="FEL", dv_stream=1))
    assert "hdr.dv_second_track" not in [i.code for i in hdr.issues(found, settings, missing)]


@pytest.mark.parametrize("transfer", ["smpte2084", "arib-std-b67"])
def test_an_hdr_source_at_8_bit_warns(transfer):
    """HDR10 (PQ) or HLG tagged from the source at 8-bit: a warning that names the fix; the Encoder tab's hint says
    the same. HDR10+ and Dolby Vision at 8-bit block on their own, so no second message."""
    video = VideoInfo(3840, 2160)
    video.color.transfer = transfer
    (issue,) = hdr.issues(video, EncoderSettings(encoder=Encoder.X264, depth=8))
    assert (issue.severity.value, issue.code) == ("warn", "hdr.depth")
    assert issue.message == ("An HDR source needs a 10-bit encode, or its gradients can band. Set the bit depth to 10")
    vp8 = hdr.issues(video, EncoderSettings(encoder=Encoder.VP8, depth=8, preset="2"))
    assert [i.message for i in vp8] == [
        "An HDR source needs a 10-bit encode, or its gradients can band. VP8 is 8-bit only, so choose another encoder"
    ]
    assert hdr.issues(video, EncoderSettings(encoder=Encoder.X264, depth=10)) == []
    assert hdr.issues(video, EncoderSettings(encoder=Encoder.X264, depth=8, source_color=False)) == []
    assert hdr.issues(VideoInfo(1920, 1080), EncoderSettings(encoder=Encoder.X264, depth=8)) == []
    plus = replace(video, hdr=VideoHdr(hdr10plus=True))
    assert [i.code for i in hdr.issues(plus, EncoderSettings(encoder=Encoder.X265, depth=8))] == ["hdr.hdr10plus_depth"]


def test_hdr10plus_frames_and_x264(tmp_path):
    meta = tmp_path / "hdr10plus.json"
    meta.write_text('{"JSONInfo": {"HDR10plusProfile": "B"}, "SceneInfo": [{}, {}, {}]}', encoding="utf-8")
    assert hdr10plus_frames(meta) == 3
    x264 = encoder_command("x264", EncoderSettings(), output=Path("v.264"), hdr10plus=meta)
    assert "--dhdr10-info" not in x264  # x264 has no HDR10+
    x265 = encoder_command(
        "x265", EncoderSettings(encoder=Encoder.X265, depth=10), output=Path("v.hevc"), hdr10plus=meta
    )
    assert x265[x265.index("--dhdr10-info") + 1] == str(meta)


def test_script_frames_reads_vspipe_info(monkeypatch):
    """process.run hands back vspipe's lines tagged with its name."""

    def fake_run(argvs, log, cancel=None):
        for line in ("Output Index: 0", "Width: 3840", "Frames: 1200", "FPS: 24000/1001 (23.976 fps)"):
            log(f"[vspipe] {line}")

    monkeypatch.setattr(hdr, "run", fake_run)
    assert hdr.script_frames("vspipe", Path("video.vpy")) == 1200


def test_l5_offsets_follow_crop_and_resize():
    bars = {"id": 0, "left": 0, "right": 0, "top": 276, "bottom": 276}  # 2.40:1 in 3840x2160
    plain = VideoSettings()
    assert l5_offsets(bars, plain, 3840, 2160) == {"left": 0, "right": 0, "top": 276, "bottom": 276}
    cropped = VideoSettings(crop=Crop(top=276, bottom=276))
    assert l5_offsets(bars, cropped, 3840, 2160) == dict.fromkeys(("left", "right", "top", "bottom"), 0)
    # cropped past the bars: 0, not negative (DoviCrop's -f)
    over = VideoSettings(crop=Crop(left=4, right=4, top=280, bottom=270))
    assert l5_offsets(bars, over, 3840, 2160) == {"left": 0, "right": 0, "top": 0, "bottom": 6}
    # a resize after the crop scales what's left: 3840 -> 1920 halves it
    half = VideoSettings(crop=Crop(bottom=270), resize=Resize(1920, 945))
    assert l5_offsets(bars, half, 3840, 2160) == {"left": 0, "right": 0, "top": 138, "bottom": 3}
    # the resize's src_ arguments cut the bars like a crop, before it scales them
    part = VideoSettings(resize=Resize(1920, 804, args="src_top=270, src_height=1614"))
    assert l5_offsets(bars, part, 3840, 2160) == {"left": 0, "right": 0, "top": 3, "bottom": 0}
    # a resize before the crop: the crop is in the resized picture's pixels
    first = VideoSettings(
        crop=Crop(top=138, bottom=138),
        resize=Resize(1920, 1080),
        filters=[FilterStep(FilterCategory.RESIZE, "Resize"), FilterStep(FilterCategory.CROP, "Crop")],
    )
    assert l5_offsets(bars, first, 3840, 2160) == dict.fromkeys(("left", "right", "top", "bottom"), 0)

    export = {"mode": 0, "active_area": {"crop": True, "presets": [bars], "edits": {"0-1796": 0}}}
    assert rpu_edit(export, cropped, 3840, 2160) == {
        "mode": 2,
        "active_area": {
            "crop": True,
            "presets": [{"id": 0, "left": 0, "right": 0, "top": 0, "bottom": 0}],
            "edits": {"0-1796": 0},
        },
    }
    assert rpu_edit({"presets": [bars]}, plain, 3840, 2160)["active_area"]["edits"] == {"all": 0}  # older export
    assert rpu_edit({"mode": 0}, plain, 3840, 2160) == {"mode": 2}  # no L5


def _preset(pid, top, bottom, left=0, right=0):
    return {"id": pid, "left": left, "right": right, "top": top, "bottom": bottom}


def test_l5_bars_both_export_shapes():
    """dovi_tool >= 2.3.3 wraps the area in "active_area"; older ones export it bare (DoviCrop reads both)."""
    godzilla = _preset(0, 276, 277)  # Godzilla Minus One's L5: an odd bottom
    new = {"mode": 0, "active_area": {"crop": True, "presets": [godzilla], "edits": {"0-461": 0}}}
    assert hdr.l5_bars(new) == Crop(left=0, top=276, right=0, bottom=277)
    assert hdr.l5_bars({"presets": [godzilla], "edits": {"all": 0}}) == Crop(top=276, bottom=277)
    assert hdr.l5_bars({"mode": 0}) == Crop()  # no L5 authored
    assert hdr.l5_bars({"active_area": {"presets": [], "edits": {}}}) == Crop()


def test_l5_bars_varying_aspect_keeps_every_frame():
    """IMAX scenes (another preset): each side takes the smallest bar, so the open-matte frames keep their picture;
    a preset only used in the first or last 1000 frames (a full-frame logo) doesn't count."""
    presets = [_preset(0, 0, 0), _preset(1, 276, 276), _preset(2, 140, 142, left=2, right=4)]
    film = {"active_area": {"presets": presets, "edits": {"0-239": 0, "240-90000": 1, "90001-120000": 2}}}
    assert hdr.l5_bars(film) == Crop(left=0, top=140, right=0, bottom=142)  # the logo's 0 skipped
    one = {"active_area": {"presets": presets, "edits": {"0-239": 0, "240-120000": 1}}}
    assert hdr.l5_bars(one) == Crop(top=276, bottom=276)
    # the IMAX scenes in the middle of the film count
    imax = {"active_area": {"presets": presets, "edits": {"0-50000": 1, "50001-60000": 0, "60001-120000": 1}}}
    assert hdr.l5_bars(imax) == Crop()
    # a short clip: the margin is 5% of it (23 frames of 462), so a cut still has frames left
    cut = {"active_area": {"presets": presets, "edits": {"0-10": 0, "11-461": 1}}}
    assert hdr.l5_bars(cut) == Crop(top=276, bottom=276)
    # all of it in the margin: every preset counts
    tiny = {"active_area": {"presets": presets[:2], "edits": {"0-0": 0, "1-1": 1}}}
    assert hdr.l5_bars(tiny) == Crop()


def test_l5_crop_rounds_down_and_checks_the_picture():
    l5 = Crop(top=276, bottom=277)
    # the luma crop stops 2-3 px short (the bars' soft edge): the L5's, an odd side rounded down (1 px of bar kept)
    crop, origin = hdr.l5_crop(l5, Crop(top=274, bottom=274))
    assert crop == Crop(top=276, bottom=276)
    assert origin.startswith("Dolby Vision L5 (left 0, top 276, right 0, bottom 277; detected 0, 274, 0, 274)")
    assert hdr.l5_crop(Crop(left=3, right=5, top=1), Crop(left=2, right=4))[0] == Crop(left=2, right=4)
    # past the L5 is fine: the L5 is the smaller crop (a dark scene by the bar reads as bar)
    assert hdr.l5_crop(l5, Crop(top=300, bottom=300))[0] == Crop(top=276, bottom=276)
    # the picture shows inside the L5's bar: that side takes the detected crop, and says so
    crop, origin = hdr.l5_crop(l5, Crop(top=200, bottom=274), "detected black borders")
    assert crop == Crop(top=200, bottom=276)
    assert origin.endswith("the picture shows inside the L5 bar, so detected: top 200 (L5 276)")
    # no bars: the detected crop
    assert hdr.l5_crop(Crop(), Crop(top=20, bottom=20), "detected black borders") == (
        Crop(top=20, bottom=20),
        "detected black borders (the Dolby Vision L5 has no bars)",
    )


def test_dolby_vision_x265_args():
    rpu = Path("dv_rpu.bin")
    x264 = encoder_command("x264", EncoderSettings(), output=Path("v.264"), dolby_vision=rpu)
    assert "--dolby-vision-rpu" not in x264
    x265 = encoder_command(
        "x265", EncoderSettings(encoder=Encoder.X265, depth=10), output=Path("v.hevc"), dolby_vision=rpu
    )
    i = x265.index("--dolby-vision-profile")
    assert x265[i : i + 4] == ["--dolby-vision-profile", "8.1", "--dolby-vision-rpu", "dv_rpu.bin"]
    # VBV from --level-idc, only where the job sets none
    leveled = EncoderSettings(encoder=Encoder.X265, depth=10, options={"level-idc": "5.1", "vbv-maxrate": "50000"})
    x265 = encoder_command("x265", leveled, output=Path("v.hevc"), dolby_vision=rpu)
    assert x265[i + 4 : i + 6] == ["--vbv-bufsize", "160000"] and x265.count("--vbv-maxrate") == 1
    plain = encoder_command("x265", leveled, output=Path("v.hevc"))
    assert "--vbv-bufsize" not in plain  # only for Dolby Vision


def test_svtav1hdr_metadata_args():
    """SVT-AV1-HDR: the HDR10+ JSON and the RPU after the colour, no x265 profile or VBV; profile 5's colour forced
    after the job's own flags."""
    rpu, meta = Path("dv_rpu.bin"), Path("hdr10plus.json")
    s = EncoderSettings(encoder=Encoder.SVTAV1HDR, depth=10, preset="4", extra="--color-range 0")
    argv = encoder_command("svt", s, output=Path("v.ivf"), hdr10plus=meta, dolby_vision=rpu)
    assert argv[argv.index("--hdr10plus-json") + 1] == "hdr10plus.json"
    assert argv[argv.index("--dolby-vision-rpu") + 1] == "dv_rpu.bin"
    assert "--dolby-vision-profile" not in argv and "--vbv-bufsize" not in argv and argv.count("--color-range") == 1
    five = encoder_command("svt", s, output=Path("v.ivf"), dolby_vision=rpu, dv_profile="5")
    assert five[-10:-2] == list(SVT_DV5_ARGS) and five[five.index("--color-range") :][:2] == ["--color-range", "0"]
    assert five[-2:] == ["--output", "v.ivf"] and "--hdr10plus-json" not in five
    tags = effective_container_color(None, s, "5")
    assert (tags.primaries, tags.transfer, tags.matrix, tags.full_range) == (2, 2, 2, True)
    assert effective_container_color(None, s, "8.1").full_range is False  # the job's --color-range 0


def _obu(kind: int, payload: bytes, extension: bool = False) -> bytes:
    """One OBU with its size field (and an extension byte when asked)."""
    header = bytes([(kind << 3) | (4 if extension else 0) | 2]) + (b"\x00" if extension else b"")
    size, out = len(payload), b""
    while True:
        out += bytes([(size & 0x7F) | (0x80 if size > 0x7F else 0)])
        size >>= 7
        if not size:
            return header + out + payload


def _ivf(path: Path, units: list[bytes]) -> Path:
    head = b"DKIF" + (0).to_bytes(2, "little") + (32).to_bytes(2, "little") + b"AV01" + bytes(20)
    frames = b"".join(len(u).to_bytes(4, "little") + n.to_bytes(8, "little") + u for n, u in enumerate(units))
    path.write_bytes(head + frames)
    return path


def test_av1_metadata_counts_the_t35_obus(tmp_path):
    """Each frame's HDR10+ and Dolby Vision T.35 metadata OBUs (metadata type 4), past a temporal delimiter, an
    extension byte and a long (two-byte leb128) payload; another provider's T.35 or another metadata type isn't
    counted."""
    hdr10plus = _obu(5, b"\x04" + bytes((0xB5, 0x00, 0x3C, 0x00, 0x01, 0x04)) + bytes(200))
    dovi = _obu(5, b"\x04" + bytes((0xB5, 0x00, 0x3B, 0x00, 0x00, 0x08, 0x00, 0x37, 0xCD, 0x08)) + b"rpu", True)
    other = _obu(5, b"\x04" + bytes((0xB5, 0x00, 0x31)) + b"x") + _obu(5, b"\x01" + bytes(8))  # ATSC, HDR CLL
    frame = _obu(6, bytes(40))
    units = [_obu(2, b"") + hdr10plus + dovi + frame, _obu(2, b"") + dovi + other + frame, _obu(2, b"") + frame]
    assert hdr.av1_metadata(_ivf(tmp_path / "v.ivf", units)) == (3, 1, 2)
    (tmp_path / "bad.ivf").write_bytes(b"not an ivf")
    with pytest.raises(ValueError, match="isn't an IVF"):
        hdr.av1_metadata(tmp_path / "bad.ivf")


def test_av1_output_check(tmp_path):
    """An SVT-AV1-HDR output: MediaInfo's profile 10 (an MKV's without its compatibility, an MP4's 10.1), and the
    HDR10+ and the RPU counted on every frame of the encode, which MediaInfo can't read."""
    video = VideoInfo(3840, 2160, hdr=VideoHdr(dv_profile=8, dv_compat=1, hdr10plus=True))
    s = EncoderSettings(encoder=Encoder.SVTAV1HDR, depth=10)
    meta = _obu(5, b"\x04" + bytes((0xB5, 0x00, 0x3C, 0x00, 0x01, 0x04)))
    rpu = _obu(5, b"\x04" + bytes((0xB5, 0x00, 0x3B, 0x00, 0x00, 0x08, 0x00, 0x37, 0xCD, 0x08)))
    full = _ivf(tmp_path / "full.ivf", [meta + rpu, meta + rpu])
    part = _ivf(tmp_path / "part.ivf", [meta + rpu, rpu])

    def output(dv_profile, dv_compat=None):
        return SimpleNamespace(video=SimpleNamespace(hdr=VideoHdr(dv_profile=dv_profile, dv_compat=dv_compat)))

    assert hdr.output_issues(video, s, output(10), full) == []
    assert hdr.output_issues(video, s, output(10, 1), full) == []
    messages = [i.message for i in hdr.output_issues(video, s, output(10, 1), part)]
    assert messages == ["The output has HDR10+ on only 1 of its 2 frames"]
    messages = [i.message for i in hdr.output_issues(video, s, output(10, 0), full)]
    assert messages == ["The output has Dolby Vision 10.0, not 10.1 (8.1)"]
    assert [i.code for i in hdr.output_issues(video, s, output(0), full)] == ["hdr.dv_missing"]
    no_rpu = _ivf(tmp_path / "meta.ivf", [meta, meta])
    messages = [i.message for i in hdr.output_issues(video, s, output(10), no_rpu)]
    assert messages == ["The output's Dolby Vision RPU is on 0 of its 2 frames"]
    five = replace(video, hdr=VideoHdr(dv_profile=5))
    assert hdr.output_issues(five, s, output(10), full) == []
    assert [i.code for i in hdr.output_issues(five, s, output(10, 1), full)] == ["hdr.dv_missing"]
    (tmp_path / "bad.ivf").write_bytes(b"x")
    (issue,) = hdr.output_issues(video, s, output(10), tmp_path / "bad.ivf")
    assert issue.code == "hdr.av1_unread" and "isn't an IVF" in issue.message
    # without the encode (a test that left it out) MediaInfo's HDR10+ stands
    assert [i.code for i in hdr.output_issues(video, s, output(10))] == ["hdr.hdr10plus_missing"]


def test_a_build_without_the_metadata_flags_blocks(monkeypatch):
    """Settings pointing SVT-AV1-HDR at a build whose help leaves the flags out (mainline SVT-AV1, one built
    without libdovi / hdr10plus) blocks the metadata it can't write; a build it can't read checks nothing."""
    video = VideoInfo(3840, 2160, hdr=VideoHdr(dv_profile=8, dv_compat=1, hdr10plus=True))
    video.color.master_display = "G(13250,34500)B(7500,3000)"
    s = EncoderSettings(encoder=Encoder.SVTAV1HDR, depth=10, preset="4")
    tools = SimpleNamespace(ffmpeg="", dovi_tool="", mkvmerge="", hdr10plus_tool="")
    monkeypatch.setattr(hdr, "_missing_tools", lambda *_: [])
    monkeypatch.setattr(hdr, "known_options", lambda *_: {"preset": "", "crf": ""})
    assert [i.code for i in hdr.issues(video, s, tools)] == ["hdr.svt_build", "hdr.svt_build"]
    monkeypatch.setattr(hdr, "known_options", lambda *_: {"dolby-vision-rpu": "", "hdr10plus-json": ""})
    assert hdr.issues(video, s, tools) == []
    monkeypatch.setattr(hdr, "known_options", lambda *_: {})
    assert hdr.issues(video, s, tools) == []


@pytest.mark.parametrize(
    ("options", "extra", "vbv"),
    [
        ({"vbv-maxrate": "40000", "vbv-bufsize": "30000"}, "", []),
        ({}, "", None),
        ({"level-idc": "5.1"}, "", ["--vbv-maxrate", "160000", "--vbv-bufsize", "160000"]),
        ({"level-idc": "51", "no-high-tier": ""}, "", ["--vbv-maxrate", "40000", "--vbv-bufsize", "40000"]),
        ({"level-idc": "4"}, "--vbv-maxrate=20000", ["--vbv-bufsize", "30000"]),
        ({}, "--level-idc 6.2 --no-high-tier", ["--vbv-maxrate", "240000", "--vbv-bufsize", "240000"]),
        ({"level-idc": "3"}, "", ["--vbv-maxrate", "6000", "--vbv-bufsize", "6000"]),  # no High tier
        ({"level-idc": "4.4"}, "", None),
        ({"level-idc": "high"}, "", None),
    ],
)
def test_level_vbv(options, extra, vbv):
    assert level_vbv(EncoderSettings(encoder=Encoder.X265, options=options, extra=extra)) == vbv


def test_starter_presets():
    """The starters build commands; the Dolby Vision one keeps DV on and fills x265's VBV from its level."""
    by_name = {s.name: s.settings for s in starters()}
    dv = encoder_command("x265", by_name["x265-dv"], output=Path("v.hevc"), dolby_vision=Path("rpu.bin"))
    assert dv[dv.index("--vbv-maxrate") + 1] == dv[dv.index("--vbv-bufsize") + 1] == "160000"
    assert by_name["x265-dv"].dolby_vision and not by_name["x265-hdr10"].dolby_vision
    for s in by_name.values():
        argv = encoder_command(s.encoder.value, s, output=Path("v"))
        assert s.depth == 10 and s.preset in argv
    assert starters()[0].settings is not starters()[0].settings  # fresh copies


@pytest.mark.parametrize(
    ("dv", "hdr10plus", "transfer", "expected"),
    [
        (VideoHdr(), False, "bt709", []),
        (VideoHdr(), False, "smpte2084", ["HDR10"]),
        (VideoHdr(), False, "arib-std-b67", ["HLG"]),
        (VideoHdr(), True, "smpte2084", ["HDR10+"]),
        (VideoHdr(7, 6, 6, "BL+EL+RPU", "FEL"), False, "smpte2084", ["DV 7.6 FEL", "HDR10"]),
        (VideoHdr(7, 6, 6, "BL+EL+RPU", "MEL"), True, "smpte2084", ["DV 7.6 MEL", "HDR10+"]),
        # no dovi_tool: the enhancement layer wasn't read, and it decides the encode
        (VideoHdr(7, 6, 6, "BL+EL+RPU"), False, "smpte2084", ["DV 7.6 FEL/MEL?", "HDR10"]),
        (VideoHdr(8, 1, 6, "BL+RPU"), False, "smpte2084", ["DV 8.1", "HDR10"]),
        (VideoHdr(5, None, 6, "BL+RPU"), False, "smpte2084", ["DV 5"]),  # its base layer isn't HDR10
    ],
)
def test_formats_names_the_sources_hdr(dv, hdr10plus, transfer, expected):
    video = VideoInfo(3840, 2160, hdr=replace(dv, hdr10plus=hdr10plus))
    video.color.transfer = transfer
    assert hdr.formats(video) == expected
    assert hdr.formats(None) == []


@pytest.mark.parametrize(("layers", "el", "reads"), [("BL+FEL+RPU", "FEL", False), ("BL+EL+RPU", "", True)])
def test_probe_inputs_reads_el_type_only_when_mediainfo_doesnt(monkeypatch, tmp_path, layers, el, reads):
    """MediaInfo 26.12+'s FEL / MEL stands; an older one's "BL+EL+RPU" still goes to dovi_tool."""
    from videoforge.core import jobs
    from videoforge.core.models import JobInputs, SourceInfo

    video = VideoInfo(3840, 2160, hdr=VideoHdr(7, 6, 6, layers, dv_el=el))
    monkeypatch.setattr(jobs, "probe", lambda *a, **k: SourceInfo(tmp_path / "s.mkv", "s.mkv", video))
    monkeypatch.setattr(jobs, "locate", lambda _: "dovi_tool")
    calls = []
    monkeypatch.setattr(hdr, "read_el_type", lambda *a: calls.append(a) or "MEL")
    tools = SimpleNamespace(mkvmerge="mkvmerge", ffprobe="ffprobe", dovi_tool="dovi_tool")
    probed = jobs.probe_inputs(JobInputs(tmp_path / "s.mkv"), SimpleNamespace(tools=tools))
    assert bool(calls) is reads
    assert probed.source.video.hdr.dv_el == ("MEL" if reads else el)
