"""A job's steps from its spec and plan.

    script -> (burned subtitle) extract, place -> index -> (Dolby Vision) RPU -> script info -> chapters/qpf -> (VFR)
    timestamps -> audio encodes -> video (1 or 2 passes) -> mux

The script info (vspipe --info) gives the encode's frame rate, which an IVTC or a double-rate deinterlace makes
other than the source's: AutoQPF and the mux read it when their turn comes (Step.refresh). A VFR source's
timestamps (core/video/vfr.py) time an MKV's encode instead, when they fit the script's frame count. A source
subtitle track burned in (core/video/burn.py) is extracted with the index, so the preview can draw it too; a PGS
track is placed on the cropped picture after it (burn.place).

The audio encodes are background steps: with AppConfig.parallel_audio they run alongside the
video encode (after the index, which reads the whole source too), and the mux waits for them. A target size's
second pass waits for them too: its bitrate counts their files (core/video/target.py).

Everything is written into the job's work folder except the mux, which writes
<output>.partial and moves it into place when it is complete. A job that reuses
an existing encode has no script/index/chapters/video steps.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field, replace
from fractions import Fraction
from functools import partial
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

from videoforge.core import naming, pgs
from videoforge.core.config import AppConfig, mkv_ui
from videoforge.core.execute import loudness
from videoforge.core.execute.audio import (
    audio_command,
    downmix_argv,
    downmix_path,
    measure_argv,
    measure_path,
    needs_downmix,
    needs_measure,
)
from videoforge.core.execute.mux import MP4, MUXERS, MuxError, frame_rate, split_args
from videoforge.core.execute.process import LogFn, ToolError
from videoforge.core.job import JobSpec
from videoforge.core.models import (
    AudioAction,
    AudioCodec,
    Plan,
    PlannedAudio,
    SubFormat,
    SubTrack,
    VideoColor,
    VideoInfo,
)
from videoforge.core.pipeline import edits
from videoforge.core.pipeline.steps import Step
from videoforge.core.tools import locate
from videoforge.core.video import burn as burn_in, fieldscan, hdr, info, remux, target, vfr
from videoforge.core.video.color import ContainerColor, effective_container_color
from videoforge.core.video.encoders import (
    TOOLS,
    analysis_file,
    effective_encoder,
    encoder_command,
    forces_keyframes,
    qpfile_frames,
    stats_path,
    vspipe_command,
)
from videoforge.core.video.qpf import make_qpf, qpf_from_chapters, qpf_paths
from videoforge.core.video.script import build_script, ffms2_index, index_exists
from videoforge.core.video.settings import Crop, EncoderSettings, SourceFilter, VideoSettings
from videoforge.core.workdir import finished_files

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet


@dataclass(slots=True)
class JobSteps:
    steps: list[Step]
    output: Path
    encoded_audio: dict[int, Path] = field(default_factory=dict)  # plan.audio position -> file
    # The user's command edits (JobSpec.command_edits): the steps edited, as VideoForge made them, by id; and the
    # steps whose edit is stale (their settings changed since), which run VideoForge's command
    edited: dict[str, Step] = field(default_factory=dict)
    stale_edits: list[Step] = field(default_factory=list)


def output_path(spec: JobSpec, plan: Plan, rule_set: RuleSet, out_dir: Path) -> Path:
    """The job's output in out_dir: its own name if it has one, else its name template's (when that names the
    file), else the rule set's; then the job's label and name suffix, if any: `<name>.<label>.<suffix>.mkv`
    (naming.file_stem)."""
    return out_dir / (naming.file_stem(spec, plan, rule_set) + MUXERS[spec.container(rule_set)].extension)


def job_output(spec: JobSpec, plan: Plan, rule_set: RuleSet) -> Path | None:
    """The file a job writes; None without an output folder."""
    if spec.output_dir is None:
        return None
    return output_path(spec, plan, rule_set, spec.output_dir)


def mp4_chapters_step(plan: Plan, work: Path) -> Step | None:
    """MP4Box takes OGM text only: a chapter XML, or the source's own chapters (mkvmerge carries
    those by itself), become chapters_mp4.txt in the work folder, through AutoQPF. None when there's nothing to
    convert."""
    given = plan.chapters_path
    if given is not None and given.suffix.lower() != ".xml":
        return None
    if given is None and not plan.source.has_chapters:
        return None
    src = given or plan.source.path
    if src is None:  # has_chapters says the source has a path
        raise ValueError("No chapters to convert")
    out = work / "chapters_mp4.txt"

    def convert(log: LogFn) -> None:
        from auto_qpf import read_chapter_file, to_ogm
        from auto_qpf.media import chapters_from_media_info, parse

        found = read_chapter_file(src) if given is not None else chapters_from_media_info(parse(src, parse_speed=0.5))
        if not found:
            raise ToolError(f"No chapters could be read from {src.name}")
        out.write_text(to_ogm(found), encoding="utf-8")
        log(f"{len(found)} chapters written for MP4Box")

    return Step("chapters.mp4", "Chapters for MP4", call=convert, outputs=(out,), inputs=(src,), weight=0.05)


def baked_el(spec: JobSpec, video: VideoInfo | None) -> Path | None:
    """The enhancement layer the job's script bakes in (hdr.bakes_fel), in its work folder; None without one."""
    return spec.work_dir / hdr.DV_EL if spec.encodes_video and hdr.bakes_fel(video, spec.encoder) else None


