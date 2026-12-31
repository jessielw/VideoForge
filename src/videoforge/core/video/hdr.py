"""A source's dynamic HDR metadata: Dolby Vision and HDR10+ (MediaInfo), a profile 7 enhancement layer's
kind (FEL or MEL: MediaInfo 26.12+ reads it from the RPU, "BL+FEL+RPU"; else a second of the RPU through
dovi_tool), and carrying both into an x265 or an SVT-AV1-HDR encode (DYNAMIC_HDR).

SVT-AV1-HDR takes the same files (`--hdr10plus-json`, `--dolby-vision-rpu`) and writes them as AV1 metadata OBUs,
Dolby Vision as AV1's profile 10 (8.1 -> 10.1, 5 -> 10.0, by the RPU). It needs no VBV; a 10-bit encode and, for
8.1, a mastering display, as x265. A profile 5 encode's colour is forced to x265's (color.SVT_DV5_ARGS).

The dovi_tool FEL / MEL read (for an older MediaInfo's "BL+EL+RPU", and a UHD Blu-ray M2TS's second track) is
dv_check's (StaxRip's "dv_check" folder): a second of the video stream from 10 s in, through dovi_tool
extract-rpu, then `dovi_tool info -f 0` on its first frame for `el_type`.

HDR10+ (as StaxRip does it): `ffmpeg ... -f hevc - | hdr10plus_tool extract -o hdr10plus.json -` into the
work folder, then x265 `--dhdr10-info hdr10plus.json`. The JSON has one entry per frame of the source, so
the script must give the same frames: a check step compares them before the encode (a trim, a frame-rate
filter or a source filter counting frames its own way would put the metadata out of step).

Dolby Vision (profile 8.1, and a profile 7 MEL as 8.1; StaxRip's flow): `ffmpeg ... | dovi_tool extract-rpu`
writes the source's RPU to the work folder, with the index: auto crop takes the source's bars from its L5
(l5_bars, l5_crop: DoviCrop's idea, checked against the detected borders). An edit step moves its L5 active area
(the letterbox offsets) by the job's crop and resize (DoviCrop's: `dovi_tool export`, each offset less the crop, at
least 0) and makes it profile 8.1 (`dovi_tool editor`, mode 2); a check compares its frames with the script's, as for HDR10+; x265
writes it (`--dolby-vision-profile 8.1 --dolby-vision-rpu`). x265 needs VBV for it (HRD; with only
`--level-idc` set, the level's max bitrate fills it, as StaxRip does), a 10-bit encode and a mastering display.
Profile 5 (StaxRip's too) stays profile 5: its base layer is IPTPQc2, not HDR10 (no mastering display; x265
writes its own colour signalling), and the edit leaves the RPU as it is but for the L5 (mode 0). 8.4 (HLG) isn't
carried yet.

A profile 7 FEL's enhancement layer is baked into the picture (StaxRip's flow, felbaker's fel.Bake): the index
lane demuxes it (`dovi_tool demux --el-only`), muxes it into an MKV with the source's frame duration (so the
source filter can seek it) and indexes it; the script's head bakes it into the base layer right after the
source (script.bake_lines), and the RPU goes on as above. The HDR10 SEI then comes from the RPU, as
Parse-Fel-Master-Data and DoVi_Scripts do it (fel_color): the mastering display's luminance from "RPU
mastering display" and MaxCLL / MaxFALL from the whole RPU's L1 (measured on the reconstructed picture, which
can be brighter than the base layer), else L6, else the source's. A source's HDR10+ is left out then (as
DoVi_Scripts' bake leaves it out): it was measured on the base layer, so its per-scene values don't fit the
baked picture.

A UHD Blu-ray's M2TS has its enhancement layer (with the RPU) in a video track of its own, which MediaInfo
doesn't read as Dolby Vision (dual_layer): its profile and FEL / MEL come from a second of that track's RPU,
and the RPU and the enhancement layer are taken from it (`-map 0:v:1`; the track is the enhancement layer
already, so ffmpeg copies it out without dovi_tool's demux). The HDR10+, as the picture, is the base layer's.
"""

from __future__ import annotations

from dataclasses import replace
from fractions import Fraction
import functools
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from videoforge.core.config import Tools
from videoforge.core.execute.process import LogFn, ToolError, run
from videoforge.core.models import Issue, Severity, SourceInfo, VideoColor, VideoHdr, VideoInfo
from videoforge.core.tools import locate
from videoforge.core.video.encoders import level_vbv
from videoforge.core.video.options import known_options
from videoforge.core.video.settings import (
    Crop,
    Encoder,
    EncoderSettings,
    FilterCategory,
    SourceFilter,
    VideoSettings,
)

logger = logging.getLogger(__name__)

