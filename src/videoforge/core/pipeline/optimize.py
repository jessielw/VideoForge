"""The settings optimizer (x264, x265): which encoder settings give the smallest video at the quality a CRF search's
target asks for, found on the search's sample.

    <job>/sample/optimize/<settings>/crf-<n>/   a try: its encode, MKV and scores (sample.py's names)
    <job>/sample/optimize/<settings>/check-<n>/ the winner on scenes the tries didn't see
    <job>/sample/optimize/optimize.json         the settings tried and what was found (Result)

1. A CRF search of the job's settings (crfsearch.search, the search's own files). Its tries say how much bitrate a
   score is worth (Curve).
2. One setting at a time is changed from the best so far and encoded once. The bitrates compared are what each would
   need to *just reach the target* (every minimum of it), so a setting that saves bits by looking worse gains nothing. One that gains at
   least MIN_GAIN is kept, and the next builds on it. An ordered setting goes on the same way while it gains.
   The sample is a few scenes, so a gain can be chance: Curves.at_least says what nearly every other mix of the same
   scenes gives. It's shown, not asked for: on one of two films, asking for it here left out changes that saved 2% on
   unseen scenes.
   With Goal.grain, one that leaves much less grain than the job's settings do isn't kept either (grain_kept), and
   without grain to measure the PSY settings aren't tried.
   B-frames start from a try that allows many: the runs the encoder really uses give the limit to try (limit_of).
3. Up to Goal.combos more tries at what nearly gained: two settings that didn't on their own, changed together, and one
   that didn't before a later change was kept, once more on top of it. The most promising first (_combine). Off by
   default: on two films, the one combination that was kept did worse on other scenes than the single change did.
4. A CRF search of the winner. Its size and the job's settings' are compared at the target, on scenes no try saw when
   the video has them, so a gain that only the sample has doesn't count.

The values the settings have now are read from the baseline's stream, where x264 and x265 write them, so a preset's
and a tune's are known too. A setting in the job's extra arguments is left alone: those win over the options.
Tries are steps with records, so the same run again, after a stop too, goes through the ones already made.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import random
import re
from statistics import fmean
import sys
from typing import Any

from videoforge.core.arguments import split_args
from videoforge.core.config import AppConfig
from videoforge.core.job import JobSpec, StepRecord
from videoforge.core.models import Plan
from videoforge.core.pipeline import crfsearch, sample
from videoforge.core.pipeline.crfsearch import Metric, Target, Trials, Try
from videoforge.core.pipeline.steps import Step
from videoforge.core.video import metrics
from videoforge.core.video.encoders import output_name
from videoforge.core.video.settings import Encoder, EncoderSettings

OPTIMIZE_DIR = "optimize"  # in the test encode's folder
RESULT = "optimize.json"
ENCODERS = (Encoder.X264, Encoder.X265)
BUDGET = 24  # encodes, the baseline's and the winner's included
MIN_BUDGET, MAX_BUDGET = 8, 120
RESERVE = 4  # of them for the winner's CRF search and its check
MIN_GAIN = 0.01  # of the bitrate at the target
LEAST_GAIN, MOST_GAIN = 0.0025, 0.1  # what a run may ask for instead
TIE = 0.0025  # ... and as good as the same
SURE = 0.9  # how sure the gain said to be there "at least" is
LEAST_SURE, MOST_SURE = 0.5, 0.99
MIXES = 1000  # of the scenes, to tell
MAX_COMBOS = 20
NEAR = -0.02  # a change whose gain was above this may still help next to another
LEAST_LOSS, MOST_LOSS = 0.02, 0.2  # of the grain
LEAST_GRAINY = 4  # scenes whose grain can be measured, and a quarter of them: fewer say nothing
MISSES = 4  # combinations in a row that gain nothing: the rest promise less
MAX_SHIFT = 1.5  # CRF: a try whose score is further off than this is encoded again at a closer one
MAX_BFRAMES = 16
BFRAME_SHARE = 5.0  # percent: a limit whose own runs are at least this common is too low


@dataclass(frozen=True, slots=True)
class Goal:
    """What the lane optimizes for (JobQueue.sample)."""

    target: Target
    budget: int = BUDGET
    gain: float = MIN_GAIN  # what a change has to save to be kept
    settings: tuple[str, ...] | None = None  # the ones to try, in names()' order; None: all but PSY's
    sure: float = 0.0  # how sure the winner has to be to save anything; 0: what it saves is enough
    combos: int = 0  # tries at most at what nearly gained, together or again
    grain: float = 0.0  # how much of the grain the job's settings keep may be lost; 0: not looked at

    def __post_init__(self) -> None:
        if not MIN_BUDGET <= self.budget <= MAX_BUDGET:
            raise ValueError(f"budget: {MIN_BUDGET} to {MAX_BUDGET} encodes")
        if not LEAST_GAIN <= self.gain <= MOST_GAIN:
            raise ValueError(f"min_saving: {LEAST_GAIN:.2%} to {MOST_GAIN:.0%}")
        if self.sure and not LEAST_SURE <= self.sure <= MOST_SURE:
            raise ValueError(f"sure: 0, or {LEAST_SURE:.0%} to {MOST_SURE:.0%}")
        if not 0 <= self.combos <= MAX_COMBOS:
            raise ValueError(f"combos: 0 to {MAX_COMBOS}")
        if self.grain and not LEAST_LOSS <= self.grain <= MOST_LOSS:
            raise ValueError(f"grain: 0, or {LEAST_LOSS:.0%} to {MOST_LOSS:.0%}")


@dataclass(frozen=True, slots=True)
class Setting:
    name: str  # the option, without dashes
    values: tuple[str, ...]  # in order, when ordered
    ordered: bool = True
    aliases: tuple[str, ...] = ()  # other options that set it, which go when it's changed


_AQ_STRENGTH = Setting("aq-strength", ("0.5", "0.6", "0.7", "0.8", "0.9", "1", "1.1", "1.2"))
_QCOMP = Setting("qcomp", ("0.55", "0.6", "0.65", "0.7", "0.75", "0.8"))
# The sample's blocks are 48 frames and unrelated, so looking further ahead shows nothing on them.
_LOOKAHEAD = Setting("rc-lookahead", ("20", "30", "40"))
_DEBLOCK = Setting("deblock", ("-3:-3", "-2:-2", "-1:-1", "0:0", "1:1"), aliases=("no-deblock", "f", "nf"))
SETTINGS: dict[Encoder, tuple[Setting, ...]] = {  # what usually saves most first: the budget may end before the last
    Encoder.X264: (
        Setting("aq-mode", ("1", "2", "3"), ordered=False),
        _AQ_STRENGTH,
        _QCOMP,
        Setting("mbtree", ("0", "1"), ordered=False, aliases=("no-mbtree",)),
        _LOOKAHEAD,
    ),
    Encoder.X265: (
        Setting("aq-mode", ("1", "2", "3", "4"), ordered=False, aliases=("hevc-aq", "no-hevc-aq")),
        _AQ_STRENGTH,
        _QCOMP,
        Setting("cutree", ("0", "1"), ordered=False, aliases=("no-cutree",)),
        _LOOKAHEAD,
    ),
}
# They keep grain and sharpness, which scores count as errors: only tried when asked for. x264's psy-rd has its trellis
# part too, which stays as it is (_improve).
PSY: dict[Encoder, tuple[Setting, ...]] = {
    Encoder.X264: (
        Setting("psy-rd", ("0.6", "0.8", "1", "1.2"), aliases=("no-psy",)),
        _DEBLOCK,
    ),
    Encoder.X265: (
        Setting("psy-rd", ("1", "1.5", "2", "2.5"), aliases=("no-psy-rd",)),
        Setting("psy-rdoq", ("0", "1", "2", "3"), aliases=("no-psy-rdoq",)),
        _DEBLOCK,
    ),
}


def names(encoder: Encoder, psy: bool = True) -> tuple[str, ...]:
    """The settings a run can try, in order."""
    return ("bframes", *(s.name for s in SETTINGS[encoder] + (PSY[encoder] if psy else ())))


_SWITCHES = ("mbtree", "cutree")  # on and off are two flags: --cutree, --no-cutree


def _number(text: str) -> str:
    """ "1.00" and "1" as one."""
    try:
        return f"{float(text):g}"
    except ValueError:
        return text


def stream_settings(head: bytes) -> dict[str, str]:
    """The settings x264 and x265 write at the start of their stream, by the options' names; {} without them."""
    start = head.find(b"options: ")
    if start < 0:
        return {}
    text = re.split(rb"[^\x20-\x7e]", head[start + 9 :], maxsplit=1)[0].decode("ascii")
    found: dict[str, str] = {}
    for word in text.split():
        name, eq, value = word.partition("=")
        name = name.replace("_", "-")
        if eq:
            found.setdefault(name, value)
        elif name.startswith("no-"):
            found.setdefault(name[3:], "0")
        else:
            found.setdefault(name, "1")
    out = {
        k: _number(found[k]) for k in ("bframes", "b-adapt", "rc-lookahead", "qcomp", "mbtree", "cutree") if k in found
    }
    for name in ("aq-mode", "aq-strength", "psy-rdoq"):
        if name in found:
            out[name] = _number(found[name])
    if "aq" in found:  # x264's "mode:strength", or 0
        mode, _, strength = found["aq"].partition(":")
        out["aq-mode"] = _number(mode)
        if strength:
            out["aq-strength"] = _number(strength)
    if "psy-rd" in found:  # x264's has its trellis part
        out["psy-rd"] = ":".join(_number(part) for part in found["psy-rd"].split(":"))
    if "deblock" in found:  # x264's "1:-2:-2" (on, then the two), x265's "-2:-2"
        out["deblock"] = ":".join(_number(part) for part in found["deblock"].split(":")[-2:])
    return out