def source_rpu(spec: JobSpec, video: VideoInfo | None) -> Path | None:
    """The source's Dolby Vision RPU the job carries (hdr.keeps_dv), in its work folder: extracted with the index,
    as auto crop reads its L5. None without one."""
    return spec.work_dir / hdr.DV_SOURCE_RPU if spec.encodes_video and hdr.keeps_dv(video, spec.encoder) else None


def rpu_ready(spec: JobSpec, video: VideoInfo | None) -> Path | None:
    """The job's source_rpu once its step has finished it (not one an extract stopped part way); else None."""
    rpu = source_rpu(spec, video)
    return rpu if rpu is not None and rpu.name in finished_files(rpu.parent) else None


DETECTED = "detected black borders"  # auto crop's origin without a Dolby Vision L5


def auto_crop(spec: JobSpec, video: VideoInfo | None, dovi_tool: str, detected: Crop) -> tuple[Crop, str]:
    """Auto crop's result for the job, and where it came from: a Dolby Vision RPU's L5 (hdr.l5_crop, checked
    against the detected crop) when the job carries one, else the detected crop."""
    rpu = rpu_ready(spec, video)
    if rpu is None:
        return detected, DETECTED
    if not locate(dovi_tool):
        return detected, f"{DETECTED} (dovi_tool isn't set, so no Dolby Vision L5)"
    try:
        bars = hdr.source_l5(dovi_tool, rpu)
    except (OSError, ToolError, ValueError) as ex:
        return detected, f"{DETECTED} (the Dolby Vision L5 couldn't be read: {ex})"
    return hdr.l5_crop(bars, detected, DETECTED)


def job_script(spec: JobSpec, video: VideoInfo | None, burn: SubTrack | None = None) -> str:
    """The job's VapourSynth script, as the encode runs it (a PGS track it burns is placed on the cropped picture
    once it's extracted: burn.place)."""
    burn_in.prepare(burn, spec.work_dir, spec.video.crop, video)
    return build_script(
        spec.video, spec.inputs.source, spec.work_dir, depth=spec.encoder.depth, el=baked_el(spec, video), burn=burn
    )


def mkvextract_input(
    app: AppConfig, source: Path, kind: str, track: int, out: Path, step_id: str, shift_ms: int = 0
) -> tuple[list[Step], Path, int]:
    """Where mkvextract reads a source's track: the source itself (an MKV), else out, an MKV of the track
    alone that the step returned writes first (core/video/remux.py). The file and the track's id in it."""
    if not remux.needed(source) and not shift_ms:
        return [], source, track
    what = "video" if kind == "video" else "subtitle"
    step = Step(
        step_id,
        f"Copy the {what} track into an MKV (mkvmerge)",
        argvs=(remux.argv(app.tools.mkvmerge, source, kind, track, out, shift_ms),),
        outputs=(out,),
        inputs=burn_in.files(source, source.suffix.lower() == ".idx"),
        weight=0.3,
    )
    return [step], out, 0


_TEXT_OFFSET_MS = 100  # timed text further ahead of the video than this is retimed


def mp4_subtitle_steps(plan: Plan, work: Path, app: AppConfig) -> tuple[list[Step], Plan]:
    """Extract source SRTs before MP4Box imports them: its MKV importer loses the last cue's duration.
    Timed text of an MP4 whose video starts late goes the same way: an edit list that cuts into a text track is read
    differently by each player, so its cues have to move. They lose their styling, so a small offset stays.

    Align the extract to the decoded video here; the mux must not shift it a second time.
    Only the mux's local plan changes, preserving the source identities used by the UI and validation.
    """
    steps: list[Step] = []
    subs = list(plan.subs)
    source = plan.source.path
    if source is None:
        raise ToolError("The plan has no source file")
    for pos, sub in enumerate(subs, 1):
        track = sub.source
        early = track.format is SubFormat.TX3G and plan.source.container == MP4 and track.delay_ms <= -_TEXT_OFFSET_MS
        if track.is_external or not (track.format is SubFormat.SRT or early):
            continue
        out = work / f"subtitle.{pos}.srt"
        copied, mkv, tid = mkvextract_input(
            app,
            source,
            "subtitles",
            track.id,
            out.with_suffix(".mks"),
            f"subs.{pos}.remux",
            burn_in.shift_ms(track, source, plan.source.video),
        )
        steps += copied
        steps.append(
            Step(
                f"subs.{pos}.extract",
                f"Subtitle {pos} for MP4 (mkvextract)",
                argvs=(burn_in.extract_argv(app.tools.mkvextract, mkv, replace(track, id=tid), out),),
                inputs=(mkv,),
                outputs=(out,),
                weight=0.5,
            )
        )
        extracted = replace(
            track, id=-1, format=SubFormat.SRT, external_path=out, extracted_from=None, delay_ms=0, late_edit=()
        )
        subs[pos - 1] = replace(sub, source=extracted)
    return steps, replace(plan, subs=subs)


