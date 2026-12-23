"""The single mux pass that builds a release from a plan: mkvmerge (MKV) or MP4Box (MP4).

mkvmerge:
Inputs, in order: the encode (video only), the source (copied audio and
subtitles, and its attachments: an ASS subtitle's fonts), then one file per encoded audio track, per copied track of an added
audio file or copy of a track (Overrides.copies: mkvmerge takes a track once per
input), and per external subtitle.
No input's metadata reaches the output: the segment title is set empty (mkvmerge would take the first
input's, e.g. the source's old movie name) and no input's global or track tags are taken (mkvmerge writes
its own statistics tags). Track names, languages and flags come from the plan.

Timing: the encode starts at 0. Source tracks are shifted by the source video's
start offset so they line up with it (mkvmerge keeps an MKV's timestamps, and a TS's
offset to its earliest stream, taken or not). From an MP4, mkvmerge starts the earliest
track it takes at 0: those tracks go back by that one's delay to the video. DeeZy output already carries the source's
"delay relative to video"; AAC starts at its first sample, so it gets the delay
here. A copied track of an added audio file gets its own delay (e.g. from
"DELAY 42ms" in its name).
gMKVExtract SRTs keep the source's container timestamps, so they get the same
shift as the source tracks; other external SRTs are used as timed.

MP4Box takes the same inputs and timing (`:delay=`; it starts each track it takes at 0, so a
copied track gets its delay to the video, as an encoded one does), each track straight from its
file (`#trackID=`: mkvmerge id + 1 in an MKV, the track number mkvmerge read in an MP4 or a TS: its
track ID, its PID). MP4 has no track flags as such: the default
track of each kind is the enabled one in its alternate group, a forced SRT gets
the timed-text forced flags, and the other flags are left out (a WARN says so).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import re
from typing import Protocol

from videoforge.core import lang
from videoforge.core.arguments import split_args as split_args
from videoforge.core.config import AppConfig
from videoforge.core.execute.audio import delay_in_encode
from videoforge.core.models import (
    AudioAction,
    AudioCodec,
    AudioTrack,
    Issue,
    Plan,
    PlannedAudio,
    PlannedSub,
    Severity,
    SubFormat,
    SubTrack,
    VideoInfo,
    track_key,
)
from videoforge.core.pairing import VIDEO_REUSE_CONTAINERS
from videoforge.core.video.color import ContainerColor
from videoforge.core.video.remux import MATROSKA

# Frame durations (ns) of common rates, so a raw stream gets an exact fraction
# instead of a rounded nanosecond value.
_RATES = ("24000/1001", "24", "25", "30000/1001", "30", "48", "50", "60000/1001", "60")
_TOLERANCE_NS = 2


class MuxError(ValueError):
    pass


def _known_rate(default_duration_ns: int) -> str | None:
    for rate in _RATES:
        num, _, den = rate.partition("/")
        if abs(1e9 * int(den or 1) / int(num) - default_duration_ns) <= _TOLERANCE_NS:
            return rate
    return None


def frame_rate(default_duration_ns: int) -> Fraction:
    """The exact rate behind a container's (rounded) frame duration, e.g. 41708333 ns -> 24000/1001."""
    rate = _known_rate(default_duration_ns)
    return Fraction(rate) if rate else Fraction(1_000_000_000, default_duration_ns)


def _frame_rate(default_duration_ns: int) -> str:
    rate = _known_rate(default_duration_ns)
    return f"{rate}p" if rate else f"{default_duration_ns}ns"


def _raw_rate(video: VideoInfo | None, fps: Fraction | None) -> str:
    """A raw encode's frame rate as MP4Box takes it ("24000/1001"): the script's (fps), else the source's."""
    if fps:
        return str(fps)
    if not (video and video.default_duration_ns):
        raise MuxError("Raw encode needs the source frame rate, and the source has none")
    return _known_rate(video.default_duration_ns) or f"1000000000/{video.default_duration_ns}"


def _flag(on: bool) -> str:
    return "1" if on else "0"


