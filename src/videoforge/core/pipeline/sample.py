"""A test encode (StaxRip's compressibility check): the job's script and encoder settings on short blocks spread
over the video, for the bitrate they give, the size and time the whole encode would take, and frames to compare
with what went into the encoder.

    <job>/sample/sample.vpy   the job's script, then SelectEvery: `length` frames of every `cycle`
    <job>/sample/video.<ext>  the encode: one pass (a 2-pass job's at the bitrate its first pass gets)
    <job>/sample/sample.mkv   the encode in an MKV (mkvmerge), which the preview opens (FFMS2) and a player plays
    <job>/sample/sample.quality.json  its SSIMULACRA2, XPSNR and (with a GPU) CVVDP against sample.vpy
                              (Settings' quality score, off by default; core/video/metrics.py)
    <job>/sample/sample.json  what it gave (SampleResult)

The blocks are StaxRip's: 2 s each, one in every 100 / percent (5%: 2 s of every 40 s). SelectEvery keeps each
frame's duration, so the sample is timed as the job's encode. HDR10+ and Dolby Vision metadata and the chapters'
keyframes are left out (their frames are the whole video's); the source colour and HDR10 go in as the job's encode
writes them. A search's Quick sample (QUICK) is QUICK_BLOCKS blocks however long the video is, and its check
(check_selection) takes blocks it didn't. The script info step (the whole script's frames and rate) runs first: the blocks are laid out by it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import sys

from videoforge.core.config import AppConfig
from videoforge.core.execute.mux import frame_rate
from videoforge.core.execute.process import LogFn
from videoforge.core.job import JobSpec, StepRecord
from videoforge.core.models import Plan
from videoforge.core.pipeline.build import info_step, job_script, script_reads
from videoforge.core.pipeline.steps import Step
from videoforge.core.plan_io import to_json
from videoforge.core.video import burn as burn_in, info, metrics, target
from videoforge.core.video.encoders import TOOLS, effective_encoder, encoder_command, output_name, vspipe_command
from videoforge.core.video.info import ScriptInfo
from videoforge.core.video.script import ffms2_index
from videoforge.core.video.settings import EncoderSettings, RateControl

SAMPLE_DIR = "sample"  # in the job's folder
SCRIPT = "sample.vpy"
MKV = "sample.mkv"
RESULT = "sample.json"
QUALITY = "sample.quality.json"
_METRICS = "ssimulacra2 mean, p5; xpsnr y; scenes, grain"  # what the quality step measures: a change measures again
_CVVDP = "; cvvdp blocks mean, worst"  # ... with a GPU for it
_TV = "; tv"  # ... on the TV, not the monitor
_THIN = "ssimulacra2 mean, p5 of every 3rd; scenes, grain"  # instead of _METRICS, with thin
THIN = 3
PERCENTS = (1, 2, 5, 10)  # of the video's length
DEFAULT_PERCENT = 5  # StaxRip's CompCheckPercentage
QUICK = 0  # instead of a percent: a few blocks, as many for any length
# On a film's 2% sample (61 blocks), 18 of them found CVVDP's CRF within 0.4 and SSIMULACRA2's within 0.7; 12
# were up to 0.9 and 1.3 off, 6 up to 1.2 and 2.3
QUICK_BLOCKS = 18
MIN_BLOCKS, MAX_BLOCKS = 6, 60  # what a search may ask for instead
BLOCK_SECONDS = 2  # StaxRip's CompCheckTestblockSeconds
_RAW = (".264", ".hevc")  # mkvmerge needs their frame rate


def sample_dir(spec: JobSpec) -> Path:
    return spec.job_dir / SAMPLE_DIR


@dataclass(frozen=True, slots=True)
class Selection:
    """`length` frames of every `cycle`, from each of the starts in it."""

    cycle: int
    length: int
    starts: tuple[int, ...] = (0,)

    def frames(self, total: int) -> int:
        """The frames it takes from a clip of total frames."""
        rest = total % self.cycle
        return (total // self.cycle) * self.length * len(self.starts) + sum(
            min(max(rest - start, 0), self.length) for start in self.starts
        )


def selection(
    found: ScriptInfo, percent: int, fallback_fps: Fraction | None = None, blocks: int = QUICK_BLOCKS
) -> Selection:
    """The blocks for percent of the script, or for QUICK that many blocks: BLOCK_SECONDS each, at its frame rate (a
    variable one: fallback_fps, the source's; else 24). Quick's start a little into their cycle, so the first isn't
    the opening logo; a video too short for that many is taken whole."""
    fps = found.fps or fallback_fps or Fraction(24)
    length = max(1, round(fps * BLOCK_SECONDS))
    if percent != QUICK:
        return Selection(max(length, round(length * 100 / percent)), length)
    cycle = max(length, math.ceil(found.frames / blocks))
    return Selection(cycle, length, (cycle // 6 if cycle >= 3 * length else 0,))


def check_selection(sel: Selection, percent: int) -> Selection | None:
    """Blocks the sample left out: as many as its own, or half as many again for a Quick one. None when the video
    is too short to have them."""
    cycle, length = sel.cycle, sel.length
    if cycle < 3 * length:
        return None
    if percent != QUICK or cycle < 6 * length:
        return Selection(cycle, length, (cycle // 2,))
    return Selection(2 * cycle, length, (cycle // 2, cycle + cycle // 2, 2 * cycle - cycle // 6 - length))


def script_text(job_script: str, sel: Selection) -> str:
    """The job's script with the selection before its output."""
    head, out = job_script.rstrip("\n").rsplit("\n", 1)
    offsets = f"list(range({sel.length}))"
    if sel.starts != (0,):
        offsets = "[" + ", ".join(f"*range({s}, {s + sel.length})" for s in sel.starts) + "]"
    return (
        "\n".join(
            [
                head,
                f"# VideoForge test encode: {sel.length * len(sel.starts)} frames of every {sel.cycle}",
                f"clip = core.std.SelectEvery(clip, cycle={sel.cycle}, offsets={offsets}, modify_duration=False)",
                out,
            ]
        )
        + "\n"
    )


def sample_key(spec: JobSpec, plan: Plan, app: AppConfig | None = None) -> str:
    """What a sample depends on besides its percent: the job's script and encoder settings. A result made with
    another key is out of date."""
    enc = effective_encoder(spec.encoder, app) if app is not None else spec.encoder
    doc = json.dumps([job_script(spec, plan.source.video, plan.burn), to_json(enc)], default=str)
    return hashlib.sha1(doc.encode("utf-8"), usedforsecurity=False).hexdigest()


def one_pass(enc: EncoderSettings, plan: Plan, container: str, found: ScriptInfo) -> EncoderSettings:
    """The job's settings as one pass: 2-pass at its bitrate, a target size's as its first pass works it out."""
    if enc.rate_control is not RateControl.TWO_PASS:
        return enc
    kbps = enc.bitrate_kbps
    if target.applies(enc) and enc.target_mb is not None:
        found_budget = target.budget(enc.target_mb, plan, container, found)
        if found_budget is not None:
            kbps = found_budget.kbps
    return replace(enc, rate_control=RateControl.ABR, bitrate_kbps=kbps)


def amount(percent: int) -> str:
    """How much of the video, for a label: "2%", "Quick"."""
    return "Quick" if percent == QUICK else f"{percent}%"


def describe(enc: EncoderSettings) -> str:
    """The rate the sample ran at, for its result: "x265 CRF 18", "x264 8000 kb/s"."""
    rate = f"CRF {enc.crf:g}" if enc.rate_control is RateControl.CRF else f"{enc.bitrate_kbps} kb/s"
    return f"{enc.encoder.label} {rate}"


def prepare_steps(spec: JobSpec, plan: Plan, app: AppConfig) -> list[Step]:
    """What the sample needs first, after the job's index steps (index_steps): the script's info, which lays
    out the blocks."""
    step = info_step(spec, app, job_script(spec, plan.source.video, plan.burn))
    return [replace(step, reads=script_reads(spec, plan.source.video, plan.burn))]


@dataclass(frozen=True, slots=True)
class Place:
    """Where a sample's files go and what its steps are called: the test encode's (place()), or a CRF search
    try's (pipeline/crfsearch.py: the tries share one script)."""

    home: Path  # the encode, its MKV and its scores
    script: Path
    script_id: str  # the script step's id
    prefix: str  # the others': <prefix>.video, <prefix>.mux, <prefix>.quality


def place(spec: JobSpec) -> Place:
    home = sample_dir(spec)
    return Place(home, home / SCRIPT, "sample.script", "sample")


def sample_steps(
    spec: JobSpec,
    plan: Plan,
    app: AppConfig,
    container: str,
    percent: int,
    quality: bool = False,
    where: Place | None = None,
    cvvdp: metrics.Gpu = metrics.NO_GPU,
    *,
    thin: bool = False,
    check: bool = False,
    blocks: int = QUICK_BLOCKS,
    screen: metrics.Screen = metrics.Screen.MONITOR,
) -> list[Step]:
    """The sample's script, encode and MKV, then with quality its scores against the script (with cvvdp, CVVDP
    too, on that GPU and for that screen; with thin, SSIMULACRA2 on every THINth frame and no XPSNR); the script info step
    (prepare_steps) has run. where: the test encode's place by default. check: the blocks the sample leaves out
    instead (check_selection; ValueError when there are none). blocks: how many QUICK takes. Scores whose CVVDP failed are deleted, so they're measured again."""
    found = info.read(spec.job_dir / info.SCRIPT_INFO)
    if found is None:
        raise ValueError("The script's frame count isn't known yet, because its info step hasn't run")
    where = where or place(spec)
    v, home = plan.source.video, where.home
    source_fps = frame_rate(v.default_duration_ns) if v is not None and v.default_duration_ns else None
    sel = selection(found, percent, source_fps, blocks)
    if check:
        unseen = check_selection(sel, percent)
        if unseen is None:
            raise ValueError("The video is too short to have blocks the sample left out")
        sel = unseen
    text = script_text(job_script(spec, v, plan.burn), sel)
    script, mkv = where.script, home / MKV
    enc = one_pass(effective_encoder(spec.encoder, app), plan, container, found)
    out = home / output_name(enc)

    def write_script(_log: LogFn) -> None:
        for folder in (home, script.parent):
            folder.mkdir(parents=True, exist_ok=True)
        script.write_text(text, encoding="utf-8")

    argv = encoder_command(
        getattr(app.tools, TOOLS[enc.encoder]),
        enc,
        output=out,
        frames=sel.frames(found.frames) if enc.encoder.svt else None,
        sar=spec.video.output_sar(v.width, v.height, v.sar) if v is not None else None,
        color=v.color if v is not None else None,
    )
    inputs = (script, spec.inputs.source)
    if plan.burn is not None:
        inputs += burn_in.dependencies(plan.burn, spec.work_dir)
    fps = found.fps or source_fps
    mux = [app.tools.mkvmerge, "--output", str(mkv)]
    if out.suffix in _RAW and fps:
        mux += ["--default-duration", f"0:{fps}p"]
    steps = [
        Step(
            where.script_id,
            "Write the test encode's script",
            call=write_script,
            outputs=(script,),
            key=text,
            weight=0.01,
        ),
        Step(
            f"{where.prefix}.video",
            f"Test encode ({enc.encoder.label}, {amount(percent)})",
            argvs=(tuple(vspipe_command(app.tools.vspipe, script)), tuple(argv)),
            outputs=(out,),
            inputs=inputs,
            reads=script_reads(spec, v, plan.burn),
            key=text,
            weight=60,
        ),
        Step(
            f"{where.prefix}.mux",
            "Test encode into an MKV (mkvmerge)",
            argvs=((*mux, str(out)),),
            outputs=(mkv,),
            inputs=(out,),
            weight=1,
            # The last MKV's FFMS2 index (the preview's, the quality step's): Source() won't open a new one by it
            finalize=lambda: ffms2_index(mkv, home).unlink(missing_ok=True),
        ),
    ]
    if quality:
        scores = home / QUALITY
        if cvvdp and (old := metrics.read(scores)) is not None and old.cvvdp_error:
            scores.unlink(missing_ok=True)
        measure = (
            sys.executable,
            "-m",
            "videoforge.core.video.metrics",
            *("--scenes", str(sel.length)),
            *(("--cvvdp", str(sel.length)) if cvvdp else ()),
            *(("--on", str(cvvdp.id)) if cvvdp.id else ()),
            *(("--screen", screen.value) if cvvdp and screen is not metrics.Screen.MONITOR else ()),
            *(("--every", str(THIN)) if thin else ()),
        )
        steps.append(
            Step(
                f"{where.prefix}.quality",
                f"Test encode quality (SSIMULACRA2{'' if thin else ', XPSNR'}{', CVVDP' if cvvdp else ''})",
                argvs=((*measure, str(script), str(mkv), str(scores)),),
                outputs=(scores,),
                inputs=(script, mkv),
                reads=script_reads(spec, v, plan.burn),
                key=(_THIN if thin else _METRICS)
                + (_CVVDP + (_TV if screen is metrics.Screen.TV else "") if cvvdp else ""),
                weight=20,
            )
        )
    return steps


@dataclass(frozen=True, slots=True)
class SampleResult:
    percent: int
    cycle: int
    length: int
    frames: int  # the sample's
    total_frames: int  # the script's
    fps: float | None  # the script's (None: variable)
    bytes: int  # the encoded stream's
    seconds: float  # the encode took
    encoder: str  # describe()
    key: str  # sample_key() when it was made
    finished: str  # ISO time
    # Its quality against the script (metrics.Scores), when Settings' quality score was on
    ssimulacra2: float | None = None
    ssimulacra2_p5: float | None = None
    xpsnr: float | None = None  # dB
    cvvdp: float | None = None  # JOD, the blocks' mean
    cvvdp_worst: float | None = None  # the worst block's
    cvvdp_error: str = ""  # why there's no CVVDP, when it was tried
    screen: str = metrics.Screen.MONITOR.value  # what CVVDP looked at it on

    @property
    def kbps(self) -> float | None:
        return self.bytes * 8 / 1000 / (self.frames / self.fps) if self.fps and self.frames else None

    @property
    def estimate_mb(self) -> float | None:
        """The whole video's encode, in decimal MB, at the sample's bitrate (no container overhead)."""
        rate = self.kbps
        return rate * (self.total_frames / self.fps) / 8 / 1000 if rate is not None and self.fps else None

    @property
    def estimate_seconds(self) -> float | None:
        """The whole video's encode time at the sample's pace (one pass)."""
        return self.seconds * self.total_frames / self.frames if self.frames and self.seconds else None

    @property
    def encode_fps(self) -> float | None:
        return self.frames / self.seconds if self.seconds else None


def finish(
    spec: JobSpec,
    plan: Plan,
    container: str,
    percent: int,
    records: dict[str, StepRecord],
    quality: bool = False,
    *,
    app: AppConfig | None = None,
    screen: metrics.Screen = metrics.Screen.MONITOR,
) -> SampleResult:
    """The sample's result from its steps' files and records (with quality, the quality step's scores), written
    to sample.json."""
    found = info.read(spec.job_dir / info.SCRIPT_INFO)
    if found is None:
        raise ValueError("The script's frame count isn't known yet, because its info step hasn't run")
    v = plan.source.video
    source_fps = frame_rate(v.default_duration_ns) if v is not None and v.default_duration_ns else None
    sel = selection(found, percent, source_fps)
    enc = one_pass(spec.encoder, plan, container, found)
    out = sample_dir(spec) / output_name(enc)
    record = records.get("sample.video")
    fps = found.fps or source_fps
    scores = metrics.read(sample_dir(spec) / QUALITY) if quality else None
    result = SampleResult(
        percent=percent,
        cycle=sel.cycle,
        length=sel.length,
        frames=sel.frames(found.frames),
        total_frames=found.frames,
        fps=float(fps) if fps else None,
        bytes=out.stat().st_size,
        seconds=record.seconds if record else 0.0,
        encoder=describe(enc),
        key=sample_key(spec, plan, app),
        finished=datetime.now().isoformat(timespec="seconds"),
        ssimulacra2=scores.ssimulacra2 if scores else None,
        ssimulacra2_p5=scores.ssimulacra2_p5 if scores else None,
        xpsnr=scores.xpsnr if scores else None,
        cvvdp=scores.cvvdp if scores else None,
        cvvdp_worst=scores.cvvdp_worst if scores else None,
        cvvdp_error=scores.cvvdp_error if scores else "",
        screen=screen.value,
    )
    (sample_dir(spec) / RESULT).write_text(json.dumps(asdict(result), indent=2), encoding="utf-8")
    return result


def read_result(spec: JobSpec) -> SampleResult | None:
    """The job's last sample, while its MKV is there; None without one (or one that can't be read). One from
    before the quality scores has none."""
    home = sample_dir(spec)
    if not (home / MKV).is_file():
        return None
    try:
        data = json.loads((home / RESULT).read_text(encoding="utf-8"))
        return SampleResult(**{f.name: data[f.name] for f in fields(SampleResult) if f.name in data})
    except (OSError, ValueError, KeyError, TypeError):
        return None