def _names(setting: Setting) -> tuple[str, ...]:
    return (setting.name, *setting.aliases)


def locked(setting: Setting, enc: EncoderSettings) -> bool:
    """The job's extra arguments set it."""
    try:
        flags = {arg.partition("=")[0].lstrip("-") for arg in split_args(enc.extra) if arg.startswith("-")}
    except ValueError:
        return True
    return any(name in flags for name in _names(setting))


def changed(options: dict[str, str], setting: Setting, value: str) -> dict[str, str]:
    """The options with the setting at value, in the place it had."""
    name, text = setting.name, value
    if setting.name in _SWITCHES:
        name, text = (setting.name if value == "1" else f"no-{setting.name}"), ""
    out: dict[str, str] = {}
    for key, old in options.items():
        if key.lstrip("-") not in _names(setting):
            out[key] = old
        elif name not in out:
            out[name] = text
    out.setdefault(name, text)
    return out


BFRAMES = Setting("bframes", tuple(str(n) for n in range(MAX_BFRAMES + 1)), aliases=("b",))
B_ADAPT = Setting("b-adapt", ("0", "1", "2"))


def limit_of(shares: list[float]) -> int | None:
    """The B-frame limit a histogram asks for: after its main peak, the first length whose runs are under
    BFRAME_SHARE percent of the frames (exactly that is too many). None when none is: a higher limit has to be seen."""
    if not shares:
        return None
    peak = max(range(len(shares)), key=lambda n: shares[n])
    return next((n for n in range(peak + 1, len(shares)) if shares[n] < BFRAME_SHARE), None)