def _track_args(tid: int, t: PlannedAudio | PlannedSub) -> list[str]:
    """Language, name and every flag, set explicitly so nothing is inherited from the input file."""
    return [
        "--language",
        f"{tid}:{t.language}",
        "--track-name",
        f"{tid}:{t.title}",
        "--default-track-flag",
        f"{tid}:{_flag(t.default)}",
        "--forced-display-flag",
        f"{tid}:{_flag(t.forced)}",
        "--hearing-impaired-flag",
        f"{tid}:{_flag(t.hearing_impaired)}",
        "--commentary-flag",
        f"{tid}:{_flag(t.commentary)}",
        "--original-flag",
        f"{tid}:{_flag(t.original)}",
        "--visual-impaired-flag",
        f"{tid}:{_flag(t.visual_impaired)}",
    ]


def _sync(tid: int, ms: int) -> list[str]:
    return ["--sync", f"{tid}:{ms}"] if ms else []


MP4 = "MP4/QuickTime"  # mkvmerge's container type for an MP4


def _source_shift(plan: Plan, tracks: list[AudioTrack | SubTrack]) -> int:
    """The --sync that lines up the source tracks one mkvmerge input takes with the encode."""
    if plan.source.container == MP4:
        return min((t.delay_ms for t in tracks), default=0)
    return -(plan.source.video.start_ms if plan.source.video else 0)


