"""The Settings page: tool paths (with each tool found and its version), folder-browser roots,
the default rule set, whether batch indexing waits for an encode on the same disk, where
notifications go (Apprise URLs, each with the events it wants), the actions run after a job or the
queue ends, and which plugins load.

Changes are saved in the store (layered over videoforge.toml) and applied at once: new
jobs, probes and runs use them. Switching a plugin on or off takes effect on the next start.
"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import asdict, fields
import os
from pathlib import Path
import subprocess
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from videoforge.core import custom_audio
from videoforge.core.actions import ACTION_LABELS, JOB_TOKENS, QUEUE_TOKENS, Action
from videoforge.core.config import PROJECT_ROOT, tools_dir, with_tools
from videoforge.core.custom_audio import TOOL_MACROS, CustomAudioEncoder
from videoforge.core.execute.audio import AUDIO_MACROS, ENCODES, AudioEncode, audio_macros
from videoforge.core.execute.control import Priority
from videoforge.core.macros import expand
from videoforge.core.models import AudioCodec, AudioTrack, Layout, PlannedAudio
from videoforge.core.naming import NamePolicy
from videoforge.core.notify import DEFAULT_EVENTS, EVENT_LABELS, Destination
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.subtitle_order import MAX_SUBS_FIRST, load_first
from videoforge.core.template_io import check_settings
from videoforge.core.tools import (
    TOOL_NAMES,
    TOOLS,
    ToolCheck,
    ToolStatus,
    check,
    detect,
    missing_for_encodes,
    x265_avx512,
)
from videoforge.core.video import options as video_options, vs as vsx
from videoforge.core.video.metrics import Screen
from videoforge.core.video.settings import Encoder
from videoforge.plugins.loader import describe as describe_plugins
from videoforge.rule_sets import default_rule_set_id
from videoforge.server.concurrency import Concurrency
from videoforge.server.settings import (
    MAX_PARALLEL_AUDIO,
    WORK_ROOT,
    X265_AVX512,
    Appearance,
    SavedSettings,
)

router = APIRouter(prefix="/api/config")
RESTART_FOR: dict[str, str] = {  # setting -> why VideoForge needs a restart for it
    "plugins": "Plugins switched on or off load (or stop loading) when VideoForge starts again.",
    "configuration": "Imported plugin settings take effect when VideoForge starts again.",
    "profile": "This profile's plugin settings take effect when VideoForge starts again.",
    "plugin_files": "Installed, replaced or removed plugins take effect when VideoForge starts again.",
    "plugin_settings": "Plugin settings take effect when VideoForge starts again.",
}


def _state(request: Request) -> dict[str, Any]:
    s = request.app.state
    saved: SavedSettings = s.saved
    base_tools, tools = asdict(s.base_config.tools), asdict(s.config.tools)
    ids = s.rule_set_ids
    rule_sets = s.queue.rule_sets
    # the macros whose value is the same for every job (the macros page shows it)
    fixed = {t: tools[t] for t in TOOL_MACROS} | {"tools_dir": str(tools_dir()), "app_dir": str(PROJECT_ROOT)}
    return {
        "tools": [
            {
                "name": t.name,
                "label": t.label,
                "purpose": t.purpose,
                "folder": t.folder,
                "path": tools[t.name],
                "default": base_tools[t.name],
                "custom": saved.tools.get(t.name),
            }
            for t in TOOLS
        ],
        "x265_avx512": s.config.x265_avx512,
        "concurrency": s.queue.concurrency.model_dump(),
        "roots": [str(r) for r in s.settings.roots],
        "roots_custom": saved.roots is not None,
        "default_roots": [str(r) for r in s.default_roots],
        "rule_set": s.default_rule_set,
        "rule_set_default": default_rule_set_id(s.base_config.rule_set, ids),
        "rule_sets": [{"id": pid, "name": rule_sets(pid).name} for pid in ids],
        "restart": [RESTART_FOR[n] for n in sorted(s.restart_for)],
        "index_waits_for_disk": saved.index_waits_for_disk,
        "index_during_video": saved.index_during_video,
        "sample_quality": saved.sample_quality,
        "cvvdp_gpu": saved.cvvdp_gpu,
        "cvvdp_screen": saved.cvvdp_screen,
        "auto_index": saved.auto_index,
        "auto_crop": saved.auto_crop,
        "naming": {pid: to_json(p) for pid, p in saved.naming.items()},
        "subs_first": saved.subs_first,
        "subs_kinds": saved.subs_kinds,
        "appearance": to_json(saved.appearance),
        "parallel_audio": s.config.parallel_audio,
        "parallel_audio_default": s.base_config.parallel_audio,
        "delete_work_dir": s.config.delete_work_dir,
        "delete_work_dir_default": s.base_config.delete_work_dir,
        WORK_ROOT: s.store.get_global(WORK_ROOT),
        "encoder_priority": s.config.encoder_priority,
        "encoder_priority_default": s.base_config.encoder_priority,
        "tool_priority": s.config.tool_priority,
        "tool_priority_default": s.base_config.tool_priority,
        "priorities": [p.value for p in Priority],
        "records_dir": str(s.settings.records_dir),
        "data_dir": str(s.settings.data_dir),
        "notifications": [d.to_json() for d in saved.notifications],
        "notification_events": [
            {"id": e.value, "label": label, "default": e in DEFAULT_EVENTS} for e, label in EVENT_LABELS.items()
        ],
        "actions": [a.to_json() for a in saved.actions],
        "action_kinds": [{"id": k.value, "label": label} for k, label in ACTION_LABELS.items()],
        "action_tokens": {"job": JOB_TOKENS, "queue": QUEUE_TOKENS},
        "allow_commands": s.base_config.allow_commands,
        "custom_audio": [e.to_json() for e in saved.custom_audio],
        "custom_audio_problems": {
            e.id: e.problems(allow_commands=s.base_config.allow_commands) for e in saved.custom_audio
        },
        "audio_macros": [
            {"token": d.token, "help": d.help, "list": d.list, "value": fixed.get(d.name)} for d in AUDIO_MACROS
        ],
        "custom_audio_tools": [f"%{t}%" for t in TOOL_MACROS],
        "plugins": describe_plugins(s.plugins.report, saved.disabled_plugins) | {"folder": str(s.settings.plugins_dir)},
    }


@router.get("")
def get_config(request: Request) -> dict[str, Any]:
    return _state(request)


@router.put("")
def put_config(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Change any of: tools ({name: path, or "" / null for the default}), roots (a list, or null
    for every drive), rule_set (an id, or null for videoforge.toml's), index_waits_for_disk (bool),
    index_during_video (bool: with index_waits_for_disk, a job still goes while the encode only encodes video),
    sample_quality (bool: a test encode measures its SSIMULACRA2, XPSNR and CVVDP),
    cvvdp_gpu (the name of the GPU that measures CVVDP, or "" / null for the fastest), cvvdp_screen (what it looks at the picture on: "monitor" or "tv"), x265_avx512 (bool: shared by profiles),
    auto_index (bool: new jobs are indexed once probed), auto_crop (bool: and their crop detected),
    naming ({rule set id: {file_name, title}}, each "template", "on" or "off": the name template's switches a job
    takes with a template or its rule set's defaults; the whole map),
    parallel_audio (audio encodes at once beside the video, 0 to MAX_PARALLEL_AUDIO; null for videoforge.toml's),
    delete_work_dir (bool: delete a done job's work folder; null for videoforge.toml's),
    work_root (absolute folder for new jobs and batch indexes, shared by profiles, or null),
    encoder_priority / tool_priority (a Priority; null for videoforge.toml's),
    notifications (the whole list: [{name, url, enabled, events}]), actions (the whole list:
    [{name, kind, target, enabled, events, overwrite}]), disabled_plugins (plugin ids),
    custom_audio (the whole list of custom audio encoders: core.custom_audio.CustomAudioEncoder as JSON),
    subs_first (language tags the subtitle sort puts first, in order; the whole list),
    subs_kinds (bool: the subtitle sort puts a language's tracks forced, full, SDH, commentary),
    appearance ({mode, palette, radius, density, accent, oled}: the whole look; null for the default)."""
    s = request.app.state
    saved: SavedSettings = s.saved
    concurrency = None
    if "concurrency" in body:
        try:
            concurrency = Concurrency.model_validate(body["concurrency"])
        except ValueError as ex:
            raise HTTPException(422, str(ex)) from None
    if X265_AVX512 in body and not isinstance(body[X265_AVX512], bool):
        raise HTTPException(422, "x265_avx512: true or false")
    work_root = _work_root(body[WORK_ROOT]) if WORK_ROOT in body else None
    tools = dict(saved.tools)
    for name, path in (body.get("tools") or {}).items():
        if name not in TOOL_NAMES:
            raise HTTPException(422, f"Unknown tool {name!r}")
        if path and str(path).strip():
            tools[name] = str(path).strip()
        else:
            tools.pop(name, None)
    roots = saved.roots
    if "roots" in body:
        roots = [str(r).strip() for r in body["roots"] if str(r).strip()] if body["roots"] is not None else None
        missing = [r for r in roots or [] if not os.path.isdir(r)]
        if missing:
            raise HTTPException(422, "Not a folder: " + ", ".join(missing))
        roots = roots or None
    rule_set = saved.rule_set
    if "rule_set" in body:
        rule_set = body["rule_set"] or None
        if rule_set is not None and rule_set not in s.rule_set_ids:
            raise HTTPException(422, f"The rule set {rule_set!r} isn't installed")
    waits = bool(body["index_waits_for_disk"]) if "index_waits_for_disk" in body else saved.index_waits_for_disk
    during_video = bool(body["index_during_video"]) if "index_during_video" in body else saved.index_during_video
    quality = bool(body["sample_quality"]) if "sample_quality" in body else saved.sample_quality
    gpu = saved.cvvdp_gpu
    if "cvvdp_gpu" in body:
        gpu = body["cvvdp_gpu"] or ""
        if not isinstance(gpu, str) or len(gpu) > 300:
            raise HTTPException(422, "cvvdp_gpu: a GPU's name, or null for the fastest")
    screen = body.get("cvvdp_screen", saved.cvvdp_screen)
    if screen not in tuple(Screen):
        raise HTTPException(422, f"cvvdp_screen: one of {', '.join(Screen)}")
    index = bool(body["auto_index"]) if "auto_index" in body else saved.auto_index
    crop = bool(body["auto_crop"]) if "auto_crop" in body else saved.auto_crop
    naming = saved.naming
    if "naming" in body:
        naming = _naming(body["naming"])
    parallel = saved.parallel_audio
    if "parallel_audio" in body:
        parallel = body["parallel_audio"]
        if parallel is not None and (
            not isinstance(parallel, int) or isinstance(parallel, bool) or not 0 <= parallel <= MAX_PARALLEL_AUDIO
        ):
            raise HTTPException(422, f"parallel_audio: a whole number from 0 to {MAX_PARALLEL_AUDIO}")
    delete_work = saved.delete_work_dir
    if "delete_work_dir" in body:
        delete_work = body["delete_work_dir"]
        if delete_work is not None and not isinstance(delete_work, bool):
            raise HTTPException(422, "delete_work_dir: true, false or null")
    priorities = {}
    for key in ("encoder_priority", "tool_priority"):
        priorities[key] = getattr(saved, key)
        if key in body:
            if body[key] is not None and body[key] not in tuple(Priority):
                raise HTTPException(422, f"{key}: one of {', '.join(Priority)}, or null")
            priorities[key] = None if body[key] is None else Priority(body[key])
    destinations = saved.notifications
    if "notifications" in body:
        try:
            destinations = [Destination.from_json(d) for d in body["notifications"] or []]
        except (ValueError, TypeError, AttributeError) as ex:
            raise HTTPException(422, str(ex)) from None

    actions = saved.actions
    if "actions" in body:
        try:
            actions = [Action.from_json(a) for a in body["actions"] or []]
        except (ValueError, TypeError, AttributeError) as ex:
            raise HTTPException(422, str(ex)) from None
    custom = saved.custom_audio
    if "custom_audio" in body:
        custom = _custom_audio(body["custom_audio"], s.base_config.allow_commands)
    subs_first = saved.subs_first
    if "subs_first" in body:
        value = body["subs_first"]
        if not isinstance(value, list) or any(not isinstance(t, str) for t in value) or len(value) > MAX_SUBS_FIRST:
            raise HTTPException(422, f"subs_first: a list of up to {MAX_SUBS_FIRST} language tags")
        subs_first = load_first(value)
    kinds = bool(body["subs_kinds"]) if "subs_kinds" in body else saved.subs_kinds
    appearance = saved.appearance
    if "appearance" in body:
        try:
            check_settings(Appearance | None, body["appearance"], "appearance")
        except ValueError as ex:
            raise HTTPException(422, str(ex)) from None
        appearance = from_json(Appearance | None, body["appearance"])
    disabled = saved.disabled_plugins
    if "disabled_plugins" in body:
        disabled = sorted({str(i) for i in body["disabled_plugins"] or []})

    new = SavedSettings(
        tools,
        roots,
        rule_set,
        waits,
        destinations,
        actions,
        disabled,
        parallel,
        delete_work,
        plugin_settings=saved.plugin_settings,
        sample_quality=quality,
        cvvdp_gpu=gpu,
        cvvdp_screen=Screen(screen),
        auto_index=index,
        auto_crop=crop,
        index_during_video=during_video,
        naming=naming,
        custom_audio=custom,
        subs_first=subs_first,
        subs_kinds=kinds,
        appearance=appearance,
        **priorities,
    )
    new.save(s.store)
    if concurrency is not None:
        s.queue.set_concurrency(concurrency)
    if X265_AVX512 in body:
        s.store.set_global(X265_AVX512, body[X265_AVX512])
    if WORK_ROOT in body:
        s.store.set_global(WORK_ROOT, work_root)
    apply_settings(request, new)
    return _state(request)


