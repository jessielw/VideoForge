"""Audio encodes: what each one makes (ENCODES) and the command for a planned track.

DeeZy 2 (DEE 6.7, and dee_shim when it is there) makes DD, DDP and DDP Atmos, ffmpeg | qaac makes AAC,
ffmpeg | opusenc makes Opus,
and ffmpeg's own encoders make FLAC, Opus, AAC, AC-3, E-AC-3, MP3 and Vorbis. ENCODES is the one list
the planner, the tool checks and the UI read: a new encode is an AudioAction, an entry
here and its command. Each encode's options are per-track settings; a rule set's
AudioSettings can change some of their defaults (option_defaults).

Delay: the source's "delay relative to video" is applied exactly once. DeeZy
never reads it from the container (only from --delay or a "DELAY Xms" file name
token), so we pass it explicitly; DeeZy bakes it into the stream (padding or
trimming, plus DEE's own priming) and the output starts at 0. ffmpeg (alone or
into qaac or opusenc) starts at the first audio sample, so those get the delay at mux
(mkvmerge --sync).

Normalize (StaxRip's ffmpeg modes; DeeZy's DEE measures its own dialogue level): peak and loudnorm read the
track first (measure_argv, core/execute/loudness.py) and the encode applies what that found; dynaudnorm is one
pass. The measure runs the encode's own downmix first, so the level it reads is the output's.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
import shutil
import sys

from videoforge.core import dee
from videoforge.core.arguments import split_args
from videoforge.core.config import PROJECT_ROOT, Tools, tools_dir
from videoforge.core.execute.process import ToolError
from videoforge.core.macros import MacroDoc, MacroValue, expand, fill
from videoforge.core.models import AudioAction, AudioCodec, Layout, PlannedAudio


def _layouts(*names: str) -> tuple[Layout, ...]:
    return tuple(Layout.parse(n) for n in names)


@dataclass(frozen=True, slots=True)
class EncodeOption:
    """One setting of an encode, kept as text in TrackOverride.options / PlannedAudio.options."""

    key: str
    label: str
    default: str
    choices: tuple[tuple[str, str], ...] = ()  # (value, label); a pick list when set
    int_range: tuple[int, int] | None = None  # a whole number in this range when set
    num_range: tuple[float, float] | None = None  # a number (decimals too) in this range when set
    help: str = ""  # anything else is free text
    when: tuple[str, str] | None = None  # (key, value): used only while that option has that value

    @property
    def range(self) -> tuple[float, float] | None:
        return self.int_range or self.num_range

    def problem(self, value: str) -> str:
        """Why this value can't be used ("" when it can)."""
        if self.choices and value not in {v for v, _ in self.choices}:
            return f"{self.label} must be one of {', '.join(v for v, _ in self.choices)}"
        if self.int_range:
            lo, hi = self.int_range
            if not value.lstrip("-").isdigit() or not lo <= int(value) <= hi:
                return f"{self.label} must be a whole number from {lo} to {hi}"
        if self.num_range:
            lo, hi = self.num_range
            try:
                ok = lo <= float(value) <= hi  # False for nan
            except ValueError:
                ok = False
            if not ok:
                return f"{self.label} must be a number from {lo:g} to {hi:g}"
        if not self.choices and not self.range and value.count('"') % 2:
            return f"{self.label} has an unclosed quote"
        return ""


def _extra(tool: str, example: str) -> EncodeOption:
    return EncodeOption("extra", f"Extra {tool} arguments", "", help=f"Added to the {tool} command, e.g. {example}")


_EXTRA = _extra("ffmpeg", "-cutoff 20000")
_DRC = (
    ("", "DeeZy's default (film light)"),
    ("film_standard", "Film standard"),
    ("film_light", "Film light"),
    ("music_standard", "Music standard"),
    ("music_light", "Music light"),
    ("speech", "Speech"),
    ("none", "None"),
)
_DEEZY = (
    EncodeOption("drc_line", "DRC line mode", "", choices=_DRC, help="Dynamic range compression"),
    EncodeOption("drc_rf", "DRC RF mode", "", choices=_DRC, help="Dynamic range compression"),
    EncodeOption("dialnorm", "Dialogue level (dialnorm)", "0", int_range=(-31, 0), help="0 lets DEE measure it"),
    EncodeOption(
        "deezy_debug",
        "DeeZy debug mode",
        "off",
        choices=(("off", "Off"), ("on", "On")),
        help="Enables DeeZy debug logging for this encode",
    ),
)
# DeeZy's DD+ loudness options, by option key
DDP_LOUDNESS_FLAGS = {"loudness_target": "--loudness-target", "peak_limit": "--peak-limit", "user_data": "--user-data"}
_DDP_LOUDNESS = (
    EncodeOption(
        "loudness_target",
        "Loudness target (LKFS)",
        "",
        int_range=(-31, -8),
        help="Measures and corrects the loudness. Can't be combined with a dialnorm other than 0, "
        "and isn't available for Blu-ray DDP",
    ),
    EncodeOption(
        "peak_limit",
        "Peak limit (dBTP)",
        "",
        num_range=(-12, -0.1),
        help="Works with a loudness target, and isn't used for Blu-ray DDP",
    ),
    EncodeOption("user_data", "User data", "", int_range=(-1, 65535), help="-1 leaves it out"),
)
_SURROUND_3DB = EncodeOption(
    "surround_3db",
    "Surround 3 dB attenuation",
    "off",
    choices=(("off", "Off"), ("on", "On")),
    help="Lowers the surround channels by 3 dB. Off is DEE's default; DeeZy 1 had it on",
)
_STEREO_DOWNMIX = EncodeOption(
    "stereo_downmix",
    "Stereo downmix",
    "",
    choices=(
        ("", "DeeZy's default"),
        ("loro", "Lo/Ro"),
        ("ltrt", "Lt/Rt"),
        ("dpl2", "Dolby Pro Logic II"),
    ),
    help="Used when making 2.0 from more channels",
)
_DIALNORM = EncodeOption(
    "dialnorm",
    "Dialogue level (dialnorm)",
    "-31",
    int_range=(-31, -1),
    help="-31 leaves the level as it is. Players turn quieter dialogue up",
)


