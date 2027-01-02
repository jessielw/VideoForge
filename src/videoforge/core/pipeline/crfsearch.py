"""A CRF search (ab-av1's crf-search, on the test encode's blocks): the sample (pipeline/sample.py) encoded at
several CRFs, each scored against the frames the encoder got (core/video/metrics.py), for the highest CRF whose
score still reaches a target, and the other scores their minimums (Target.also).

    <job>/sample/search/sample.vpy   the job's script on the blocks, shared by the tries
    <job>/sample/search/crf-<n>/     a try: its encode, MKV and scores (sample.py's names)
    <job>/sample/search/check.vpy, check-<n>/   the same of blocks the tries didn't see
    <job>/sample/search/search.json  the target, the tries so far and the CRF found (SearchResult)

The first try is the job's CRF. Until one try passes and a higher one fails, the next goes JUMP further (up after
a pass, down after a failure) within the encoder's range; between a pass and the failure above it, the CRF where a
straight line through their scores meets the target, kept off both. It ends when they are one step apart (STEP), at
either end of the range, or after MAX_TRIES; the answer is the highest pass. A small sample may have missed the hard
scenes, so that CRF is encoded once more on blocks the tries didn't see; when it falls short there, a lower one is
checked, by as much as the scores ask for, CHECKS times at most. Every try's steps have records of their own,
so the same search again, or one for another target, reuses the CRFs it already encoded.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
from enum import StrEnum
from fractions import Fraction
import json
import math
from pathlib import Path
import time
from typing import Any

from videoforge.core.config import AppConfig
from videoforge.core.execute.mux import frame_rate
from videoforge.core.job import JobSpec, StepRecord
from videoforge.core.models import Plan
from videoforge.core.pipeline import sample
from videoforge.core.pipeline.steps import Step
from videoforge.core.video import info, metrics
from videoforge.core.video.encoders import SVTAV1_CRF, output_name
from videoforge.core.video.settings import Encoder, RateControl

SEARCH_DIR = "search"  # in the test encode's folder
RESULT = "search.json"
CHECK_SCRIPT = "check.vpy"
MAX_TRIES = 8
CHECKS = 3  # of the CRF found, and lower ones, on blocks the tries didn't see
# Each encoder's CRF range: x264 / x265's, libvpx's (VP8 from 4), SvtAv1EncApp's
CRF_RANGE: dict[Encoder, tuple[int, int]] = {
    Encoder.X264: (0, 51),
    Encoder.X265: (0, 51),
    Encoder.VP8: (4, 63),
    Encoder.VP9: (0, 63),
    Encoder.SVTAV1: SVTAV1_CRF,
    Encoder.SVTAV1HDR: SVTAV1_CRF,
}
_REPLACE_WAITS = (0.02, 0.05, 0.1, 0.2, 0.5, None)  # seconds, then give up
JUMP: dict[Encoder, int] = {Encoder.X264: 4, Encoder.X265: 4}  # the others' (a longer range): 6
STEP: dict[Encoder, float] = {Encoder.VP8: 1, Encoder.VP9: 1}  # the others': 0.5 (libvpx takes whole ones)


class Metric(StrEnum):
    SSIMULACRA2 = "ssimulacra2"  # the frames' mean
    SSIMULACRA2_P5 = "ssimulacra2_p5"  # the worst 5%
    XPSNR = "xpsnr"  # luma, dB
    CVVDP = "cvvdp"  # JOD, the blocks' mean; needs a GPU (metrics.find_gpu)
    CVVDP_WORST = "cvvdp_worst"  # the worst block's

    @property
    def label(self) -> str:
        return {
            "ssimulacra2": "SSIMULACRA2",
            "ssimulacra2_p5": "SSIMULACRA2 (worst 5%)",
            "xpsnr": "XPSNR",
            "cvvdp": "CVVDP",
            "cvvdp_worst": "CVVDP (worst block)",
        }[self.value]

    @property
    def needs_gpu(self) -> bool:
        return self in (Metric.CVVDP, Metric.CVVDP_WORST)


@dataclass(frozen=True, slots=True)
class Target:
    metric: Metric
    value: float
    also: tuple[tuple[Metric, float], ...] = ()  # other scores' minimums
    blocks: int = sample.QUICK_BLOCKS  # a Quick sample's
    verify: bool = True  # check the CRF found on blocks the tries didn't see
    screen: metrics.Screen = metrics.Screen.MONITOR  # what CVVDP looks at it on

    @property
    def minimums(self) -> tuple[tuple[Metric, float], ...]:
        return ((self.metric, self.value), *self.also)

    @property
    def needs_gpu(self) -> bool:
        return any(metric.needs_gpu for metric, _ in self.minimums)

    @property
    def thin(self) -> bool:
        """SSIMULACRA2 is only a minimum next to CVVDP: every 3rd frame will do, without XPSNR."""
        return self.metric.needs_gpu and all(metric is not Metric.XPSNR for metric, _ in self.also)

    def __str__(self) -> str:
        said = ", ".join(f"{m.label} {v:g}" + (" dB" if m is Metric.XPSNR else "") for m, v in self.minimums)
        return f"{said} (on a TV)" if self.needs_gpu and self.screen is metrics.Screen.TV else said


@dataclass(frozen=True, slots=True)
class Try:
    crf: float
    bytes: int  # the encoded stream's
    seconds: float  # the encode took
    kbps: float | None
    estimate_mb: float | None  # the whole video's at kbps (sample.SampleResult.estimate_mb)
    ssimulacra2: float
    ssimulacra2_p5: float
    xpsnr: float | None
    cvvdp: float | None = None
    cvvdp_worst: float | None = None
    cvvdp_error: str = ""  # why there's no CVVDP, when it was tried
    scenes: tuple[metrics.Scene, ...] = field(default=(), compare=False)  # kept in the scores' file only (saved())

    def score(self, metric: Metric) -> float | None:
        value = getattr(self, metric.value)
        return float(value) if value is not None else None


def saved(items: list[tuple[str, Any]]) -> dict[str, Any]:
    """asdict's dict_factory for a result with tries: without their scenes, hundreds of numbers each."""
    return {k: v for k, v in items if k != "scenes"}