@dataclass(frozen=True, slots=True)
class Curve:
    """What the baseline's tries say around a minimum: how the score falls and the bitrate shrinks with the CRF."""

    metric: Metric
    minimum: float
    score_per_crf: float  # below 0
    log_rate_per_score: float  # above 0: the bitrate's logarithm

    def _lacks(self, t: Try) -> float:
        return self.minimum - (t.score(self.metric) or 0.0)

    def rate(self, t: Try) -> float:
        """The bitrate t's settings need for the minimum."""
        return (t.kbps or 0.0) * math.exp(self.log_rate_per_score * self._lacks(t))

    def crf(self, t: Try) -> float:
        """The CRF at which t's settings reach it."""
        return t.crf + self._lacks(t) / self.score_per_crf


@dataclass(frozen=True, slots=True)
class Curves:
    """One for every minimum of the target: the one that needs the most bits decides."""

    each: tuple[Curve, ...]

    def rate(self, t: Try) -> float:
        return max(c.rate(t) for c in self.each)

    def crf(self, t: Try, step: float) -> float:
        return round(min(c.crf(t) for c in self.each) / step) * step

    def gain(self, t: Try, best: Try) -> float:
        """How much smaller t's settings are than best's, both where they just reach the target."""
        return 1 - self.rate(t) / self.rate(best)

    def at_least(self, t: Try, best: Try, sure: float) -> float | None:
        """The gain t's settings have with this much certainty: the same scenes are drawn for both, again and again
        and some more than once, and this is what all but 1 - sure of the draws reach. What a few scenes alone give
        falls with it. None when the scenes aren't known."""
        count = len(t.scenes)
        if count < 2 or count != len(best.scenes):
            return None
        scores = [(c, _scorer(t.scenes, c.metric), _scorer(best.scenes, c.metric)) for c in self.each]
        sizes, known = [s.bytes for s in t.scenes], [s.bytes for s in best.scenes]
        mix = random.Random(0)  # noqa: S311 - the same draws every time, so a run again decides the same
        gains = []
        for _ in range(MIXES):
            draw = mix.choices(range(count), k=count)
            need = other = -math.inf  # the bitrate's logarithm, for the minimum that needs the most
            for c, mine, its in scores:
                if mine is None or its is None:
                    return None
                need = max(need, c.log_rate_per_score * (c.minimum - mine(draw)))
                other = max(other, c.log_rate_per_score * (c.minimum - its(draw)))
            rate = sum(sizes[n] for n in draw) / max(1, sum(known[n] for n in draw))
            gains.append(1 - rate * math.exp(need - other))
        return sorted(gains)[int((1 - sure) * MIXES)]