def _work_root(value: Any) -> str | None:
    if value is None or isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, str):
        raise HTTPException(422, "Enter an absolute work folder path")
    try:
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            raise ValueError("Enter an absolute work folder path")
        path = path.resolve()
        if path.exists() and not path.is_dir():
            raise ValueError("The work folder path points to a file")
    except (OSError, RuntimeError, ValueError) as ex:
        raise HTTPException(422, str(ex)) from None
    return str(path)


def _custom_audio(value: Any, allow_commands: bool) -> list[CustomAudioEncoder]:
    if not isinstance(value, list):
        raise HTTPException(422, "custom_audio: a list of custom audio encoders")
    try:
        encoders = [CustomAudioEncoder.from_json(e) for e in value]
    except ValueError as ex:
        raise HTTPException(422, str(ex)) from None
    if problems := custom_audio.check(encoders, allow_commands=allow_commands):
        raise HTTPException(422, "; ".join(problems))
    return encoders


def _naming(value: Any) -> dict[str, NamePolicy]:
    """The naming map as sent: {rule set id: {file_name, title}}; a policy left as the templates say is dropped."""
    keys = {f.name for f in fields(NamePolicy)}
    if not isinstance(value, dict) or any(not isinstance(p, dict) or p.keys() - keys for p in value.values()):
        raise HTTPException(422, "naming: {rule set id: {file_name, title}}")
    try:
        policies = {str(pid): from_json(NamePolicy, p) for pid, p in value.items()}
    except ValueError:
        raise HTTPException(422, "naming: each of file_name and title is template, on or off") from None
    return {pid: p for pid, p in policies.items() if p != NamePolicy()}