_LOUDNORM = ("normalize", "loudnorm")
_NORMALIZE = (
    EncodeOption(
        "normalize",
        "Normalize",
        "",
        choices=(
            ("", "Off"),
            ("peak", "Peak to 0 dB (volumedetect)"),
            ("loudnorm", "Loudness, EBU R128 (loudnorm)"),
            ("dynaudnorm", "Dynamic (dynaudnorm)"),
        ),
        help="Peak and Loudness read the whole track before encoding",
    ),
    EncodeOption("loudnorm_i", "Target loudness (LUFS)", "-24", num_range=(-70, -5), when=_LOUDNORM),
    EncodeOption("loudnorm_tp", "Highest true peak (dBTP)", "-2", num_range=(-9, 0), when=_LOUDNORM),
    EncodeOption(
        "loudnorm_lra",
        "Loudness range (LU)",
        "7",
        num_range=(1, 50),
        help="A source with a wider range is compressed to fit",
        when=_LOUDNORM,
    ),
)


# DEE 6.7's data rates (`deezy bitrates`): DeeZy moves any other to the nearest one, so the plan checks them.
_DDP_RATES = (
    *(32, 40, 48, 56, 64, 72, 80, 88, 96, 104, 112, 120, 128, 144, 160, 176, 192, 200, 208, 216, 224, 232, 240),
    *(248, 256, 272, 288, 304, 320, 336, 352, 368, 384, 400, 448, 512, 576, 640, 704, 768, 832, 896, 960, 1008, 1024),
)
DDP_RATES = {
    "1.0": _DDP_RATES,
    "2.0": tuple(r for r in _DDP_RATES if r >= 96),
    "5.0": tuple(r for r in _DDP_RATES if r >= 192),  # coded as 5.1 without its LFE
    "5.1": tuple(r for r in _DDP_RATES if r >= 192),
    # through dee_shim (DEE alone has no streaming 7.1)
    "7.1": (384, 448, 504, 576, 640, 704, 768, 832, 896, 960, 1008, 1024, 1152, 1280, 1408, 1512, 1536, 1664, 1792),
}
DDP_BLURAY_RATES = {"7.1": (768, 1024, 1280, 1536, 1664)}
# DEE's DD (AC-3) rates: 5.0 is coded as 5.1 without its LFE, at 5.1's rates
_DD_RATES = (96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)
DD_RATES = {
    "1.0": _DD_RATES,
    "2.0": _DD_RATES,
    "5.0": tuple(r for r in _DD_RATES if r >= 224),
    "5.1": tuple(r for r in _DD_RATES if r >= 224),
}
ATMOS_RATES = {
    "streaming": {"5.1": (384, 448, 576, 640, 768, 1024)},
    "bluray": {"7.1": (1152, 1280, 1408, 1512, 1536, 1664)},  # through dee_shim; "standard" takes 448 to 2048
}
# Each encode's modes that only DeeZy's dee_shim makes (tools.tool_issues blocks them without it)
SHIM_ATMOS_MODES = ("standard", "bluray")

MP3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
AC3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)