def _scorer(scenes: tuple[metrics.Scene, ...], metric: Metric) -> Callable[[list[int]], float] | None:
    """What gives the metric's score of some of the scenes (their numbers), as metrics.py works it out for the whole
    sample; None when a scene has none."""
    if metric is Metric.SSIMULACRA2_P5:
        frames = [s.ssimulacra2 for s in scenes]
        return (lambda draw: metrics.percentile([x for n in draw for x in frames[n]], 5)) if all(frames) else None
    if metric.needs_gpu:
        each = [s.cvvdp for s in scenes if s.cvvdp is not None]
    elif metric is Metric.XPSNR:
        each = [fmean(0.0 if x is None else 10 ** (-x / 20) for x in s.xpsnr) for s in scenes if s.xpsnr]
    else:
        each = [fmean(s.ssimulacra2) for s in scenes if s.ssimulacra2]
    if len(each) != len(scenes):
        return None
    if metric is Metric.CVVDP_WORST:
        return lambda draw: min(each[n] for n in draw)
    if metric is Metric.XPSNR:
        return lambda draw: -20 * math.log10(max(1e-9, fmean(each[n] for n in draw)))
    return lambda draw: fmean(each[n] for n in draw)


def grain_kept(t: Try, base: Try) -> float | None:
    """How much of the grain base has t has, over the scenes where it can be measured; None with too few."""
    if len(t.scenes) != len(base.scenes):
        return None
    scenes = zip(t.scenes, base.scenes, strict=True)
    pairs = [(a.grain, b.grain) for a, b in scenes if a.grain is not None and b.grain]
    if len(pairs) < max(LEAST_GRAINY, len(base.scenes) / 4):
        return None
    return sum(a for a, _ in pairs) / sum(b for _, b in pairs)


def _curve(tries: list[Try], metric: Metric, minimum: float) -> Curve | None:
    known = [t for t in tries if t.score(metric) is not None and t.kbps]
    known.sort(key=lambda t: abs((t.score(metric) or 0.0) - minimum))
    for other in known[1:]:
        a, b = sorted((known[0], other), key=lambda t: t.crf)
        fall = (a.score(metric) or 0.0) - (b.score(metric) or 0.0)
        rate = math.log((a.kbps or 1.0) / (b.kbps or 1.0))
        if b.crf - a.crf >= 1 and fall > 0 and rate > 0:
            return Curve(metric, minimum, -fall / (b.crf - a.crf), rate / fall)
    return None


def curves(tries: list[Try], target: Target) -> Curves | None:
    """Each from the two tries nearest the minimum; None when they can't say (one try, or equal scores)."""
    found = [_curve(tries, metric, minimum) for metric, minimum in target.minimums]
    each = tuple(c for c in found if c is not None)
    return Curves(each) if len(each) == len(found) else None


@dataclass(slots=True)
class Variant:
    """One encode with a setting changed from the best so far."""

    label: str  # "aq-mode 3"
    options: dict[str, str]
    result: Try
    gain: float  # smaller than the best so far, both at the target; 0.03 is 3%
    kept: bool = False
    least: float | None = None  # the gain it has for sure (Curves.at_least); None: not known
    grain: float | None = None  # of what the job's settings keep (grain_kept); None: can't be measured
    grainless: bool = False  # it gained enough, but lost too much of it


@dataclass(slots=True)
class Measurement:
    """One encode measured, whatever it was for: the job's settings at a CRF, a change, a change again at another CRF,
    the result's own search, a check on other scenes. For the job's Optimizer tab; the idea is umbrarum's."""

    phase: str  # "baseline", "variant" or "finalist"
    label: str  # a variant's
    options: dict[str, str]
    result: Try
    passed: bool  # it reaches the target
    check: bool = False  # on scenes the tries didn't see
    decision: str = ""  # a variant's: "kept", "not-kept", "grain-loss", or "retune" (tried again at another CRF)
    gain: float | None = None  # these as Variant's
    least: float | None = None
    grain: float | None = None