def passes(t: Try, target: Target) -> bool:
    return not short(t, target)


def short(t: Try, target: Target) -> list[tuple[Metric, float]]:
    """The minimums it doesn't reach."""
    return [(m, v) for m, v in target.minimums if (score := t.score(m)) is None or score < v]


def over_source(t: Try | None, plan: Plan) -> str:
    """What to say of a result that makes a larger video than the source's own; "" for a smaller one, or when either
    size isn't known."""
    v = plan.source.video
    if t is None or t.estimate_mb is None or v is None or not v.size_bytes or t.estimate_mb * 1e6 <= v.size_bytes:
        return ""
    return (
        f"about {t.estimate_mb / 1000:.1f} GB for the whole video, larger than the source's {v.size_bytes / 1e9:.1f} GB"
    )


def step_of(encoder: Encoder) -> float:
    return STEP.get(encoder, 0.5)


def _down(crf: float, step: float) -> float:
    """crf on the step at or below it."""
    return math.floor(crf / step + 1e-9) * step


def crf_range(encoder: Encoder) -> tuple[int, int]:
    return CRF_RANGE[encoder]


def next_crf(tries: Sequence[Try], target: Target, start: float, encoder: Encoder) -> float | None:
    """The CRF to try next, or None once the search is over (see the module's doc)."""
    (lo, hi), step = crf_range(encoder), step_of(encoder)
    if len(tries) >= MAX_TRIES:
        return None
    if not tries:
        return min(hi, max(lo, _down(start + step / 2, step)))
    best = max((t for t in tries if passes(t, target)), key=lambda t: t.crf, default=None)
    above = [t for t in tries if not passes(t, target) and (best is None or t.crf > best.crf)]
    fail = min(above, key=lambda t: t.crf, default=None)
    jump = JUMP.get(encoder, 6)
    if best is None:  # nothing passes yet: lower
        lowest = min(t.crf for t in tries)
        return max(lo, lowest - jump) if lowest > lo else None
    if fail is None:  # nothing above the best fails yet: higher
        return min(hi, best.crf + jump) if best.crf < hi else None
    if fail.crf - best.crf <= step:
        return None
    at = fail.crf
    for metric, value in short(fail, target):  # the one that falls short first decides
        good, bad = best.score(metric) or 0.0, fail.score(metric)  # a pass has a score
        if bad is None:  # a failure without a score can't be interpolated: halve
            at = (best.crf + fail.crf) / 2
            break
        at = min(at, best.crf + (good - value) / (good - bad) * (fail.crf - best.crf))
    return min(fail.crf - step, max(best.crf + step, _down(at, step)))