# In the work folder
HDR10PLUS_JSON = "hdr10plus.json"
DV_SOURCE_RPU = "dv_source.bin"  # the source's RPU
DV_RPU = "dv_rpu.bin"  # the encode's: cropped, resized, profile 8.1 (or 5)
DV_EL_HEVC = "dv_el.hevc"  # a FEL's enhancement layer, as demuxed
DV_EL = "dv_el.mkv"  # the same in an MKV, which the source filter opens
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# vspipe --info's and dovi_tool info -s's; process.run tags lines "[vspipe] "
_FRAMES = re.compile(r"(?:^|\] )\s*Frames:\s*(\d+)", re.MULTILINE)
_L5 = ("left", "right", "top", "bottom")
L5_MARGIN = 1000  # frames at each end whose L5 presets the crop ignores (StaxRip's _autoCropThresholdBegin / End)
L5_SLACK = 4  # px a detected side may fall short of the L5 bar (a bar's soft edge) before the L5 is doubted
_PROFILE = re.compile(r"Profile (\d+)(?:\.(\d+))?")
_DVHE = re.compile(r"\b(?:dvhe|dvh1|dvav|dva1|dav1)\.(\d+)", re.IGNORECASE)
# dovi_tool info -s: "RPU mastering display: 0.0050/4000 nits", "RPU content light level (L1): MaxCLL: 0.01 nits,
# MaxFALL: 0.00 nits", "L6 metadata: Mastering display: 0.0050/4000 nits. MaxCLL: 2573 nits, MaxFALL: 684 nits"
_RPU_DISPLAY = re.compile(r"RPU mastering display:\s*([\d.]+)/([\d.]+) nits")
_RPU_L1 = re.compile(r"RPU content light level[^:]*:\s*MaxCLL:\s*([\d.]+) nits,\s*MaxFALL:\s*([\d.]+) nits")
_RPU_L6 = re.compile(r"L6 metadata:.*?MaxCLL:\s*([\d.]+) nits,\s*MaxFALL:\s*([\d.]+) nits")


def _parts(track: Any, name: str) -> list[str]:
    """A MediaInfo field with one value per HDR format ("Dolby Vision / SMPTE ST 2086"), split."""
    value = getattr(track, name, None)
    return [p.strip() for p in str(value).split(" / ")] if value else []


def _at(values: list[str], index: int) -> str:
    return values[index] if index < len(values) else ""


def from_mediainfo(track: Any) -> VideoHdr:
    """A MediaInfo video track's Dolby Vision profile, compatibility, level and layers, and HDR10+."""
    if track is None:
        return VideoHdr()
    formats = _parts(track, "hdr_format")
    hdr10plus = any("2094 App 4" in f for f in formats) or any(
        "HDR10+" in c for c in _parts(track, "hdr_format_commercial")
    )
    dv = next((n for n, f in enumerate(formats) if f.startswith("Dolby Vision")), None)
    if dv is None:
        return VideoHdr(hdr10plus=hdr10plus)
    other = getattr(track, "other_hdr_format", None) or []
    text = _at([str(o) for o in other], 0).split(" / ")[0] if other else ""
    profile, compat = 0, None
    if m := _PROFILE.search(text):  # "Dolby Vision, Version 1.0, Profile 7.6, dvhe.07.06, BL+EL+RPU, ..."
        profile, compat = int(m.group(1)), int(m.group(2)) if m.group(2) else None
    elif m := _DVHE.search(_at(_parts(track, "hdr_format_profile"), dv)):  # "dvhe.07"
        profile = int(m.group(1))
    level = _at(_parts(track, "hdr_format_level"), dv)
    layers = _at(_parts(track, "hdr_format_settings"), dv)
    # MediaInfo 26.12+ reads the RPU's el_type ("BL+FEL+RPU" / "BL+MEL+RPU"); older ones say "BL+EL+RPU"
    el = next((e for e in ("FEL", "MEL") if e in layers.split("+")), "")
    return VideoHdr(
        dv_profile=profile,
        dv_compat=compat,
        dv_level=int(level) if level.isdigit() else 0,
        dv_layers=layers,
        dv_el=el if profile == 7 else "",
        hdr10plus=hdr10plus,
    )


def video_stream_argv(
    ffmpeg: str, source: Path, *, start_s: float = 0, seconds: float = 0, stream: int = 0, stats: bool = False
) -> list[str]:
    """ffmpeg writing one of the source's video streams (the first; VideoHdr.dv_stream for its RPU and
    enhancement layer) as raw HEVC (Annex B) to stdout, as dovi_tool and hdr10plus_tool read it (StaxRip's
    command); start_s / seconds take a part of it. stats: ffmpeg prints its "frame=" progress lines too."""
    argv = [ffmpeg, "-hide_banner", "-loglevel", "error", *(["-stats"] if stats else [])]
    argv += ["-analyzeduration", "100M", "-probesize", "50M"]
    argv += ["-ss", f"{start_s:g}"] if start_s else []
    argv += ["-i", str(source)]
    argv += ["-t", f"{seconds:g}"] if seconds else []
    return [*argv, "-map", f"0:v:{stream}", "-c:v:0", "copy", "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-"]