@dataclass(frozen=True, slots=True)
class AudioEncode:
    """One way to encode an audio track."""

    action: AudioAction
    label: str
    codec: AudioCodec
    suffix: str  # of the encoded file in the work folder
    layouts: tuple[Layout, ...]  # output layouts it takes
    tools: tuple[str, ...]  # Tools field names it needs
    ffmpeg_encoder: str = ""  # an encoder the ffmpeg build must have
    # Default kb/s by output channels (the nearest count for others, the lower on a tie); None = no bitrate (lossless).
    bitrates: dict[int, int] | None = None
    bitrate_range: tuple[int, int] | None = None  # allowed kb/s (None = not checked here)
    bitrate_choices: tuple[int, ...] = ()  # only these, when set
    per_channel_max: int | None = None  # kb/s per channel
    layout_rates: Mapping[str, tuple[int, ...]] | None = None  # only these kb/s, by output layout (others: any)
    vbr_default: bool = False  # no bitrate set = the encoder's quality VBR
    default_max: Layout | None = None  # the default layout is at most this (a downmix below it is chosen)
    delay_in_encode: bool = False  # it applies the source delay itself, so the mux must not
    # it codes the source's own speakers: no center or LFE the source lacks (DDP's 5.0 to 5.1 aside)
    adds_no_speakers: bool = False
    upmixes_50: bool = False  # it can add a silent LFE to a 5.0 source (DeeZy's --upmix-50-to-51)
    options: tuple[EncodeOption, ...] = ()
    # A custom encoder's (core.custom_audio) command templates, filled in by audio_macros: two are piped
    templates: tuple[str, ...] = ()
    filter: str = ""  # ... and its own ffmpeg filter, with macros: last in %filters% (after layout and normalize)

    def configured(self, options: Mapping[str, str]) -> AudioEncode:
        """The layouts, defaults and rates for the selected encoder mode."""
        if self.action is AudioAction.DDP and options.get("ddp_mode") == "bluray":
            return replace(self, layouts=_layouts("7.1"), bitrates={8: 1280}, layout_rates=DDP_BLURAY_RATES)
        if self.action is AudioAction.ATMOS and options.get("atmos_mode") == "standard":
            return replace(
                self, layouts=_layouts("7.1"), bitrates={8: 1152}, layout_rates=None, bitrate_range=(448, 2048)
            )
        if self.action is AudioAction.ATMOS and options.get("atmos_mode") == "bluray":
            return replace(self, layouts=_layouts("7.1"), bitrates={8: 1280}, layout_rates=ATMOS_RATES["bluray"])
        return self

    def resolve_options(
        self, given: dict[str, str], defaults: dict[str, str] | None = None
    ) -> tuple[dict[str, str], list[str]]:
        """Every option's value (the given one, else the rule set's default, else the option's own),
        and the problems with given ones. Keys this encode doesn't have are dropped (another encode's)."""
        out, problems = {}, []
        for o in self.options:
            default = (defaults or {}).get(o.key, o.default)
            value = given.get(o.key, default).strip()
            problem = o.problem(value) if value != default else ""
            if problem:
                problems.append(problem)
                value = default
            out[o.key] = value
        return out, problems

    def default_layout(self, source: Layout) -> Layout:
        """The source's layout when this encode takes it (up to its default_max); else the biggest one it
        takes that is no bigger (and, for DDP, adds no speaker: a 7.0 source makes 5.0)."""
        cap = self.default_max.channels if self.default_max else source.channels
        fits = [
            lay
            for lay in self.layouts
            if lay.channels <= min(source.channels, cap) and not (self.adds_no_speakers and self._adds(source, lay))
        ]
        if source in fits:
            return source
        return max(fits, key=lambda lay: (lay.channels, lay.lfe)) if fits else self.layouts[0]

    @staticmethod
    def _adds(source: Layout, layout: Layout) -> bool:
        return layout.main > source.main or layout.lfe > source.lfe

    def upmix_50(self, source: Layout, layout: Layout) -> bool:
        """True for DD's or DDP's 5.1 from a source of five or more speakers and no LFE (5.0, 6.0, 7.0), the one
        upmix allowed: DeeZy adds a silent LFE to a 5.0 source (--upmix-50-to-51), so a bigger one is downmixed to
        5.0 for it first (needs_downmix)."""
        return (
            self.upmixes_50
            and source.main >= 5
            and not source.lfe
            and layout == Layout(5, 1)
            and layout in self.layouts
        )

    def upmixes(self, source: Layout, layout: Layout) -> bool:
        """True when this layout needs channels the source doesn't have (for DDP, any speaker it lacks:
        DeeZy codes a source without an LFE without one)."""
        if self.upmix_50(source, layout):
            return False
        return layout.channels > source.channels or (self.adds_no_speakers and self._adds(source, layout))

    def default_bitrate(self, layout: Layout) -> int | None:
        if not self.bitrates or self.vbr_default:
            return None
        nearest = min(self.bitrates, key=lambda c: (abs(c - layout.channels), c))
        return self.bitrates[nearest]

    def bitrate_problem(self, kbps: int, layout: Layout) -> str:
        """Why this bitrate can't be used ("" when it can)."""
        if self.bitrates is None:
            return ""
        if self.bitrate_choices and kbps not in self.bitrate_choices:
            return f"{self.label} takes {', '.join(map(str, self.bitrate_choices))} kb/s"
        if self.bitrate_range and not self.bitrate_range[0] <= kbps <= self.bitrate_range[1]:
            return f"{self.label} takes {self.bitrate_range[0]} to {self.bitrate_range[1]} kb/s"
        if self.per_channel_max and kbps > self.per_channel_max * layout.channels:
            return f"{self.label} takes at most {self.per_channel_max} kb/s per channel"
        if self.layout_rates and (rates := self.layout_rates.get(str(layout))) and kbps not in rates:
            near = [
                r
                for r in (
                    max((r for r in rates if r < kbps), default=0),
                    min((r for r in rates if r > kbps), default=0),
                )
                if r
            ]
            return f"{self.label} at {layout} takes {' or '.join(map(str, near))} kb/s, not {kbps} (DEE's rates)"
        return ""


class _Encodes(Mapping[AudioAction, AudioEncode]):
    """The built-in encodes, then the custom encoders (core.custom_audio) set_custom_encodes registered."""

    def __init__(self, builtin: dict[AudioAction, AudioEncode]) -> None:
        self.builtin = builtin
        self.custom: dict[AudioAction, AudioEncode] = {}

    def __getitem__(self, action: AudioAction) -> AudioEncode:
        return self.builtin[action] if action in self.builtin else self.custom[action]

    def __iter__(self) -> Iterator[AudioAction]:
        yield from self.builtin
        yield from self.custom

    def __len__(self) -> int:
        return len(self.builtin) + len(self.custom)