@dataclass(slots=True)
class Result:
    percent: int
    metric: Metric
    target: float
    also: dict[str, float]
    budget: int
    encoder: str  # Encoder.label
    frames: int  # the sample's
    total_frames: int
    key: str  # crfsearch.search_key() when it began
    started: str  # ISO time
    gain: float = MIN_GAIN  # Goal.gain
    sure: float = 0.0  # Goal.sure
    combos: int = 0  # Goal.combos
    grain_loss: float = 0.0  # Goal.grain
    grainy: bool | None = None  # its scenes have grain to measure; None: not looked at
    settings: list[str] = field(default_factory=list)  # the ones it may try
    baseline: Try | None = None  # the job's settings at the CRF they need
    variants: list[Variant] = field(default_factory=list)  # in the order tried
    measurements: list[Measurement] = field(default_factory=list)  # every encode, in order
    screen: str = metrics.Screen.MONITOR.value  # Target.screen
    skipped: list[str] = field(default_factory=list)  # settings the extra arguments set
    done: bool = False
    changes: dict[str, str] = field(default_factory=dict)  # the winner's settings that differ from the job's: new value
    was: dict[str, str] = field(default_factory=dict)  # the values they had
    options: dict[str, str] | None = None  # EncoderSettings.options for them; None: keep the job's
    crf: float | None = None  # for them
    winner: Try | None = None  # them at that CRF
    saving: float | None = None  # of the whole video's size, both at the target; None: nothing changed
    least: float | None = None  # the saving it has for sure, as Variant.least
    grain: float | None = None  # as Variant.grain, where the saving was measured
    unseen: bool = False  # the saving is on scenes no try saw
    checked: bool | None = None  # the winner reaches the target there

    def to_json(self) -> dict:
        return asdict(self, dict_factory=crfsearch.saved)


def optimize_dir(spec: JobSpec) -> Path:
    return sample.sample_dir(spec) / OPTIMIZE_DIR


def area(spec: JobSpec) -> crfsearch.Area:
    """Where a winner's or a variant's tries go: a folder for its options, so each is encoded once."""
    doc = json.dumps(list(spec.encoder.options.items()))
    name = hashlib.sha1(doc.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]
    return crfsearch.Area(optimize_dir(spec) / name, f"optimize.{name}")


def check(spec: JobSpec, goal: Goal) -> None:
    """ValueError when the job's settings can't be optimized, or not the ones asked for."""
    crfsearch.check(spec)
    if spec.encoder.encoder not in ENCODERS:
        raise ValueError("Only x264 and x265 settings can be optimized")
    if goal.settings is not None:
        known = names(spec.encoder.encoder)
        if not goal.settings or (unknown := [n for n in goal.settings if n not in known]):
            raise ValueError(
                f"settings: one or more of {', '.join(known)}" + (f", not {unknown[0]}" if goal.settings else "")
            )


class _Spent(Exception):
    """The budget for variants is used up."""


@dataclass(frozen=True, slots=True)
class _Near:
    """A setting's best value that wasn't kept but came close."""

    label: str
    changes: tuple[tuple[Setting, str], ...]
    gain: float
    on: dict[str, str]  # the options it was changed from