def mp4_audio_steps(plan: Plan, work: Path, app: AppConfig) -> tuple[list[Step], Plan]:
    """Extract a copied TrueHD track from a Matroska file (the source, or an added MKA) before MP4Box imports it.
    MP4Box reads Matroska through FFmpeg, whose TrueHD packets skip its TrueHD reframer (the one that writes the
    dmlp box): GPAC 26.07 refuses them ("Feature Not Supported"), 2.4 waits forever. A raw .thd it frames itself,
    as it does a TS's TrueHD. The copy keeps its delay (the mux adds it back: MP4Box starts every track at 0), and
    the mux's local plan alone changes, as for the subtitles. One extract per track, for its copies too."""
    steps: list[Step] = []
    audio = list(plan.audio)
    extracted: dict[tuple[Path, int], Path] = {}
    for pos, a in enumerate(audio):
        track = a.source
        file = track.external_path or plan.source.path
        if a.action is not AudioAction.COPY or track.codec is not AudioCodec.TRUEHD or file is None:
            continue
        if remux.needed(file):  # not Matroska: MP4Box reads it itself
            continue
        out = extracted.get((file, track.id))
        if out is None:
            out = extracted[(file, track.id)] = work / f"truehd.{len(extracted) + 1}.thd"
            steps.append(
                Step(
                    f"truehd.{len(extracted)}.extract",
                    f"TrueHD {track.id} for MP4 (mkvextract)",
                    argvs=(
                        (app.tools.mkvextract, *mkv_ui(app.tools.mkvextract), "tracks", str(file), f"{track.id}:{out}"),
                    ),
                    inputs=(file,),
                    outputs=(out,),
                    weight=0.5,
                )
            )
        audio[pos] = replace(a, source=replace(track, id=0, number=None, external_path=out))
    return steps, replace(plan, audio=audio)


def index_key(source: Path, source_filter: SourceFilter) -> tuple[Path, SourceFilter]:
    return source.resolve(), source_filter


def script_reads(spec: JobSpec, video: VideoInfo | None, burn: SubTrack | None) -> tuple[Hashable, ...]:
    reads: list[Hashable] = [index_key(spec.inputs.source, spec.video.source_filter)]
    if el := baked_el(spec, video):
        reads.extend((el, index_key(el, spec.video.source_filter)))
    if burn:
        reads.extend(burn_in.dependencies(burn, spec.work_dir))
    return tuple(reads)


