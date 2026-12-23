# Storage and backups

VideoForge writes application data, per-source working files, and finished outputs to separate locations. Back up the application data and configuration; keep work folders when you need reuse.

## Application data

| Installation | Default data folder |
| --- | --- |
| Windows portable or source | `%APPDATA%\VideoForge` |
| Linux from source | `$XDG_DATA_HOME/VideoForge`, or `~/.local/share/VideoForge` |
| Docker | `/data` inside the container; `./data` in the Compose example |

`videoforge serve --data-dir <folder>` changes the data location. **Settings → Files & folders** shows the one in use.

The data folder contains:

| Path | Contents |
| --- | --- |
| `videoforge.db` | Queue, and each [profile](settings.md#profiles)'s templates, presets, saved settings, notification destinations, and actions |
| `logs/` | Application logs and the queue-wide `events.jsonl` stream |
| `records/` | Preserved job records and text logs from cleaned work folders |
| `node/` | On a computer that runs a [node](nodes.md): its log, its hub's address and key (`settings.json`, plain text: keep it private), results not yet sent to the hub, and, without shared storage, the files it downloaded |
| `plugins/` | Installed folder-based plugins |
| `plugin-data/` | Files owned by individual plugins |
| `plugin-staging/` | Pending plugin file changes, applied on the next start |
| `plugin-repositories.json` | The [plugin repositories](../plugin-repositories.md) you added, with their tokens in plain text: keep it private |

The newest **50 application session logs** are kept. The current session's log is also on the **Log** page, under **App**. The queue-wide event stream rolls over at **10 MB**, retaining three rotated files. Archived records and text logs retain the newest **100 of each**; they are not a permanent archive of every run.

## Per-source work folders

For `Show.S01E01.mkv`, the work folder is `Show.S01E01.mkv_tmp/` beside the source. What comes from the source alone (its index, an enhancement layer, HDR metadata, subtitles extracted for burning in) sits at the top, shared by every job on the source. Each job has its own folder in it, named by its label (`main/` without one): its `video.vpy`, video and audio encodes, pass statistics, chapters, its own `videoforge.log`, and its records and events.

```text
Show.S01E01.mkv_tmp/
  Show.S01E01.mkv.ffindex       shared: the source's index, HDR metadata, burn-in extracts
  finished-steps.json
  main/                         the job without a label
    video.vpy  video.hevc  audio0_eng.ac3  chapters.qpf
    videoforge.log
    Show.S01E01.mkv.videoforge.json
  dubbed/                       the job labeled "dubbed"
    video.vpy  video.hevc  audio0_jpn.ac3 ...
    videoforge.log
    Show.S01E01.dubbed.mkv.videoforge.json
```

When two jobs on one source would make the same encode (dubbed and subbed usually differ only in the mux), the second links the first one's file into its own folder instead of encoding again: a hard link, so it takes no extra space, or a copy where the drive can't link. Renaming a label later starts a new folder; the old one stays until the work folder is removed.

With this layout, the source directory must be writable. Allow space for intermediate video and audio in addition to the final output.

A [node](nodes.md#work-folders) uses a folder of its own with its tag in the name, `Show.S01E01.mkv.<tag>_tmp/`, so several machines can work on one source.

## Global work folder

Set **Settings → Files & folders → Global work folder** to put the work for new jobs on one drive. VideoForge saves that location with each job. Existing jobs continue to use their saved folders. Clearing the setting puts new jobs beside their sources again.

VideoForge arranges new jobs by profile. A template can add a **Work subfolder** under the profile. For example, an Archive profile might use `1080p`, while a Streaming profile uses its profile folder directly.

```text
VideoForge/
  _shared/Movie.mkv-<source key>_tmp/            indexes, HDR metadata, source extracts
  Archive/1080p/Movie.mkv-<source key>_tmp/main/ scripts, encodes, log, job files
  Streaming/Movie.mkv-<source key>_tmp/main/      scripts, encodes, log, job files
```

The source key includes the full source path, so files with the same name from different folders have their own caches. Batch Index uses the current global work folder. Use **Index** on the Queue for jobs saved to a previous location. Jobs on the same source and source filter share the index, and jobs in different profiles or template subfolders can reuse matching intermediate encodes. Add the source from each profile or choose a different template work subfolder to keep both jobs in the queue. If both jobs produce the same filename, give them distinct output folders or names.

## Cleanup

**Settings → Files & folders → Work folders** can delete a done job's working files automatically. When jobs work beside their source, cleanup waits until no other job in the queue uses that folder. VideoForge copies records and text logs to the data folder's `records/` first. The queue-wide event stream keeps the same events until it rotates. Work folders that [nodes](nodes.md#work-folders) made for the source are deleted too.

With a global work folder, cleanup removes the selected job's folder and keeps the shared source files under `_shared/` for future jobs. To clear those files as well, stop VideoForge and delete the corresponding source folder under `_shared/`. VideoForge will rebuild its index and other source files when it needs them.

The Queue's **Remove → Remove and delete work folders** shows the folders and their sizes for confirmation, then archives the same records and log before removing working files. A job that is queued, running, indexing, or running a test encode or CRF search is kept with its folder, and the dialog marks it. If archiving fails, the folder is kept and the error is shown. Keep a work folder if you expect to reuse its encodes. Removing intermediate files means the affected steps must run again. Queue-only removal offers **Undo** while this server session remains open (the latest 100 removed jobs are retained).

## Back up

### Share templates and presets

Use **Settings → Preset sharing → Export presets…** to choose templates, video encoder presets, audio encoder presets, and video processing presets for a group. The resulting preset pack keeps display names, nested folders, and encoding settings. It excludes application settings, tool paths, saved folder choices, notification URLs, actions, plugin configuration, and default selections.

Use **Import presets…** in the same panel to preview and select entries from a pack. A matching name (for encoder and audio presets: in the same encoder and folder) replaces yours, so importing an updated pack again adds no duplicates; tick **Keep both** for numbered copies instead. Local settings and defaults stay the same. Review any custom scripts and extra arguments before sharing: user-authored text is preserved and can contain private paths or values.

### Full configuration backup

For a configuration-only backup, open **Settings → Configuration backup → Export configuration**. It covers the active profile; switch profiles to export another. One JSON file includes all of that profile's saved templates, video processing presets, video and audio encoder presets (with names and folders), default template selections, app settings, appearance, tool paths, folder choices, notifications, actions, custom audio encoders, pairing rules, and plugin configuration and switches.

Use **Import configuration…** in the same panel to preview the libraries and included scripts and actions, then choose where the backup goes: **A new profile** (named after the profile it was exported from, or the file for older backups) or an existing profile, whose configuration it replaces; other profiles stay as they are. Export a profile's configuration first if you want to keep it. Importing into a profile other than the active one applies nothing until you switch to it; **Switch to it after importing** does that at once (the queue must be stopped). The restore is atomic and preserves template default references. Empty libraries in a backup clear that library. Existing jobs keep their own settings. Unavailable rule sets and browser roots are reported; install missing rule sets and check paths when moving between machines. Plugin configuration changes require a restart. New exports use configuration format version 6, including the profile's name, saved plugin form values, the default subtitle rules and the test encode's quality score setting. Version 5 and older backups carry no profile name. Version 4 and older backups name the default rule set `profile`; it restores as the rule set. Version 3 and older backups restore that setting off; version 2 backups restore no default subtitle rules; version 1 backups also restore an empty set of plugin UI overrides. Plugin staging and the startup permission to manage plugins are not transferred. The template editor and New jobs preset selections reset to the imported defaults; selected source files in the New jobs form are kept.

Configuration files support up to 20 MiB and 5,000 presets in each library. They can contain credentials embedded in notification URLs, action targets, or plugin settings, plus scripts and command actions; keep backups private and review files before importing them. Exporting and previewing never execute included code. The file excludes jobs, logs, media, work folders and the global work folder setting, installed tools, plugin code and plugin-owned files, browser-local drafts, and server launch options such as host, port, and data directory.

To back up the queue and all application files as well:

1. Stop VideoForge, or stop the Docker service with `docker compose stop`.
2. Copy the entire data folder to your backup location.
3. Copy `videoforge.local.toml`, any custom configuration, and your Compose file separately.
4. Copy any work folders whose intermediate encodes you need to preserve.
5. Restart VideoForge, or run `docker compose start`.

Saved destinations and plugin settings can contain service credentials. Keep their backups private.

## Restore or move machines

Stop the application, restore the data folder and configuration, and start with that data folder. Check tool paths and every saved source and output path before running the queue. Docker jobs use container paths, so retaining the same mount paths avoids rewriting job inputs.

For the machine-readable output format, see [Job records and events](../job-record.md).
