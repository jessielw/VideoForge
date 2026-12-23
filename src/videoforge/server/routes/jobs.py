"""Jobs: match inputs, add, list, inspect, edit (one or many), duplicate, remove, reorder, re-probe, logs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from videoforge.core import lang, sub_timing
from videoforge.core.execute.mux import MuxSettings
from videoforge.core.execute.process import ToolError
from videoforge.core.job import OutputPolicy, track_order, with_sub_order
from videoforge.core.match_names import shape
from videoforge.core.models import JobInputs, Overrides, SubSort
from videoforge.core.pairing import (
    AUDIO_EXTENSIONS,
    SUB_FORMATS,
    VIDEO_REUSE_CONTAINERS,
    MatchResult,
    learn_patterns,
    match_files,
    match_reason,
    name_language,
    slot_files,
    subtitle_label,
)
from videoforge.core.pipeline import edits
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.probe import ProbeError, mediainfo_report, mkvmerge_identify
from videoforge.core.template import Template
from videoforge.core.video.settings import Crop, EncoderSettings, VideoSettings
from videoforge.core.workdir import plain_work_path, work_dir_size, work_subfolder
from videoforge.server import match_patterns, output_folders, reveal
from videoforge.server.queue import LOG_LINES, Busy, JobQueue, clean_group_name
from videoforge.server.routes.presets import default_template, subs_default
from videoforge.server.views import detail, summary

router = APIRouter(prefix="/api")


def queue_of(request: Request) -> JobQueue:
    return request.app.state.queue


def _entry(q: JobQueue, job_id: str):
    try:
        return q.get(job_id)
    except KeyError:
        raise HTTPException(404, f"No job {job_id}") from None


def _paths(body: dict[str, Any], key: str) -> list[Path]:
    return [Path(p) for p in body.get(key) or []]


def _match(request: Request, body: dict[str, Any]) -> MatchResult:
    q = queue_of(request)
    rule_set = q.rule_sets(body.get("rule_set") or request.app.state.default_rule_set)
    rules = q.app.matching
    sets = slot_files(
        _paths(body, "sources"),
        _paths(body, "encodes"),
        _paths(body, "subtitles") if rule_set.external_subtitles else [],
        _paths(body, "chapters"),
        rules,
    )
    result = match_files(sets, rules, _assign(body), match_patterns.load(request.app.state.store))
    track_ids = body.get("encode_tracks", {})
    if not isinstance(track_ids, dict) or not all(isinstance(path, str) for path in track_ids):
        raise HTTPException(422, "encode_tracks must map video file paths to track IDs")
    tracks = {Path(path): _encode_track_id(value) for path, value in track_ids.items()}
    for job in result.jobs:
        if job.encode is not None:
            job.encode_track_id = tracks.get(job.encode)
    if rule_set.external_subtitles and (languages := _subtitle_languages(body)):
        for job in result.jobs:
            job.subtitle_languages = {
                str(p): languages[p] for p in job.subtitles if p in languages and name_language(p.stem) is None
            }
    return result


def _encode_track_id(value: Any) -> int | None:
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
        raise HTTPException(422, "A video track ID must be a nonnegative integer or null")
    return value


def _assign(body: dict[str, Any]) -> dict[Path, Path | None]:
    """{file: source, or null for no source}: files the user matched by hand in Matched files."""
    assign = body.get("assign") or {}
    if not isinstance(assign, dict) or not all(
        isinstance(k, str) and (v is None or isinstance(v, str)) for k, v in assign.items()
    ):
        raise HTTPException(422, "assign must map file paths to source paths or null")
    return {Path(k): Path(v) if v else None for k, v in assign.items()}


def _subtitle_languages(body: dict[str, Any]) -> dict[Path, str]:
    languages = body.get("subtitle_languages", {})
    if not isinstance(languages, dict) or not all(
        isinstance(path, str) and isinstance(tag, str) and re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*", tag)
        for path, tag in languages.items()
    ):
        raise HTTPException(422, "subtitle_languages must map file paths to language tags")
    return {Path(path): normalized for path, tag in languages.items() if (normalized := lang.normalize(tag)) != "und"}


def _unmatched(result: MatchResult) -> list[Path]:
    left = result.unmatched
    return left.encodes + left.subtitles + left.chapters


@router.post("/match")
def match(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Preview what Add would create from the given files and folders. Each job says how each of its files matched
    (matches: {path: reason}) and, for a guess, what it went on (details: {path: words}). Each unmatched file has
    sources to offer (suggestions: {path: [{source, why, detail}]}); held lists the unmatched files the user set to
    no source, and spare those left out because their source already has one of their kind ({path: source})."""
    result = _match(request, body)
    q = queue_of(request)
    unmatched = _unmatched(result)
    try:
        if "work_subfolder" in body:
            subfolder = work_subfolder(body["work_subfolder"])
        else:
            template = _template(body) or _default_template(request, body)
            subfolder = template.work_subfolder if template else ""
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    location = q.new_work_location(subfolder)

    def files(j: JobInputs) -> list[Path]:
        return [f for f in (j.encode, j.chapters) if f] + j.subtitles

    return {
        "jobs": [
            to_json(j)
            | {
                "existing_id": existing.id if (existing := q._find_source(j.source, location)) else None,
                "existing_status": existing.status if existing else None,
                "subtitle_info": [
                    subtitle_label(p, j.source, result.how.get(p), assigned_language=j.subtitle_languages.get(str(p)))
                    for p in j.subtitles
                ],
                "matches": {str(f): result.how.get(f) or match_reason(f, j.source) for f in files(j)},
                "details": {str(f): result.detail[f] for f in files(j) if f in result.detail},
                # the remembered pattern each "learned" file went by, to forget it
                "patterns": {str(f): shape(f.stem) for f in files(j) if result.how.get(f) == "learned"},
            }
            for j in result.jobs
        ],
        "unmatched": [str(p) for p in unmatched],
        "held": [str(p) for p in unmatched if result.how.get(p) == "manual"],
        "spare": {str(p): str(s) for p, s in result.spare.items()},
        "suggestions": {
            str(p): [{"source": str(s), "why": why, "detail": d} for s, why, d in result.suggestions.get(p, [])]
            for p in unmatched
        },
    }