def index_steps(
    spec: JobSpec, app: AppConfig, video: VideoInfo | None = None, burn: SubTrack | None = None
) -> list[Step]:
    """Write the script and index the source: a job's first steps, and all a batch index runs. video is the
    source's (the plan's): a FEL to bake adds its enhancement layer's demux, MKV and index. burn is the subtitle
    track the job burns in (plan.burn): a source track's is extracted."""
    work, source = spec.work_dir, spec.inputs.source
    text = job_script(spec, video, burn)
    script = spec.job_dir / "video.vpy"
    source_filter = spec.video.source_filter
    el = baked_el(spec, video)

    def write_script(_log: LogFn) -> None:
        script.write_text(text, encoding="utf-8")

    steps = [
        Step("script", "Write the VapourSynth script", call=write_script, outputs=(script,), key=text, weight=0.01)
    ]
    if el is not None and video is not None:
        if not video.default_duration_ns:
            raise ToolError("The source has no frame rate to time its enhancement layer by")
        hevc, stream = work / hdr.DV_EL_HEVC, video.hdr.dv_stream
        steps += [
            Step(
                "dovi.el",
                f"Dolby Vision enhancement layer ({'ffmpeg, its own track' if stream else 'dovi_tool demux'})",
                argvs=hdr.el_argvs(app.tools, source, hevc, stream),
                outputs=(hevc,),
                inputs=(source,),
                weight=1,
                frames=video.frames or None,
            ),
            Step(
                "dovi.el_mkv",
                "Enhancement layer into an MKV (mkvmerge)",
                argvs=(hdr.el_mkv_argv(app.tools.mkvmerge, hevc, el, video.default_duration_ns),),
                outputs=(el,),
                inputs=(hevc,),
                weight=0.3,
            ),
        ]

    if burn is not None and (burn.external_path is None or burn.extracted_from is not None):
        sub = burn_in.file(burn, work)
        subtitle_source = burn.external_path or source
        if burn.external_path is not None and burn.format in burn_in.IMAGE and sub.suffix == ".idx":
            subtitle_source = subtitle_source.with_suffix(".idx")
        copied, mkv, track = mkvextract_input(
            app,
            subtitle_source,
            "subtitles",
            0 if burn.external_path else burn.id,
            sub.with_suffix(".mks"),
            "burn.remux",
            burn_in.shift_ms(burn, source, video),
        )
        steps += copied
        steps.append(
            Step(
                "burn.extract",
                f"Subtitle to burn in (mkvextract): {burn_in.label(burn)}",
                argvs=(burn_in.extract_argv(app.tools.mkvextract, mkv, replace(burn, id=track), sub),),
                outputs=burn_in.dependencies(burn, work),
                inputs=(mkv,),
                weight=0.5,
                finalize=partial(burn_in.empty, burn, work),
            )
        )

    crop = spec.video.crop
    if burn is not None and spec.video.custom is None and (placed := burn_in.placed(burn, work, crop)) is not None:
        size = (video.width, video.height) if video is not None else None

        def place(log: LogFn) -> None:
            try:
                burn_in.place(burn, work, crop, video, log, again=True)
            except pgs.PgsError as ex:
                raise ToolError(f"{burn_in.label(burn)} can't be placed on the cropped picture: {ex}") from None

        steps.append(
            Step(
                "burn.place",
                "Place the subtitle on the cropped picture",
                call=place,
                inputs=burn_in.dependencies(burn, work),
                outputs=(placed,),
                key=f"crop {crop.left},{crop.top},{crop.right},{crop.bottom} source {size}",
                weight=0.05,
            )
        )

    if source_filter is SourceFilter.FFMS2:
        # FFMS2's Source() indexes silently: build its index first, with progress (core/video/ffindex.py).
        # It depends on the source alone, so a crop edit doesn't index again.
        argv = (sys.executable, "-m", "videoforge.core.video.ffindex", str(source), str(ffms2_index(source, work)))
        inputs: tuple[Path, ...] = (source,)
    else:
        # Opening the script makes the source filter build its index (minutes on a big remux).
        # With a FEL to bake, the script opens its enhancement layer too: both are indexed.
        argv, inputs = (app.tools.vspipe, "--info", str(script), "-"), (source, script)
    marker = work / f".{source_filter.value}.indexed"
    owns = [index_key(source, source_filter)]
    if el is not None and source_filter is not SourceFilter.FFMS2:
        owns.append(index_key(el, source_filter))
    steps.append(
        # Reused while the index is there (BestSource names its file after the track).
        Step(
            "index",
            "Index the source",
            argvs=(argv,),
            inputs=inputs,
            outputs=(marker,),
            writes=(),
            owns=tuple(owns),
            reads=script_reads(spec, video, burn) if source_filter is not SourceFilter.FFMS2 else (),
            finalize=marker.touch,
            key=source_filter.value,
            weight=2,
            present=lambda: _index_present(spec, video),
        )
    )
    if el is not None and source_filter is SourceFilter.FFMS2:
        el_index = (sys.executable, "-m", "videoforge.core.video.ffindex", str(el), str(ffms2_index(el, work)))
        steps.append(
            Step(
                "dovi.el_index",
                "Index the enhancement layer",
                argvs=(el_index,),
                inputs=(el,),
                owns=(index_key(el, source_filter),),
                weight=0.5,
                present=lambda: index_exists(el, source_filter, work),
            )
        )
    if (rpu := source_rpu(spec, video)) is not None:
        # With the index, not the encode: auto crop reads its L5 (hdr.l5_crop), and the encode's turn reuses it.
        steps.append(
            Step(
                "dovi.rpu",
                "Dolby Vision RPU (dovi_tool)",
                argvs=hdr.rpu_argvs(app.tools, source, rpu, video.hdr.dv_stream if video is not None else 0),
                outputs=(rpu,),
                inputs=(source,),
                weight=1,
                frames=video.frames or None if video is not None else None,
            )
        )
    return steps


def scan_filter(spec: JobSpec, video: VideoInfo | None) -> SourceFilter:
    """The source filter the field scan decodes with: the job's, unless the source has pulldown flags and the job's
    filter can't apply them (FFMS2): BestSource then, which the scan's Apply switches the job to."""
    f = spec.video.source_filter
    return SourceFilter.BESTSOURCE if video is not None and video.pulldown and not f.applies_pulldown else f


def field_scan_steps(spec: JobSpec, video: VideoInfo | None) -> list[Step]:
    """The source's field scan (core/video/fieldscan.py), after its index, for a source MediaInfo says is stored as
    fields or has pulldown flags (fieldscan.scans): its frames as the job's source filter decodes them, with the
    flags applied (scan_filter). One report per source, in its work folder: a new source filter doesn't scan
    again (the frames are the same). The index lane runs it after the index, with the source unlocked
    (JobQueue._scan); a job's run doesn't wait for it."""
    if not spec.encodes_video or video is None or not fieldscan.scans(video):
        return []
    work, source = spec.work_dir, spec.inputs.source
    source_filter = scan_filter(spec, video)
    text = build_script(
        VideoSettings(source_filter=source_filter, pulldown=video.pulldown), source, work, stage="source"
    )
    script, report = work / fieldscan.SCRIPT, work / fieldscan.REPORT

    def write_script(_log: LogFn) -> None:
        script.write_text(text, encoding="utf-8")

    index = index_key(source, source_filter)
    own = source_filter is not spec.video.source_filter  # BestSource for an FFMS2 job: the scan makes its index
    return [
        Step(
            "fieldscan.script",
            "Write the field scan's script",
            call=write_script,
            outputs=(script,),
            key=text,
            weight=0.01,
        ),
        Step(
            "fieldscan",
            "Field scan",
            argvs=((sys.executable, "-m", "videoforge.core.video.fieldscan", str(script), str(report)),),
            outputs=(report,),
            inputs=(source,),
            reads=() if own else (index,),
            owns=(index,) if own else (),
            key=f"{fieldscan.VERSION} pulldown={video.pulldown}",
            weight=2,
        ),
    ]