def rpu_info(dovi_tool: str, rpu: Path, frame: int = 0) -> dict[str, Any]:
    """`dovi_tool info -f N` of an RPU file: that frame's RPU as JSON (dovi_profile, el_type, header, ...)."""
    out = subprocess.run(
        [dovi_tool, "info", "-f", str(frame), "-i", str(rpu)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=_NO_WINDOW,
    )
    start = out.stdout.find("{")  # after "Parsing RPU file..."
    if out.returncode != 0 or start < 0:
        raise ToolError(f"dovi_tool info failed: {(out.stderr or out.stdout).strip()[-300:]}", out.returncode)
    return json.loads(out.stdout[start:])


def read_el_type(source: Path, tools: Tools) -> str:
    """ "FEL" or "MEL" for a profile 7 source, from a second of its RPU (10 s in, or the start of a shorter
    file); "" when it can't be read. Cached per file, size and mtime."""
    return _rpu_sample(source, tools, 0)[1]


def dual_layer(source: Path, tools: Tools, found: VideoHdr) -> VideoHdr:
    """A UHD Blu-ray M2TS's Dolby Vision (VideoInfo.second_hevc), which MediaInfo doesn't see: profile 7 (7.6, as
    the disc's MKV remux reads) with its FEL / MEL and the stream it's in, from a second of the second video
    track's RPU. found (MediaInfo's: the HDR10+ is the base layer's) as it is when that track has no RPU."""
    profile, el_type = _rpu_sample(source, tools, 1)
    if profile != 7:
        return found
    return replace(found, dv_profile=7, dv_compat=6, dv_layers="BL+EL+RPU", dv_el=el_type, dv_stream=1)


def _rpu_sample(source: Path, tools: Tools, stream: int) -> tuple[int, str]:
    """A video stream's RPU from a second of it (10 s in, or the start of a shorter file): its dovi_profile and
    el_type; (0, "") when it has none or it can't be read. Cached per file, size and mtime."""
    try:
        st = source.stat()
    except OSError:
        return 0, ""
    return _sample(str(source), st.st_size, st.st_mtime_ns, tools.ffmpeg, tools.dovi_tool, stream)


@functools.lru_cache(maxsize=64)
def _sample(source: str, _size: int, _mtime: int, ffmpeg: str, dovi_tool: str, stream: int) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="vf_dv_") as tmp:
        rpu = Path(tmp) / "sample.bin"
        for start in (10, 0):
            dovi = [dovi_tool, "extract-rpu", "-", "-o", str(rpu)]
            ffmpeg_argv = video_stream_argv(ffmpeg, Path(source), start_s=start, seconds=1, stream=stream)
            try:
                run([ffmpeg_argv, dovi], lambda _line: None)
                if rpu.is_file() and os.path.getsize(rpu) > 0:
                    info = rpu_info(dovi_tool, rpu)
                    return int(info.get("dovi_profile") or 0), str(info.get("el_type") or "")
            except (OSError, ToolError, ValueError) as ex:
                logger.info("%s: no RPU sample from 0:v:%s at %s s: %s", Path(source).name, stream, start, ex)
    return 0, ""


def formats(video: VideoInfo | None) -> list[str]:
    """The source's HDR formats, as a release names them: "DV 7.6 FEL", "HDR10+", "HDR10", "HLG"; [] for SDR.
    A profile 7 enhancement layer whose RPU wasn't read (no dovi_tool) is "FEL/MEL?": it decides the encode."""
    if video is None:
        return []
    h, out = video.hdr, []
    if h.dv_profile:
        unread = h.dv_profile == 7 and "EL" in h.dv_layers and not h.dv_el
        out.append(f"DV {h.dv_name}" + (" FEL/MEL?" if unread else ""))
    transfer = video.color.transfer
    if h.hdr10plus:
        out.append("HDR10+")
    elif transfer == "smpte2084" and h.dv_profile != 5:  # profile 5's base layer isn't HDR10 (IPTPQc2)
        out.append("HDR10")
    elif transfer == "arib-std-b67":
        out.append("HLG")
    return out


# The encoders that write HDR10+ and Dolby Vision, and the flag each takes a mastering display by
DYNAMIC_HDR = {Encoder.X265: "master-display", Encoder.SVTAV1HDR: "mastering-display"}
_CARRIERS = "x265 and SVT-AV1-HDR"


def keeps_hdr10plus(video: VideoInfo | None, settings: EncoderSettings) -> bool:
    """Whether the encode carries the source's HDR10+: x265 or SVT-AV1-HDR, the source has it, the job didn't
    untick it, and no FEL is baked in (its HDR10+ was measured on the base layer, which the baked picture no longer
    is)."""
    return (
        video is not None
        and video.hdr.hdr10plus
        and settings.hdr10plus
        and settings.encoder in DYNAMIC_HDR
        and not bakes_fel(video, settings)
    )


def keeps_dv(video: VideoInfo | None, settings: EncoderSettings) -> bool:
    """Whether the encode carries the source's Dolby Vision: x265 or SVT-AV1-HDR, a profile 5, 7 or 8 source, and
    the job didn't untick it (issues() blocks the ones it can't carry yet)."""
    return (
        video is not None
        and video.hdr.dv_profile in (5, 7, 8)
        and settings.dolby_vision
        and settings.encoder in DYNAMIC_HDR
    )


def dv_profile(video: VideoInfo | None) -> str:
    """The profile the encode's Dolby Vision is written as (x265's --dolby-vision-profile): 5 for a profile 5
    source, 8.1 for the others (a profile 7 MEL or FEL, 8.1), as StaxRip writes them."""
    return "5" if video is not None and video.hdr.dv_profile == 5 else "8.1"