_DOLBY = _layouts("1.0", "2.0", "5.0", "5.1")
_ANY = _layouts("1.0", "2.0", "5.0", "5.1", "6.1", "7.1")
ALL_LAYOUTS = _ANY  # every layout an encode may take
NORMALIZE_OPTIONS = _NORMALIZE
_BUILTIN: dict[AudioAction, AudioEncode] = {
    e.action: e
    for e in (
        AudioEncode(
            AudioAction.DDP,
            "DDP (DEE)",
            AudioCodec.EAC3,
            ".ec3",
            _layouts("1.0", "2.0", "5.0", "5.1", "7.1"),
            ("deezy", "dee", "ffmpeg"),
            bitrates={1: 192, 2: 256, 6: 640, 8: 1024},
            layout_rates=DDP_RATES,
            delay_in_encode=True,
            adds_no_speakers=True,
            upmixes_50=True,
            options=(
                EncodeOption(
                    "ddp_mode",
                    "DDP mode",
                    "standard",
                    choices=(("standard", "Standard"), ("bluray", "Blu-ray")),
                    help="Blu-ray is 7.1 with an AC-3 core; its auto bitrate is 1280 kb/s. Standard 7.1 needs dee_shim",
                ),
                *_DEEZY,
                *_DDP_LOUDNESS,
                _SURROUND_3DB,
                _STEREO_DOWNMIX,
                _extra("DeeZy", "--no-low-pass-filter"),
            ),
        ),
        AudioEncode(
            AudioAction.DD,
            "DD (DEE)",
            AudioCodec.AC3,
            ".ac3",
            _layouts("1.0", "2.0", "5.0", "5.1"),
            ("deezy", "dee", "ffmpeg"),
            bitrates={1: 192, 2: 224, 6: 640},
            layout_rates=DD_RATES,
            delay_in_encode=True,
            adds_no_speakers=True,
            upmixes_50=True,
            options=(
                *_DEEZY,
                _SURROUND_3DB,
                _STEREO_DOWNMIX,
                _extra("DeeZy", "--no-low-pass-filter"),
            ),
        ),
        AudioEncode(
            AudioAction.ATMOS,
            "DDP Atmos (DEE)",
            AudioCodec.EAC3,
            ".ec3",
            _layouts("5.1"),
            ("deezy", "dee", "ffmpeg", "truehdd"),
            bitrates={6: 768},
            layout_rates=ATMOS_RATES["streaming"],
            delay_in_encode=True,
            options=(
                EncodeOption(
                    "atmos_mode",
                    "Atmos mode",
                    "streaming",
                    choices=(
                        ("streaming", "Streaming (5.1)"),
                        ("standard", "Standard (7.1)"),
                        ("bluray", "Blu-ray (7.1, AC-3 core)"),
                    ),
                    help="The bed Atmos is coded over. Standard and Blu-ray need dee_shim",
                ),
                *_DEEZY,
                EncodeOption(
                    "warp",
                    "Warp mode",
                    "",
                    choices=(
                        ("", "DEE's default (warping)"),
                        ("normal", "Normal"),
                        ("warping", "Warping"),
                        ("prologiciix", "Pro Logic IIx"),
                        ("loro", "Lo/Ro"),
                    ),
                    help="For a TrueHD Atmos track that doesn't carry one (older disc authoring). DeeZy 1 used Normal",
                ),
                _extra("DeeZy", "--no-oamd-as-is"),
            ),
        ),
        AudioEncode(
            AudioAction.AAC,
            "AAC (qaac)",
            AudioCodec.AAC,
            ".m4a",
            _layouts("1.0", "2.0", "5.1"),
            ("ffmpeg", "qaac"),
            bitrates={1: 96, 2: 192, 6: 384},
            bitrate_range=(8, 1280),
            vbr_default=True,
            default_max=Layout(2, 0),
            options=(
                EncodeOption(
                    "quality",
                    "Quality (TVBR)",
                    "127",
                    int_range=(0, 127),
                    help="Used when no bitrate is set. 127 is the best quality",
                ),
                *_NORMALIZE,
                _extra("qaac", "--lowpass 20000"),
            ),
        ),
        AudioEncode(
            AudioAction.FLAC,
            "FLAC",
            AudioCodec.FLAC,
            ".flac",
            _ANY,
            ("ffmpeg",),
            ffmpeg_encoder="flac",
            options=(
                EncodeOption(
                    "level",
                    "Compression level",
                    "8",
                    int_range=(0, 12),
                    help="Higher levels make smaller files but take longer. Every level is lossless",
                ),
                EncodeOption(
                    "bit_depth",
                    "Bit depth",
                    "",
                    choices=(("", "Source's"), ("16", "16-bit"), ("24", "24-bit")),
                    help="16-bit from a 24-bit or float source rounds the extra bits away",
                ),
                *_NORMALIZE,
                _EXTRA,
            ),
        ),
        AudioEncode(
            AudioAction.OPUS,
            "Opus (ffmpeg)",
            AudioCodec.OPUS,
            ".opus",
            _ANY,
            ("ffmpeg",),
            ffmpeg_encoder="libopus",
            bitrates={1: 96, 2: 160, 6: 384, 8: 512},
            bitrate_range=(6, 2048),
            per_channel_max=256,
            options=(
                EncodeOption(
                    "vbr",
                    "Bitrate mode",
                    "on",
                    choices=(("on", "Variable"), ("constrained", "Constrained variable"), ("off", "Constant")),
                ),
                EncodeOption(
                    "application",
                    "Tuned for",
                    "audio",
                    choices=(("audio", "Music and film"), ("voip", "Speech"), ("lowdelay", "Low delay")),
                ),
                EncodeOption("complexity", "Complexity", "10", int_range=(0, 10), help="10 is the best quality"),
                *_NORMALIZE,
                _EXTRA,
            ),
        ),
        AudioEncode(
            AudioAction.OPUSENC,
            "Opus (opusenc)",
            AudioCodec.OPUS,
            ".opus",
            _ANY,
            ("ffmpeg", "opusenc"),
            bitrates={1: 96, 2: 160, 6: 384, 8: 512},
            bitrate_range=(6, 2048),
            per_channel_max=256,
            options=(
                EncodeOption(
                    "mode",
                    "Bitrate mode",
                    "vbr",
                    choices=(("vbr", "Variable"), ("cvbr", "Constrained variable"), ("hard-cbr", "Constant")),
                ),
                EncodeOption(
                    "tune",
                    "Tuned for",
                    "",
                    choices=(("", "Automatic"), ("music", "Music"), ("speech", "Speech")),
                    help="Matters at low bitrates",
                ),
                EncodeOption("comp", "Complexity", "10", int_range=(0, 10), help="10 is the best quality"),
                *_NORMALIZE,
                _extra("opusenc", "--framesize 40"),
            ),
        ),
        AudioEncode(
            AudioAction.AAC_FFMPEG,
            "AAC (ffmpeg)",
            AudioCodec.AAC,
            ".m4a",
            _ANY,
            ("ffmpeg",),
            ffmpeg_encoder="aac",
            bitrates={1: 96, 2: 192, 6: 384, 8: 512},
            bitrate_range=(8, 1536),
            options=(
                EncodeOption("coder", "Coder", "twoloop", choices=(("twoloop", "Two-loop (better)"), ("fast", "Fast"))),
                *_NORMALIZE,
                _EXTRA,
            ),
        ),
        AudioEncode(
            AudioAction.AC3,
            "AC-3",
            AudioCodec.AC3,
            ".ac3",
            _DOLBY,
            ("ffmpeg",),
            ffmpeg_encoder="ac3",
            bitrates={1: 192, 2: 224, 6: 640},
            bitrate_choices=AC3_BITRATES,
            options=(_DIALNORM, *_NORMALIZE, _EXTRA),
        ),
        AudioEncode(
            AudioAction.EAC3,
            "E-AC-3 (ffmpeg)",
            AudioCodec.EAC3,
            ".eac3",
            _DOLBY,
            ("ffmpeg",),
            ffmpeg_encoder="eac3",
            bitrates={1: 192, 2: 256, 6: 640},
            bitrate_range=(32, 6144),
            options=(_DIALNORM, *_NORMALIZE, _EXTRA),
        ),
        AudioEncode(
            AudioAction.MP3,
            "MP3",
            AudioCodec.MP3,
            ".mp3",
            _layouts("1.0", "2.0"),
            ("ffmpeg",),
            ffmpeg_encoder="libmp3lame",
            bitrates={1: 128, 2: 192},
            bitrate_choices=MP3_BITRATES,
            default_max=Layout(2, 0),
            options=(*_NORMALIZE, _extra("ffmpeg", "-joint_stereo 0")),
        ),
        AudioEncode(
            AudioAction.VORBIS,
            "Vorbis",
            AudioCodec.VORBIS,
            ".ogg",
            _ANY,
            ("ffmpeg",),
            ffmpeg_encoder="libvorbis",
            bitrates={1: 96, 2: 160, 6: 384, 8: 512},
            bitrate_range=(32, 1024),
            options=(*_NORMALIZE, _EXTRA),
        ),
    )
}