def script_fps(spec: JobSpec) -> Fraction | None:
    """The script's frame rate, once the job's script info step has written it; None before that, or for a
    variable rate."""
    found = info.read(spec.job_dir / info.SCRIPT_INFO)
    return found.fps if found else None


def _index_present(spec: JobSpec, video: VideoInfo | None) -> bool:
    s, el, work = spec.video.source_filter, baked_el(spec, video), spec.work_dir
    return index_exists(spec.inputs.source, s, work) and (el is None or index_exists(el, s, work))


def indexed(spec: JobSpec, video: VideoInfo | None, burn: SubTrack | None) -> bool:
    """Whether the job's source (and a FEL's enhancement layer it bakes) is indexed, a subtitle it burns in
    extracted and a Dolby Vision RPU it carries extracted: opening its video is quick, and auto crop has the L5."""
    return (
        _index_present(spec, video)
        and burn_in.present(burn, spec.work_dir)
        and (source_rpu(spec, video) is None or rpu_ready(spec, video) is not None)
    )


def info_step(spec: JobSpec, app: AppConfig, text: str) -> Step:
    """The script's frames and frame rate (core/video/info.py); text is the job's script."""
    script, info_file = spec.job_dir / "video.vpy", spec.job_dir / info.SCRIPT_INFO
    return Step(
        "script.info",
        "Script frames and frame rate (vspipe --info)",
        argvs=(info.info_argv(app.tools.vspipe, script, info_file),),
        outputs=(info_file,),
        inputs=(script, spec.inputs.source),
        key=text,
        weight=0.05,
    )