class _Optimizer:
    def __init__(
        self,
        trials: Trials,
        goal: Goal,
        result: Result,
        log: Callable[[str], None],
        on_update: Callable[[], None] | None = None,
    ) -> None:
        self.trials, self.goal, self.result, self.log = trials, goal, result, log
        self.target = goal.target
        self.step = crfsearch.step_of(trials.spec.encoder.encoder)
        self.baseline = trials.spec
        self.spec = trials.spec  # the best so far
        self.before: dict[str, str] = {}  # the job's settings
        self.values: dict[str, str] = {}  # the best's
        self.crf = 0.0  # where it reaches the target
        self.best: Try | None = None
        self.first: Try | None = None  # the job's settings, whose grain counts
        self.curves: Curves | None = None
        self.near: dict[str, _Near] = {}  # by the setting's name
        self.on_update = on_update
        self.phase, self.label = "baseline", ""  # of the encodes now
        self.trials.on_try = self._measured

    def _measured(self, spec: JobSpec, t: Try, check: bool) -> None:
        passed = crfsearch.passes(t, self.target)
        self.result.measurements.append(
            Measurement(self.phase, self.label, dict(spec.encoder.options), t, passed, check)
        )
        self._write()

    def run(self) -> None:
        result, target = self.result, self.target
        search = crfsearch.run_search(self.trials, self.baseline)
        if search.crf is None:
            raise ValueError(f"No CRF tried reaches {target}, so there's nothing to compare settings at")
        first = crfsearch.answer(search.tries, target)
        self.best = next(t for t in search.tries if t.crf == first)
        self.curves = curves(search.tries, target)
        if self.curves is None or self.best.kbps is None:
            raise ValueError("The tries' scores don't say how the bitrate follows them, so settings can't be compared")
        self.crf = self.best.crf
        result.baseline = self.first = self.best
        if self.goal.grain:
            result.grainy = grain_kept(self.best, self.best) is not None
            if not result.grainy:
                self.log(
                    "Optimizer: too little of the scenes is flat and still to measure grain on, so it isn't checked"
                )
        self._write()
        self.before = stream_settings(self._stream_head(self.best))
        self.values = dict(self.before)
        try:
            if "bframes" in result.settings:
                self._bframes()
            encoder = self.spec.encoder.encoder
            blind = result.grainy is False  # asked to keep grain, and can't tell
            for setting in SETTINGS[encoder] + (() if blind else PSY[encoder]):
                if setting.name in result.settings:
                    self._improve(setting)
            self._combine()
        except _Spent:
            self.log(f"Optimizer: {self.goal.budget} tries used, so the settings left aren't tried")
        self._finish(search)

    def _stream_head(self, t: Try) -> bytes:
        where = crfsearch.try_place(self.baseline, t.crf)
        with (where.home / output_name(self.baseline.encoder)).open("rb") as f:
            return f.read(65536)

    def _write(self) -> None:
        crfsearch.write_json(optimize_dir(self.baseline) / RESULT, self.result.to_json())
        if self.on_update is not None:
            self.on_update()

    def _locked(self, *settings: Setting) -> bool:
        names = [s.name for s in settings if locked(s, self.baseline.encoder)]
        for name in names:
            if name not in self.result.skipped:
                self.result.skipped.append(name)
                self.log(f"Optimizer: {name} is in the extra arguments, so it's left alone")
        return bool(names)

    def _encode(self, spec: JobSpec, crf: float) -> Try:
        if self.trials.made >= self.goal.budget - RESERVE:
            raise _Spent
        low, high = crfsearch.crf_range(spec.encoder.encoder)
        return self.trials.attempt(spec, min(high, max(low, crf)), area=area(spec))

    def _try(self, label: str, *changes: tuple[Setting, str], least: float | None = None) -> bool:
        """Encode the best so far with the changes; whether they gained enough to be kept
        (least; the goal's by default)."""
        if self.best is None or self.curves is None:
            raise RuntimeError("optimizer: no baseline")
        options = self.spec.encoder.options
        for setting, value in changes:
            options = changed(options, setting, value)
        spec = replace(self.spec, encoder=replace(self.spec.encoder, options=options))
        self.phase, self.label = "variant", label
        t = self._encode(spec, self.crf)
        crf = self.curves.crf(t, self.step)
        if abs(crf - t.crf) > MAX_SHIFT:  # the line between the scores isn't straight for that long
            self.result.measurements[-1].decision = "retune"
            t = self._encode(spec, crf)
            crf = self.curves.crf(t, self.step)
        gain = self.curves.gain(t, self.best)
        enough = gain >= (self.goal.gain if least is None else least)
        grain = grain_kept(t, self.first) if self.first is not None else None
        kept = enough and not self._lost(grain)
        self.result.variants.append(
            Variant(label, options, t, gain, kept, self._least(t, self.best), grain, enough and not kept)
        )
        v, m = self.result.variants[-1], self.result.measurements[-1]
        m.decision = "kept" if v.kept else "grain-loss" if v.grainless else "not-kept"
        m.gain, m.least, m.grain = v.gain, v.least, v.grain
        said = f"{gain:.1%} smaller" if gain >= 0 else f"{-gain:.1%} larger"
        self.log(
            f"Optimizer: {label} is {said} for the target, {'kept' if kept else 'not kept'}"
            + (f": it has {grain:.0%} of the grain" if enough and not kept else "")
        )
        if kept:
            self.spec, self.best, self.crf = spec, t, crf
            self.values.update({setting.name: value for setting, value in changes})
        self._write()
        return kept

    def _lost(self, grain: float | None) -> bool:
        return self.goal.grain > 0 and grain is not None and grain < 1 - self.goal.grain

    def _single(self, label: str, *changes: tuple[Setting, str], least: float | None = None) -> bool:
        """_try() for one setting, which is remembered when it came close."""
        name, on = changes[0][0].name, self.spec.encoder.options
        if self._try(label, *changes, least=least):
            self.near.pop(name, None)  # what it was before is worse than this
            return True
        gain, known = self.result.variants[-1].gain, self.near.get(name)
        if self.result.variants[-1].grainless:
            return False
        if gain > NEAR and (known is None or known.label == label or gain > known.gain):
            self.near[name] = _Near(label, changes, gain, on)
        return False

    def _combine(self) -> None:
        """Changes that came close, two at a time or once more when another was kept since. By what they gained
        before, so the first are the likeliest, and a few that don't help end it."""
        done: set[frozenset[str]] = set()
        misses = 0
        while len(done) < self.goal.combos and misses < MISSES:
            near = list(self.near.values())
            groups: list[tuple[_Near, ...]] = [(n,) for n in near if n.on != self.spec.encoder.options]
            groups += [(a, b) for i, a in enumerate(near) for b in near[i + 1 :]]
            left = [g for g in groups if frozenset(n.label for n in g) not in done]
            if not left:
                return
            group = max(left, key=lambda g: sum(n.gain for n in g))
            done.add(frozenset(n.label for n in group))
            if len(group) == 1:
                kept = self._single(f"{group[0].label}, again", *group[0].changes)
            else:
                kept = self._try(" + ".join(n.label for n in group), *(c for n in group for c in n.changes))
            misses = 0 if kept else misses + 1
            if kept:
                for n in group:
                    self.near.pop(n.changes[0][0].name, None)

    def _least(self, t: Try, best: Try) -> float | None:
        return self.curves.at_least(t, best, self.goal.sure or SURE) if self.curves is not None else None

    def _improve(self, setting: Setting) -> None:
        if self._locked(setting):
            return
        now = self.values.get(setting.name)
        if setting.name == "aq-strength" and self.values.get("aq-mode") == "0":
            return
        if setting.name == "rc-lookahead" and now is not None:  # never below what the preset chose: only ever worse
            setting = replace(setting, values=tuple(v for v in setting.values if float(v) >= float(now)))
        if setting.name == "psy-rd" and now is not None and ":" in now:  # x264's "strength:trellis"
            trellis = now.partition(":")[2]
            setting = replace(setting, values=tuple(f"{v}:{trellis}" for v in setting.values))
        for values in directions(setting, now):
            gained = False
            for value in values:
                label = f"{setting.name} {value}"
                if setting.name in _SWITCHES:
                    label = f"{setting.name} {'on' if value == '1' else 'off'}"
                if self._single(label, (setting, value)):
                    gained = True
                elif setting.ordered:
                    break
            if gained and setting.ordered:
                return

    def _bframes(self) -> None:
        """A try that allows many, then the limit its runs ask for, and one or two more while that one's own are
        still common. They're kept by what they gain, like the rest."""
        if self._locked(BFRAMES, B_ADAPT):
            return
        now = int(self.values.get("bframes", "3"))
        adapt = () if self.values.get("b-adapt") == "2" else ((B_ADAPT, "2"),)
        limit, wide = None, now
        while limit is None and wide < MAX_BFRAMES:
            wide = 8 if wide < 8 else MAX_BFRAMES
            shares = self._shares((BFRAMES, str(wide)), *adapt)
            limit = limit_of(shares)
        tried = {now, wide}
        while limit is not None and limit < wide and limit not in tried:
            tried.add(limit)
            # Against the try that allowed many, when that was kept: the lower limit only has to be as good.
            least = -TIE if self.values.get("bframes") == str(wide) else None
            shares = self._shares((BFRAMES, str(limit)), *adapt, least=least)
            if len(shares) <= limit or shares[limit] < BFRAME_SHARE:
                return
            limit += 1

    def _shares(self, *changes: tuple[Setting, str], least: float | None = None) -> list[float]:
        self._single(f"bframes {changes[0][1]}", *changes, least=least)
        variant = self.result.variants[-1]
        spec = replace(self.baseline, encoder=replace(self.baseline.encoder, options=variant.options))
        where = crfsearch.try_place(spec, variant.result.crf, area=area(spec))
        out = where.home / "bframes.json"
        mkv = where.home / sample.MKV
        argv = (sys.executable, "-m", "videoforge.core.video.metrics", "--bframes", str(mkv), str(out))
        self.trials.run(
            [Step(f"{where.prefix}.bframes", "Count the B-frames", argvs=(argv,), outputs=(out,), inputs=(mkv,))],
            self.trials.made,
        )
        return [float(x) for x in json.loads(out.read_text(encoding="utf-8"))["shares"]]

    def _finish(self, search: crfsearch.SearchResult) -> None:
        """The winner's own CRF search, and its size against the job's settings' at the same score."""
        result, target = self.result, self.target
        if self.spec is not self.baseline and self.curves is not None:
            start = replace(self.spec, encoder=replace(self.spec.encoder, crf=self.crf))
            self.phase, self.label = "finalist", ""
            final = crfsearch.run_search(self.trials, start, area(self.spec))
            winner = next((t for t in final.tries if t.crf == crfsearch.answer(final.tries, target)), None)
            if winner is not None and final.crf is not None and result.baseline is not None:
                pair = (winner, result.baseline)
                if final.checks and search.checks:
                    pair, result.unseen = (final.checks[-1], search.checks[-1]), True
                result.winner, result.checked = winner, final.checked
                result.saving, result.least = self.curves.gain(*pair), self._least(*pair)
                names = [n for n in self.values if self.values[n] != self.before.get(n)]
                result.changes = {n: self.values[n] for n in names}
                result.was = {n: self.before.get(n, "") for n in names}
                chance = self.goal.sure > 0 and result.least is not None and result.least <= 0
                result.grain = grain_kept(*pair)
                lost = self._lost(result.grain)
                if result.saving >= self.goal.gain and not chance and not lost and final.checked is not False:
                    result.options, result.crf = self.spec.encoder.options, final.crf
        result.done = True
        self._write()
        if result.options is None:
            self.log("Optimizer: no change saves enough, so keep the job's settings")
        else:
            what = ", ".join(f"{name} {value}" for name, value in result.changes.items())
            self.log(f"Optimizer: {what} at CRF {result.crf:g} is {result.saving or 0:.1%} smaller for {target}")
        over = crfsearch.over_source(result.winner if result.options is not None else result.baseline, self.trials.plan)
        if over:
            self.log(f"Optimizer: that's {over}. A lower target makes it smaller")


