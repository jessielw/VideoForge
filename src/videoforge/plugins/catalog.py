"""What the plugin repositories offer, against what is installed: the Settings page's Available list, the
update notice, and fetching a plugin for the next start. A rule set is a plugin like any other here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from videoforge import version as app_version
from videoforge.plugins import API_VERSION
from videoforge.plugins.index import IndexedPlugin, IndexProblem, PluginVersion, System, choose, is_newer
from videoforge.plugins.manager import MAX_ZIP_BYTES, Package, PluginManager, read_package
from videoforge.plugins.repositories import Read, Repositories


def this_system() -> System:
    return System(app_version=app_version(), api=API_VERSION)


@dataclass(frozen=True, slots=True)
class CatalogRow:
    plugin: IndexedPlugin
    repository: str
    repository_name: str
    version: PluginVersion | None  # the newest that fits
    newer: str  # a version that doesn't fit, and why
    installed: str | None  # the installed version, or None
    state: str
    """"new", "current", "update", "replace" (installed by hand), "elsewhere" (installed from another repository),
    "pending" (it has a change waiting for the next start) or "unfit"."""

    def public(self) -> dict[str, Any]:
        v = self.version
        return {
            "id": self.plugin.plugin_id,
            "name": self.plugin.name,
            "summary": self.plugin.summary,
            "author": self.plugin.author,
            "homepage": self.plugin.homepage,
            "repository": self.repository,
            "repository_name": self.repository_name,
            "version": v.version if v else None,
            "date": v.date if v else "",
            "changes": v.changes if v else "",
            "newer": self.newer,
            "installed": self.installed,
            "state": self.state,
        }


def catalog(
    manager: PluginManager, repositories: Repositories, *, fresh: bool = False, background: bool = False
) -> tuple[list[Read], list[CatalogRow]]:
    reads = repositories.read_all(fresh=fresh, background=background)
    if not reads:
        return [], []
    sources = {pid.casefold(): url for pid, url in repositories.file.read().sources.items()}
    with manager.lock:
        installed = {pid: manifest.version for pid, (_, manifest) in manager.installed().items()}
        pending = {operation["id"].casefold() for _, operation in manager.pending()}
    system = this_system()
    rows: list[CatalogRow] = []
    for read in reads:
        url = read.repository.url
        for plugin in read.index.plugins if read.index else ():
            key = plugin.plugin_id.casefold()
            choice = choose(plugin, system)
            current = installed.get(key)
            if key in pending:
                state = "pending"
            elif current is not None and sources.get(key, url) != url:
                state = "elsewhere"
            elif choice.version is None:
                state = "unfit"
            elif current is None:
                state = "new"
            elif key not in sources:
                state = "replace"
            else:
                state = "update" if is_newer(choice.version.version, current) else "current"
            name = read.repository.name or url
            rows.append(CatalogRow(plugin, url, name, choice.version, choice.newer, current, state))
    rows.sort(key=lambda row: row.plugin.name.casefold())
    return reads, rows


def updates(manager: PluginManager, repositories: Repositories) -> list[CatalogRow]:
    """Installed plugins with a newer version. Reads each repository at most once a day."""
    return [row for row in catalog(manager, repositories, background=True)[1] if row.state == "update"]


def fetch(manager: PluginManager, repositories: Repositories, repository: str, plugin_id: str, version: str) -> Package:
    """Download what `catalog` offered. `version` is the one somebody agreed to; a newer one since then is asked
    about again."""
    row = next(
        (
            r
            for r in catalog(manager, repositories)[1]
            if r.repository == repository and r.plugin.plugin_id == plugin_id
        ),
        None,
    )
    if row is None:
        raise IndexProblem("The repository doesn't have this plugin any more")
    if row.state == "pending":
        raise IndexProblem("This plugin already has a pending change; restart VideoForge first")
    if row.state == "elsewhere":
        raise IndexProblem(
            "It was installed from another repository, and only that one can update it. "
            "Remove it first to install it from here"
        )
    if row.version is None:
        raise IndexProblem(f"It doesn't fit: {row.newer}")
    if row.version.version != version:
        raise IndexProblem(f"The repository now has {row.version.version}; look at it again")
    file = choose(row.plugin, this_system()).file
    source = next((r for r in repositories.file.read().repositories if r.url == repository), None)
    if file is None or source is None:
        raise IndexProblem("There is no such repository")
    package = read_package(repositories.download(source, file, MAX_ZIP_BYTES))
    if package.manifest.id != plugin_id:
        raise IndexProblem(f"The file holds another plugin, {package.manifest.id!r}")
    if package.manifest.version != version:  # else it would be offered as an update for ever
        raise IndexProblem(f"The file holds version {package.manifest.version}, not {version}")
    return package