def mux_command(
    plan: Plan,
    encoded_audio: dict[int, Path],
    output: Path,
    mkvmerge: str,
    raw_extensions: tuple[str, ...],
    extra: list[str] | None = None,
    fps: Fraction | None = None,
    timestamps: Path | None = None,
    *,
    sar: Fraction | None = None,
    color: ContainerColor | None = None,
    pgs_zlib: bool = False,
    title: str = "",
) -> list[str]:
    """mkvmerge argv for a plan. encoded_audio maps plan.audio positions to their encoded files;
    extra (the user's arguments) goes before the first input. fps is a raw encode's frame rate (the script's,
    which an IVTC or a double-rate deinterlace changed); without it, the source's. timestamps (a VFR source's,
    core/video/vfr.py) time the encode instead. sar and color tag an encode whose stream doesn't hold them (VP8 /
    VP9), or whose stream mkvmerge doesn't read them from (AV1): its pixel aspect, its colour as H.273 code points,
    and an AV1 encode's HDR10 mastering display and light levels. pgs_zlib enables lossless zlib compression
    for PGS subtitles; otherwise their compression is explicitly disabled. title is the segment title (none when
    empty)."""
    if plan.encode_path is None or plan.source.path is None:
        raise MuxError("Plan has no encode or no source file")
    video = plan.source.video
    start_ms = video.start_ms if video else 0
    external_chapters = plan.chapters_path is not None
    vid = plan.encode_video.id if plan.encode_video is not None else 0

    # An empty --title stops mkvmerge taking an input's; the user's own --title (in extra) still wins.
    argv: list[str] = [mkvmerge, "--output", str(output), "--title", title, *(extra or [])]
    order = [f"0:{vid}"]

    # 0: the encode, video only.
    raw = plan.encode_path.suffix.lower() in raw_extensions
    if timestamps is not None:
        argv += ["--timestamps", f"{vid}:{timestamps}"]
    elif raw:
        if fps:
            rate = f"{fps}p"
        elif video and video.default_duration_ns:
            rate = _frame_rate(video.default_duration_ns)
        else:
            raise MuxError("Raw encode needs the source frame rate, and the source has none")
        argv += ["--default-duration", f"{vid}:{rate}"]
    if not raw:
        # Chapters come from the qpf file or the source, never the encode.
        argv += [
            "--video-tracks",
            str(vid),
            "--no-audio",
            "--no-subtitles",
            "--no-chapters",
            "--no-attachments",
            "--no-global-tags",
            "--no-track-tags",
        ]
        if plan.encode_path.suffix.lower() == ".mkv" and plan.encode_video is not None:
            argv += _sync(vid, -plan.encode_video.start_ms)
    if sar is not None and sar != 1:
        argv += ["--aspect-ratio-factor", f"{vid}:{sar.numerator}/{sar.denominator}"]
    for flag, code in (
        ("--colour-matrix-coefficients", color.matrix if color else None),
        ("--colour-range", None if color is None or color.full_range is None else 2 if color.full_range else 1),
        ("--colour-transfer-characteristics", color.transfer if color else None),
        ("--colour-primaries", color.primaries if color else None),
    ):
        argv += [flag, f"{vid}:{code}"] if code is not None else []
    if color is not None and (m := color.mastering) is not None:
        argv += [
            "--chromaticity-coordinates",
            f"{vid}:" + ",".join((*m.red, *m.green, *m.blue)),
            "--white-colour-coordinates",
            f"{vid}:" + ",".join(m.white),
            "--max-luminance",
            f"{vid}:{m.max_luminance}",
            "--min-luminance",
            f"{vid}:{m.min_luminance}",
        ]
    if color is not None and (color.max_cll or color.max_fall):
        argv += ["--max-content-light", f"{vid}:{color.max_cll}", "--max-frame-light", f"{vid}:{color.max_fall}"]
    argv += [
        "--language",
        f"{vid}:{video.language if video else 'und'}",
        "--default-track-flag",
        f"{vid}:1",
        str(plan.encode_path),
    ]

    # 1: the source, copied audio and subtitles, and its attachments (an ASS subtitle's fonts); none of its tags.
    copied = [a for a in plan.audio if a.action is AudioAction.COPY and not a.source.is_external and not a.source.copy]
    internal_subs = [s for s in plan.subs if not s.source.is_external]
    argv += ["--no-video", "--no-global-tags", "--no-track-tags"]
    if external_chapters:
        argv += ["--no-chapters"]
    argv += ["--audio-tracks", ",".join(str(a.source.id) for a in copied)] if copied else ["--no-audio"]
    argv += (
        ["--subtitle-tracks", ",".join(str(s.source.id) for s in internal_subs)]
        if internal_subs
        else ["--no-subtitles"]
    )
    shift = _source_shift(plan, [a.source for a in copied] + [s.source for s in internal_subs])
    for a in copied:
        argv += _track_args(a.source.id, a) + _sync(a.source.id, shift + a.sync_ms)
    for s in internal_subs:
        argv += _track_args(s.source.id, s) + _sync(s.source.id, shift)
        if s.source.format is SubFormat.PGS:
            argv += ["--compression", f"{s.source.id}:{'zlib' if pgs_zlib else 'none'}"]
    argv.append(str(plan.source.path))

    # 2+: encoded audio and external subtitles, one file each.
    file_id = 2
    audio_order: list[str] = []
    for pos, a in enumerate(plan.audio):
        if a.action is AudioAction.COPY and (a.source.is_external or a.source.copy):
            tid = a.source.id
            argv += [
                "--no-video",
                "--no-subtitles",
                "--no-chapters",
                "--no-attachments",
                "--no-global-tags",
                "--no-track-tags",
                "--audio-tracks",
                str(tid),
            ]
            shift = a.source.delay_ms if a.source.is_external else _source_shift(plan, [a.source])
            argv += _track_args(tid, a) + _sync(tid, shift + a.sync_ms)
            argv.append(str(a.source.external_path or plan.source.path))
            audio_order.append(f"{file_id}:{tid}")
            file_id += 1
            continue
        if a.action is AudioAction.COPY:
            audio_order.append(f"1:{a.source.id}")
            continue
        path = encoded_audio.get(pos)
        if path is None:
            raise MuxError(f"No encoded file for audio {pos + 1} ({a.title})")
        argv += ["--no-global-tags", "--no-track-tags", *_track_args(0, a)]
        argv += _sync(0, (0 if delay_in_encode(a.action) else a.source.delay_ms) + a.sync_ms)
        argv.append(str(path))
        audio_order.append(f"{file_id}:0")
        file_id += 1

    sub_order: list[str] = []
    for s in plan.subs:
        if not s.source.is_external:
            sub_order.append(f"1:{s.source.id}")
            continue
        argv += ["--sub-charset", "0:UTF-8", "--no-global-tags", "--no-track-tags"]
        argv += _track_args(0, s)
        if s.source.format is SubFormat.PGS:
            argv += ["--compression", f"0:{'zlib' if pgs_zlib else 'none'}"]
        if s.source.extracted_from is not None:
            argv += _sync(0, -start_ms)
        argv.append(str(s.source.external_path))
        sub_order.append(f"{file_id}:0")
        file_id += 1

    if external_chapters:
        argv += ["--chapters", str(plan.chapters_path)]
    argv += ["--track-order", ",".join(order + audio_order + sub_order)]
    return argv


