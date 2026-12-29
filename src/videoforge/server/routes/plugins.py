"""Plugin management endpoints. ZIP validation and inventory never import plugin code."""

from dataclasses import replace as replace_settings
import json
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from videoforge.plugins import catalog as plugin_catalog
from videoforge.plugins.index import IndexProblem
from videoforge.plugins.manager import MAX_ZIP_BYTES, Package, PluginConflict, read_package
from videoforge.plugins.manifest import PluginError
from videoforge.plugins.repositories import as_public
from videoforge.server.routes.config import _state, apply_settings

router = APIRouter(prefix="/api/plugins")


def _identified(body: dict) -> tuple[str, dict]:
    """Keep arbitrary plugin ids out of URLs: names such as event_logger match privacy filters."""
    pid = body.get("id")
    if not isinstance(pid, str) or not pid:
        raise HTTPException(422, "id must be a non-empty plugin id")
    return pid, {key: value for key, value in body.items() if key != "id"}


@router.put("/enabled")
def set_enabled(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    _allowed(request)
    pid, values = _identified(body)
    return enable(request, pid, values)


@router.put("/settings")
def set_settings(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    _allowed(request)
    pid, values = _identified(body)
    return save_settings(request, pid, values)


@router.post("/remove")
def remove_identified(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    _allowed(request)
    pid, values = _identified(body)
    if set(values) != {"revision"} or not isinstance(values["revision"], str):
        raise HTTPException(422, "revision must be the plugin revision from its details")
    return remove(request, pid, values["revision"])


def _allowed(request: Request) -> None:
    if not request.app.state.settings.can_manage_plugins:
        raise HTTPException(
            403,
            "Installing and removing plugins is off on this server. "
            "Tick Allow plugin changes from the page in the Windows tray, or start VideoForge with --plugin-management",
        )


def _inventory(request: Request) -> dict:
    s = request.app.state
    try:
        result: dict[str, Any] = s.plugin_manager.inventory(
            s.plugins, s.saved.disabled_plugins, s.base_config.plugins, s.saved.plugin_settings
        )
    except (PluginError, OSError) as ex:
        result = {"folder": str(s.settings.plugins_dir), "items": [], "failures": [str(ex)]}
    for item in result["items"]:  # the switch as this run started: the page says "on next start" only for a change
        item["enabled_at_start"] = item["id"] not in s.plugins_off_at_start
    return result | {"management_enabled": s.settings.can_manage_plugins, "restart": _state(request)["restart"]}


def _error(ex: Exception) -> HTTPException:
    return HTTPException(409 if isinstance(ex, PluginConflict) else 422, str(ex))


async def _zip(request: Request) -> bytes:
    _allowed(request)
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_ZIP_BYTES:
            raise HTTPException(413, "Plugin ZIP files must be 50 MiB or smaller")
    return bytes(raw)


@router.get("")
def inventory(request: Request) -> dict:
    return _inventory(request)


@router.post("/preview")
async def preview(request: Request) -> dict:
    raw = await _zip(request)

    def inspect() -> dict:
        try:
            result = request.app.state.plugin_manager.preview(read_package(raw))
            # Password defaults should not be displayed in the browser.
            for setting in result["plugin"]["settings"]:
                if setting["type"] == "password":
                    setting["default"] = None
            if result["current"]:
                for setting in result["current"]["settings"]:
                    if setting["type"] == "password":
                        setting["default"] = None
            return result
        except (PluginError, OSError) as ex:
            raise _error(ex) from None

    return await run_in_threadpool(inspect)


def _stage(request: Request, package: Package, revision: str, *, replace: bool, repository: str = "") -> dict:
    s = request.app.state
    s.plugin_manager.stage_install(package, revision, replace=replace, repository=repository)
    if not replace and package.manifest.id in s.saved.disabled_plugins:
        new = replace_settings(
            s.saved, disabled_plugins=[p for p in s.saved.disabled_plugins if p != package.manifest.id]
        )
        new.save(s.store)
        apply_settings(request, new)
    s.restart_for.add("plugin_files")
    return _inventory(request)


@router.post("/import")
async def install(request: Request, revision: str, replace: bool = False) -> dict:
    raw = await _zip(request)

    def stage() -> dict:
        try:
            return _stage(request, read_package(raw), revision, replace=replace)
        except (PluginError, OSError) as ex:
            raise _error(ex) from None

    return await run_in_threadpool(stage)


def _texts(body: dict, *keys: str) -> list[str]:
    if set(body) != set(keys) or any(not isinstance(body[key], str) for key in keys):
        raise HTTPException(422, f"Expected {', '.join(keys)} as text")
    return [body[key] for key in keys]


@router.get("/catalog")
def catalog(request: Request, fresh: bool = False) -> dict:
    """The repositories and what they offer. Reads them, unless that was done in the last hour."""
    s = request.app.state
    if fresh:
        _allowed(request)
    try:
        reads, rows = plugin_catalog.catalog(s.plugin_manager, s.repositories, fresh=fresh)
    except (PluginError, IndexProblem, OSError) as ex:
        raise _error(ex) from None
    return {"repositories": [as_public(read) for read in reads], "plugins": [row.public() for row in rows]}


@router.get("/updates")
def updates(request: Request) -> list[dict]:
    """Installed plugins with a newer version, for the app-wide notice. Reads the repositories at most once a
    day, and not at all where nobody could install the update."""
    s = request.app.state
    if not s.settings.can_manage_plugins:
        return []
    try:
        return [row.public() for row in plugin_catalog.updates(s.plugin_manager, s.repositories)]
    except (PluginError, IndexProblem, OSError) as ex:
        raise _error(ex) from None


@router.post("/catalog/install")
def install_from_catalog(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    """Fetch the version somebody agreed to and stage it, as a ZIP chosen by hand is."""
    _allowed(request)
    repository, pid, version = _texts(body, "repository", "id", "version")
    s = request.app.state
    try:
        package = plugin_catalog.fetch(s.plugin_manager, s.repositories, repository, pid, version)
        with s.plugin_manager.lock:
            current = s.plugin_manager.preview(package)
            return _stage(
                request, package, current["revision"], replace=bool(current["current"]), repository=repository
            )
    except (PluginError, IndexProblem, OSError) as ex:
        raise _error(ex) from None


@router.post("/repositories")
def add_repository(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    """Add a repository, or give one another token."""
    _allowed(request)
    url, token = _texts(body, "url", "token")
    try:
        request.app.state.repositories.add(url, token)
    except (IndexProblem, OSError) as ex:
        raise _error(ex) from None
    return catalog(request)


@router.post("/repositories/remove")
def remove_repository(request: Request, body: dict = Body(...)) -> dict:  # noqa: B008
    _allowed(request)
    (url,) = _texts(body, "url")
    try:
        request.app.state.repositories.remove(url)
    except (IndexProblem, OSError) as ex:
        raise _error(ex) from None
    return catalog(request)


@router.delete("/{pid}")
def remove(request: Request, pid: str, revision: str) -> dict:
    _allowed(request)
    s = request.app.state
    try:
        s.plugin_manager.stage_remove(pid, revision)
    except (PluginError, OSError) as ex:
        raise _error(ex) from None
    s.restart_for.add("plugin_files")
    return _inventory(request)


@router.put("/{pid}/settings")
def save_settings(request: Request, pid: str, body: dict = Body(...)) -> dict:  # noqa: B008
    """Patch declared values; reset lists override keys to delete. Omitted passwords are preserved."""
    _allowed(request)
    s = request.app.state
    try:
        if set(body) - {"values", "reset"}:
            raise PluginError("Expected values and optional reset keys")
        values, reset = body.get("values", {}), body.get("reset", [])
        if not isinstance(values, dict) or not isinstance(reset, list) or any(not isinstance(k, str) for k in reset):
            raise PluginError("values must be an object and reset must be a list of field keys")
        json.dumps(values, allow_nan=False)
        with s.plugin_manager.lock:
            manifest = s.plugin_manager.settings_manifest(pid)
            declared = {setting.key for setting in manifest.settings}
            if (set(values) | set(reset)) - declared:
                raise PluginError("Only declared plugin settings can be edited")
            overrides = dict(s.saved.plugin_settings.get(pid, {}))
            for key in reset:
                overrides.pop(key, None)
            overrides.update(values)
            manifest.validate_settings(manifest.effective(s.base_config.plugins.get(pid, {}), overrides))
            new = replace_settings(s.saved, plugin_settings=s.saved.plugin_settings | {pid: overrides})
            new.save(s.store)
            apply_settings(request, new)
        return _inventory(request)
    except (PluginError, OSError, ValueError, TypeError) as ex:
        raise _error(ex) from None


@router.put("/{pid}/enabled")
def enable(request: Request, pid: str, body: dict = Body(...)) -> dict:  # noqa: B008
    _allowed(request)
    s = request.app.state
    if set(body) != {"enabled"} or type(body["enabled"]) is not bool:
        raise HTTPException(422, "enabled must be true or false")
    with s.plugin_manager.lock:
        if pid not in {item["id"] for item in _inventory(request)["items"]}:
            raise HTTPException(404, "No plugin with this id")
        disabled = set(s.saved.disabled_plugins)
        if body["enabled"]:
            disabled.discard(pid)
        else:
            disabled.add(pid)
        new = replace_settings(s.saved, disabled_plugins=sorted(disabled))
        new.save(s.store)
        apply_settings(request, new)
    return _inventory(request)