ENCODES = _Encodes(_BUILTIN)


def set_custom_encodes(encodes: Iterable[AudioEncode]) -> None:
    """Replace the custom encoders ENCODES lists after the built-in ones (core.custom_audio.register)."""
    ENCODES.custom = {e.action: e for e in encodes}


# Options an encode had and lost: a saved preset or override that still names one has it dropped.
RETIRED_OPTIONS = {AudioAction.ATMOS: frozenset({"bed_conform"})}  # DeeZy 2 has no --bed-conform


def delay_in_encode(action: AudioAction) -> bool:
    """True when the encoder applies the source delay itself, so the mux must not."""
    enc = ENCODES.get(action)
    return enc is not None and enc.delay_in_encode


@dataclass(frozen=True, slots=True)
class AudioSettings:
    """Encoder knobs a rule set sets once (per-track choices live on PlannedAudio)."""

    atmos_mode: str = "streaming"
    qaac_tvbr: int = 127
    deezy_extra_args: tuple[str, ...] = ()  # before each track's own extra arguments
    qaac_extra_args: tuple[str, ...] = ()
    dialnorm: int | None = None  # DeeZy's --custom-dialnorm (-31..-1) for DD / DDP / Atmos; None: DEE measures it

    def option_defaults(self, action: AudioAction) -> dict[str, str]:
        """This rule set's defaults for an encode's options (ENCODES[action].options keys)."""
        out: dict[str, str] = {}
        if self.dialnorm is not None and action in (AudioAction.DD, AudioAction.DDP, AudioAction.ATMOS):
            out["dialnorm"] = str(self.dialnorm)
        if action is AudioAction.ATMOS:
            out["atmos_mode"] = self.atmos_mode
        if action is AudioAction.AAC:
            out["quality"] = str(self.qaac_tvbr)
        return out


@dataclass(frozen=True, slots=True)
class AudioCommand:
    """One encode. With two argvs, the first one's stdout is piped into the second."""

    planned: PlannedAudio
    output: Path
    argvs: tuple[tuple[str, ...], ...]


def output_path(planned: PlannedAudio, position: int, temp_dir: Path) -> Path:
    return temp_dir / f"audio{position}_{planned.language}{ENCODES[planned.action].suffix}"


def measure_path(planned: PlannedAudio, position: int, temp_dir: Path) -> Path:
    """What a track's measure step found (core/execute/loudness.py), beside its encode."""
    return output_path(planned, position, temp_dir).with_suffix(".loudness.json")


def needs_downmix(planned: PlannedAudio) -> bool:
    """True for DD's or DDP's 5.1 from a 6.0 or 7.0 source: DeeZy adds an LFE to a 5.0 source alone (and codes a bigger
    one without an LFE as 5.0), so a downmix step makes the track 5.0 first (downmix_argv)."""
    return planned.upmix_50 and planned.source.layout.main > 5


def downmix_path(planned: PlannedAudio, position: int, temp_dir: Path) -> Path:
    """The downmix step's 5.0 of a track (needs_downmix), beside its encode."""
    return output_path(planned, position, temp_dir).with_suffix(".5.0.flac")


def downmix_argv(planned: PlannedAudio, source: Path, out: Path, tools: Tools) -> tuple[str, ...]:
    """ffmpeg downmixes the track to 5.0 for DeeZy, as 24-bit FLAC. In float: the speakers it folds in come in
    at -3 dB and the rest keep their level (an integer downmix turns every channel down to stay under clipping,
    the fronts of a 7.0 by 4.6 dB)."""
    return (
        tools.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-map",
        f"0:a:{planned.source.index}",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        "aformat=sample_fmts=flt:channel_layouts=5.0(side)",
        "-c:a",
        "flac",
        "-sample_fmt",
        "s32",
        str(out),
    )


def _normalize(planned: PlannedAudio) -> str:
    """The track's normalize mode; "" for none, or an encode without the option (a copy, DeeZy's)."""
    enc = ENCODES.get(planned.action)
    return _opt(planned, "normalize") if enc and any(o.key == "normalize" for o in enc.options) else ""


def needs_measure(planned: PlannedAudio) -> bool:
    """True when the encode applies what a measure step reads first (peak and loudness normalizing)."""
    return _normalize(planned) in ("peak", "loudnorm")


def _chain(*filters: str) -> str:
    return ",".join(f for f in filters if f)


def _layout_filter(planned: PlannedAudio) -> str:
    layout = str(planned.out_layout)
    return f"aformat=channel_layouts={_FFMPEG_LAYOUT.get(layout, layout)}"


def _pre(planned: PlannedAudio) -> str:
    """The encode's own filter before normalizing: its output layout. qaac's comes from -ac, after any filter,
    so a normalized downmix makes it a filter (only a downmix: at the same count -ac keeps the source's layout)."""
    if planned.action is AudioAction.AAC and planned.out_layout.channels >= planned.source.layout.channels:
        return ""
    return _layout_filter(planned)


def _loudnorm(planned: PlannedAudio) -> str:
    return f"loudnorm=I={_opt(planned, 'loudnorm_i')}:TP={_opt(planned, 'loudnorm_tp')}:LRA={_opt(planned, 'loudnorm_lra')}"


# loudnorm's second-pass options, by the first pass's JSON keys
_MEASURED = {"input_i": "I", "input_tp": "TP", "input_lra": "LRA", "input_thresh": "thresh"}


