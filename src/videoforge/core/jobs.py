"""Engine flow for one job: discover inputs, probe them once, plan with a rule set.

Probing is the slow part (network shares), so ProbedInputs is kept by callers and
any override replans from it without touching the files again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from videoforge.core.config import AppConfig
from videoforge.core.models import (
    AudioTrack,
    EncodeState,
    Issue,
    JobInputs,
    Overrides,
    Plan,
    Severity,
    SourceInfo,
    SubTrack,
    track_key,
)
from videoforge.core.pairing import (
    MatchResult,
    discover,
    external_sub_track,
    name_delay_ms,
    name_language,
    name_without_delay,
)
from videoforge.core.probe import mkvmerge_identify, probe
from videoforge.core.tools import locate
from videoforge.core.video import burn, hdr

if TYPE_CHECKING:
    from videoforge.core.rule_set import RuleSet


def has_audio_via_mkvmerge(app: AppConfig) -> Callable[[Path], bool]:
    def has_audio(path: Path) -> bool:
        return any(t["type"] == "audio" for t in mkvmerge_identify(path, app.tools.mkvmerge).get("tracks", []))

    return has_audio


def discover_jobs(
    paths: Iterable[Path], app: AppConfig, has_audio: Callable[[Path], bool] | None = None
) -> MatchResult:
    """Files/folders (one mixed drop) to matched job inputs."""
    return discover(paths, app.matching, has_audio or has_audio_via_mkvmerge(app))


@dataclass(slots=True)
class ProbedInputs:
    inputs: JobInputs
    source: SourceInfo
    encode: SourceInfo | None
    external_subs: list[SubTrack] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)  # from reading the inputs (e.g. unparseable sub names)
    external_audio: list[AudioTrack] = field(default_factory=list)  # the tracks of added audio files


def external_tracks(
    source: SourceInfo, paths: list[Path], languages: Mapping[str, str] | None = None
) -> tuple[list[SubTrack], list[Issue]]:
    """Parse external subtitle files into tracks.

    A file whose name has no language can take one assigned at import. Otherwise it stays "und" with a WARN;
    plan_job drops it unless the rule set has a track editor (where the user sets the language).
    A file extracted from the source ("_trackN_") inherits that track's title and
    forced/SDH flags, so "English (ASS Foreign)" converted to SRT is still forced.
    """
    languages = languages or {}
    tracks: list[SubTrack] = []
    issues: list[Issue] = []
    stem = source.path.stem if source.path else source.name.rsplit(".", 1)[0]
    by_number = {s.number: s for s in source.subs if s.number is not None}
    for i, path in enumerate(paths):
        track = external_sub_track(path, stem, i, keep_unknown=True)
        if track is None:
            continue
        if track.language == "und" and (assigned := languages.get(str(path))):
            track = replace(track, language=assigned)
        if track.language == "und":
            issues.append(
                Issue(
                    Severity.WARN,
                    "subs.external_name",
                    f"Ignored {path.name}, because its file name has no language (for example .en.srt)",
                )
            )
        origin = by_number.get(track.extracted_from) if track.extracted_from else None
        if origin is not None:
            track = replace(
                track,
                title=origin.title,
                title_from=origin.id,
                forced=track.forced or origin.forced,
                hearing_impaired=track.hearing_impaired or origin.hearing_impaired,
            )
        tracks.append(track)
    return tracks, issues


def external_audio_tracks(paths: list[Path], mkvmerge: str) -> tuple[list[AudioTrack], list[Issue]]:
    """Probe added audio files: each audio track is kept with its file. A language the container
    lacks comes from the file name; an eac3to "DELAY Xms" in the name is the delay to apply."""
    tracks: list[AudioTrack] = []
    issues: list[Issue] = []
    for path in paths:
        info = probe(path, mkvmerge)
        if not info.audio:
            issues.append(
                Issue(Severity.WARN, "audio.external_none", f"Ignored {path.name}, because it has no audio track")
            )
        delay = name_delay_ms(path.stem)
        for t in info.audio:
            language = t.language if t.language != "und" else (name_language(name_without_delay(path.stem)) or "und")
            tracks.append(
                replace(t, external_path=path, language=language, delay_ms=t.delay_ms if delay is None else delay)
            )
    return tracks, issues


def probe_inputs(inputs: JobInputs, app: AppConfig) -> ProbedInputs:
    mkvmerge = app.tools.mkvmerge
    source = probe(inputs.source, mkvmerge, app.tools.ffprobe)
    v = source.video
    if v is not None and v.second_hevc and not v.hdr.dv_profile and locate(app.tools.dovi_tool):
        v.hdr = hdr.dual_layer(inputs.source, app.tools, v.hdr)  # a UHD Blu-ray M2TS: MediaInfo sees HDR10 only
    elif (
        v is not None
        and v.hdr.dv_profile == 7
        and "EL" in v.hdr.dv_layers
        and not v.hdr.dv_el  # MediaInfo 26.12+ reads it from the RPU
        and locate(app.tools.dovi_tool)
    ):
        v.hdr.dv_el = hdr.read_el_type(inputs.source, app.tools)  # an older MediaInfo: "BL+EL+RPU", no FEL / MEL
    encode = (
        probe(inputs.encode, mkvmerge, app.tools.ffprobe, video_track_id=inputs.encode_track_id)
        if inputs.encode
        else None
    )
    ext, ext_issues = external_tracks(source, inputs.subtitles, inputs.subtitle_languages)
    ext_audio, audio_issues = external_audio_tracks(inputs.audio, mkvmerge)
    return ProbedInputs(inputs, source, encode, ext, ext_issues + audio_issues, ext_audio)


def plan_job(
    rule_set: RuleSet,
    probed: ProbedInputs,
    original_language: str | None = None,
    overrides: Overrides | None = None,
) -> Plan:
    """The rule set's plan, plus what the engine knows about the inputs."""
    inputs = probed.inputs
    if not rule_set.external_audio and probed.external_audio:
        probed = replace(probed, external_audio=[])
    if not rule_set.external_subtitles and probed.external_subs:
        probed = replace(probed, external_subs=[])
    elif rule_set.track_editor:  # the user sets a missing language there (the rule set warns while it's unset)
        probed = replace(probed, issues=[i for i in probed.issues if i.code != "subs.external_name"])
    else:
        probed = replace(probed, external_subs=[t for t in probed.external_subs if t.language != "und"])
    overrides = overrides or Overrides()
    plan = rule_set.plan(probed, original_language, overrides)
    plan.rule_set = rule_set.id
    plan.inputs = inputs
    if probed.encode is not None and plan.encode_path == probed.encode.path:
        plan.encode_video = probed.encode.video
    plan.issues[:0] = probed.issues
    if inputs.encode is not None and (probed.encode is None or probed.encode.video is None):
        track = "a video track" if inputs.encode_track_id is None else f"video track {inputs.encode_track_id}"
        plan.issues.insert(0, Issue(Severity.BLOCK, "input.encode_video", f"{inputs.encode.name} has no {track}"))
    # A subtitle burned into the video leaves the mux, whatever the rule set chose for it.
    marked = burn.picked(probed.source.subs + probed.external_subs, overrides) if inputs.encode is None else []
    if marked:
        plan.burn = marked[0]
        plan.subs = [s for s in plan.subs if track_key(s.source) != track_key(marked[0])]
        plan.issues += burn.issues(marked)
    if inputs.encode is not None and inputs.encode_state is EncodeState.IN_PROGRESS:
        plan.issues.insert(0, Issue(Severity.BLOCK, "pair.encoding", f"{inputs.encode.name} is still encoding"))
    plan.issues += apply_sync(plan, overrides)
    return plan


HIGH_DELAY_MS = 2000  # StaxRip's: a delay beyond it suggests a sync problem


def apply_sync(plan: Plan, overrides: Overrides) -> list[Issue]:
    """Each output audio track's sync correction from its override (for every rule set: it's a correction of the
    source, not a policy), and a warning for a track that ends up further than HIGH_DELAY_MS off the video."""
    issues = []
    for a in plan.audio:
        ov = overrides.tracks.get(track_key(a.source))
        a.sync_ms = (ov.sync_ms or 0) if ov is not None else 0
        delay = a.source.delay_ms + a.sync_ms
        if abs(delay) > HIGH_DELAY_MS:
            issues.append(
                Issue(
                    Severity.WARN,
                    "audio.delay",
                    f"{a.title or a.language}: its delay of {delay:+d} ms against the video is unusually high. "
                    "Check its sync",
                )
            )
    return issues