def _mp4_title(title: str) -> str:
    """MP4Box splits its track options on ':' and has no escape for it."""
    return re.sub(r"\s*:\s*", " - ", title).strip(" -")


def _set_by_hand(plan: Plan, t: PlannedAudio | PlannedSub, flag: str) -> bool:
    ov = plan.overrides.tracks.get(track_key(t.source))
    return bool(ov and ov.flags.get(flag))


# Plan flags an MP4 can't carry (default is the enabled track; forced only on timed text). An original
# flag carried over from the source (most releases set it on every track) is left out without a warning;
# one set by hand in the track editor warns like the others.
_MP4_DROPPED = ("hearing_impaired", "commentary", "original", "visual_impaired")
_MP4_FORCED_TEXT = "C0000000"  # tx3g display flags: some + all samples forced


def _mp4_options(t: PlannedAudio | PlannedSub, group: int, delay_ms: int) -> str:
    opts = [f"lang={t.language}", f"group={group}"]
    if t.title:
        opts.append(f"name={_mp4_title(t.title)}")
    # MP4Box can inherit the imported track's disabled flag.
    opts.append("disable=no" if t.default else "disable")
    if delay_ms:
        opts.append(f"delay={delay_ms}")  # replaces the track's edit list
    elif edit := _mp4_from_zero(t.source):
        opts.append(edit[1:])
    if isinstance(t, PlannedSub) and t.forced and t.source.format is SubFormat.SRT:
        opts.append(f"txtflags={_MP4_FORCED_TEXT}")
    return ":" + ":".join(opts)


def _mp4_track(path: Path, t: AudioTrack | SubTrack | VideoInfo) -> str:
    """The track selector MP4Box uses for an input."""
    return f"{path}#trackID={t.id + 1 if path.suffix.lower() in MATROSKA or t.number is None else t.number}"


def _mp4_from_zero(t: AudioTrack | SubTrack | VideoInfo) -> str:
    """MP4Box keeps the edit list of a track it takes from an MP4: a late one gets the same edit, from 0."""
    if len(t.late_edit) != 4:
        return ""
    duration, movie_scale, start, media_scale = t.late_edit
    length = f"-{duration}/{movie_scale}" if duration else ""
    return f":edits=re0{length},{start}/{media_scale}"