def directions(setting: Setting, now: str | None) -> Iterator[list[str]]:
    """The values to try from the one it has now: an ordered setting's above it, then below it, nearest first;
    another's all the others."""
    if now is None or not setting.ordered:
        yield [v for v in setting.values if v != now]
        return

    def place(value: str) -> tuple[float, ...]:
        return tuple(float(part) for part in value.split(":"))

    here = place(now)[:1]
    yield [v for v in setting.values if place(v)[:1] > here]
    yield [v for v in reversed(setting.values) if place(v)[:1] < here]


def optimize(
    spec: JobSpec,
    plan: Plan,
    app: AppConfig,
    container: str,
    percent: int,
    goal: Goal,
    records: dict[str, StepRecord],
    run: Callable[[list[Step], int], None],
    log: Callable[[str], None],
    cvvdp: metrics.Gpu = metrics.NO_GPU,
    on_update: Callable[[], None] | None = None,
) -> Result:
    """Like crfsearch.search: run(steps, try number) runs a try, and the script info step (sample.prepare_steps) has
    run. optimize.json is written after every try, and once done; on_update is told each time."""
    check(spec, goal)
    encoder = spec.encoder.encoder
    wanted = goal.settings if goal.settings is not None else names(encoder, psy=False)
    trials = Trials(spec, plan, app, container, percent, goal.target, records, run, log, cvvdp)
    result = Result(
        percent=percent,
        metric=goal.target.metric,
        target=goal.target.value,
        also={m.value: v for m, v in goal.target.also},
        budget=goal.budget,
        gain=goal.gain,
        sure=goal.sure,
        combos=goal.combos,
        grain_loss=goal.grain,
        settings=[n for n in names(encoder) if n in wanted],
        encoder=spec.encoder.encoder.label,
        frames=trials.frames,
        total_frames=trials.total,
        key=crfsearch.search_key(spec, plan, app),
        started=datetime.now().isoformat(timespec="seconds"),
        screen=goal.target.screen.value,
    )
    crfsearch.write_json(optimize_dir(spec) / RESULT, result.to_json())
    _Optimizer(trials, goal, result, log, on_update).run()
    return result