@router.post("/match/timing")
def match_timing(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{pairs: {subtitle: source}}: whether each text subtitle's last cue fits its source's length (sub_timing).
    Returns {subtitle: {verdict: "late" | "early" | null, last_ms, source_ms}}, leaving out the ones that can't be
    read (image subtitles, no cues, no source length). Reading a source's length is slow on a share: the caller
    asks only when someone looks."""
    pairs = body.get("pairs") or {}
    if not isinstance(pairs, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in pairs.items()):
        raise HTTPException(422, "pairs must map subtitle paths to source paths")
    mkvmerge = queue_of(request).app.tools.mkvmerge
    subs = {Path(s): Path(src) for s, src in pairs.items() if Path(s).suffix.lower() in sub_timing.TEXT_FORMATS}
    with ThreadPoolExecutor(max_workers=4) as pool:
        lasts = dict(zip(subs, pool.map(sub_timing.last_cue_ms, subs), strict=True))
        wanted = sorted({src for s, src in subs.items() if lasts[s] is not None}, key=str)
        lengths = dict(zip(wanted, pool.map(lambda p: sub_timing.source_length_ms(p, mkvmerge), wanted), strict=True))
    out: dict[str, Any] = {}
    for s, src in subs.items():
        last, length = lasts[s], lengths.get(src)
        if last is None or not length:
            continue
        forced = "forced" in subtitle_label(s)["tags"]
        out[str(s)] = {"verdict": sub_timing.verdict(last, length, forced=forced), "last_ms": last, "source_ms": length}
    return out


@router.get("/video-tracks")
def video_tracks(request: Request, path: str) -> list[dict[str, Any]]:
    """Video tracks available for direct reuse from a container."""
    file = Path(path)
    if file.suffix.lower() not in VIDEO_REUSE_CONTAINERS or not file.is_file():
        raise HTTPException(422, "Choose an existing MKV or MP4 video file")
    try:
        found = mkvmerge_identify(file, queue_of(request).app.tools.mkvmerge)
    except (ProbeError, OSError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    tracks = []
    for track in found.get("tracks", []):
        if track["type"] != "video":
            continue
        props = track.get("properties", {})
        tracks.append(
            {
                "id": track["id"],
                "codec": track.get("codec", ""),
                "dimensions": props.get("pixel_dimensions", ""),
                "title": props.get("track_name", ""),
            }
        )
    return tracks


@router.get("/match/patterns")
def list_match_patterns(request: Request) -> list[dict[str, Any]]:
    """Name patterns remembered from sets the user matched by hand (match_patterns), newest first."""
    return [
        {"shape": p.shape, "position": p.position, "example": p.example}
        for p in match_patterns.load(request.app.state.store)
    ]


@router.post("/match/patterns/forget")
def forget_match_patterns(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{shape}: forget that pattern, or every one when shape is left out. Returns {forgotten: count}."""
    shape = body.get("shape")
    if shape is not None and not isinstance(shape, str):
        raise HTTPException(422, "shape must be text")
    return {"forgotten": match_patterns.forget(request.app.state.store, shape)}


def _optional_bool(body: dict[str, Any], key: str) -> bool | None:
    value = body.get(key)
    if value is not None and not isinstance(value, bool):
        raise HTTPException(422, f"{key} must be true or false")
    return value


@router.post("/jobs")
def add_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    q = queue_of(request)
    result = _match(request, body)
    if not result.jobs:
        raise HTTPException(422, "No source matched")
    excluded = body.get("exclude_subtitles") or []
    if not isinstance(excluded, list) or not all(isinstance(p, str) for p in excluded):
        raise HTTPException(422, "exclude_subtitles must be a list of paths")
    drop = set(excluded)  # subtitles unticked in Matched files
    for inputs in result.jobs:
        inputs.subtitles = [p for p in inputs.subtitles if str(p) not in drop]
        inputs.subtitle_languages = {p: tag for p, tag in inputs.subtitle_languages.items() if p not in drop}
    group_name = body.get("group_name") or None  # a queue group for the new jobs, when there are two or more
    if group_name is not None:
        try:
            group_name = clean_group_name(group_name)
        except ValueError as ex:
            raise HTTPException(422, str(ex)) from None
    node = body.get("node")  # the machine they run on, "" for any (left out: the one Settings has)
    if node is not None and (not isinstance(node, str) or (node and q.nodes.find(node) is None)):
        raise HTTPException(422, "node: no such machine")
    template = _template(body) or _default_template(request, body)
    location = q.new_work_location(template.work_subfolder if template else "")
    beside = _optional_bool(body, "output_beside_source") or False  # each job saves in its source's folder
    out_dir = Path(body["output_dir"]) if body.get("output_dir") and not beside else None
    if out_dir is not None:
        request.app.state.store.set_setting("output_dir", str(out_dir))
        _remember_output(request, out_dir)
    added, skipped = q.add(
        result.jobs,
        body.get("rule_set") or request.app.state.default_rule_set,
        original_language=body.get("original_language") or None,
        output_dir=out_dir,
        output_beside_source=beside,
        video=from_json(VideoSettings, body["video"]) if body.get("video") else None,
        encoder=from_json(EncoderSettings, body["encoder"]) if body.get("encoder") else None,
        template=template,
        replace_existing=body.get("replace_existing") or [],
        subs_default=subs_default(request.app.state.store),
        auto_index=_optional_bool(body, "auto_index"),
        auto_crop=_optional_bool(body, "auto_crop"),
        group_name=group_name,
        work_location=location,
        node=node,
    )
    if added:  # sets the user matched by hand teach later batches
        match_patterns.remember(request.app.state.store, learn_patterns(_assign(body), [j.source for j in result.jobs]))
    added_sources = {e.spec.inputs.source for e in added}
    kept = []
    for inputs in result.jobs:
        if inputs.source in added_sources:
            continue
        existing = q._find_source(inputs.source, location)
        kept.append(
            {
                "source": str(inputs.source),
                "id": existing.id if existing else None,
                "name": existing.spec.name if existing else inputs.source.name,
                "status": existing.status if existing else None,
                "reason": f"Existing job is {existing.status}; settings were kept"
                if existing
                else "Source was not added; match again to review it",
            }
        )
    return {
        "added": [e.id for e in added],
        "skipped": skipped,
        "kept": kept,
        # not those the user set to no source: they meant to leave them out
        "unmatched": [str(p) for p in _unmatched(result) if result.how.get(p) != "manual"],
    }


@router.get("/jobs")
def list_jobs(request: Request) -> list[dict[str, Any]]:
    q = queue_of(request)
    groups = q.group_names()
    return [summary(e, groups) for e in q.entries()]


@router.post("/jobs/apply-crop")
def apply_crop(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return queue_of(request).apply_crop(body.get("ids") or [], from_json(Crop, body.get("crop") or {}))


@router.post("/jobs/apply-filters")
def apply_filters(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids, filters}: the filter chain on every job. Each job keeps its own crop and resize."""
    try:
        filters = from_json(VideoSettings, {"filters": body["filters"]}).filters
    except (KeyError, ValueError, TypeError) as ex:
        raise HTTPException(422, f"{type(ex).__name__}: {ex}") from None
    return queue_of(request).apply_filters(body.get("ids") or [], filters)


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str) -> dict[str, Any]:
    q = queue_of(request)
    return detail(_entry(q, job_id), q)


def _template(body: dict[str, Any]) -> Template | None:
    """A template's settings, sent whole (the UI has the user's and each rule set's defaults)."""
    try:
        return from_json(Template, body["template"]) if body.get("template") else None
    except (TypeError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None


def _default_template(request: Request, body: dict[str, Any]) -> Template | None:
    """Jobs added with no settings of their own get the rule set's default template, if it has one."""
    if body.get("video") or body.get("encoder") or "template" in body:
        return None
    return default_template(request.app.state.store, body.get("rule_set") or request.app.state.default_rule_set)


def _changes(body: dict[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if "output_policy" in body:
        changes["output_policy"] = OutputPolicy(body["output_policy"])
    if body.get("template"):
        changes["template"] = _template(body)
    if "video" in body:
        changes["video"] = from_json(VideoSettings, body["video"])
    if "encoder" in body:
        changes["encoder"] = from_json(EncoderSettings, body["encoder"])
    if "overrides" in body:
        changes["overrides"] = from_json(Overrides, body["overrides"])
    if "output_dir" in body:
        changes["output_dir"] = Path(body["output_dir"]) if body["output_dir"] else None
    if "qpf" in body:
        changes["qpf"] = bool(body["qpf"])
    if "mux" in body:
        changes["mux"] = from_json(MuxSettings, body["mux"])
    if body.get("container") is not None:
        changes["container"] = str(body["container"])
    if body.get("rule_set"):
        changes["rule_set"] = body["rule_set"]
    if body.get("label") is not None:
        changes["label"] = str(body["label"])
    if body.get("output_name") is not None:
        changes["output_name"] = str(body["output_name"])
    return changes


def _files(paths: list[str], suffixes: set[str]) -> list[Path]:
    """Files as given, a folder as its files with these suffixes (by name); each must exist."""
    out: list[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            out += sorted(
                (f for f in p.iterdir() if f.is_file() and f.suffix.lower() in suffixes), key=lambda f: f.name.lower()
            )
        elif p.is_file():
            out.append(p)
        else:
            raise HTTPException(422, f"No file {p}")
    return list(dict.fromkeys(out))


def _inputs(current: JobInputs, body: dict[str, Any]) -> JobInputs:
    """The job's inputs with any of subtitles (the whole list), chapters, encode (a path or null) replaced."""

    def one(key: str, old: Path | None) -> Path | None:
        if key not in body:
            return old
        if not body[key]:
            return None
        path = Path(body[key])
        if not path.is_file():
            raise HTTPException(422, f"No file {path}")
        return path

    subs = _files(body["subtitles"], set(SUB_FORMATS)) if "subtitles" in body else current.subtitles
    audio = _files(body["audio"], set(AUDIO_EXTENSIONS)) if "audio" in body else current.audio
    encode = one("encode", current.encode)
    track = current.encode_track_id if encode == current.encode else None
    track = _encode_track_id(body["encode_track_id"]) if "encode_track_id" in body else track
    if track is not None and encode is None:
        raise HTTPException(422, "Choose a video file before selecting its track")
    return JobInputs(
        current.source,
        encode=encode,
        subtitles=subs,
        chapters=one("chapters", current.chapters),
        encode_state=current.encode_state,
        audio=audio,
        subtitle_languages={
            str(p): current.subtitle_languages[str(p)] for p in subs if str(p) in current.subtitle_languages
        },
        encode_track_id=track,
    )


def _remember_output(request: Request, folder: Any) -> None:
    """An output folder set on New jobs or in the queue goes to the front of the saved ones' recent list."""
    if not folder:
        return
    store = request.app.state.store
    saved = output_folders.clean(store.get_setting(output_folders.KEY, []))
    store.set_setting(output_folders.KEY, output_folders.remember(saved, str(folder)))


@router.patch("/jobs/{job_id}")
def update_job(request: Request, job_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Change a job: any of template, video, encoder, overrides, output_dir, output_name, label, qpf, rule_set, mux,
    container, and inputs
    ({subtitles?, audio?: [paths or folders], chapters?: path | null, encode?: path | null, encode_track_id?: int})."""
    q = queue_of(request)
    e = _entry(q, job_id)
    try:
        changes = _changes(body)
        if body.get("inputs") is not None:
            changes["inputs"] = _inputs(e.spec.inputs, body["inputs"])
        e = q.update(job_id, **changes)
    except Busy as ex:
        raise HTTPException(409, str(ex)) from None
    except (KeyError, ValueError, TypeError) as ex:
        raise HTTPException(422, f"{type(ex).__name__}: {ex}") from None
    _remember_output(request, body.get("output_dir"))
    return detail(e, q)


@router.post("/jobs/apply")
def apply_to_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """The same settings on several jobs (a batch): {ids, template?, video?, encoder?, output_dir?, qpf?, mux?,
    container?, original_language?}. A template's auto crop is detected per job afterwards. original_language
    (a tag, or null to read it from each source again) changes only that in each job's track choices."""
    q = queue_of(request)
    body = {k: v for k, v in body.items() if k not in ("overrides", "output_name")}  # these are per job
    original = {}
    if "original_language" in body:
        tag = body["original_language"]
        original["original_language"] = lang.normalize(tag) if tag else None
    updated, skipped = [], []
    for job_id in body.get("ids") or []:
        try:
            q.update(job_id, **_changes(body), **original)  # parsed per job: no settings object is shared
            updated.append(job_id)
        except (Busy, KeyError):
            skipped.append(job_id)
    if updated:
        _remember_output(request, body.get("output_dir"))
    return {"updated": updated, "skipped": skipped}


def _sort_by(body: dict[str, Any]) -> SubSort:
    by = body.get("by")
    if by not in (SubSort.LANGUAGE, SubSort.TITLE):
        raise HTTPException(422, "by: language or title")
    return SubSort(by)


def _track_order(q: JobQueue, e, kind: str, by: SubSort) -> list[str] | None:
    """None for a job not read yet, or whose rule set has no track editor."""
    rule_set = q.rule_set(e)
    if e.probed is None or e.plan is None or not rule_set.track_editor:
        return None
    return track_order(e.spec, e.probed, e.plan, rule_set, kind, by, q.sub_sort)


@router.post("/jobs/{job_id}/track-order")
def job_track_order(request: Request, job_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """The job's audio or subtitle track keys sorted ({kind: "audio" | "sub", by: "language" | "title"}), with
    Settings' languages first; nothing is saved (the track editor saves the order like a drag)."""
    q = queue_of(request)
    kind = body.get("kind", "sub")
    if kind not in ("audio", "sub"):
        raise HTTPException(422, "kind: audio or sub")
    order = _track_order(q, _entry(q, job_id), kind, _sort_by(body))
    if order is None:
        raise HTTPException(409, "This job's tracks can't be sorted: they aren't read yet, or its rule set picks them")
    return {"keys": order}


@router.post("/jobs/sort-subs")
def sort_job_subs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Sort each job's subtitles ({ids, by: "language" | "title"}) with Settings' languages first
    (core.subtitle_order), saved as its output order. A job that's busy, not read yet, or whose rule set has no
    track editor is skipped."""
    q = queue_of(request)
    by = _sort_by(body)
    updated, skipped = [], []
    for job_id in body.get("ids") or []:
        try:
            e = _entry(q, job_id)
            if e.plan is None or (order := _track_order(q, e, "sub", by)) is None:
                skipped.append(job_id)
                continue
            q.update(job_id, overrides=with_sub_order(e.spec, e.plan, order))
            updated.append(job_id)
        except (Busy, HTTPException, KeyError):
            skipped.append(job_id)
    return {"updated": updated, "skipped": skipped}


@router.post("/jobs/node")
def set_node(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids, node}: the machine these jobs run on, "" for any. A running job stays where it is: {updated, skipped}."""
    try:
        return queue_of(request).set_node(body.get("ids") or [], str(body.get("node") or ""))
    except KeyError:
        raise HTTPException(404, "No such machine") from None


@router.post("/jobs/remove")
def remove_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids, work_dirs}: remove jobs (queued, running, indexing or sampling ones stay); with work_dirs, also delete
    their work folders (queue.delete_work_dirs). Returns {removed, deleted, kept}."""
    q = queue_of(request)
    entries = {e.id: e for e in q.entries()}
    removed = q.remove(body.get("ids") or [])
    deleted, kept = q.delete_work_dirs(entries[i] for i in removed) if body.get("work_dirs") else ([], {})
    return {"removed": removed, "deleted": deleted, "kept": kept}


@router.post("/jobs/removal-preview")
def removal_preview(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    q = queue_of(request)
    folders = []
    for job_id in dict.fromkeys(body.get("ids") or []):
        e = _entry(q, job_id)
        error = (  # the jobs queue.remove() keeps
            "Kept with its work folder: the job is queued or running, indexing, or running a test encode or CRF search"
            if e.busy or e.indexing or e.sampling or e.scanning
            else ""
        )
        size = None
        folder = e.spec.cleanup_dir
        try:
            if e.spec.work_location and not plain_work_path(e.spec.work_location.root, folder):
                raise OSError("The work folder is linked to another location")
            size = work_dir_size(e.spec.inputs.source, folder=folder)
        except OSError as ex:
            error = str(ex)
        folders.append({"id": e.id, "path": str(folder), "bytes": size, "error": error})
    return {"folders": folders}


@router.post("/jobs/duplicate")
def duplicate_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids}: a copy of each job right after it, with a label of its own (queue.duplicate). Returns {added}."""
    return {"added": [e.id for e in queue_of(request).duplicate(body.get("ids") or [])]}


@router.post("/jobs/save-files")
def save_job_files(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids}: write each job's file (core/job_file.py) into its folder in the source's work folder, as the job is
    now (a run writes it too, when it starts). Returns {saved: {id: path}}."""
    q = queue_of(request)
    saved = {}
    for job_id in dict.fromkeys(body.get("ids") or []):
        if (path := q.save_job_file(_entry(q, job_id))) is not None:
            saved[job_id] = str(path)
    return {"saved": saved}


@router.post("/jobs/import")
def import_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{paths}: add the jobs saved in job files, exactly as they were. A path is a job file, a job's folder, or a
    source's work folder (`<source>_tmp`: every job in it). Returns {added: [ids], skipped: [{path, reason}]}."""
    added, skipped = queue_of(request).import_jobs(_paths(body, "paths"))
    if not added and not skipped:
        raise HTTPException(422, "No path given")
    return {"added": [e.id for e in added], "skipped": skipped}


@router.post("/jobs/restore")
def restore_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    return {"restored": queue_of(request).restore(body.get("ids") or [])}


@router.delete("/jobs/{job_id}")
def delete_job(request: Request, job_id: str) -> dict[str, Any]:
    q = queue_of(request)
    if not q.remove([job_id]):
        e = _entry(q, job_id)
        raise HTTPException(409, f"{e.spec.name} is queued or running")
    return {"removed": [job_id]}


@router.post("/jobs/reorder")
def reorder_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    q = queue_of(request)
    q.reorder(body.get("ids") or [])
    return {"ids": [e.id for e in q.entries()]}


@router.post("/jobs/{job_id}/reveal")
def reveal_job(request: Request, job_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{target: "output" | "work"}: the file manager opens at the job's output file, or at its work folder (its own
    folder, else the source's work folder, else the source's folder: the first that exists). Only for a browser
    on this machine."""
    if not reveal.local(request):
        raise HTTPException(403, "Show in folder works only in a browser on the computer VideoForge runs on")
    e = _entry(queue_of(request), job_id)
    target = body.get("target")
    if target == "output":
        if not e.state.output or not Path(e.state.output).exists():
            raise HTTPException(404, "The output file isn't there")
        path = Path(e.state.output)
    elif target == "work":
        spec = e.spec
        path = next((p for p in (spec.job_dir, spec.work_dir) if p.is_dir()), spec.inputs.source.parent)
    else:
        raise HTTPException(422, 'target is "output" or "work"')
    try:
        reveal.reveal(path)
    except OSError as ex:
        raise HTTPException(500, f"Couldn't open the file manager: {ex}") from None
    return {"path": str(path)}


def _ids(body: dict[str, Any]) -> list[str]:
    ids = body.get("ids") or []
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise HTTPException(422, "ids must be a list of job ids")
    return ids


@router.post("/jobs/move")
def move_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids, before, group}: the jobs go just before `before` (null: at the end), in queue group `group`
    ("" or null: none). Returns the queue order."""
    q = queue_of(request)
    before, group = body.get("before"), body.get("group") or ""
    if not isinstance(before, str | None) or not isinstance(group, str):
        raise HTTPException(422, "before is a job id or null, group a group id or empty")
    try:
        q.move(_ids(body), before, group)
    except KeyError as ex:
        raise HTTPException(404, str(ex)) from None
    return {"ids": [e.id for e in q.entries()]}


@router.post("/jobs/group")
def group_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """{ids, name}: a new queue group of these jobs, where the first of them is. Returns {group}."""
    try:
        return {"group": queue_of(request).group(_ids(body), body.get("name"))}
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    except KeyError as ex:
        raise HTTPException(404, str(ex)) from None


@router.post("/groups/{group_id}/rename")
def rename_group(request: Request, group_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    try:
        queue_of(request).rename_group(group_id, body.get("name"))
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    except KeyError as ex:
        raise HTTPException(404, str(ex)) from None
    return {"group": group_id}


@router.post("/groups/{group_id}/ungroup")
def ungroup(request: Request, group_id: str) -> dict[str, Any]:
    """The group goes; its jobs stay where they are."""
    try:
        queue_of(request).ungroup(group_id)
    except KeyError as ex:
        raise HTTPException(404, str(ex)) from None
    return {"group": group_id}


@router.post("/jobs/reprobe")
def reprobe_jobs(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    q = queue_of(request)
    ids = body.get("ids") or [e.id for e in q.entries()]
    q.probe([i for i in ids if not q.get(i).running])
    return {"ids": ids}


@router.get("/jobs/{job_id}/commands")
def job_commands(request: Request, job_id: str) -> list[dict[str, Any]]:
    """The command line of every step the job would run (a preview; nothing is started), with the user's edits
    (core/pipeline/edits.py): lines (one per piped command, as the editor shows them), editable (or reason) and,
    for an edited step, generated: VideoForge's own lines."""
    q = queue_of(request)
    e = _entry(q, job_id)
    if e.plan is None:
        raise HTTPException(409, "VideoForge hasn't read the job's tracks yet")
    try:
        built = q.steps(e)
    except (ToolError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    rule_set = q.rule_set(e)
    out = []
    for s in built.steps:
        made = built.edited.get(s.id)
        reason = edits.not_editable(made or s, rule_set)
        out.append(
            {
                "id": s.id,
                "label": s.label,
                "command": s.command_line or "(runs in VideoForge)",
                "lines": edits.command_line(s.argvs),
                "editable": not reason,
                "reason": reason,
                "generated": edits.command_line(made.argvs) if made else None,
            }
        )
    return out


@router.put("/jobs/{job_id}/commands/{step_id}")
def edit_command(request: Request, job_id: str, step_id: str, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Run the user's command(s) for a step: {lines: [one per piped command]}. Until the job's settings change
    that step's command (core/pipeline/edits.py). {warnings: [...]}: what didn't stop it."""
    lines = body.get("lines")
    if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
        raise HTTPException(422, "lines: a list of command lines")
    return {"warnings": _edit(request, job_id, step_id, lines)}


@router.delete("/jobs/{job_id}/commands/{step_id}")
def reset_command(request: Request, job_id: str, step_id: str) -> dict[str, Any]:
    """Go back to VideoForge's command for a step."""
    return {"warnings": _edit(request, job_id, step_id, None)}


@router.delete("/jobs/{job_id}/edits-reset")
def dismiss_edits_reset(request: Request, job_id: str) -> dict[str, Any]:
    """Forget the job's notes of command edits its settings dropped."""
    q = queue_of(request)
    _entry(q, job_id)
    q.dismiss_edits_reset(job_id)
    return {"id": job_id}


def _edit(request: Request, job_id: str, step_id: str, lines: list[str] | None) -> list[str]:
    q = queue_of(request)
    _entry(q, job_id)
    try:
        return q.edit_command(job_id, step_id, lines, allow_commands=request.app.state.base_config.allow_commands)
    except Busy as ex:
        raise HTTPException(409, str(ex)) from None
    except KeyError as ex:
        raise HTTPException(404, str(ex.args[0])) from None
    except (ToolError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None


def _media_files(inputs: JobInputs, output: Path | None) -> list[Path]:
    """The job's files MediaInfo can report on: the source, its encode, added audio and subtitle files, and the
    output a run made."""
    encode = [inputs.encode] if inputs.encode else []
    made = [output] if output else []
    return [inputs.source, *encode, *inputs.audio, *inputs.subtitles, *made]


@router.get("/jobs/{job_id}/mediainfo")
def job_mediainfo(request: Request, job_id: str, path: str | None = None) -> dict[str, Any]:
    """MediaInfo's text report of one of the job's files (the source when no path is given)."""
    e = _entry(queue_of(request), job_id)
    files = _media_files(e.spec.inputs, e.state.output)
    target = files[0] if path is None else next((f for f in files if str(f) == path), None)
    if target is None:
        raise HTTPException(404, "Not one of this job's files")
    if not target.is_file():
        raise HTTPException(404, f"Can't find {target}")
    try:
        return {"path": str(target), "text": mediainfo_report(target)}
    except Exception as ex:  # pymediainfo raises plain errors (no library, unreadable file)
        raise HTTPException(422, f"MediaInfo couldn't read {target.name}: {ex}") from None


@router.get("/jobs/{job_id}/log")
def job_log(request: Request, job_id: str, tail: int = LOG_LINES) -> dict[str, Any]:
    e = _entry(queue_of(request), job_id)
    return {"lines": list(e.log)[-tail:]}


@router.get("/jobs/{job_id}/steps")
def job_steps(request: Request, job_id: str) -> list[dict[str, Any]]:
    """The last run's steps: command line, status, exit code, time, error and output lines."""
    q = queue_of(request)
    return q.step_output(_entry(q, job_id))


@router.get("/jobs/{job_id}/log-snapshot")
def log_snapshot(request: Request, job_id: str) -> dict[str, Any]:
    q = queue_of(request)
    return q.log_snapshot(_entry(q, job_id))