# MediaInfo's (profile, compatibility) of each written profile; in AV1, profile 10 (dvvC's: 10.0 and 10.1), whose
# compatibility MediaInfo leaves out of an MKV without colour tags ("Profile 10, dav1.10.03")
_DV_FOUND = {"5": (5, None), "8.1": (8, 1)}
_DV_FOUND_AV1 = {"5": (10, 0), "8.1": (10, 1)}
# ITU-T T.35 metadata OBUs' payload starts: the country (B5, USA) and provider code, then HDR10+'s provider-oriented
# code and application id (ST 2094-40), or Dolby's RPU header
_T35_HDR10PLUS = bytes((0xB5, 0x00, 0x3C, 0x00, 0x01, 0x04))
_T35_DOVI = bytes((0xB5, 0x00, 0x3B, 0x00, 0x00, 0x08, 0x00, 0x37, 0xCD, 0x08))
_OBU_METADATA, _METADATA_T35 = 5, 4
# dovi_tool's editor mode per written profile: 0 leaves the RPU as it is, 2 makes it 8.1 (StaxRip's)
_DV_MODES = {"5": 0, "8.1": 2}


def bakes_fel(video: VideoInfo | None, settings: EncoderSettings) -> bool:
    """Whether the encode bakes a profile 7 FEL's enhancement layer into the picture (and carries its RPU)."""
    return keeps_dv(video, settings) and video is not None and video.hdr.dv_profile == 7 and video.hdr.dv_el == "FEL"


def _missing_tools(tools: Tools | None, names: tuple[str, ...]) -> list[str]:
    return [n for n in names if not locate(getattr(tools, n))] if tools is not None else []


def _flags(settings: EncoderSettings) -> set[str]:
    """The flag names the job's options and extra arguments set ("vbv-maxrate", ...)."""
    extra = (a.lstrip("-").split("=")[0] for a in settings.extra.split() if a.startswith("--"))
    return {n.lstrip("-") for n in settings.options} | set(extra)


def issues(
    video: VideoInfo | None,
    settings: EncoderSettings,
    tools: Tools | None = None,
    video_settings: VideoSettings | None = None,
) -> list[Issue]:
    """What stands in the way of carrying the source's HDR10+ and Dolby Vision (the Encoder tab's "HDR10+ /
    Dolby Vision from the source"), and an HDR source tagged as one at 8-bit."""
    if video is None:
        return []
    out = _hdr10plus_issues(video, settings, tools) + _dv_issues(video, settings, tools, video_settings)
    return out + _depth_issues(video, settings, [i.code for i in out])


def _depth_issues(video: VideoInfo, settings: EncoderSettings, codes: list[str]) -> list[Issue]:
    """PQ or HLG tagged from the source at 8-bit (the Encoder tab's "An HDR source: encode it at 10-bit."); HDR10+
    and Dolby Vision block on their own, so they need no second message."""
    if (
        video.color.transfer not in ("smpte2084", "arib-std-b67")
        or not settings.source_color
        or settings.depth >= 10
        or {"hdr.hdr10plus_depth", "hdr.dv_depth"} & set(codes)
    ):
        return []
    fix = (
        "VP8 is 8-bit only, so choose another encoder" if settings.encoder is Encoder.VP8 else "Set the bit depth to 10"
    )
    return [Issue(Severity.WARN, "hdr.depth", f"An HDR source needs a 10-bit encode, or its gradients can band. {fix}")]


def _dv_issues(
    video: VideoInfo, settings: EncoderSettings, tools: Tools | None, video_settings: VideoSettings | None
) -> list[Issue]:
    dv = video.hdr
    if video.second_hevc and not dv.dv_profile and _missing_tools(tools, ("dovi_tool",)):
        return [
            Issue(
                Severity.WARN,
                "hdr.dv_second_track",
                "The source has a second HEVC video track that couldn't be read. It may be a UHD Blu-ray's Dolby "
                "Vision enhancement layer. Set dovi_tool in Settings › Tools, or the encode keeps only the base layer",
            )
        ]
    if dv.dv_profile == 5 and not keeps_dv(video, settings):
        return [
            Issue(
                Severity.WARN,
                "hdr.dv_profile5",
                "Dolby Vision profile 5 has no HDR10 layer. Without its RPU, the encode's colors look wrong unless the "
                "script maps them. To keep the RPU, use x265 or SVT-AV1-HDR and tick Dolby Vision from the source on "
                "the Encoder tab",
            )
        ]
    if dv.dv_profile not in (5, 7, 8) or not settings.dolby_vision:
        return []
    untick = "or untick Dolby Vision from the source on the Encoder tab"
    if settings.encoder not in DYNAMIC_HDR:
        return [
            Issue(
                Severity.WARN,
                "hdr.dv_x264",
                f"{settings.encoder.label} can't carry Dolby Vision ({_CARRIERS} can), so the encode keeps only the "
                "HDR10 layer",
            )
        ]
    out = []
    name, master = settings.encoder.label, DYNAMIC_HDR[settings.encoder]

    def block(code: str, message: str) -> None:
        out.append(Issue(Severity.BLOCK, code, f"{message}, {untick}"))

    # these two say what unticking keeps, so they don't take block()'s "or untick" tail
    if dv.dv_compat == 4:
        out.append(
            Issue(
                Severity.BLOCK,
                "hdr.dv_hlg",
                "Dolby Vision 8.4 (HLG) isn't carried yet. Untick Dolby Vision from the source on the Encoder tab, "
                "and the encode keeps the HLG layer",
            )
        )
    if dv.dv_profile == 7 and dv.dv_el not in ("MEL", "FEL"):
        out.append(
            Issue(
                Severity.BLOCK,
                "hdr.dv_el",
                "The enhancement layer's kind (FEL or MEL) couldn't be read. Check that dovi_tool is set. Or untick "
                "Dolby Vision from the source on the Encoder tab, and the encode keeps the base layer",
            )
        )
    tools_needed: tuple[str, ...] = ("ffmpeg", "dovi_tool")
    if dv.dv_profile == 7 and dv.dv_el == "FEL":
        tools_needed += ("mkvmerge",)
        if video_settings is not None and video_settings.source_filter is SourceFilter.BESTSOURCE:
            block(
                "hdr.dv_bake_bs",
                "Baking a FEL needs FFMS2 or L-SMASH as the source filter. BestSource counts this source's frames "
                "differently, so the enhancement layer and the RPU would be out of step. Pick another source filter "
                "on the Video tab",
            )
    if settings.depth != 10:
        block("hdr.dv_depth", "Dolby Vision needs a 10-bit encode. Set the bit depth to 10")
    flags = _flags(settings)
    if settings.encoder is Encoder.X265 and level_vbv(settings) is None:
        block(
            "hdr.dv_vbv",
            "x265 needs --vbv-maxrate and --vbv-bufsize for Dolby Vision (HRD). Set them in the options, or "
            "--level-idc to fill them in from its max bitrate",
        )
    if dv.dv_profile != 5 and not (settings.source_color and video.color.master_display) and master not in flags:
        block(
            "hdr.dv_master",
            f"{name}'s Dolby Vision 8.1 needs a mastering display, and the source has none or Color from the source "
            f"is off. Add --{master} in the options",
        )
    if video_settings is not None and video_settings.custom is not None:
        block(
            "hdr.dv_custom",
            "Dolby Vision follows the Video tab's crop and resize, and a custom script body's aren't known. Go back "
            "to the generated script",
        )
    if missing := _missing_tools(tools, tools_needed):
        them = "it" if len(missing) == 1 else "them"
        block("tools.missing", f"Dolby Vision needs {' and '.join(missing)}. Set {them} in Settings › Tools")
    if _lacks(settings, tools, "dolby-vision-rpu"):
        block(
            "hdr.svt_build",
            f"This {name} build can't carry Dolby Vision, because it has no --dolby-vision-rpu option (it may have "
            "been built without libdovi). Set another build in Settings › Tools",
        )
    return out