def apply_settings(request: Request, new: SavedSettings) -> None:
    """Apply validated, persisted settings to the running services."""
    s = request.app.state
    before = s.config.tools
    s.saved = new
    s.queue.set_index_waits_for_disk(new.index_waits_for_disk, new.index_during_video)
    s.queue.set_sample_quality(new.sample_quality)
    s.queue.cvvdp_choice, s.queue.cvvdp_screen = new.cvvdp_gpu, new.cvvdp_screen
    s.queue.auto_index = new.auto_index
    s.queue.auto_crop = new.auto_crop
    s.queue.name_policies = dict(new.naming)
    s.queue.sub_sort = new.sub_sort
    s.notifier.destinations = new.notifications
    s.actions.actions = new.actions
    s.actions.allow_commands = s.base_config.allow_commands
    custom_before = dict(ENCODES.custom)
    custom_audio.register(new.custom_audio, allow_commands=s.base_config.allow_commands)
    s.queue.custom_audio = list(new.custom_audio)
    if frozenset(new.disabled_plugins) != s.plugins_off_at_start:
        s.restart_for.add("plugins")
    else:
        s.restart_for.discard("plugins")
    if new.plugin_settings != s.plugin_settings_at_start:
        s.restart_for.add("plugin_settings")
    else:
        s.restart_for.discard("plugin_settings")
    s.default_rule_set = default_rule_set_id(new.rule_set or s.base_config.rule_set, s.rule_set_ids)
    cfg = new.app_config(s.base_config, s.default_rule_set, x265_avx512=s.store.get_global(X265_AVX512) is True)
    s.config = cfg
    s.queue.app = cfg  # new probes and runs use it; a running job keeps the one it started with
    s.settings.roots = [Path(r) for r in new.roots] if new.roots else list(s.default_roots)
    if cfg.tools != before or ENCODES.custom != custom_before:
        s.queue.replan_all()  # an encode whose tool went missing (or came back) blocks (or unblocks)
    if cfg.tools.vs_plugins != before.vs_plugins:
        vsx.configure(cfg.tools.vs_plugins)  # vspipe runs inherit it from now on
        request.app.state.preview.restart("The VapourSynth plugin folder changed")  # ... and the next preview worker
    if cfg.tools.vspipe != before.vspipe:
        with suppress(Exception):  # a broken vspipe shows in the tools check
            vsx.ensure_vspipe(cfg.tools.vspipe)


