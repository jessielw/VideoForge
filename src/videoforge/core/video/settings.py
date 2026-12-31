"""What a job does to the video: the VapourSynth processing and the encoder settings.

Both are plain data, stored with the job and edited in the UI. script.py turns
VideoSettings into a script; encoders.py turns EncoderSettings into command lines.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from fractions import Fraction
import math
import re
from typing import Any


class SourceFilter(StrEnum):
    FFMS2 = "ffms2"  # core.ffms2.Source: quick index (the default)
    BESTSOURCE = "bestsource"  # core.bs.VideoSource: exact seeking, slow first index (decodes the whole video)
    LSMASH = "lsmash"  # core.lsmas.LWLibavSource

    @property
    def applies_pulldown(self) -> bool:
        """It can repeat fields by the stream's pulldown flags (BestSource's rff, L-SMASH's repeat); FFMS2 can't."""
        return self is not SourceFilter.FFMS2


@dataclass(slots=True)
class Crop:
    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0

    @property
    def is_zero(self) -> bool:
        return not (self.left or self.top or self.right or self.bottom)


KERNELS = ("Spline36", "Spline64", "Lanczos", "Bicubic", "Bilinear", "Point")  # frontend/src/lib/resize.ts
DEFAULT_KERNEL = "Spline36"
# One extra argument of a resize and the comma after it: name=number or name='text'. frontend/src/lib/resize.ts has the
# same rules.
_RESIZE_ARG = re.compile(
    r"""\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(-?(?:(?:0|[1-9][0-9]*)(?:[.][0-9]+)?|[.][0-9]+)"""
    r"""|'[^'"\\\r\n]*'|"[^'"\\\r\n]*")\s*(,|$)"""
)
_RESIZE_WINDOW = ("src_left", "src_top", "src_width", "src_height")


def resize_args(text: str) -> dict[str, str]:
    """A resize's extra arguments ("src_top=1, src_height=1606") by name, each value as Python source. Only plain
    numbers and text, so stored or imported settings can't put other code in the call. ValueError says what's wrong;
    a name core.resize doesn't know is VapourSynth's to refuse."""
    out: dict[str, str] = {}
    at = 0
    text = text.strip()
    while at < len(text):
        m = _RESIZE_ARG.match(text, at)
        if m is None:
            raise ValueError(
                "Resize arguments are name=value pairs with commas between, such as src_top=1, src_height=1606"
            )
        name, value = m[1], m[2]
        if name in ("clip", "width", "height"):
            raise ValueError(f"Resize arguments can't set {name}: it's already in the call")
        if name in out:
            raise ValueError(f"Resize arguments set {name} twice")
        if name in _RESIZE_WINDOW and value[0] in "'\"":
            raise ValueError(f"Resize argument {name} must be a number")
        if name in ("src_width", "src_height") and Fraction(value) <= 0:
            raise ValueError(f"Resize argument {name} must be more than 0")
        out[name] = value
        at = m.end()
    return out


@dataclass(slots=True)
class Resize:
    width: int
    height: int  # with keep_ar, the last fitted height: each replan fits it to the job's source and crop
    kernel: str = DEFAULT_KERNEL  # one of KERNELS: it is written into the script as a core.resize function name
    # StaxRip's resize: the height follows the width, so the square-pixel output keeps the display aspect
    # ratio of the picture going in (the cropped source, an anamorphic one's pixel aspect included).
    keep_ar: bool = False
    mod: int = 2  # both sides are a multiple of this
    # More arguments for the core.resize call (resize_args), such as "src_top=1, src_height=1606". Not in the repr:
    # the Dolby Vision step's key has that, and a job from before this field must keep its key.
    args: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        resize_args(self.args)  # ValueError: refused, not dropped, so the picture is never silently another one
        # Imported or stored data can't put code in the script: anything else falls back to the default.
        if self.kernel not in KERNELS:
            self.kernel = DEFAULT_KERNEL

    def window(self, width: int, height: int) -> tuple[Fraction, Fraction, Fraction, Fraction]:
        """The part of a width x height picture the resize reads: left, top, width, height (its src_ arguments).
        As in VapourSynth, src_top alone moves the window without making it smaller."""
        a = resize_args(self.args)
        left, top = Fraction(a.get("src_left", 0)), Fraction(a.get("src_top", 0))
        return left, top, Fraction(a.get("src_width", width)), Fraction(a.get("src_height", height))


SQUARE_ENOUGH = Fraction(1, 100)  # a pixel this close to square is written as square


def round_mod(value: Fraction | float, mod: int) -> int:
    """The nearest multiple of mod (halves up; at least mod). frontend/src/lib/resize.ts does the same."""
    return max(mod, math.floor(Fraction(value) / mod + Fraction(1, 2)) * mod)


def fit_height(
    width: int, src_width: int | Fraction, src_height: int | Fraction, sar: Fraction = Fraction(1), mod: int = 2
) -> int:
    """The height of a width-wide, square-pixel picture with the display aspect ratio of src_width x
    src_height pixels shaped sar (width / height of one pixel)."""
    return round_mod(Fraction(width * src_height) / (src_width * sar), mod)


def fit_width(height: int, src_width: int, src_height: int, sar: Fraction = Fraction(1), mod: int = 2) -> int:
    return round_mod(Fraction(height) * src_width * sar / src_height, mod)


def ar_error(width: int, height: int, src_width: int, src_height: int, sar: Fraction = Fraction(1)) -> float:
    """How far width x height's aspect ratio is from the source's display aspect ratio, in percent."""
    return float((Fraction(width, height) / (Fraction(src_width, src_height) * sar) - 1) * 100)


class FilterCategory(StrEnum):
    """Where a filter goes in the chain: a new one is placed after the others of its category and those
    before it (StaxRip's categories, with field matching before the crop so the crop can't break it)."""

    FIELD = "field"  # IVTC, deinterlacing
    CROP = "crop"
    SUBTITLE = "subtitle"  # burned in: StaxRip puts it right after the crop
    RESTORATION = "restoration"  # dirty lines, deblocking, dehaloing
    NOISE = "noise"  # denoising
    LINE = "line"  # anti-aliasing, sharpening
    RESIZE = "resize"
    DEBAND = "deband"
    GRAIN = "grain"
    CUSTOM = "custom"  # the user's own lines

    @property
    def rank(self) -> int:
        return list(FilterCategory).index(self)


@dataclass(slots=True)
class FilterStep:
    category: FilterCategory
    name: str
    # Lines that read and reassign `clip`. The crop and resize steps have none: theirs come from
    # VideoSettings.crop and .resize (the steps only say where in the chain they go).
    script: str = ""
    enabled: bool = True


def default_chain() -> list[FilterStep]:
    return [FilterStep(FilterCategory.CROP, "Crop"), FilterStep(FilterCategory.RESIZE, "Resize")]


@dataclass(slots=True)
class VideoSettings:
    source_filter: SourceFilter = SourceFilter.FFMS2
    crop: Crop = field(default_factory=Crop)
    resize: Resize | None = None
    # The processing, in order: always one crop step and one resize step, and any filters around them.
    filters: list[FilterStep] = field(default_factory=default_chain)
    # A whole processing body instead of the filters (also reads `src`, assigns `clip`).
    custom: str | None = None
    # The source's pulldown flags applied (soft telecine, a DVD's 2:3 pulldown): its fields repeated as a player
    # shows them, so film comes out telecined at 29.97 for an IVTC to match, like the parts telecined for real.
    # Off, the source filter gives the stored frames. BestSource and L-SMASH Works only (field_issues).
    pulldown: bool = False

    def __post_init__(self) -> None:
        # Exactly one crop and one resize step: a missing one goes in at its category's place.
        steps: list[FilterStep] = []
        seen: set[FilterCategory] = set()
        for s in self.filters:
            if s.category in (FilterCategory.CROP, FilterCategory.RESIZE):
                if s.category in seen:
                    continue
                seen.add(s.category)
                s.enabled = True
            steps.append(s)
        for missing in (c for c in default_chain() if c.category not in seen):
            at = next((i for i, s in enumerate(steps) if s.category.rank > missing.category.rank), len(steps))
            steps.insert(at, missing)
        self.filters = steps

    @staticmethod
    def upgrade_json(data: dict[str, Any]) -> dict[str, Any]:
        """Settings saved before the chain: `filters` was extra lines after the crop and resize."""
        lines = data.get("filters")
        if not isinstance(lines, str):
            return data
        chain = [{"category": "crop", "name": "Crop"}, {"category": "resize", "name": "Resize"}]
        if lines.strip():
            chain.append({"category": "custom", "name": "Custom", "script": lines})
        return {**data, "filters": chain}

    def output_size(self, width: int, height: int) -> tuple[int, int]:
        """The size the crop and resize make of a width x height source, in their chain order."""
        for s in self.filters:
            if s.category is FilterCategory.CROP:
                c = self.crop
                width, height = width - c.left - c.right, height - c.top - c.bottom
            elif s.category is FilterCategory.RESIZE and self.resize is not None:
                width, height = self.resize.width, self.resize.height
        return width, height

    def resize_input(self, width: int, height: int) -> tuple[Fraction, Fraction]:
        """The size going into the resize step: the source's, less the crop when it comes first, or the part of
        that its src_width and src_height arguments take."""
        for s in self.filters:
            if s.category is FilterCategory.RESIZE:
                break
            if s.category is FilterCategory.CROP:
                c = self.crop
                width, height = width - c.left - c.right, height - c.top - c.bottom
        if self.resize is None:
            return Fraction(width), Fraction(height)
        return self.resize.window(width, height)[2:]

    def fit_resize(self, width: int, height: int, sar: Fraction = Fraction(1)) -> bool:
        """A keep_ar resize fitted to a width x height source (sar-shaped pixels) and the crop: the width
        on its mod, the height following it. True when that changed the size."""
        r = self.resize
        if r is None or not r.keep_ar or self.custom is not None:
            return False
        in_w, in_h = self.resize_input(width, height)
        if in_w <= 0 or in_h <= 0:
            return False
        w = round_mod(r.width, r.mod)
        h = fit_height(w, in_w, in_h, sar, r.mod)
        if (w, h) == (r.width, r.height):
            return False
        r.width, r.height = w, h
        return True

    def output_sar(self, width: int, height: int, sar: Fraction = Fraction(1)) -> Fraction | None:
        """The encode's pixel aspect ratio for a width x height source of sar-shaped pixels, so it plays at
        the shape it had (vspipe's y4m carries none: the encoder is told). Without a resize, the source's
        (a crop doesn't change a pixel's shape); after a keep-AR resize, square; after a fixed size, the
        pixel shape that undoes its stretch (square when that's within SQUARE_ENOUGH, as a fixed size
        rounded from the aspect is). None for a custom body: its size isn't known here."""
        if self.custom is not None:
            return None
        r = self.resize
        if r is None:
            return sar
        if r.keep_ar:
            return Fraction(1)
        in_w, in_h = self.resize_input(width, height)
        if min(in_w, in_h, r.width, r.height) <= 0:
            return Fraction(1)
        shape = (sar * in_w * r.height / (in_h * r.width)).limit_denominator(10000)
        return Fraction(1) if abs(shape - 1) <= SQUARE_ENOUGH else shape


class Encoder(StrEnum):
    X264 = "x264"
    X265 = "x265"
    VP8 = "vp8"  # ffmpeg's libvpx, as StaxRip encodes VP8 / VP9
    VP9 = "vp9"
    SVTAV1 = "svtav1"  # SvtAv1EncApp, as StaxRip's SVT-AV1 encoder
    # juliobbv-p's SVT-AV1-HDR fork (also SvtAv1EncApp): SVT-AV1's command line, plus HDR10+ and Dolby Vision
    SVTAV1HDR = "svtav1hdr"

    @property
    def svt(self) -> bool:
        """An SvtAv1EncApp build: SVT-AV1 or SVT-AV1-HDR, which share its command line and its IVF output."""
        return self in (Encoder.SVTAV1, Encoder.SVTAV1HDR)

    @property
    def libvpx(self) -> bool:
        """Encoded by ffmpeg (libvpx) into an IVF. The stream has no pixel aspect and little colour (VP9 the
        matrix and the range, VP8 none): the mux writes them (encoders.py)."""
        return self in (Encoder.VP8, Encoder.VP9)

    @property
    def label(self) -> str:
        """The name messages and the UI show."""
        return {"vp8": "VP8", "vp9": "VP9", "svtav1": "SVT-AV1", "svtav1hdr": "SVT-AV1-HDR"}.get(self.value, self.value)

    @property
    def ivf(self) -> bool:
        """Writes an IVF (VP8, VP9, AV1), whose stream has no pixel aspect: the mux tags it, with the colour."""
        return self.libvpx or self.svt

    @property
    def video_format(self) -> str:
        """The video format MediaInfo reads its stream as (VideoInfo.format): AVC, HEVC, VP8, VP9, AV1."""
        return {"x264": "AVC", "x265": "HEVC", "vp8": "VP8", "vp9": "VP9"}.get(self.value, "AV1")


class RateControl(StrEnum):
    CRF = "crf"  # one pass, constant quality
    ABR = "abr"  # one pass, average bitrate
    TWO_PASS = "2pass"  # noqa: S105 (two passes, average bitrate)


@dataclass(slots=True)
class EncoderSettings:
    encoder: Encoder = Encoder.X264
    rate_control: RateControl = RateControl.CRF
    crf: float = 18.0
    bitrate_kbps: int = 10000
    # 2-pass: the output file's size in MB (decimal), which sets the bitrate instead (core/video/target.py)
    target_mb: int | None = None
    # VP8 / VP9: ffmpeg's -cpu-used (0 slowest); SVT-AV1: --preset (-1 to 13, 13 fastest; SVT-AV1-HDR from -3)
    preset: str = "slower"
    tune: str = ""  # x264 / x265; SVT-AV1: --tune's number
    depth: int = 8  # output bit depth; the script converts to it
    # --name value pairs, in order; an empty value is a bare flag (e.g. "no-fast-pskip": "").
    options: dict[str, str] = field(default_factory=dict)
    extra: str = ""  # raw arguments appended last
    source_color: bool = True  # tag the encode with the source's colour description and HDR10 metadata (color.py)
    # the options' and extra arguments' colour flags win over the source's (a source whose tags are wrong); off, a
    # flag the source has a value for is dropped from them, as StaxRip's "Import VUI metadata" replaces its profile's
    color_override: bool = False
    hdr10plus: bool = True  # carry a source's HDR10+ metadata into an x265 or SVT-AV1-HDR encode (hdr.py)
    # carry a source's Dolby Vision (as profile 8.1, or 5) into an x265 or SVT-AV1-HDR encode (hdr.py)
    dolby_vision: bool = True

    @property
    def passes(self) -> int:
        return 2 if self.rate_control is RateControl.TWO_PASS else 1