def _lacks(settings: EncoderSettings, tools: Tools | None, flag: str) -> bool:
    """Whether the SVT-AV1-HDR build Settings points at leaves flag out of its help (mainline SVT-AV1, or a build
    without libdovi / hdr10plus); False when it isn't there or lists nothing (the tool checks say so)."""
    if settings.encoder is not Encoder.SVTAV1HDR or tools is None:
        return False
    known = known_options(settings.encoder, tools)
    return bool(known) and flag not in known


def _hdr10plus_issues(video: VideoInfo, settings: EncoderSettings, tools: Tools | None) -> list[Issue]:
    if not video.hdr.hdr10plus or not settings.hdr10plus:
        return []
    untick = "or untick HDR10+ from the source on the Encoder tab"
    if settings.encoder not in DYNAMIC_HDR:
        return [
            Issue(
                Severity.WARN,
                "hdr.hdr10plus_x264",
                f"{settings.encoder.label} can't carry HDR10+ ({_CARRIERS} can), so the encode keeps only HDR10",
            )
        ]
    if bakes_fel(video, settings):
        return [
            Issue(
                Severity.WARN,
                "hdr.hdr10plus_fel",
                "HDR10+ is left out, because it describes the base layer and not the picture with the FEL baked in, "
                "which can be brighter. The Dolby Vision RPU and the HDR10 values come from the baked picture",
            )
        ]
    out = []
    if settings.depth < 10:
        out.append(
            Issue(
                Severity.BLOCK,
                "hdr.hdr10plus_depth",
                f"HDR10+ needs a 10-bit encode. Set the bit depth to 10, {untick}",
            )
        )
    if missing := _missing_tools(tools, ("ffmpeg", "hdr10plus_tool")):
        them = "it" if len(missing) == 1 else "them"
        out.append(
            Issue(
                Severity.BLOCK,
                "tools.missing",
                f"HDR10+ needs {' and '.join(missing)}. Set {them} in Settings › Tools, {untick}",
            )
        )
    if _lacks(settings, tools, "hdr10plus-json"):
        out.append(
            Issue(
                Severity.BLOCK,
                "hdr.svt_build",
                f"This {settings.encoder.label} build can't carry HDR10+, because it has no --hdr10plus-json option "
                f"(it may have been built without hdr10plus). Set another build in Settings › Tools, {untick}",
            )
        )
    return out


def hdr10plus_argvs(tools: Tools, source: Path, out: Path) -> tuple[tuple[str, ...], ...]:
    """The source's HDR10+ metadata into a JSON file: ffmpeg | hdr10plus_tool extract."""
    extract = (tools.hdr10plus_tool, "extract", "-o", str(out), "-")
    return (tuple(video_stream_argv(tools.ffmpeg, source, stats=True)), extract)


def script_frames(vspipe: str, script: Path) -> int:
    """The frames a VapourSynth script gives (`vspipe --info`)."""
    lines: list[str] = []
    run([(vspipe, "--info", str(script), "-")], lines.append)
    m = _FRAMES.search("\n".join(lines))
    if m is None:
        raise ToolError(f"vspipe --info printed no frame count for {script.name}")
    return int(m.group(1))


def hdr10plus_frames(path: Path) -> int:
    """The frames an hdr10plus_tool JSON describes."""
    with path.open(encoding="utf-8") as f:
        return len(json.load(f).get("SceneInfo") or [])