def answer(tries: Sequence[Try], target: Target) -> float | None:
    """The highest CRF that passed; None when none did."""
    return max((t.crf for t in tries if passes(t, target)), default=None)


def lower_crf(failed: Try, tries: Sequence[Try], target: Target, encoder: Encoder) -> float | None:
    """The CRF to check after one that fell short on the unseen blocks: lower by what its worst shortfall is worth,
    at the slope of the tries' scores (one step at least, JUMP at most). None at the range's end."""
    (lo, _), step = crf_range(encoder), step_of(encoder)
    if failed.crf <= lo:
        return None
    ordered = sorted(tries, key=lambda t: t.crf)
    drop = step
    for metric, value in short(failed, target):
        score, first, last = failed.score(metric), ordered[0].score(metric), ordered[-1].score(metric)
        if score is None or first is None or last is None or first <= last:
            continue
        slope = (first - last) / (ordered[-1].crf - ordered[0].crf)
        drop = max(drop, math.ceil((value - score) / slope / step - 1e-9) * step)
    return max(lo, failed.crf - min(drop, JUMP.get(encoder, 6)))


def search_dir(spec: JobSpec) -> Path:
    return sample.sample_dir(spec) / SEARCH_DIR


@dataclass(frozen=True, slots=True)
class Area:
    """Where a search's tries go, and what their steps are called."""

    home: Path
    prefix: str


def try_place(spec: JobSpec, crf: float, check: bool = False, area: Area | None = None) -> sample.Place:
    """A try's place: in the search's own folder, or area. The scripts are the search's for every area."""
    area = area or Area(search_dir(spec), "search")
    scripts, kind = search_dir(spec), "check" if check else "crf"
    script, script_id = (CHECK_SCRIPT, "search.check.script") if check else (sample.SCRIPT, "search.script")
    return sample.Place(area.home / f"{kind}-{crf:g}", scripts / script, script_id, f"{area.prefix}.{kind}{crf:g}")


def try_spec(spec: JobSpec, crf: float) -> JobSpec:
    return replace(spec, encoder=replace(spec.encoder, crf=float(crf)))


def search_key(spec: JobSpec, plan: Plan, app: AppConfig | None = None) -> str:
    """What a search depends on besides its target and percent: sample_key with the CRF left out (applying the
    CRF it found keeps it current)."""
    return sample.sample_key(try_spec(spec, 0), plan, app)


def check(spec: JobSpec) -> None:
    """ValueError when the job can't be searched: it reuses an encode, or doesn't encode at a CRF."""
    if not spec.encodes_video:
        raise ValueError("The job uses an existing encode, so there's no CRF to search")
    if spec.encoder.rate_control is not RateControl.CRF:
        raise ValueError("A CRF search needs the rate control set to CRF")


def try_steps(
    spec: JobSpec,
    plan: Plan,
    app: AppConfig,
    container: str,
    percent: int,
    crf: float,
    cvvdp: metrics.Gpu = metrics.NO_GPU,
    *,
    thin: bool = False,
    check: bool = False,
) -> list[Step]:
    """A try's script (shared), encode, MKV and scores, or with check the same of the blocks the tries don't see;
    the script info step (sample.prepare_steps) has run."""
    where = try_place(spec, crf, check)
    return sample.sample_steps(
        try_spec(spec, crf), plan, app, container, percent, True, where, cvvdp, thin=thin, check=check
    )


