"""The FastAPI app: the API under /api, the built Svelte app everywhere else.

create_app() wires the engine to the web: app config, rule sets, the SQLite store,
the job queue (and its worker) and the event hub. Tests pass their own settings
and fake services.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from functools import partial
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from videoforge.core import custom_audio
from videoforge.core.actions import ActionRunner
from videoforge.core.config import AppConfig, load_app_config
from videoforge.core.events import EventBus, JobFinished, NodeOffline, QueueFinished
from videoforge.core.notify import Notifier
from videoforge.core.plan_io import from_json
from videoforge.core.record import QUEUE_EVENTS, QUEUE_EVENTS_MAX, JsonLines, event
from videoforge.core.rule_set import RuleSet
from videoforge.core.video import vs as vsx
from videoforge.core.video.metrics import find_gpu, list_gpus
from videoforge.core.video.preview import Preview
from videoforge.plugins.loader import PluginHost, load_plugins
from videoforge.plugins.manager import PluginManager
from videoforge.plugins.repositories import Repositories
from videoforge.server import managed_presets
from videoforge.server.auth import Auth, AuthGate
from videoforge.server.boundary import BrowserBoundary
from videoforge.server.events import EventHub
from videoforge.server.extract_runner import ExtractRunner
from videoforge.server.index_runner import IndexRunner
from videoforge.server.queue import JobQueue, Services
from videoforge.server.routes import (
    auth as auth_routes,
    config,
    configuration,
    jobs,
    nodes,
    plugins as plugin_routes,
    preset_packs,
    presets,
    profiles,
    queue,
    subs,
    system,
    tools,
    video,
)
from videoforge.server.settings import X265_AVX512, SavedSettings, ServerSettings
from videoforge.server.store import Store

logger = logging.getLogger(__name__)


def create_app(
    settings: ServerSettings | None = None,
    app_config: AppConfig | None = None,
    *,
    rule_sets: Callable[[str], RuleSet] | None = None,
    rule_set_ids: list[str] | None = None,
    services: Services | None = None,
    setup_vapoursynth: bool = True,
) -> FastAPI:
    from videoforge.rule_sets import default_rule_set_id, get_rule_set, rule_set_ids as registered, use_folder

    settings = settings or ServerSettings()
    base = app_config or load_app_config()  # videoforge.toml (+ .local); the Settings page layers over it
    services = services or Services()

    store = Store(settings.db_path)
    file_config = base  # what a reset goes back to
    if restored_base := store.get_setting("configuration_base"):
        base = from_json(AppConfig, restored_base)
    saved = SavedSettings.load(store)
    custom_audio.register(saved.custom_audio, allow_commands=base.allow_commands)  # before any job is planned
    plugin_manager = PluginManager(settings.data_dir)
    plugin_manager.apply_pending()  # before the rule sets: a ZIP can bring one
    use_folder(settings.plugins_dir, saved.disabled_plugins)
    ids = rule_set_ids or registered()
    default = default_rule_set_id(saved.rule_set or base.rule_set, ids)
    cfg = saved.app_config(base, default, x265_avx512=store.get_global(X265_AVX512) is True)
    default_roots = list(settings.roots)
    if saved.roots:
        settings.roots = [Path(r) for r in saved.roots]
    events = EventHub()
    preview = Preview()  # VapourSynth for the preview, in a child process started on first use
    if services.detect_crop is None:
        services.detect_crop = partial(video.source_crop, preview)
    if services.release_preview is None:
        services.release_preview = preview.release
    if services.find_gpu is None and setup_vapoursynth:
        services.find_gpu = find_gpu
        services.list_gpus = list_gpus
    queue_events = JsonLines(settings.data_dir / "logs" / QUEUE_EVENTS, max_bytes=QUEUE_EVENTS_MAX)
    bus = EventBus()  # what runs do, for notifications, actions and plugins
    job_queue = JobQueue(
        cfg,
        rule_sets or get_rule_set,
        store,
        events,
        services,
        settings.probe_workers,
        queue_events=queue_events,
        bus=bus,
        records_dir=settings.records_dir,
    )
    job_queue.index_waits_for_disk = saved.index_waits_for_disk
    job_queue.index_during_video = saved.index_during_video
    job_queue.sample_quality = saved.sample_quality
    job_queue.cvvdp_choice, job_queue.cvvdp_screen = saved.cvvdp_gpu, saved.cvvdp_screen
    job_queue.auto_index = saved.auto_index
    job_queue.auto_crop = saved.auto_crop
    job_queue.name_policies = dict(saved.naming)
    job_queue.sub_sort = saved.sub_sort
    job_queue.custom_audio = list(saved.custom_audio)
    notifier = Notifier(services.send_notification, list(saved.notifications))
    bus.subscribe(notifier.on_event, JobFinished, QueueFinished, NodeOffline, name="notifications")
    actions = ActionRunner(
        list(saved.actions),
        allow_commands=base.allow_commands,
        job_log=job_queue.job_log,
        report=lambda kind, **fields: queue_events.write(event(kind, **fields)),
    )
    bus.subscribe(actions.on_event, JobFinished, QueueFinished, name="actions")
    packs, pack_problems = managed_presets.load_packs(settings.plugins_dir, saved.disabled_plugins)
    defaults_names = tuple(f"{job_queue.rule_sets(pid).name} defaults" for pid in ids)  # a built-in template's name
    changes = store.use_packs(packs, {"template": defaults_names, "video": defaults_names})
    put_back: dict[tuple[str, str], int] = {}  # a plugin's presets are what it ships: say what this start changed
    for change in changes:
        if change["action"] in ("updated", "restored", "took over"):
            key = (change["profile"], change["plugin"])
            put_back[key] = put_back.get(key, 0) + 1
    for (profile_id, plugin), n in put_back.items():
        logger.info("Profile %s: %d %s preset(s) set to what the plugin ships", profile_id, n, plugin)
    plugin_report = load_plugins(settings.plugins_dir, saved.disabled_plugins)
    plugin_settings = plugin_manager.effective_settings(base.plugins, saved.plugin_settings)
    extract_runner = ExtractRunner(events)
    index_runner = IndexRunner(events, job_queue)
    plugins = PluginHost(
        plugin_report, bus, data_dir=settings.plugin_data_dir, settings=plugin_settings, job_log=job_queue.job_log
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        events.bind(asyncio.get_running_loop())
        if setup_vapoursynth:
            vsx.configure(cfg.tools.vs_plugins)
            await asyncio.to_thread(vsx.ensure_vspipe, cfg.tools.vspipe)
        job_queue.load()
        logger.info("Data folder %s, default rule set %s", settings.data_dir, default)
        try:
            yield
        finally:
            logger.info("Shutting down")
            extract_runner.close()
            index_runner.close()
            job_queue.shutdown()
            job_queue.nodes.close()
            notifier.close()
            actions.close()
            plugins.close()
            preview.close()
            store.close()
            queue_events.close()

    app = FastAPI(title="VideoForge", lifespan=lifespan)
    hosts = ["localhost", "127.0.0.1", "::1", *settings.allowed_hosts]
    if settings.host not in {"0.0.0.0", "::"}:  # noqa: S104 (a comparison)
        hosts.append(settings.host)
    auth = Auth(settings.data_dir, settings.port)
    app.add_middleware(AuthGate, auth=auth)  # added first, so it runs after the host and origin checks
    app.add_middleware(BrowserBoundary, hosts=hosts, origins=settings.allowed_origins)
    app.state.auth = auth
    app.state.settings = settings
    app.state.base_config = base
    app.state.file_config = file_config
    app.state.default_roots = default_roots
    app.state.saved = saved
    app.state.restart_for = set()  # settings changed since start that need a restart to take full effect
    app.state.config = cfg
    app.state.store = store
    app.state.events = events
    app.state.queue = job_queue
    app.state.nodes = job_queue.nodes
    app.state.extract = extract_runner
    app.state.batch_index = index_runner
    app.state.notifier = notifier
    app.state.actions = actions
    app.state.plugins = plugins
    app.state.plugin_manager = plugin_manager
    app.state.repositories = Repositories(settings.data_dir)
    app.state.preset_pack_problems = pack_problems  # plugin packs that couldn't be read
    app.state.plugin_settings_at_start = saved.plugin_settings
    app.state.plugin_base_at_start = base.plugins
    app.state.plugins_off_at_start = frozenset(saved.disabled_plugins)
    app.state.preview = preview
    app.state.rule_set_ids = ids
    app.state.default_rule_set = default
    for module in (
        auth_routes,
        jobs,
        queue,
        nodes,
        video,
        subs,
        system,
        config,
        presets,
        configuration,
        preset_packs,
        plugin_routes,
        profiles,
        tools,
    ):
        app.include_router(module.router)
    _mount_frontend(app, settings)
    return app


def _mount_frontend(app: FastAPI, settings: ServerSettings) -> None:
    """Serve frontend/dist; any non-API path falls back to index.html (client-side routes)."""
    dist = settings.frontend_dir
    index = dist / "index.html"
    if not index.is_file():
        return
    if (dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str, request: Request) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404)
        file = (dist / path).resolve()
        if path and file.is_file() and dist.resolve() in file.parents:
            return FileResponse(file)
        # Asked for again each time (the assets it names are hashed), so a new build shows on the next load
        # instead of a cached page naming the last build's.
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