def _same_frames(frames: int, meta: int, what: str, setting: str, log: LogFn) -> None:
    if frames != meta:
        raise ToolError(
            f"The script gives {frames} frames, but the source's {what} has {meta}, so they would be out of step. "
            "A trim, a frame-rate filter, or a source filter that counts frames differently causes this. Try FFMS2, "
            f"or untick {setting} from the source on the Encoder tab to encode without it"
        )
    log(f"{what}: {meta} frames, as the script")


def check_frames(vspipe: str, script: Path, metadata: Path, log: LogFn) -> None:
    """Raise ToolError when the script's frame count isn't the HDR10+ metadata's."""
    _same_frames(script_frames(vspipe, script), hdr10plus_frames(metadata), "HDR10+ metadata", "HDR10+", log)


def rpu_argvs(tools: Tools, source: Path, out: Path, stream: int = 0) -> tuple[tuple[str, ...], ...]:
    """The source's Dolby Vision RPU into a file: ffmpeg | dovi_tool extract-rpu (as it is: mode 0), from the
    video stream holding it (VideoHdr.dv_stream)."""
    extract = (tools.dovi_tool, "-m", "0", "extract-rpu", "-", "-o", str(out))
    return (tuple(video_stream_argv(tools.ffmpeg, source, stream=stream, stats=True)), extract)


def rpu_frames(dovi_tool: str, rpu: Path) -> int:
    """The frames an RPU file describes (`dovi_tool info -s`)."""
    lines: list[str] = []
    run([(dovi_tool, "info", "-s", "-i", str(rpu))], lines.append)
    m = _FRAMES.search("\n".join(lines))
    if m is None:
        raise ToolError(f"dovi_tool info printed no frame count for {rpu.name}")
    return int(m.group(1))


def check_rpu_frames(vspipe: str, dovi_tool: str, script: Path, rpu: Path, log: LogFn) -> None:
    """Raise ToolError when the script's frame count isn't the RPU's."""
    _same_frames(script_frames(vspipe, script), rpu_frames(dovi_tool, rpu), "Dolby Vision RPU", "Dolby Vision", log)


def el_argvs(tools: Tools, source: Path, out: Path, stream: int = 0) -> tuple[tuple[str, ...], ...]:
    """A profile 7 source's enhancement layer into a raw HEVC file: ffmpeg | dovi_tool demux --el-only. A stream
    of its own (VideoHdr.dv_stream: a UHD Blu-ray M2TS's) is the layer already: ffmpeg copies it out."""
    if stream:
        return ((*video_stream_argv(tools.ffmpeg, source, stream=stream, stats=True)[:-1], "-y", str(out)),)
    demux = (tools.dovi_tool, "demux", "--el-only", "-", "-e", str(out))
    return (tuple(video_stream_argv(tools.ffmpeg, source, stats=True)), demux)


def el_mkv_argv(mkvmerge: str, hevc: Path, out: Path, default_duration_ns: int) -> tuple[str, ...]:
    """The raw enhancement layer into an MKV with the source's frame duration (raw HEVC has no timestamps, and
    the source filters seek by them)."""
    return (mkvmerge, "-o", str(out), "--default-duration", f"0:{default_duration_ns}ns", str(hevc))


def rpu_summary(dovi_tool: str, rpu: Path) -> str:
    """`dovi_tool info -s` of an RPU file. Cached per file, size and mtime (the encode's command reads it)."""
    st = rpu.stat()
    return _summary(dovi_tool, str(rpu), st.st_size, st.st_mtime_ns)


@functools.lru_cache(maxsize=16)
def _summary(dovi_tool: str, rpu: str, _size: int, _mtime: int) -> str:
    lines: list[str] = []
    run([(dovi_tool, "info", "-s", "-i", rpu)], lines.append)
    return "\n".join(lines)


def fel_color(color: VideoColor, summary: str) -> VideoColor:
    """A baked FEL's HDR10 values from its RPU's summary (rpu_summary), as Parse-Fel-Master-Data and DoVi_Scripts
    take them: the mastering display's primaries from the source (MediaInfo) and its luminance from "RPU
    mastering display"; MaxCLL / MaxFALL from L1 (the whole RPU's), else L6, else the source's."""
    out = replace(color)
    if (m := _RPU_DISPLAY.search(summary)) and color.master_display:
        lo, hi = float(m.group(1)), float(m.group(2))
        primaries = color.master_display.split("L(")[0]
        out.master_display = f"{primaries}L({math.floor(hi * 10000)},{math.floor(lo * 10000)})"
    for pattern in (_RPU_L1, _RPU_L6):
        if (m := pattern.search(summary)) and int(float(m.group(1))) > 0:
            out.max_cll, out.max_fall = int(float(m.group(1))), int(float(m.group(2)))
            break
    return out