def mp4box_command(
    plan: Plan,
    encoded_audio: dict[int, Path],
    output: Path,
    mp4box: str,
    raw_extensions: tuple[str, ...],
    extra: list[str] | None = None,
    fps: Fraction | None = None,
    *,
    sar: Fraction | None = None,
    color: ContainerColor | None = None,
    dvp: str | None = None,
) -> list[str]:
    """MP4Box argv for a plan (the same inputs, timing, fps, sar and color as mux_command). chapters_path must
    be OGM text; source SRTs are extracted/aligned by build.mp4_subtitle_steps before import so the final
    cue keeps its duration. extra goes just before -new. dvp is the encode's Dolby Vision profile: an AV1 one's
    ("10.1"), whose dvvC MP4Box writes from the stream's RPU only when it's told the profile, and an HEVC 8.1's
    ("8.1"), which MP4Box finds but would signal as 8.6 (UHD Blu-ray compatible)."""
    if plan.encode_path is None or plan.source.path is None:
        raise MuxError("Plan has no encode or no source file")
    video = plan.source.video
    start_ms = video.start_ms if video else 0

    argv: list[str] = [mp4box, "-noprog"]
    # the source's language; an empty handler name (MP4Box would write its own, e.g. "264:fps=24@GPAC..."); no HDR
    # boxes (hdr=none): the stream's own SEI carries it, and MediaInfo would list it twice. An AV1 encode's HDR10
    # (color's mastering, light levels) keeps them: MP4Box writes mdcv / clli from its metadata OBUs, which MediaInfo
    # doesn't read. A colr box takes all four values: 2 is "unspecified".
    hdr10 = color is not None and (color.mastering is not None or bool(color.max_cll or color.max_fall))
    opts = f"{'' if hdr10 else ':hdr=none'}:lang={video.language if video else 'und'}:name="
    if color is not None:
        codes = (color.primaries, color.transfer, color.matrix)
        opts = (
            f":colr=nclx,{','.join(str(2 if c is None else c) for c in codes)},{_flag(bool(color.full_range))}" + opts
        )
    if sar is not None and sar != 1:
        opts = f":par={sar.numerator}:{sar.denominator}" + opts
    if dvp:
        opts = f":dvp={dvp}" + opts
    if plan.encode_path.suffix.lower() in raw_extensions:
        argv += ["-add", f"{plan.encode_path}:fps={_raw_rate(video, fps)}{opts}"]
    elif plan.encode_video is not None and plan.encode_path.suffix.lower() in VIDEO_REUSE_CONTAINERS:
        argv += ["-add", _mp4_track(plan.encode_path, plan.encode_video) + _mp4_from_zero(plan.encode_video) + opts]
    else:
        argv += ["-add", f"{plan.encode_path}#video{opts}"]

    for pos, a in enumerate(plan.audio):
        if a.action is AudioAction.COPY:
            # A copied track gets its delay to the video here: the encode starts at 0, whatever the source's did.
            source_path = a.source.external_path or plan.source.path
            argv += [
                "-add",
                _mp4_track(source_path, a.source) + _mp4_options(a, 1, a.source.delay_ms + a.sync_ms),
            ]
            continue
        encoded = encoded_audio.get(pos)
        if encoded is None:
            raise MuxError(f"No encoded file for audio {pos + 1} ({a.title})")
        delay = (0 if delay_in_encode(a.action) else a.source.delay_ms) + a.sync_ms
        argv += ["-add", str(encoded) + _mp4_options(a, 1, delay)]

    for s in plan.subs:
        if s.source.is_external:
            delay = -start_ms if s.source.extracted_from is not None else 0
            argv += ["-add", str(s.source.external_path) + _mp4_options(s, 2, delay)]
        else:
            # never a cut from an MP4's: build.mp4_subtitle_steps retimes the text that needs one
            delay = max(s.source.delay_ms, 0) if plan.source.container == MP4 else -start_ms
            argv += ["-add", _mp4_track(plan.source.path, s.source) + _mp4_options(s, 2, delay)]

    if plan.chapters_path is not None:
        argv += ["-chap", str(plan.chapters_path)]
    argv += [*(extra or []), "-new", str(output)]
    return argv


@dataclass(slots=True)
class MuxSettings:
    """A job's muxer: container ("" = the rule set's), extra arguments and MKV PGS compression; and the output's
    naming (core/naming.py): a name template, whether it names the file and the MKV title, and a suffix before
    the extension."""

    container: str = ""
    extra: str = ""
    # `container` as it was when `extra` was last changed: the tool the arguments were typed for. The server sets it
    # (JobQueue.update, a template's save). None: saved before it was kept, so it never warns (job.extra_issues).
    extra_container: str | None = None
    pgs_zlib: bool = False
    name_template: str = ""  # "" = naming.DEFAULT_TEMPLATE
    template_file_name: bool = False  # the file is named from name_template (a name typed for the job still wins)
    template_title: bool = False  # an MKV's segment title is name_template's name (none otherwise)
    name_suffix: str = ""  # goes before the extension, after the label: <name>.<label>.<suffix>.mkv