def video_steps(
    spec: JobSpec, plan: Plan, app: AppConfig, container: str = "mkv", encoded: Mapping[int, Path] | None = None
) -> list[Step]:
    """encoded: plan.audio position -> its encoded file, which a target size's pass 2 counts."""
    # The source's extracts are in the shared work folder; the script, chapters and encode in the job's.
    work, home, source = spec.work_dir, spec.job_dir, spec.inputs.source
    enc = effective_encoder(spec.encoder, app)
    script = home / "video.vpy"
    v = plan.source.video
    text = job_script(spec, v, plan.burn)
    steps = index_steps(spec, app, v, plan.burn)
    info_file = home / info.SCRIPT_INFO
    steps.append(info_step(spec, app, text))
    qpfile = None
    if spec.makes_qpfile:
        files = qpf_paths(home)
        given = spec.inputs.chapters  # the user's chapter file: the qpfile alone, from it (the mux takes the file)
        video = plan.source.video
        source_fps = frame_rate(video.default_duration_ns) if video and video.default_duration_ns else None

        # The chapters' frames are the script's: its frame rate once the info step has read it (before a run,
        # the source's, which MediaInfo doesn't give for every TS).
        def chapters_step(fps: Fraction | None) -> Step:
            def make_chapters(log: LogFn) -> None:
                if fps is None:
                    raise ToolError("Neither the source nor the script has a frame rate to place chapters by")
                if make_qpf(source, home, fps) is None:
                    raise ToolError("AutoQPF couldn't read or make chapters for the source")
                log(f"Chapters and qpfile written ({fps} fps)")

            def make_qpfile(log: LogFn) -> None:
                if fps is None:
                    raise ToolError("Neither the source nor the script has a frame rate to place chapters by")
                if given is None:  # only this step's call when a chapter file is given
                    raise ValueError("No chapter file to make the qpfile from")
                count = qpf_from_chapters(given, home, fps)
                if not count:
                    raise ToolError(f"No chapters could be read from {given.name} to make the qpfile from")
                log(f"Qpfile written from {given.name}: {count} chapters ({fps} fps)")

            if given is None:
                label, call, outputs, inputs = (
                    "Chapters and qpfile (AutoQPF)",
                    make_chapters,
                    (files.qpfile, files.chapters),
                    (source,),
                )
            else:
                label, call, outputs, inputs = (
                    "Qpfile from the chapter file (AutoQPF)",
                    make_qpfile,
                    (files.qpfile,),
                    (given,),
                )
            return Step(
                "chapters",
                label,
                call=call,
                outputs=outputs,
                inputs=inputs,
                key=str(fps),
                weight=0.1,
                refresh=lambda: chapters_step(script_fps(spec) or source_fps),
            )

        steps.append(chapters_step(source_fps))
        qpfile = files.qpfile

    exe = getattr(app.tools, TOOLS[enc.encoder])
    sar = spec.video.output_sar(v.width, v.height, v.sar) if v is not None else None
    color = v.color if v is not None else None
    pipe = tuple(vspipe_command(app.tools.vspipe, script))
    shared = (script, source) + ((qpfile,) if qpfile else ())
    if plan.burn is not None:
        shared += burn_in.dependencies(plan.burn, work)
    hdr10plus = None
    if hdr.keeps_hdr10plus(v, enc):
        hdr10plus = work / hdr.HDR10PLUS_JSON
        meta = hdr10plus

        def check_frames(log: LogFn) -> None:
            hdr.check_frames(app.tools.vspipe, script, meta, log)

        steps += [
            Step(
                "hdr10plus",
                "HDR10+ metadata (hdr10plus_tool)",
                argvs=hdr.hdr10plus_argvs(app.tools, source, meta),
                outputs=(meta,),
                inputs=(source,),
                weight=1,
                frames=(v.frames or None) if v is not None else None,
            ),
            Step(
                "hdr10plus.check",
                "HDR10+ frames against the script",
                call=check_frames,
                inputs=(script, meta),
                key=text,
                weight=0.1,
            ),
        ]
        shared += (meta,)
    dolby_vision, dv_source, dv_profile = None, work / hdr.DV_SOURCE_RPU, hdr.dv_profile(v)
    if hdr.keeps_dv(v, enc) and v is not None:
        dolby_vision = home / hdr.DV_RPU  # edited for the job's crop and resize
        rpu, width, height = dolby_vision, v.width, v.height
        order = [s.category.value for s in spec.video.filters if s.category.value in ("crop", "resize")]
        resize_args = f" {r.args}" if (r := spec.video.resize) is not None and r.args else ""  # not in its repr

        def edit_rpu(log: LogFn) -> None:
            hdr.edit_rpu(app.tools.dovi_tool, dv_source, rpu, spec.video, width, height, log, dv_profile)

        def check_rpu(log: LogFn) -> None:
            hdr.check_rpu_frames(app.tools.vspipe, app.tools.dovi_tool, script, rpu, log)

        steps += [  # the source's RPU: extracted with the index (index_steps)
            # Keyed by the crop and resize (and their order): a new one edits the RPU again.
            Step(
                "dovi.edit",
                f"Dolby Vision RPU: crop, resize, profile {dv_profile}",
                call=edit_rpu,
                outputs=(rpu,),
                inputs=(dv_source,),
                key=f"{width}x{height} {spec.video.crop} {spec.video.resize} {order} {dv_profile}{resize_args}",
                weight=0.2,
            ),
            Step(
                "dovi.check",
                "Dolby Vision frames against the script",
                call=check_rpu,
                inputs=(script, rpu),
                key=text,
                weight=0.1,
            ),
        ]
        shared += (rpu,)
    out = spec.video_output
    name = enc.encoder.label
    audio_files = tuple((encoded or {}).values())

    def sized(final: bool) -> EncoderSettings:
        """The settings with a target size's bitrate: the script's length once its info step has run (before a
        run, the source's); pass 2 (final) counts the encoded audio's files, pass 1 the planned sizes. Without a
        length, the typed bitrate (target.issues blocks the job)."""
        if not target.applies(enc) or enc.target_mb is None:
            return enc
        found = target.budget(
            enc.target_mb, plan, container, info.read(info_file), encoded if final else None, (hdr10plus, dolby_vision)
        )
        return enc if found is None else replace(enc, bitrate_kbps=found.kbps)

    # VP8 / VP9 (ffmpeg) and SVT-AV1 force the qpfile's frames as keyframes: read when the encode's turn comes (the
    # chapters step writes it), so the encode refreshes then.
    keyframes = qpfile is not None and forces_keyframes(enc)
    # SvtAv1EncApp doesn't know a pipe's length (its pass 2 printed no total): it's given the script's frames, as
    # StaxRip gives them, once the info step has read them.
    counts = enc.encoder.svt

    def encodes(color: VideoColor | None) -> list[Step]:
        found = info.read(info_file) if counts else None
        command = partial(
            encoder_command,
            exe,
            frames=found.frames if found else None,
            qpfile=qpfile,
            sar=sar,
            color=color,
            hdr10plus=hdr10plus,
            dolby_vision=dolby_vision,
            dv_profile=dv_profile,
            keyframes=qpfile_frames(qpfile) if keyframes and qpfile is not None else (),
        )
        if enc.passes != 2:
            argv = command(enc, output=out)
            return [
                Step(
                    "video",
                    f"Video ({name})",
                    argvs=(pipe, tuple(argv)),
                    outputs=(out,),
                    inputs=shared,
                    key=text,
                    weight=60,
                )
            ]
        stats = stats_path(home, enc)
        analysis = analysis_file(enc, stats)  # x265's multi-pass analysis: pass 1 writes it beside the stats
        kept = (stats,) if analysis is None else (stats, analysis)
        first = command(sized(False), output=Path(os.devnull), pass_number=1, stats=stats)
        second = command(sized(True), output=out, pass_number=2, stats=stats)
        # A target size's pass 2 waits for the audio encodes (run_steps), whose files its bitrate counts.
        waits = audio_files if target.applies(enc) else ()
        return [
            Step(
                "video.pass1",
                f"Video pass 1/2 ({name})",
                argvs=(pipe, tuple(first)),
                outputs=kept,
                inputs=shared,
                key=text,
                weight=40,
            ),
            Step(
                "video.pass2",
                f"Video pass 2/2 ({name})",
                argvs=(pipe, tuple(second)),
                outputs=(out,),
                inputs=(*shared, *kept, *waits),
                key=text,
                weight=60,
            ),
        ]

    fel = baked_el(spec, v) is not None and color is not None
    if not fel and not target.applies(enc) and not keyframes and not counts:
        return steps + encodes(color)
    # A baked FEL's HDR10 values come from the source's RPU, read when the encode's turn comes (the steps
    # before it extract the RPU); until then (the Encoder tab before a run) the source's. A target size's
    # bitrate is worked out again then too: by the script's length and the files the steps before it wrote; a
    # VP8 / VP9 / SVT-AV1 encode's keyframes, by the qpfile; and SVT-AV1's frames, by the script's info.
    source_color, dovi_tool = color, app.tools.dovi_tool

    def fel_color() -> VideoColor | None:
        if not fel or source_color is None or not dv_source.is_file():
            return source_color
        return hdr.fel_color(source_color, hdr.rpu_summary(dovi_tool, dv_source))

    def refreshed(k: int) -> Step:
        return replace(encodes(fel_color())[k], refresh=lambda: refreshed(k))

    return steps + [refreshed(k) for k in range(len(encodes(color)))]