def l5_offsets(offsets: dict[str, Any], video_settings: VideoSettings, width: int, height: int) -> dict[str, int]:
    """An L5 active area (the letterbox bars, in pixels of the width x height source) on the encode's picture:
    each side less the crop (at least 0: cropped past the bar), then less what the resize's src_ arguments cut and
    scaled by it, in the chain's order."""
    out = {k: int(offsets.get(k) or 0) for k in _L5}
    for s in video_settings.filters:
        if s.category is FilterCategory.CROP:
            c = video_settings.crop
            out = {k: max(0, v - getattr(c, k)) for k, v in out.items()}
            width, height = width - c.left - c.right, height - c.top - c.bottom
        elif s.category is FilterCategory.RESIZE and (r := video_settings.resize) is not None and width and height:
            left, top, w, h = r.window(width, height)
            cut = {"left": left, "top": top, "right": width - left - w, "bottom": height - top - h}
            scale = {"left": r.width / w, "top": r.height / h}
            scale |= {"right": scale["left"], "bottom": scale["top"]}
            out = {k: math.floor(max(Fraction(0), v - cut[k]) * scale[k] + Fraction(1, 2)) for k, v in out.items()}
            width, height = r.width, r.height
    return out


def _area(level5: dict[str, Any]) -> dict[str, Any]:
    return level5.get("active_area") or level5  # dovi_tool < 2.3.3 exports the bare active area (DoviCrop)