@dataclass(slots=True)
class SearchResult:
    percent: int
    metric: Metric
    target: float
    start: float  # the job's CRF when it began
    encoder: str  # Encoder.label
    frames: int  # the sample's
    total_frames: int  # the script's
    key: str  # search_key() when it began
    started: str  # ISO time
    tries: list[Try] = field(default_factory=list)
    done: bool = False  # False while it runs (or after a failure: the tries so far)
    crf: float | None = None  # answer(), once done; lower when the check asked for it
    exact: bool = False  # the CRF above it was tried and failed (not the range's end or MAX_TRIES)
    also: dict[str, float] = field(default_factory=dict)  # Target.also, by Metric
    step: float = 1  # between the CRFs it tries
    checks: list[Try] = field(default_factory=list)  # on blocks the tries didn't see, in order
    checked: bool | None = None  # crf reaches the target there too; None: not checked (too short a video)
    check_frames: int = 0  # a check's
    screen: str = metrics.Screen.MONITOR.value  # Target.screen

    @property
    def goal(self) -> Target:
        also = tuple((Metric(m), v) for m, v in self.also.items())
        return Target(self.metric, self.target, also, screen=metrics.Screen(self.screen))

    def to_json(self) -> dict:
        return asdict(self, dict_factory=saved)


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.partial")
    partial.write_text(json.dumps(data, indent=2), encoding="utf-8")
    for wait in _REPLACE_WAITS:  # Windows refuses while a job view reads the last one
        try:
            partial.replace(path)
            return
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def read_try(
    spec: JobSpec,
    crf: float,
    sel_frames: int,
    total: int,
    fps: Fraction | None,
    records: dict[str, StepRecord],
    where: sample.Place,
) -> Try:
    """A try's size and scores, from its steps' files."""
    scores = metrics.read(where.home / sample.QUALITY)
    if scores is None:
        raise ValueError(f"CRF {crf:g}: its quality scores weren't written")
    out = where.home / output_name(try_spec(spec, crf).encoder)
    size = out.stat().st_size
    record = records.get(f"{where.prefix}.video")
    kbps = float(size * 8 / 1000 / (sel_frames / fps)) if fps and sel_frames else None
    return Try(
        crf=crf,
        bytes=size,
        seconds=record.seconds if record else 0.0,
        kbps=kbps,
        estimate_mb=float(kbps * (total / fps) / 8 / 1000) if kbps is not None and fps else None,
        ssimulacra2=scores.ssimulacra2,
        ssimulacra2_p5=scores.ssimulacra2_p5,
        xpsnr=scores.xpsnr,
        cvvdp=scores.cvvdp,
        cvvdp_worst=scores.cvvdp_worst,
        cvvdp_error=scores.cvvdp_error,
        scenes=scores.scenes,
    )


class Trials:
    """The encodes of a job's sample for a target, one per CRF and settings: run(steps, number) runs one's steps, whose
    records go to records. cvvdp: the GPU for CVVDP, which is measured when the target asks for it. The script info
    step (sample.prepare_steps) has run."""

    def __init__(
        self,
        spec: JobSpec,
        plan: Plan,
        app: AppConfig,
        container: str,
        percent: int,
        target: Target,
        records: dict[str, StepRecord],
        run: Callable[[list[Step], int], None],
        log: Callable[[str], None],
        cvvdp: metrics.Gpu = metrics.NO_GPU,
    ) -> None:
        found = info.read(spec.job_dir / info.SCRIPT_INFO)
        if found is None:
            raise ValueError("The script's frame count isn't known yet, because its info step hasn't run")
        self.spec, self.plan, self.app, self.container, self.percent = spec, plan, app, container, percent
        self.target, self.records, self.run, self.log = target, records, run, log
        self.gpu = cvvdp if target.needs_gpu else metrics.NO_GPU
        v = plan.source.video
        source_fps = frame_rate(v.default_duration_ns) if v is not None and v.default_duration_ns else None
        self.fps, self.total = found.fps or source_fps, found.frames
        sel = sample.selection(found, percent, source_fps, target.blocks)
        unseen = sample.check_selection(sel, percent) if target.verify else None
        self.frames = sel.frames(found.frames)
        self.check_frames = unseen.frames(found.frames) if unseen is not None else 0  # 0: there are none
        self.made = 0  # encodes asked for, reused ones too
        self.on_try: Callable[[JobSpec, Try, bool], None] | None = None  # told of each, checks (True) too

    def attempt(self, spec: JobSpec, crf: float, *, check: bool = False, area: Area | None = None) -> Try:
        """spec's settings at a CRF, on the sample or with check on the blocks it leaves out. ValueError when a
        score the target needs can't be measured."""
        where = try_place(spec, crf, check, area)
        where.home.mkdir(parents=True, exist_ok=True)  # the shared script step made only the first
        number, self.made = self.made, self.made + 1
        steps = sample.sample_steps(
            try_spec(spec, crf),
            self.plan,
            self.app,
            self.container,
            self.percent,
            True,
            where,
            self.gpu,
            thin=self.target.thin,
            check=check,
            blocks=self.target.blocks,
            screen=self.target.screen,
        )
        self.run(steps, number)
        frames = self.check_frames if check else self.frames
        t = read_try(spec, crf, frames, self.total, self.fps, self.records, where)
        for metric, _ in self.target.minimums:
            if t.score(metric) is None and metric.needs_gpu:
                raise ValueError(f"CVVDP can't be measured: {t.cvvdp_error or 'it needs a GPU'}")
            if t.score(metric) is None:
                raise ValueError(
                    f"{metric.label} can't be measured on this script, because it needs YUV video with an even size"
                )
        rate = f"{t.kbps:.0f} kb/s" if t.kbps is not None else "no bitrate"
        scores = ", ".join(f"{m.label} {t.score(m):.2f}" for m, _ in self.target.minimums)
        verdict = "reaches" if passes(t, self.target) else "is below"
        place = " on other scenes" if check else ""
        self.log(f"CRF {crf:g}{place}, {rate}, {scores} {verdict} {self.target}")
        if self.on_try is not None:
            self.on_try(spec, t, check)
        return t