def current(result: Result, spec: JobSpec, plan: Plan, app: AppConfig | None = None) -> bool:
    """Whether the job is as it was for the run but for its CRF, or has the settings the run found."""
    return result.key == crfsearch.search_key(spec, plan, app) or applied(result, spec)


def applied(result: Result, spec: JobSpec) -> bool:
    """The job has the settings found, or those of one of the run's other encodes."""
    now = (spec.encoder.options, spec.encoder.crf)
    return now == (result.options, result.crf) or any(now == (m.options, m.result.crf) for m in result.measurements)


def read_result(spec: JobSpec) -> Result | None:
    """The job's last run (or the one running), None without one or one that can't be read."""
    try:
        data = json.loads((optimize_dir(spec) / RESULT).read_text(encoding="utf-8"))
        known = {f.name for f in fields(Result)}
        rest: dict[str, Any] = {k: v for k, v in data.items() if k in known}
        for name in ("baseline", "winner"):
            rest[name] = crfsearch.read_tries([rest[name]])[0] if rest.get(name) else None
        rest["variants"] = [
            Variant(
                v["label"],
                v["options"],
                crfsearch.read_tries([v["result"]])[0],
                v["gain"],
                v["kept"],
                v.get("least"),
                v.get("grain"),
                v.get("grainless", False),
            )
            for v in data.get("variants", [])
        ]
        rest["measurements"] = [
            Measurement(result=crfsearch.read_tries([m["result"]])[0], **{k: v for k, v in m.items() if k != "result"})
            for m in data.get("measurements", [])
        ]
        rest["metric"] = Metric(data["metric"])
        return Result(**rest)
    except (OSError, ValueError, KeyError, TypeError):
        return None
