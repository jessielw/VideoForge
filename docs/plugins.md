# Plugins

A plugin is Python code that VideoForge calls when things happen: a job starts or ends, the queue finishes, a source is indexed. Use one when an [action](actions.md) isn't enough: talk to a server's API, read the job record, decide per job what to do.

[examples/plugins/library_scan](https://github.com/jessielw/VideoForge/tree/main/examples/plugins/library_scan) is a complete one (it asks Jellyfin to scan after jobs are done). Browse the [example collection](https://github.com/jessielw/VideoForge/tree/main/examples/plugins) for readable source and setup instructions. Matching [releases](https://github.com/jessielw/VideoForge/releases) include an installable `VideoForge-plugin-<id>-<version>.zip` for each example.

## Install and configure

1. Open **Settings → Plugins → Install ZIP…** and choose a plugin ZIP.
2. Review its name and version, confirm you trust its Python code, and choose **Install on restart**.
3. Expand **Details and settings** and choose **Configure** if the plugin declares options.
4. Restart VideoForge. The plugin list shows whether it is running and any load or setup error.

Importing another ZIP with the same id offers **Replace on restart**, showing both versions. It keeps the plugin's enabled state, settings and data. **Remove** deletes plugin code on the next restart; settings and `plugin-data/<id>/` remain available if you reinstall it. Installed Python entry point packages are managed outside this UI. A plugin with a pending file change must be restarted before another file change can be queued.

To install from a web address and be told about new versions, add a [plugin repository](plugin-repositories.md).

ZIP previews and installation never import Python or install packages. Code executes when the app next starts, with the same file and network access as VideoForge. The installer accepts a manifest at the ZIP root or in one enclosing folder, up to 50 MiB compressed, 250 MiB extracted and 5,000 entries. Invalid paths, links, encrypted files, duplicate names and Windows case collisions are rejected.

Web management defaults to enabled for loopback bindings and disabled for non-loopback bindings, including Docker's `0.0.0.0`. Use `serve --plugin-management` to enable it explicitly, or `--no-plugin-management` to disable it. This startup permission is not included in configuration backups. Folder plugins can still be installed manually when web management is disabled.

## Built-in plugins

These ship with VideoForge and are listed under Settings → Plugins like any other. A plugin folder with the same id replaces one.

### FrameForge indexes (`frameforge`)

[FrameForge](https://github.com/jessielw/FrameForge) makes source vs encode comparison screenshots and reads a done job's work folder to replay its field filter. Without an index there it indexes the source and the encode itself first, a minute or two per episode over a network share. VideoForge's own indexes are FFMS2's, which only load in the exact FFMS2 and FFmpeg build that wrote them, so this plugin adds L-SMASH Works indexes after a job is done. An `.lwi` loads in the same L-SMASH Works release on any OS, since it checks only the file's size, not its path:

| File                                          | What       |
| --------------------------------------------- | ---------- |
| `<source>_tmp/<source file name>.lwi`         | The source |
| `<source>_tmp/<label>/<output file name>.lwi` | The encode |

It does nothing until it's switched on: **Settings → Plugins → Configure FrameForge indexes → Index jobs**, or in `videoforge.toml` (a value saved on the Settings page wins over the file's):

```toml
[plugins.frameforge]
index = "first"  # "off" (the default), "first" or "all"
```

- `first` indexes only the lowest episode of each season in the source's folder: E01, or the first episode a pack has. Specials (E00) don't count. A source without `SxxEyy`, such as a movie, is always indexed. One episode per season is usually all a comparison needs.
- `all` indexes every done job.

Each index is built by `python -m videoforge.core.video.lwindex` in a separate process, because opening L-SMASH Works sources from two threads of one process at once can crash it. Lines in the job's log show what was built and how long it took. With Settings → Work folders deleting done jobs' work folders, there is nowhere to keep the indexes, and the plugin skips them.

## A plugin

A folder in the plugins folder (`%APPDATA%\VideoForge\plugins` on Windows; Settings → Plugins shows where), holding a manifest and a module:

```text
plugins/
  library_scan/
    videoforge-plugin.toml
    library_scan.py          (or a package: library_scan/__init__.py, ...)
    vendor/                  (optional: packages it brings along)
```

```toml
# videoforge-plugin.toml
id = "library_scan"          # unique; the settings table and the data folder are named after it
module = "library_scan"      # imported from this folder only
name = "Library scan"        # required for ZIP installation
version = "1.0"              # required for ZIP installation
api_version = 1              # required for ZIP installation
description = "Scan the library after encoding."
# object = "plugin"          # the Plugin's name in the module (this is the default)
```

```python
# library_scan.py
from videoforge.plugins import JobFinished, JobStatus, Plugin, PluginContext


def job_finished(event: JobFinished, ctx: PluginContext) -> None:
    if event.status is JobStatus.DONE:
        ctx.log.info("%s is done: %s", event.spec.name, event.output)
        ctx.job_log(event.spec.id, "Library scan: asked")  # shows in the job's log


plugin = Plugin(name="Library scan", version="1.0", on_job_finished=job_finished)
```

VideoForge loads plugins when it starts. Restart it after adding, changing or removing one.

An installed package can be a plugin too, through an entry point (the name is the id):

```toml
[project.entry-points."videoforge.plugins"]
library_scan = "videoforge_library_scan:plugin"
```

If two plugins have the same id, the one in the plugins folder wins. The other fails to load.

IDs are compared without letter case. ZIP plugin ids use 1–64 ASCII letters, digits, underscores or hyphens, beginning with a letter or digit, and must be valid Windows folder names. Replacements must preserve the exact id. Older folder manifests containing only `id` and `module` remain supported.

## A rule set as a plugin

A rule set (the code that picks a job's tracks and checks its output) is normally an installed Python package with a `videoforge.rule_sets` entry point. Where packages can't be added (the portable build, Docker), ship it as a plugin ZIP instead. Name the `RuleSet` class in the manifest; there is no `Plugin` object and no `object` key:

```toml
id = "mygroup"
module = "videoforge_mygroup"     # the folder's module or package
rule_set = "MyGroupRuleSet"       # the RuleSet class in it
name = "My group"
version = "1.0"
api_version = 1
```

It is installed like any plugin and appears in the rule set list after the restart. Put pure-Python dependencies in `vendor/`. The built-in `manual` rule set keeps its id, a rule set in the plugins folder wins over an installed package with the same id, and switching it off under Settings → Plugins removes it from the list on the next start.

## Ship presets with a plugin

A plugin can carry templates and encoder, audio and video presets, so one update brings the rule set and the presets written for it. Add a [preset pack](usage/templates.md) to the package and name it in the manifest:

```toml
presets = "presets/pack.json"     # relative to the plugin, forward slashes, .json
```

The pack is the ordinary preset pack format with one addition: **every entry has a `key`**, its identity for as long as the plugin exists (lowercase letters, digits, `.`, `_`, `-`; up to 64; unique within its library). Rename or move a preset freely; never reuse a key for something else.

```json
{
  "format": "videoforge.presets",
  "version": 1,
  "presets": {
    "template": [{ "key": "remux-1080p", "name": "Remux 1080p", "data": {} }],
    "video": [],
    "audio": [],
    "encoder": [
      { "key": "x265-uhd", "label": "UHD", "group": ["Mine"], "data": {} }
    ]
  }
}
```

A plugin's pack is the truth for the presets it ships. At every start, and when a profile is created, imported or reset, each profile is brought in line with the packs of the installed, enabled plugins. A shipped preset is _managed_: VideoForge remembers its key, where it is stored and what it looked like as shipped.

| Situation | What happens |
| --- | --- |
| New key | Added. If one of the user's own presets has its name, the plugin takes it over (overwrites it) instead of adding a numbered copy. A reserved name, such as a rule set's built-in `<rule set> defaults` template, still gets a numbered copy. |
| Pack changed | Updated in place, so a default template stays the default. |
| Edited by the user | Put back as shipped. |
| Deleted by the user | Put back. |
| One of the user's own presets has its name | Taken over. A numbered copy of the plugin's beside it is removed, and a rule set default that named the copy follows it. |
| Key gone from the pack | Kept and marked retired. It is no longer kept as shipped. |

To keep a change to a plugin's preset, the user saves it under a new name. A template or video preset is stored under its name, so a renamed one is the user's own, and the plugin's is put back under its own name. Encoder and audio presets are stored under an id with a label and folder. Renaming one is an edit and is put back, so a copy needs a new label or folder. A disabled plugin's presets are left as they are.

Between starts, `GET /api/preset-packs/managed` lists each managed preset's state: `current`, `edited`, `removed`, or `replaced` (deleted, with one of the user's own presets under its name, named in `replaced_by`). It also gives `retired`, `shipping` (a digest of the version the plugin ships now), `stale` (not current and not retired, so the next start changes it), and any pack that couldn't be read. `POST /api/preset-packs/managed/reset` (`{"plugin", "kind", "key"}`) does for one preset what the next start would. The installer rejects a ZIP whose pack is missing or invalid.

`GET /api/presets` carries the stale ones too, as `plugin_stale` (`plugin`, `kind`, `key`, `shipping`). While any preset is stale, every page except Settings shows a notice. **Review** opens **Settings → Presets → Plugin presets**, where **Put back now** fixes one preset and **Put all back now** fixes all of them. Either asks first when it would overwrite an edit or one of the user's own presets. Each start logs how many presets it set to what each plugin ships.

## Share it from a repository

Put the ZIP in a [plugin repository](plugin-repositories.md#publish-your-own) and everyone who added it is told about each new version. This works for rule sets too.

## Declare settings

Add fields to the manifest to create a form under **Details and settings → Configure**:

```toml
[[settings]]
key = "url"
label = "Server URL"
help = "For example, http://localhost:8096"
required = true

[[settings]]
key = "api_key"
label = "API key"
type = "password"
required = true

[[settings]]
key = "when"
label = "Run after"
type = "choice"
choices = ["job", "queue"]
default = "queue"
```

Types are `text` (the default), `password`, `checkbox` (a boolean), `integer`, and `choice` (one of its string `choices`). Keys are unique Python identifiers; labels default to their key. `help`, `default` and `required` are optional. Required strings must be non-empty. There can be up to 100 fields.

Values arrive through `ctx.settings`. Precedence is manifest defaults, then `[plugins.<id>]` from the effective application configuration, then saved UI overrides. Undeclared TOML keys are preserved. **Reset to defaults** restores the lower layers. Saves and resets take effect after restarting. Missing or invalid required settings prevent setup and event callbacks; configure the plugin and restart.

Password fields are blank in the form; leaving them unchanged preserves their stored value. Clearing a password saves an empty value (and is rejected when required). Passwords are stored with the app's configuration, not encrypted; private configuration backups include them. Ordinary plugin inventory and settings responses do not return password values.

## Package a plugin

From the plugin's folder, create a ZIP using VideoForge's Python (or any Python 3.12+):

```sh
python -m zipfile -c library_scan.zip videoforge-plugin.toml library_scan.py
```

For a package module, supply its directory instead of the `.py` file; include `vendor/` when needed. Distribute the ZIP directly. Extra dependencies must be bundled; the installer works offline and never modifies VideoForge's Python environment. Compiled dependencies must match the runtime's Python version, OS and CPU architecture. Vendored imports share the process and are not isolated between plugins.

[examples/plugins/event_logger](https://github.com/jessielw/VideoForge/tree/main/examples/plugins/event_logger) is a minimal starting point demonstrating all four slots. ZIP its manifest and `event_logger.py` to try it. To build all repository examples with their READMEs, run `python scripts/build_plugin_examples.py` from the repository root. The resulting ZIPs are written to `build/plugin-examples/`; the release workflow generates them from the same source folders.

## What you get

`Plugin` fields (all optional but `name`):

| Field | Called with | When |
| --- | --- | --- |
| `setup` | `ctx` | once, after loading, before any event |
| `on_job_started` | `JobStarted(spec, output)`, `ctx` | a run begins (`output`: where it will write) |
| `on_job_finished` | `JobFinished(spec, result, seconds, record)`, `ctx` | a run ends (`.status`, `.output` for short) |
| `on_queue_finished` | `QueueFinished(statuses, seconds, left)`, `ctx` | the queue's worker stops |
| `on_index_finished` | `IndexFinished(spec, error)`, `ctx` | the index lane finished a source |

A job canceled by shutting VideoForge down sends no `JobFinished`, because it resumes on the next start.

`JobFinished.record` is the path of the job record (`<output>.videoforge.json`, see [job-record.md](job-record.md)): every track, where it came from, the encode settings, the tools' versions. Read that instead of digging into `spec` and `result`.

`PluginContext`:

- `id`: the plugin's id.
- `settings`: the effective manifest defaults, TOML settings and saved UI overrides for its id.
- `data_dir`: `<data dir>/plugin-data/<id>`, the plugin's own files (made before `setup`).
- `log`: a logger writing to the app log, as `videoforge.plugin.<id>`.
- `job_log(job_id, line)`: adds a line to a job's log, shown in the browser.

## How it runs

- Each plugin has a thread of its own. Its functions are called one at a time, in event order. A slow plugin delays only its own later calls. The queue and other plugins keep going.
- Each plugin receives an independent event snapshot. Changing its `spec` or `result` changes neither the job nor another plugin's event. Return values do not control processing.
- A function that raises is logged, and the next event still comes. A plugin that fails to load (an import error, a bad manifest, a newer `api_version` than this VideoForge has) is listed on Settings → Plugins with the reason. VideoForge starts anyway.
- Settings → Plugins can switch a plugin off. It isn't even imported on the next start, which is how you get past one that breaks while loading.
- A failed setup stops that plugin's callbacks until restart. A failed callback is logged and later callbacks continue. The plugin's details show its most recent failure.
- Threads do not sandbox plugins or forcibly stop an infinite loop; a stuck plugin can delay process exit. Plugin callbacks and built-in Actions run independently, with no ordering guarantee. In particular, an Action may move an output before a plugin reads the event's original output path.

## Packages

A plugin can import:

- the standard library (the portable build ships a full CPython, not a frozen app),
- anything VideoForge itself depends on, including `niquests` (HTTP), `apprise`, `pymediainfo`, `numpy`, `pillow`, and `rich`,
- packages in its own `vendor/` folder (`pip install --target vendor <package>`, using a Python of the same version as VideoForge's for anything compiled). They go on the import path after VideoForge's own, so a vendored copy of a package VideoForge already has is not the one used.

## The API

Import only from `videoforge.plugins`: `Plugin`, `PluginContext`, the four events, `JobSpec`, `JobResult`, `JobStatus`, `API_VERSION`. The rest of VideoForge changes without notice. `API_VERSION` goes up when something there changes in a way that breaks plugins. Set `api_version` on your `Plugin` if you rely on a newer one.