@router.post("/notifications/test")
def test_notification(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Send a test message to an Apprise URL (saved or not): {ok}, or 400 with why it didn't go."""
    url = str(body.get("url") or "").strip()
    if not url:
        raise HTTPException(422, "No Apprise URL to test")
    error = request.app.state.notifier.test(url)
    if error:
        raise HTTPException(400, error)
    return {"ok": True}


def _limits(e: AudioEncode) -> dict[str, Any]:
    """The layouts and bitrates an encode takes."""
    return {
        "layouts": [str(x) for x in e.layouts],
        "bitrates": None if e.bitrates is None else {str(c): k for c, k in e.bitrates.items()},
        "bitrate_choices": list(e.bitrate_choices),
        "bitrate_range": e.bitrate_range,
        "per_channel_max": e.per_channel_max,
        "layout_rates": {lay: list(rates) for lay, rates in (e.layout_rates or {}).items()},
    }


def _modes(e: AudioEncode) -> list[dict[str, Any]]:
    """The option values that change the layouts and bitrates (AudioEncode.configured: DDP's Blu-ray mode,
    the 7.1 Atmos modes), each with what it takes."""
    return [
        {"key": o.key, "value": value, **_limits(c)}
        for o in e.options
        for value, _ in o.choices
        if (c := e.configured({o.key: value})) is not e
    ]


@router.get("/encoders")
def encoders(request: Request) -> list[dict[str, Any]]:
    """The audio encodes (execute.audio.ENCODES) for the track editor: layouts, bitrates (and those of each mode),
    and the tools each one is missing ([] = it can run)."""
    missing = missing_for_encodes(request.app.state.config.tools)
    return [
        {
            "id": e.action.value,
            "label": e.label,
            "codec": e.codec.value,
            **_limits(e),
            "vbr_default": e.vbr_default,
            "default_max": str(e.default_max) if e.default_max else None,
            "adds_no_speakers": e.adds_no_speakers,
            "upmixes_50": e.upmixes_50,
            "modes": _modes(e),
            "missing": missing[e.action],
            "options": [
                {
                    "key": o.key,
                    "label": o.label,
                    "default": o.default,
                    "help": o.help,
                    "choices": [{"value": v, "label": lab} for v, lab in o.choices],
                    "range": list(o.range) if o.range else None,
                    "step": 1 if o.int_range else 0.1,
                    "when": {"key": o.when[0], "value": o.when[1]} if o.when else None,
                }
                for o in e.options
            ],
        }
        for e in ENCODES.values()
    ]


@router.post("/custom-audio/preview")
def preview_custom_audio(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """A custom audio encoder's commands (not saved) for a sample track: a 7.1 TrueHD source's audio 2, at the
    encoder's default layout, bitrate and options. {problems: [...], commands: [one line each]}."""
    try:
        encoder = CustomAudioEncoder.from_json(body)
    except ValueError as ex:
        return {"problems": [str(ex)], "commands": []}
    if problems := encoder.problems(allow_commands=request.app.state.base_config.allow_commands):
        return {"problems": problems, "commands": []}
    enc = encoder.encode()
    source = AudioTrack(
        id=2, index=1, codec=AudioCodec.TRUEHD, layout=Layout(7, 1), language="en", sample_rate=48000, bit_depth=24
    )
    layout = enc.default_layout(source.layout)
    options, _ = enc.resolve_options({})
    planned = PlannedAudio(
        source=source,
        action=enc.action,
        out_codec=enc.codec,
        out_layout=layout,
        out_atmos=False,
        bitrate_kbps=enc.default_bitrate(layout),
        upmix_50=False,
        language="en",
        title="",
        default=True,
        options=options,
    )
    folder = Path("<job folder>")
    values = audio_macros(
        planned,
        Path("<source>.mkv"),
        folder / f"audio0_en{enc.suffix}",
        folder,
        request.app.state.config.tools,
        encode=enc,
    )
    try:
        argvs = [expand(t, values) for t in enc.templates]
    except ValueError as ex:
        return {"problems": [str(ex)], "commands": []}
    return {"problems": [], "commands": [subprocess.list2cmdline(a) for a in argvs]}


@router.get("/video-options/{encoder}")
def encoder_options(request: Request, encoder: Encoder) -> dict[str, Any]:
    """The option names a video encoder takes, from its own help (the Encoder tab's suggestions and checks):
    [] when the encoder isn't found or lists none."""
    known = video_options.known_options(encoder, request.app.state.config.tools)
    return {
        "dashes": video_options.dashes(encoder),
        "options": [{"name": k, "help": v} for k, v in sorted(known.items())],
    }


@router.get("/cvvdp")
def cvvdp(request: Request) -> dict[str, Any]:
    """The GPU quality scores measure CVVDP on (`gpu`), or "" and why not (`error`), and the ones to pick from
    (`gpus`: name, and software for one that's the CPU); `screen`: what it looks at the picture on."""
    queue = request.app.state.queue
    found = queue.cvvdp_gpu()
    gpus = [{"name": g.name, "software": g.software} for g in queue.cvvdp_gpus()]
    return {"gpu": found.name, "error": found.error, "gpus": gpus, "screen": queue.cvvdp_screen}


@router.get("/tools")
def tool_checks(request: Request) -> list[dict[str, Any]]:
    """Each tool: found or not, and its version (runs every tool's version command)."""
    tools = request.app.state.config.tools
    return [_tool_report(c, tools.x265) for c in detect(tools)]


@router.post("/tools/check")
def check_path(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
    """Check one tool at a path that isn't saved yet (the Test button)."""
    name, path = body.get("name"), str(body.get("path") or "").strip()
    info = next((t for t in TOOLS if t.name == name), None)
    if info is None:
        raise HTTPException(422, f"Unknown tool {name!r}")
    resolved = getattr(with_tools(request.app.state.base_config, {info.name: path}).tools, info.name) if path else ""
    return _tool_report(check(info, resolved), resolved)


def _tool_report(result: ToolCheck, x265_path: str) -> dict[str, Any]:
    report = to_json(result)
    if result.name == "x265" and result.status is ToolStatus.OK:
        report["avx512"] = x265_avx512(x265_path)
    return report
