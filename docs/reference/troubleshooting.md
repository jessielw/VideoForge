# Troubleshooting

Start with the failed job's **Log** tab. For a problem before jobs run, open **Log → App**: it shows this session's application log, with the file's path to copy. The older sessions' files are in the [data folder](../configuration/storage.md). Check **Settings** for missing or invalid tools.

## A tool is missing

Set the full executable path on **Settings** and run its check. A bare name only works if it is on the application's `PATH`. Confirm that the tool matches the chosen encoder or container; MP4 needs MP4Box, while MKV uses MKVToolNix.

The portable build does not include all external media tools. See [Tools and VapourSynth plugins](../configuration/tools.md).

## Preview won't open

1. Select the job and use **Index** on the Queue toolbar.
2. Check the job log for source-reader errors or an index waiting for another job's disk.
3. Confirm the selected FFMS2, L-SMASH, or BestSource plugin is installed. When a plugin is missing, the Video tab names it above VapourSynth's error.
4. Disable the last added filter or correct the custom script, then check preview again.
5. If using BestSource, allow its first full-source decode to finish.

VapourSynth R82 needs API 4 plugins. An older API 3 plugin cannot be fixed by changing its path. Use the supported replacement listed in the [bundled plugins](../configuration/tools.md#bundled-vapoursynth-plugins).

## Dropped files do not fill the path

Browsers do not reveal a dropped file's full local path. In Explorer select the files, press **Ctrl+Shift+C** (Copy as path), then click the path field and press **Ctrl+V**. Quotes and several lines are fine. You can also use **Browse…**.

## Docker cannot see a file or write a work folder

Use `/media/...` or another container mount path in the UI, rather than the host's path. Confirm the volume is writable by the configured UID and GID. VideoForge creates `<source filename>_tmp/` beside the source, even when the final output goes elsewhere.

## Docker is running but the page is unreachable

Confirm port **8765** is published. On Unraid, add the port mapping to the template. The supplied Compose file binds to `127.0.0.1`, so the page is reachable from the Docker host; remote access requires your own authenticated proxy and network configuration.

## The page says "Host is not allowed"

The [Windows tray](../getting-started/windows.md#access-from-another-device) accepts the PC name when it listens on the network. For an additional hostname or a Docker hostname, set `VIDEOFORGE_ALLOW_HOST` to the name in your browser's address bar, without the port, such as `tower`. On Unraid, add it as a template **Variable**. You can also open VideoForge using the server's IP address and port. See [Docker environment variables](../getting-started/docker.md#environment-variables).

## DEE or qaac is unavailable in Docker

Check the [required folder layout](../getting-started/docker.md#add-dee-or-qaac) and restart the container after adding the tools. DEE must be the Linux DEE 6.7 tools folder in `/tools/dee`, with its `license.lic` in it: an older DEE or DEE's Windows build is reported in the container's log and not used. DEE's tools need executable permission (`chmod -R a+rX /tools` on the host; the container warns in its log if files are unreadable). A path to a Windows `.exe` is run through Wine automatically. Windows qaac needs its `QTfiles64` folder and is run through Wine.

## A job is blocked or skipped

Read its planning issues. Common causes include missing inputs, unsupported track/container combinations, impossible audio layouts, unavailable tools, and HDR settings that the selected encoder cannot satisfy. Correct the indicated setting before retrying.

## A job fails at once with "Only N GB free"

Before a run's first step, VideoForge checks the free space on the disks of the job's work folder (next to the source) and its output folder. Under `[pipeline] min_free_gb` (20 GB by default), the run fails rather than filling the disk partway through an encode. Free some space, or point the output elsewhere, then run it again. Set `min_free_gb = 0` in `videoforge.local.toml` to turn the check off.

## Output exists but the job is invalid

Muxing finished, but validation found a blocking difference from the plan. Read the output issues and preserve the `.videoforge.json` record plus `videoforge.log` when investigating. Do not treat file existence alone as a successful run.

## A rerun encodes again

Reuse requires completed files and matching saved step information. Changes to source inputs, processing, encoder settings, or output identity can invalidate earlier work. Cleaning a work folder deletes the intermediate encodes needed for reuse. An interrupted encode is incomplete and starts again on rerun.

## A TOML change has no effect

Saved **Settings** values override file defaults for the server. Reset the affected UI setting and restart after editing `videoforge.local.toml`. Confirm the file is beside the active `videoforge.toml`; in Docker that is `/app/videoforge.local.toml`.

## A node doesn't connect

**Settings → Nodes** on the hub and the node itself (its tray icon, terminal, or container log) each say what they know. See [Nodes](../configuration/nodes.md) for the setup.

| It says | Do this |
| --- | --- |
| _No connection to http://…_ | Open that address in a browser on the node's computer. If it doesn't load, turn on [network access](../getting-started/windows.md#access-from-another-device) on the hub or [publish its port](../configuration/nodes.md#the-hub-in-docker), and allow it in the hub's firewall. `localhost` in `--hub` means the node's own computer |
| _The hub refused this node's key_ | Copy the whole command again. If the key is lost, use **New key…** on the hub. A node with a wrong key tries again only every 5 minutes, so restart it after the fix |
| _It runs VideoForge …, and this is …_ or _another build_ | Install the same release on both, then restart both |
| _Another machine is connected with this node's key_ | Each computer needs a node of its own: add another one on the hub |
| _The hub answered HTTP …_ | A proxy is in the way. See [Behind a reverse proxy](../configuration/nodes.md#behind-a-reverse-proxy) |
| _This node is already running_ | It's already started on that computer with this data folder. Look for its tray icon, or another terminal |

## A job doesn't run on a node

While the queue runs, a queued job's row says why it waits.

| It says | Do this |
| --- | --- |
| _doesn't have the rule set_, _has the rule set …, and this machine has …_ | Install the same one on both: [Rule sets](../configuration/nodes.md#rule-sets) |
| _doesn't have x265_ (or another tool) | Set the tool's path in the node's own VideoForge, then restart the node |
| _It runs another system than this machine_ | Choose **Mapped paths** or **No shared storage** in **Set up…** |
| _is outside the folders it shares_ | Add the source's and the output's folders in **Set up…** |
| _names a path it may not have_ | A script or extra argument has a path in it. Use **Same paths**, or run the job on the hub |
| _Its edited commands are for This machine_ | Jobs with [edited commands](../usage/commands.md) run only on the hub |

If the job starts and fails at once with _This node can't open_, _isn't the file the hub sees_, or _see different files_, a mapped folder points to the wrong place. **Test** it in **Set up…**. For a node on Windows, a drive letter such as `Z:` has to be connected for the user the node runs as; a network path (`\\server\media`) avoids that.

If uploads fail with _HTTP 413_, a proxy refuses pieces of that size. See [Behind a reverse proxy](../configuration/nodes.md#behind-a-reverse-proxy).

## Report a reproducible issue

Use [GitHub Issues](https://github.com/jessielw/VideoForge/issues) and include the VideoForge version, installation type, source container and codecs, failing step, and the relevant log excerpt. Remove private paths, notification URLs, webhook tokens, and license details before sharing.