def extra_container(new: MuxSettings, old: MuxSettings | None) -> str | None:
    """new's extra_container, against the settings new replaces (None: none, as for a new template): the old value
    while the arguments stay the same, else the container they are typed for now (None once they're cleared)."""
    if old is not None and new.extra == old.extra:
        return old.extra_container
    return new.container if new.extra else None


class Muxer(Protocol):
    """Builds the final container from a plan."""

    label: str
    extension: str
    tool: str  # the Tools field it runs
    carries_titles: bool  # titles and every flag can be read back by the output check
    carries_variants: bool  # a language's region / script (es-419, zh-Hant), not the language alone

    def command(
        self,
        plan: Plan,
        encoded_audio: dict[int, Path],
        output: Path,
        app: AppConfig,
        extra: list[str] | None = None,
        fps: Fraction | None = None,
        timestamps: Path | None = None,
        *,
        sar: Fraction | None = None,
        color: ContainerColor | None = None,
        pgs_zlib: bool = False,
        title: str = "",
        dvp: str | None = None,
    ) -> list[str]:
        """fps: a raw encode's frame rate (the script's); None for the source's. timestamps: a VFR source's,
        which time the encode instead (an MKV's; MP4Box takes none). sar and color: the pixel aspect and colour
        an encode's stream doesn't hold (VP8 / VP9) or the muxer doesn't copy (AV1), for the container to tag.
        title: the file's title (MKV's segment title; MP4Box writes none). dvp: an AV1 encode's Dolby Vision profile
        ("10.1", "10.0"), which MP4Box doesn't find in the stream (mkvmerge does)."""
        ...

    def issues(self, plan: Plan) -> list[Issue]:
        """What this container can't hold as planned: BLOCK (can't mux) or WARN (left out)."""
        ...

    def written_format(self, fmt: SubFormat) -> SubFormat:
        """A subtitle format as the output holds it."""
        ...


class MkvMerge:
    label = "MKV (mkvmerge)"
    extension = ".mkv"
    tool = "mkvmerge"
    carries_titles = True
    carries_variants = True

    def command(
        self,
        plan: Plan,
        encoded_audio: dict[int, Path],
        output: Path,
        app: AppConfig,
        extra: list[str] | None = None,
        fps: Fraction | None = None,
        timestamps: Path | None = None,
        *,
        sar: Fraction | None = None,
        color: ContainerColor | None = None,
        pgs_zlib: bool = False,
        title: str = "",
        dvp: str | None = None,
    ) -> list[str]:
        return mux_command(
            plan,
            encoded_audio,
            output,
            app.tools.mkvmerge,
            app.matching.encode_extensions,
            extra,
            fps,
            timestamps,
            sar=sar,
            color=color,
            pgs_zlib=pgs_zlib,
            title=title,
        )

    def issues(self, plan: Plan) -> list[Issue]:
        return []

    def written_format(self, fmt: SubFormat) -> SubFormat:
        return SubFormat.SRT if fmt is SubFormat.TX3G else fmt  # mkvmerge converts an MP4's timed text