def normalize_filter(planned: PlannedAudio, measured: Mapping[str, float] | None) -> str:
    """The encode's normalize filter ("" for none) from what its measure step found. Before that step has run
    (measured None), peak has no gain yet and loudnorm shows as one pass."""
    mode = _normalize(planned)
    if mode == "dynaudnorm":
        return "dynaudnorm"
    if mode == "peak":
        gain = -(measured or {}).get("max_volume", 0.0)
        return f"volume={gain:.1f}dB" if gain > 0 else ""
    if mode != "loudnorm":
        return ""
    # loudnorm resamples to 192 kHz when it can't stay linear (a source wider than the range, or a peak that
    # would pass the limit): back to the source's rate.
    rate = f"aresample={planned.source.sample_rate or 48000}"
    if measured is None:
        return _chain(_loudnorm(planned), rate)
    if any(key not in measured for key in (*_MEASURED, "target_offset")):
        return ""  # silence: no loudness to set
    values = ":".join(f"measured_{name}={measured[key]:.2f}" for key, name in _MEASURED.items())
    return _chain(f"{_loudnorm(planned)}:{values}:offset={measured['target_offset']:.2f}:linear=true", rate)


def measure_argv(planned: PlannedAudio, source: Path, out: Path, tools: Tools) -> tuple[str, ...]:
    """The measure step for normalize_filter: ffmpeg reads the track (after the encode's downmix) through
    core/execute/loudness.py, which writes what it found to out."""
    probe = "volumedetect" if _normalize(planned) == "peak" else f"{_loudnorm(planned)}:print_format=json"
    return (
        sys.executable,
        "-m",
        "videoforge.core.execute.loudness",
        str(out),
        str(planned.source.duration_ms or 0),
        tools.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(source),
        "-map",
        f"0:a:{planned.source.index}",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        _chain(_pre(planned), probe),
        "-f",
        "null",
        "-",
    )


# DEE can't open a path past Windows' MAX_PATH (259), and DeeZy refuses a --temp-dir with no room left in it for
# its job folder (at most 44: a 29-character name, a track label, a run suffix) and a job file (56).
_DEEZY_TEMP_MAX = 259 - 56 - 44


def _deezy_temp(path: Path) -> tuple[str, ...]:
    """DeeZy's --temp-dir in the job's folder, or none when that is too deep (a long source name in a deep folder):
    DeeZy then uses a short folder of its own, unique to the run, and removes it after."""
    if sys.platform == "win32" and len(str(path.absolute())) > _DEEZY_TEMP_MAX:
        return ()
    return ("--temp-dir", str(path))


DEEZY_CONFIG = Path(__file__).with_name("deezy-conf.toml")


def dee_shim(tools: Tools) -> str:
    """The dee_shim DeeZy is given ("" for none): the configured one, when it is there."""
    if not tools.dee_shim:
        return ""
    return tools.dee_shim if Path(tools.dee_shim).is_file() else shutil.which(tools.dee_shim) or ""


def _deezy(
    planned: PlannedAudio,
    source: Path,
    track_index: int,
    output: Path,
    temp_dir: Path,
    settings: AudioSettings,
    tools: Tools,
) -> tuple[str, ...]:
    track = planned.source
    common = (
        f"--track-index={track_index}",
        f"--delay={track.delay_ms}ms",
        f"--bitrate={planned.bitrate_kbps}",
        "--output",
        str(output),
        *_deezy_temp(temp_dir / f"deezy.{output.stem}"),  # its own: audio encodes may run at the same time
        # logs and batch results; DeeZy's default is beside its exe, which may not be writable (/usr/local/bin)
        "--working-dir",
        str(temp_dir / "deezy-work"),
        "--overwrite",
        "--ffmpeg",
        tools.ffmpeg,
        "--dee",
        dee.folder(tools.dee) or tools.dee,  # DeeZy takes DEE 6.7's tools folder
        "--truehdd",
        tools.truehdd,
        # the dee_shim VideoForge found, or none: never one DeeZy finds by itself, which the plan didn't count on
        *(("--dee-shim", shim) if (shim := dee_shim(tools)) else ("--no-shim",)),
    )
    if planned.action is AudioAction.ATMOS:
        mode = ("encode", "ddp-atmos", f"--atmos-mode={_opt(planned, 'atmos_mode', settings)}")
    else:
        # standard 7.1 is DeeZy's `ddp --channels 8`, which needs dee_shim (tools.tool_issues blocks it without)
        if planned.action is AudioAction.DD:
            encoder = "dd"
        else:
            encoder = "ddp-bluray" if _opt(planned, "ddp_mode") == "bluray" else "ddp"
        out = planned.out_layout
        mode = ("encode", encoder, f"--channels={6 if out.channels == 5 else out.channels}")
        if planned.upmix_50:
            mode += ("--upmix-50-to-51",)
        elif out.main >= 5 and not out.lfe:
            mode += ("--disable-lfe",)  # 5.0: DeeZy's --channels counts the LFE
        if _opt(planned, "surround_3db") == "on":
            mode += ("--surround-3db",)
    chosen = ()
    for key, flag in (
        ("drc_line", "--drc-line-mode"),
        ("drc_rf", "--drc-rf-mode"),
        ("stereo_downmix", "--stereo-down-mix"),
        ("warp", "--thd-warp-mode"),
    ):
        if value := _opt(planned, key):
            chosen += (f"{flag}={value}",)
    if (dialnorm := _opt(planned, "dialnorm", settings)) not in ("", "0"):
        chosen += (f"--custom-dialnorm={dialnorm}",)
    if planned.action is AudioAction.DDP:
        for key, flag in DDP_LOUDNESS_FLAGS.items():
            if key != "user_data" and mode[1] == "ddp-bluray":
                continue  # loudness correction isn't allowed on ddp-bluray
            if value := _opt(planned, key, settings):
                chosen += (f"{flag}={value}",)
    # DeeZy's own config (beside it, in the user's config folder or the working folder) would change the defaults
    # of every option VideoForge leaves out: an empty one of VideoForge's keeps them DeeZy's.
    config = ("--config", str(DEEZY_CONFIG))
    logging_args = ("--log-level", "debug") if _opt(planned, "deezy_debug") == "on" else ()
    return (
        tools.deezy,
        *config,
        *logging_args,
        *mode,
        *common,
        *chosen,
        *settings.deezy_extra_args,
        *_extra_args(planned),
        str(source),
    )