def run_search(trials: Trials, spec: JobSpec, area: Area | None = None) -> SearchResult:
    """The search for spec's settings, from its CRF. Its search.json is written after every try, and once done."""
    target, encoder = trials.target, spec.encoder.encoder
    result = SearchResult(
        percent=trials.percent,
        metric=target.metric,
        target=target.value,
        start=spec.encoder.crf,
        encoder=encoder.label,
        frames=trials.frames,
        total_frames=trials.total,
        key=search_key(spec, trials.plan, trials.app),
        screen=target.screen.value,
        started=datetime.now().isoformat(timespec="seconds"),
        also={m.value: v for m, v in target.also},
        step=step_of(encoder),
    )
    path = (area.home if area is not None else search_dir(spec)) / RESULT
    write_json(path, result.to_json())
    while (crf := next_crf(result.tries, target, spec.encoder.crf, encoder)) is not None:
        result.tries.append(trials.attempt(spec, crf, area=area))
        write_json(path, result.to_json())
    crf = answer(result.tries, target)
    result.crf = crf
    result.exact = crf is not None and any(t.crf == crf + result.step and not passes(t, target) for t in result.tries)
    result.check_frames = trials.check_frames
    while trials.check_frames and crf is not None and len(result.checks) < CHECKS:
        t = trials.attempt(spec, crf, check=True, area=area)
        result.checks.append(t)
        result.crf, result.checked = crf, passes(t, target)
        write_json(path, result.to_json())
        if result.checked:
            break
        crf = lower_crf(t, result.tries, target, encoder)
    result.done = True
    write_json(path, result.to_json())
    return result


def search(
    spec: JobSpec,
    plan: Plan,
    app: AppConfig,
    container: str,
    percent: int,
    target: Target,
    records: dict[str, StepRecord],
    run: Callable[[list[Step], int], None],
    log: Callable[[str], None],
    cvvdp: metrics.Gpu = metrics.NO_GPU,
) -> SearchResult:
    """The search of a job's CRF (Trials' arguments)."""
    check(spec)
    trials = Trials(spec, plan, app, container, percent, target, records, run, log, cvvdp)
    return run_search(trials, spec)


def read_tries(data: list[dict]) -> list[Try]:
    known = {f.name for f in fields(Try)}
    return [Try(**{k: v for k, v in t.items() if k in known}) for t in data]


def read_result(spec: JobSpec) -> SearchResult | None:
    """The job's last search (or the one running), None without one or one that can't be read."""
    try:
        data = json.loads((search_dir(spec) / RESULT).read_text(encoding="utf-8"))
        tries, checks = (read_tries(data.get(name, [])) for name in ("tries", "checks"))
        names = {f.name for f in fields(SearchResult)} - {"tries", "checks", "metric"}
        rest = {k: data[k] for k in names if k in data}
        return SearchResult(metric=Metric(data["metric"]), tries=tries, checks=checks, **rest)
    except (OSError, ValueError, KeyError, TypeError):
        return None