class Mp4Box:
    label = "MP4 (MP4Box)"
    extension = ".mp4"
    tool = "mp4box"
    carries_titles = False  # mkvmerge doesn't read MP4 handler names or kinds back
    carries_variants = False  # MP4Box writes the 3-letter ISO 639-2 code (StaxRip: ThreeLetterCode): es-419 is spa

    SUBS = (SubFormat.SRT, SubFormat.TX3G, SubFormat.VOBSUB)

    def command(
        self,
        plan: Plan,
        encoded_audio: dict[int, Path],
        output: Path,
        app: AppConfig,
        extra: list[str] | None = None,
        fps: Fraction | None = None,
        timestamps: Path | None = None,
        *,
        sar: Fraction | None = None,
        color: ContainerColor | None = None,
        pgs_zlib: bool = False,
        title: str = "",
        dvp: str | None = None,
    ) -> list[str]:
        return mp4box_command(
            plan,
            encoded_audio,
            output,
            app.tools.mp4box,
            app.matching.encode_extensions,
            extra,
            fps,
            sar=sar,
            color=color,
            dvp=dvp,
        )

    def issues(self, plan: Plan) -> list[Issue]:
        issues: list[Issue] = []
        if plan.source.video is not None and plan.source.video.vfr:
            issues.append(
                Issue(
                    Severity.WARN,
                    "mux.mp4_vfr",
                    "The source has a variable frame rate, but the MP4 is written at a constant rate. Use MKV to keep "
                    "the source's timestamps",
                )
            )
        for i, a in enumerate(plan.audio, 1):
            if a.action is AudioAction.COPY and a.source.core:
                issues.append(
                    Issue(
                        Severity.BLOCK,
                        "mux.mp4_core",
                        f"Audio {i} is the AC-3 core of a TrueHD track, and it can't be copied into MP4 on its own. "
                        "Encode it, or use MKV",
                    )
                )
            elif a.out_codec in (AudioCodec.LPCM, AudioCodec.VORBIS, AudioCodec.OTHER):
                issues.append(
                    Issue(
                        Severity.BLOCK,
                        "mux.mp4_audio",
                        f"Audio {i} ({a.out_codec.value}) can't go into MP4. Encode it (to FLAC, for example), or use MKV",
                    )
                )
        for i, s in enumerate(plan.subs, 1):
            if s.source.format not in self.SUBS:
                issues.append(
                    Issue(
                        Severity.BLOCK,
                        "mux.mp4_subs",
                        f"Subtitle {i} ({s.source.format.value}) can't go into MP4, which takes only SRT and VobSub. "
                        "Leave it out, or use MKV",
                    )
                )
        kinds: tuple[tuple[str, list[PlannedAudio] | list[PlannedSub]], ...] = (
            ("Audio", plan.audio),
            ("Subtitle", plan.subs),
        )
        for label, tracks in kinds:
            for i, t in enumerate(tracks, 1):
                dropped = [
                    k.replace("_", " ")
                    for k in _MP4_DROPPED
                    if getattr(t, k) and (k != "original" or _set_by_hand(plan, t, k))
                ]
                if t.forced and not (isinstance(t, PlannedSub) and t.source.format is SubFormat.SRT):
                    dropped.insert(0, "forced")
                if dropped:
                    issues.append(
                        Issue(
                            Severity.WARN,
                            "mux.mp4_flags",
                            f"{label} {i}: MP4 has no {', '.join(dropped)} flag, so it's left out",
                        )
                    )
                if lang.primary(t.language) != lang.normalize(t.language):
                    issues.append(
                        Issue(
                            Severity.WARN,
                            "mux.mp4_language",
                            f"{label} {i}: MP4 holds only a 3-letter language code, so {t.language} is written as "
                            f"{lang.primary(t.language)}",
                        )
                    )
                if t.title and _mp4_title(t.title) != t.title:
                    issues.append(
                        Issue(
                            Severity.WARN,
                            "mux.mp4_title",
                            f"{label} {i}: VideoForge can't write ':' in an MP4 title, so it's written as "
                            f"'{_mp4_title(t.title)}'",
                        )
                    )
        return issues

    def written_format(self, fmt: SubFormat) -> SubFormat:
        return SubFormat.TX3G if fmt is SubFormat.SRT else fmt


MUXERS: dict[str, Muxer] = {"mkv": MkvMerge(), "mp4": Mp4Box()}


def muxer_for(output: Path) -> Muxer:
    """The muxer that writes files like this one (by extension); mkvmerge's for anything else."""
    return next((m for m in MUXERS.values() if m.extension == output.suffix.lower()), MUXERS["mkv"])


def mux_issues(plan: Plan, container: str) -> list[Issue]:
    """What the container can't hold as planned."""
    return MUXERS[container].issues(plan)