def _aac(
    planned: PlannedAudio,
    source: Path,
    output: Path,
    settings: AudioSettings,
    tools: Tools,
    measured: Mapping[str, float] | None,
) -> tuple[tuple[str, ...], ...]:
    # Float WAV so a lossless 24-bit source isn't truncated and a downmix can't clip.
    norm = normalize_filter(planned, measured)
    ffmpeg = (
        tools.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        f"0:a:{planned.source.index}",
        *(("-af", _chain(_pre(planned), norm)) if norm else ()),
        "-ac",
        str(planned.out_layout.channels),
        "-c:a",
        "pcm_f32le",
        "-f",
        "wav",
        "-",
    )
    # --ignorelength: a piped WAV header has no real data size.
    # --no-delay: compensate encoder priming in the stream itself; MKV has no gapless metadata.
    # A bitrate means constrained VBR at about that rate; none means true VBR at the rule set's quality.
    mode = (
        ("--cvbr", str(planned.bitrate_kbps))
        if planned.bitrate_kbps
        else ("--tvbr", _opt(planned, "quality", settings))
    )
    qaac = (
        tools.qaac,
        *mode,
        "--ignorelength",
        "--no-delay",
        "--threading",
        *settings.qaac_extra_args,
        *_extra_args(planned),
        "-o",
        str(output),
        "-",
    )
    return ffmpeg, qaac


def _opusenc(
    planned: PlannedAudio, source: Path, output: Path, tools: Tools, measured: Mapping[str, float] | None
) -> tuple[tuple[str, ...], ...]:
    # Float WAV with the exact layout, so opusenc's channel mapping reads the right speakers.
    # No metadata and bitexact: opusenc warns about every LIST chunk ffmpeg would add.
    ffmpeg = (
        tools.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-i",
        str(source),
        "-map",
        f"0:a:{planned.source.index}",
        "-vn",
        "-sn",
        "-dn",
        "-map_metadata",
        "-1",
        "-fflags",
        "+bitexact",
        "-af",
        _chain(_pre(planned), normalize_filter(planned, measured)),
        "-c:a",
        "pcm_f32le",
        "-f",
        "wav",
        "-",
    )
    tune = _opt(planned, "tune")
    opusenc = (
        tools.opusenc,
        "--quiet",
        "--bitrate",
        str(planned.bitrate_kbps),
        f"--{_opt(planned, 'mode')}",
        *((f"--{tune}",) if tune else ()),
        "--comp",
        _opt(planned, "comp"),
        "--ignorelength",
        *_extra_args(planned),
        "-",
        str(output),
    )
    return ffmpeg, opusenc


# ffmpeg's name for each layout (aformat sets it exactly: libopus refuses 5.1(side), and a
# downmix to a count alone could pick a layout the encoder doesn't take).
_FFMPEG_LAYOUT = {"1.0": "mono", "2.0": "stereo"}


def track_option(p: PlannedAudio, key: str, settings: AudioSettings | None = None) -> str:
    """A planned track's option value, as its command reads it."""
    return _opt(p, key, settings)


def _opt(p: PlannedAudio, key: str, settings: AudioSettings | None = None) -> str:
    """A track's option: its own value, else the rule set's default, else the encode's ("" for a key it lacks)."""
    if value := p.options.get(key):
        return value
    if settings and (value := settings.option_defaults(p.action).get(key)):
        return value
    enc = ENCODES.get(p.action)
    return next((o.default for o in enc.options if o.key == key), "") if enc else ""


def _extra_args(p: PlannedAudio) -> list[str]:
    return split_args(p.options.get("extra", ""))


# FLAC's bit depth: ffmpeg's FLAC encoder writes s16 as 16-bit and s32 as 24-bit (said outright, so a build that
# writes 32-bit FLAC can't change it)
_FLAC_DEPTH = {"16": ("-sample_fmt", "s16"), "24": ("-sample_fmt", "s32", "-bits_per_raw_sample", "24")}

_FFMPEG_ARGS = {
    AudioAction.FLAC: lambda p: (
        "-c:a",
        "flac",
        "-compression_level",
        _opt(p, "level"),
        *_FLAC_DEPTH.get(_opt(p, "bit_depth"), ()),
        "-f",
        "flac",
    ),
    AudioAction.OPUS: lambda p: (
        "-c:a",
        "libopus",
        "-b:a",
        f"{p.bitrate_kbps}k",
        "-vbr",
        _opt(p, "vbr"),
        "-application",
        _opt(p, "application"),
        "-compression_level",
        _opt(p, "complexity"),
        "-f",
        "opus",
    ),
    AudioAction.AAC_FFMPEG: lambda p: (
        "-c:a",
        "aac",
        "-b:a",
        f"{p.bitrate_kbps}k",
        "-aac_coder",
        _opt(p, "coder"),
        "-f",
        "mp4",
    ),
    AudioAction.AC3: lambda p: (
        "-c:a",
        "ac3",
        "-b:a",
        f"{p.bitrate_kbps}k",
        "-dialnorm",
        _opt(p, "dialnorm"),
        "-f",
        "ac3",
    ),
    AudioAction.MP3: lambda p: ("-c:a", "libmp3lame", "-b:a", f"{p.bitrate_kbps}k", "-f", "mp3"),
    AudioAction.VORBIS: lambda p: ("-c:a", "libvorbis", "-b:a", f"{p.bitrate_kbps}k", "-f", "ogg"),
    AudioAction.EAC3: lambda p: (
        "-c:a",
        "eac3",
        "-b:a",
        f"{p.bitrate_kbps}k",
        "-dialnorm",
        _opt(p, "dialnorm"),
        "-f",
        "eac3",
    ),
}