def l5_bars(level5: dict[str, Any]) -> Crop:
    """The letterbox bars the whole film has, from `dovi_tool export --data level5=`: per side the smallest offset of
    the presets in use, so every frame keeps its picture (a varying-aspect film's open-matte scenes too: the
    per-frame presets then carry the rest of the bars). Presets used only in the first or last L5_MARGIN frames
    (5% of a short clip) don't count, as in StaxRip: a full-frame studio logo would otherwise undo the crop."""
    area = _area(level5)
    presets = {p.get("id", 0): p for p in area.get("presets") or []}
    if not presets:
        return Crop()
    spans: list[tuple[int, int, Any]] = []
    for frames, pid in (area.get("edits") or {}).items():
        start, _, end = str(frames).partition("-")
        if start.isdigit() and end.isdigit():
            spans.append((int(start), int(end), pid))
    used = set(presets)
    if spans:
        last = max(e for _, e, _ in spans)
        margin = min(L5_MARGIN, (last + 1) // 20)
        used = {pid for s, e, pid in spans if e >= margin and s <= last - margin} or {pid for *_, pid in spans}
    chosen = [presets[i] for i in used if i in presets] or list(presets.values())
    return Crop(**{k: min(int(p.get(k) or 0) for p in chosen) for k in _L5})


def source_l5(dovi_tool: str, rpu: Path) -> Crop:
    """l5_bars of an RPU file. Cached per file, size and mtime."""
    st = rpu.stat()
    return _source_l5(dovi_tool, str(rpu), st.st_size, st.st_mtime_ns)


@functools.lru_cache(maxsize=16)
def _source_l5(dovi_tool: str, rpu: str, _size: int, _mtime: int) -> Crop:
    with tempfile.TemporaryDirectory(prefix="vf_l5_") as tmp:
        level5 = Path(tmp) / "level5.json"
        run([(dovi_tool, "export", "--data", f"level5={level5}", "-i", rpu)], lambda _line: None)
        with level5.open(encoding="utf-8") as f:
            return l5_bars(json.load(f))


def l5_crop(bars: Crop, detected: Crop, detected_name: str = "detected", mod: int = 2) -> tuple[Crop, str]:
    """The crop from a source's L5 bars (l5_bars), each side rounded down to mod (an odd bar keeps a line of it,
    which the RPU's L5 then names), and where it came from. The L5 isn't taken on trust (StaxRip takes it as it
    is): a side where the picture shows inside the bar (the detected crop more than L5_SLACK short of it) takes the
    detected crop. All-zero bars (a full-frame film, or a disc that didn't author L5) leave the detected crop."""
    if bars.is_zero:
        return detected, f"{detected_name} (the Dolby Vision L5 has no bars)"
    out, kept = {}, []
    for k in ("left", "top", "right", "bottom"):
        bar, found = getattr(bars, k), getattr(detected, k)
        side = bar - bar % mod
        if found < side - L5_SLACK:
            side = found
            kept.append(f"{k} {found} (L5 {bar})")
        out[k] = side
    origin = "Dolby Vision L5 (" + ", ".join(f"{k} {getattr(bars, k)}" for k in ("left", "top", "right", "bottom"))
    origin += f"; detected {detected.left}, {detected.top}, {detected.right}, {detected.bottom})"
    if kept:
        origin += "; the picture shows inside the L5 bar, so detected: " + ", ".join(kept)
    return Crop(**out), origin


def rpu_edit(
    level5: dict[str, Any], video_settings: VideoSettings, width: int, height: int, profile: str = "8.1"
) -> dict[str, Any]:
    """dovi_tool editor's config for the encode's RPU, from `dovi_tool export --data level5=`: the written profile
    (8.1: mode 2; 5: mode 0, as it is) and each L5 preset on the encode's picture."""
    area = _area(level5)
    presets = area.get("presets") or []
    config: dict[str, Any] = {"mode": _DV_MODES[profile]}
    if presets:
        config["active_area"] = {
            "crop": True,
            "presets": [{**p, **l5_offsets(p, video_settings, width, height)} for p in presets],
            "edits": area.get("edits") or {"all": presets[0].get("id", 0)},
        }
    return config


def edit_rpu(
    dovi_tool: str,
    rpu: Path,
    out: Path,
    video_settings: VideoSettings,
    width: int,
    height: int,
    log: LogFn,
    profile: str = "8.1",
) -> None:
    """The source's RPU (rpu) as the encode's (out): its L5 offsets following the crop and resize, as the profile
    it's written as (dv_profile). The L5 export and the editor's config are left next to out."""
    level5, config = out.with_name(out.stem + "_l5.json"), out.with_name(out.stem + "_edit.json")
    run([(dovi_tool, "export", "--data", f"level5={level5}", "-i", str(rpu))], log)
    with level5.open(encoding="utf-8") as f:
        edit = rpu_edit(json.load(f), video_settings, width, height, profile)
    config.write_text(json.dumps(edit, indent=2), encoding="utf-8")
    run([(dovi_tool, "editor", "-i", str(rpu), "-j", str(config), "-o", str(out))], log)
    presets = edit.get("active_area", {}).get("presets", [])
    areas = "; ".join(" ".join(f"{k}={p[k]}" for k in _L5) for p in presets) or "none"
    log(f"Dolby Vision RPU: profile {profile}, L5 offsets {areas}")


def _leb128(data: bytes, at: int) -> tuple[int, int]:
    """An AV1 leb128 number at data[at:]: (its value, where it ends)."""
    value = 0
    for i in range(8):
        if at + i >= len(data):
            break
        value |= (data[at + i] & 0x7F) << (7 * i)
        if not data[at + i] & 0x80:
            return value, at + i + 1
    raise ValueError("a leb128 number runs past its OBU")


def _t35(unit: bytes) -> set[bytes]:
    """The T.35 payloads' starts (_T35_*) in one temporal unit's metadata OBUs."""
    found, at = set(), 0
    while at < len(unit):
        header = unit[at]
        kind, extension, sized = (header >> 3) & 0xF, header & 4, header & 2
        at += 2 if extension else 1
        size, at = _leb128(unit, at) if sized else (len(unit) - at, at)
        payload = unit[at : at + size]
        at += size
        if kind == _OBU_METADATA and payload:
            metadata_type, start = _leb128(payload, 0)
            if metadata_type == _METADATA_T35:
                found |= {p for p in (_T35_HDR10PLUS, _T35_DOVI) if payload.startswith(p, start)}
    return found


def av1_metadata(ivf: Path) -> tuple[int, int, int]:
    """(frames, frames with HDR10+, frames with a Dolby Vision RPU) of an AV1 IVF: the ITU-T T.35 metadata OBUs
    SVT-AV1-HDR writes with each frame (--hdr10plus-json, --dolby-vision-rpu). MediaInfo reads neither HDR10+ in
    AV1 nor an MKV's profile 10 compatibility, so the output check counts them in the encode."""
    frames = hdr10plus = dovi = 0
    with ivf.open("rb") as f:
        head = f.read(32)
        if head[:4] != b"DKIF":
            raise ValueError(f"{ivf.name} isn't an IVF")
        f.seek(int.from_bytes(head[6:8], "little"))
        while len(frame := f.read(12)) == 12:
            unit = f.read(int.from_bytes(frame[:4], "little"))
            found = _t35(unit)
            frames, hdr10plus, dovi = frames + 1, hdr10plus + (_T35_HDR10PLUS in found), dovi + (_T35_DOVI in found)
    return frames, hdr10plus, dovi


def output_issues(
    video: VideoInfo | None, settings: EncoderSettings, output: SourceInfo, encode: Path | None = None
) -> list[Issue]:
    """A BLOCK when the output was meant to carry HDR10+ or Dolby Vision and MediaInfo finds none in it. An AV1
    encode's (SVT-AV1-HDR) are counted in its IVF (encode, av1_metadata): HDR10+ and the RPU on every frame, and
    MediaInfo's Dolby Vision profile 10 (its compatibility, where it reads one, 10.1 or 10.0)."""
    found = output.video.hdr if output.video is not None else None
    if found is None:
        return []
    out = []
    av1 = settings.encoder.svt
    hdr10plus, dv = keeps_hdr10plus(video, settings), keeps_dv(video, settings)
    counts = None
    if av1 and (hdr10plus or dv) and encode is not None and encode.is_file():
        try:
            counts = av1_metadata(encode)
        except (OSError, ValueError) as error:
            return [Issue(Severity.BLOCK, "hdr.av1_unread", f"The encode's HDR metadata couldn't be read: {error}")]
    if hdr10plus and (counts[1] < counts[0] if counts else not found.hdr10plus):
        what = f"HDR10+ on only {counts[1]} of its {counts[0]} frames" if counts and counts[1] else "no HDR10+ metadata"
        out.append(Issue(Severity.BLOCK, "hdr.hdr10plus_missing", f"The output has {what}"))
    want = dv_profile(video)
    if not dv:
        return out
    if av1:
        profile, compat = _DV_FOUND_AV1[want]
        carried = found.dv_profile == profile and found.dv_compat in (compat, None)
        if carried and counts and counts[2] < counts[0]:
            out.append(
                Issue(
                    Severity.BLOCK,
                    "hdr.dv_missing",
                    f"The output's Dolby Vision RPU is on {counts[2]} of its {counts[0]} frames",
                )
            )
        want = f"{profile}.{compat} ({want})"
    else:
        carried = (found.dv_profile, found.dv_compat) == _DV_FOUND[want]
    if not carried:
        what = f"Dolby Vision {found.dv_name}" if found.dv_profile else "no Dolby Vision"
        out.append(Issue(Severity.BLOCK, "hdr.dv_missing", f"The output has {what}, not {want}"))
    return out