def build_steps(
    spec: JobSpec,
    plan: Plan,
    rule_set: RuleSet,
    app: AppConfig,
    output: Path,
    *,
    publish: Callable[[Path, Path], None] | None = None,
) -> JobSteps:
    if plan.source.path is None:
        raise ToolError("The plan has no source file")
    work, home = spec.work_dir, spec.job_dir
    settings = rule_set.audio_settings()
    encoded: dict[int, Path] = {}
    audio: list[Step] = []
    for pos, a in enumerate(plan.audio):
        src = a.source.external_path or plan.source.path  # an added audio file is read from itself
        cmd = audio_command(a, pos, src, home, settings, app.tools)
        if cmd is None:
            continue
        encoded[pos] = cmd.output
        encode = Step(
            f"audio.{pos + 1}",
            f"Encode audio {pos + 1}: {a.title}",
            argvs=cmd.argvs,
            outputs=(cmd.output,),
            inputs=(src,),
            weight=4,
            background=True,
        )
        if needs_downmix(a):
            # DDP 5.1 from 6.0 or 7.0: DeeZy adds the LFE to a 5.0 track alone, which this step makes first. The
            # encode reads it, so it waits for it (run_steps).
            mixed = downmix_path(a, pos, home)
            audio.append(
                Step(
                    f"audio.{pos + 1}.downmix",
                    f"Downmix audio {pos + 1} to 5.0: {a.title}",
                    argvs=(downmix_argv(a, src, mixed, app.tools),),
                    outputs=(mixed,),
                    inputs=(src,),
                    weight=1,
                    background=True,
                )
            )
            encode = replace(encode, inputs=(mixed,))
        if needs_measure(a):
            # Normalizing by a peak or a loudness: the encode applies what the measure step read, when its
            # turn comes (on its own thread, beside the video: run_steps).
            found = measure_path(a, pos, home)
            audio.append(
                Step(
                    f"audio.{pos + 1}.measure",
                    f"Measure audio {pos + 1}: {a.title}",
                    argvs=(measure_argv(a, src, found, app.tools),),
                    outputs=(found,),
                    inputs=(src,),
                    weight=1,
                    background=True,
                )
            )

            def measured(base: Step, a: PlannedAudio = a, pos: int = pos, src: Path = src, found: Path = found) -> Step:
                again = audio_command(a, pos, src, home, settings, app.tools, loudness.read(found))
                argvs = base.argvs if again is None else again.argvs
                return replace(base, argvs=argvs, refresh=partial(measured, base))

            encode = replace(encode, inputs=(src, found))
            encode = replace(encode, refresh=partial(measured, encode))
        audio.append(encode)
    container = spec.container(rule_set)
    steps = video_steps(spec, plan, app, container, encoded) if spec.encodes_video else []
    video = plan.source.video
    raw_reuse = spec.inputs.encode is not None and spec.inputs.encode.suffix.lower() in app.matching.encode_extensions
    timestamps = work / vfr.TIMESTAMPS if (spec.encodes_video or raw_reuse) and vfr.carries(video, container) else None
    if timestamps is not None and video is not None:
        copied, mkv, track = mkvextract_input(
            app, plan.source.path, "video", video.id, timestamps.with_suffix(".mkv"), "timestamps.remux"
        )
        raw_timestamps = work / vfr.SOURCE_TIMESTAMPS
        argv = vfr.extract_argv(app.tools.mkvextract, mkv, track, raw_timestamps)
        stamps = Step(
            "timestamps",
            "Source timestamps (mkvextract)",
            argvs=(argv,),
            outputs=(raw_timestamps,),
            inputs=(mkv,),
            weight=0.5,
        )
        normalized = Step(
            "timestamps.normalize",
            "Align video timestamps to the first frame",
            call=lambda _log: vfr.normalize(raw_timestamps, timestamps),
            inputs=(raw_timestamps,),
            outputs=(timestamps,),
            key="zero-origin-v1",
            weight=0.01,
        )
        audio[0:0] = [*copied, stamps, normalized]
    at = next((n for n, s in enumerate(steps) if s.id.startswith("video")), len(steps))
    steps[at:at] = audio

    if container == "mp4":
        subtitles, plan = mp4_subtitle_steps(plan, home, app)  # by the job's subtitle positions
        steps += subtitles
        truehd, plan = mp4_audio_steps(plan, home, app)
        steps += truehd
    if container == "mp4" and (chapters := mp4_chapters_step(plan, home)) is not None:
        steps.append(chapters)
        plan = replace(plan, chapters_path=chapters.outputs[0])
    unfinished = output.with_name(output.name + ".partial")
    mux_inputs = [
        p for p in (plan.source.path, plan.encode_path, plan.chapters_path, *encoded.values()) if p is not None
    ]
    mux_inputs += [s.source.external_path for s in plan.subs if s.source.external_path is not None]
    mux_inputs += list(dict.fromkeys(a.source.external_path for a in plan.audio if a.source.external_path is not None))
    muxer, extra = MUXERS[container], split_args(spec.mux.extra)
    title = naming.title(spec, plan)

    # The job's encode is timed by the script's frame rate, once the info step has read it (before a run, the
    # source's); a reused encode by the source's. A VFR source's timestamps time it instead, while they fit the
    # script (one per frame: an IVTC or a trim drops them for the script's rate).
    def timing() -> tuple[Fraction | None, Path | None]:
        found = info.read(home / info.SCRIPT_INFO)
        if found is None:
            return None, timestamps
        return found.fps, timestamps if timestamps is not None and vfr.fits(timestamps, found.frames) else None

    # A VP8 / VP9 / AV1 encode's stream has no pixel aspect, and VP8 / VP9's little colour: the mux tags the track
    # with them. An AV1 stream's colour and HDR10 are tagged too, which mkvmerge doesn't copy from it.
    # An AV1 encode's Dolby Vision (profile 5's colour is forced: color.SVT_DV5_ARGS) is named to MP4Box, which
    # doesn't find it in the stream, and an HEVC encode's 8.1 too (MP4Box would call it 8.6); a baked FEL's HDR10
    # is the RPU's (hdr.fel_color, as the encode's), read when the mux's turn comes.
    sar, dvp, carried = None, None, None
    ivf = spec.encodes_video and spec.encoder.encoder.ivf and video is not None
    if ivf and video is not None:
        sar = spec.video.output_sar(video.width, video.height, video.sar)
        carried = hdr.dv_profile(video) if hdr.keeps_dv(video, spec.encoder) else None
        dvp = {"8.1": "10.1", "5": "10.0"}.get(carried or "") if spec.encoder.encoder.svt else None
    elif (
        spec.encodes_video and video is not None and not spec.encoder.encoder.ivf and hdr.keeps_dv(video, spec.encoder)
    ):
        # MP4Box finds an HEVC encode's profile 8 RPU but signals it as 8.6 (UHD Blu-ray) unless told; mkvmerge
        # writes the 8.1 the RPU is made as. A profile 5 one it signals as it is.
        dvp = "8.1" if hdr.dv_profile(video) == "8.1" else None
    baked_rpu = work / hdr.DV_SOURCE_RPU if baked_el(spec, video) is not None else None

    def tags(final: bool) -> ContainerColor | None:
        if not ivf or video is None:
            return None
        color = video.color
        if final and color is not None and baked_rpu is not None and baked_rpu.is_file():
            color = hdr.fel_color(color, hdr.rpu_summary(app.tools.dovi_tool, baked_rpu))
        return effective_container_color(color, spec.encoder, carried)

    def mux_step(fps: Fraction | None, stamps: Path | None, final: bool = False) -> Step:
        try:
            argv = tuple(
                muxer.command(
                    plan,
                    encoded,
                    unfinished,
                    app,
                    extra,
                    fps,
                    stamps,
                    sar=sar,
                    color=tags(final),
                    pgs_zlib=spec.mux.pgs_zlib,
                    title=title,
                    dvp=dvp,
                )
            )
        except MuxError:
            if fps is not None or not spec.encodes_video:
                raise
            argv = ()  # a raw encode, a source MediaInfo gives no frame rate (some TS): the script's, when it comes
        return Step(
            "mux",
            "Mux",
            argvs=(argv,) if argv else (),
            outputs=(output,),
            writes=(unfinished,),
            inputs=(*mux_inputs, *((stamps,) if stamps else ())),
            finalize=lambda: publish(unfinished, output) if publish else unfinished.replace(output),
            weight=3,
            refresh=(lambda: mux_step(*timing(), final=True)) if spec.encodes_video else None,
        )

    steps.append(mux_step(None, timestamps))
    if spec.encodes_video:
        script_files = script_reads(spec, video, plan.burn)
        for i, step in enumerate(steps):
            if step.id in {"video", "video.pass1", "video.pass2", "script.info", "hdr10plus.check", "dovi.check"}:
                steps[i] = replace(step, reads=script_files)
    edited, stale = edits.apply(steps, spec.command_edits, rule_set)
    return JobSteps(steps, output, encoded, edited, stale)