# The macros an audio command template can use (custom encoders), as audio_macros fills them in.
AUDIO_MACROS = (
    MacroDoc("ffmpeg", "ffmpeg, as set in Settings → Tools"),
    MacroDoc("qaac", "qaac, as set in Settings → Tools"),
    MacroDoc("opusenc", "opusenc, as set in Settings → Tools"),
    MacroDoc("deezy", "DeeZy, as set in Settings → Tools"),
    MacroDoc("source", "The file the track is read from: the source, or an added audio file"),
    MacroDoc("track", "The track's audio index in that file (ffmpeg's 0:a:N)"),
    MacroDoc("source_dir", "The folder of that file"),
    MacroDoc("source_name", "That file's name without its extension"),
    MacroDoc("output", "The file the encode must write"),
    MacroDoc("output_name", "That file's name without its extension"),
    MacroDoc("temp_dir", "The job's folder, for any other file the encode needs"),
    MacroDoc("tools_dir", "The folder for your own tools: a program in it can run without [actions] commands"),
    MacroDoc("app_dir", "VideoForge's own folder"),
    MacroDoc("channels", "The output's channel count, e.g. 6"),
    MacroDoc("layout", "The output's layout as ffmpeg names it, e.g. 5.1 or stereo"),
    MacroDoc("bitrate", "The track's bitrate in kb/s (empty when none is set)"),
    MacroDoc("sample_rate", "The source track's sample rate in Hz (empty when unknown)"),
    MacroDoc("bit_depth", "The source track's bit depth (empty when unknown or lossy)"),
    MacroDoc("language", "The output track's language, e.g. en"),
    MacroDoc("delay_ms", "The source track's delay relative to video. The mux applies it: use it only to bake it in"),
    MacroDoc(
        "filters",
        "-af and the encode's filters (the output layout, normalizing, then the encoder's own Filter); nothing when "
        "none",
        True,
    ),
    MacroDoc("af", "The same filters as one text, without -af (empty when none)"),
    MacroDoc("opt:<key>", "The value of the encoder's option <key>"),
)


def audio_macros(
    planned: PlannedAudio,
    source: Path,
    output: Path,
    temp_dir: Path,
    tools: Tools,
    measured: Mapping[str, float] | None = None,
    settings: AudioSettings | None = None,
    encode: AudioEncode | None = None,
) -> dict[str, MacroValue]:
    """Every AUDIO_MACROS value for one planned track. measured: what its measure step found (needs_measure).
    encode: the track's encode, when ENCODES doesn't have it (a custom encoder being edited)."""
    track = planned.source
    enc = encode or ENCODES.get(planned.action)
    values: dict[str, MacroValue] = {
        "ffmpeg": tools.ffmpeg,
        "qaac": tools.qaac,
        "opusenc": tools.opusenc,
        "deezy": tools.deezy,
        "source": str(source),
        "source_dir": str(source.parent),
        "source_name": source.stem,
        "track": str(track.index),
        "output": str(output),
        "output_name": output.stem,
        "temp_dir": str(temp_dir),
        "tools_dir": str(tools_dir()),
        "app_dir": str(PROJECT_ROOT),
        "channels": str(planned.out_layout.channels),
        "layout": _FFMPEG_LAYOUT.get(str(planned.out_layout), str(planned.out_layout)),
        "bitrate": str(planned.bitrate_kbps or ""),
        "sample_rate": str(track.sample_rate or ""),
        "bit_depth": str(track.bit_depth or ""),
        "language": planned.language,
        "delay_ms": str(track.delay_ms),
    }
    for o in enc.options if enc else ():
        values[f"opt:{o.key}"] = (
            _opt(planned, o.key, settings) if encode is None else planned.options.get(o.key, o.default)
        )
    own = fill(enc.filter, values) if enc and enc.filter else ""
    chain = _chain(_pre(planned), normalize_filter(planned, measured), own)
    values["filters"] = ("-af", chain) if chain else ()
    values["af"] = chain
    return values


def _ffmpeg(
    planned: PlannedAudio, source: Path, output: Path, tools: Tools, measured: Mapping[str, float] | None
) -> tuple[str, ...]:
    return (
        tools.ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(source),
        "-map",
        f"0:a:{planned.source.index}",
        "-vn",
        "-sn",
        "-dn",
        "-map_chapters",
        "-1",
        "-map_metadata",
        "-1",
        "-af",
        _chain(_pre(planned), normalize_filter(planned, measured)),
        *_FFMPEG_ARGS[planned.action](planned),
        *_extra_args(planned),
        str(output),
    )


def audio_command(
    planned: PlannedAudio,
    position: int,
    source: Path,
    temp_dir: Path,
    settings: AudioSettings,
    tools: Tools,
    measured: Mapping[str, float] | None = None,
) -> AudioCommand | None:
    """The encode for one planned track, or None when it is copied from the source. measured: what its measure
    step found (needs_measure), once that has run."""
    if planned.action is AudioAction.COPY:
        return None
    enc = ENCODES.get(planned.action)
    if enc is None:
        raise ToolError(f"The custom audio encoder {planned.action.custom_id!r} is gone: choose another encoder")
    output = output_path(planned, position, temp_dir)
    if enc.templates:
        values = audio_macros(planned, source, output, temp_dir, tools, measured, settings)
        try:
            argvs = tuple(expand(t, values) for t in enc.templates)
        except ValueError as e:
            raise ToolError(f"{enc.label}: {e}") from None
    elif planned.action is AudioAction.AAC:
        argvs = _aac(planned, source, output, settings, tools, measured)
    elif planned.action is AudioAction.OPUSENC:
        argvs = _opusenc(planned, source, output, tools, measured)
    elif planned.action in _FFMPEG_ARGS:
        argvs = (_ffmpeg(planned, source, output, tools, measured),)
    elif needs_downmix(planned):  # DeeZy reads the downmix step's 5.0 (its only track), not the source
        argvs = (_deezy(planned, downmix_path(planned, position, temp_dir), 0, output, temp_dir, settings, tools),)
    else:
        argvs = (_deezy(planned, source, planned.source.index, output, temp_dir, settings, tools),)
    return AudioCommand(planned, output, argvs)
