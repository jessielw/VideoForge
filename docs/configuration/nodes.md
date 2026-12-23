# Nodes

One VideoForge can run its queue on several computers. The one whose page you open is the **hub**: it holds the jobs, templates, and settings. Each other computer runs a **node**, a VideoForge without a page that connects to the hub and runs the jobs it's sent, with its own tools. With no nodes added, nothing changes.

## Add a node

1. Make sure the other computer can reach the hub. VideoForge listens only on its own computer until you turn on [network access](../getting-started/windows.md#access-from-another-device), use `--host 0.0.0.0`, or publish the port in Docker.
2. Install the **same version** of VideoForge on the other computer. The hub refuses any other version, and any other build of the same one, such as a source checkout at another commit. After an update, restart both. A job's [rule set](#rule-sets) has to be the same on both too.
3. On the hub, open **Settings → Nodes → Add node…**, enter a name, and choose [how it gets your files](#how-a-node-gets-your-files).
4. Copy the command. The key in it is shown only once; **New key…** makes another.
5. Use it on the other computer:
    - **Windows:** start VideoForge there, right-click its tray icon, choose **Run as a node…**, and paste the command. See [In the Windows tray](#in-the-windows-tray).
    - **Docker:** see [Docker](#docker).
    - **Anywhere else:** run the command in a terminal.

```sh
videoforge node --hub http://192.168.1.10:8765 --key <key> --name encoder-1
```

In a Windows portable build, use `.\videoforge.cmd` in place of `videoforge`; from source, `uv run videoforge`. If you opened the hub's page as `localhost`, change that part of the command to the hub's address on your network. The node connects to the hub, so it needs no open port of its own, and `--allow-host` isn't needed for it.

The dialog says when the node is connected. It keeps reconnecting by itself until you stop it. See [Command line](../reference/cli.md#node) for every option.

A node uses the tool paths and rule set plugins of the VideoForge on its own computer. Set them there, then start the node again. **Set up…** on the hub lists the rule sets and tools it found.

### Rule sets

A rule set's checks and audio settings run on the node, so a job goes only to a node with the same version of its rule set, and the same code. If they differ, **Settings → Nodes** says which version each side has, and that rule set's jobs run on the other machines meanwhile. Install the same ZIP on both (**Settings → Plugins**), then restart both. A rule set shipped [without source](../plugins.md#ship-it-without-source) is compared by its version number and its settings files, since compiled code differs between systems.

## See how busy the machines are

**Settings → Nodes** shows each connected machine's CPU and memory use, the hub's included, and updates every few seconds while the page is open. In Docker, these are the whole computer's.

The CPU temperature shows where the system reports it: usually Linux on real hardware. Windows gives it only to programs with their own driver, and virtual machines rarely have it, so it's left out there.

## In the Windows tray

**Run as a node…** closes VideoForge on that computer and starts it again as a node. Its own page and queue are off meanwhile, but nothing in them is lost. It remembers the hub and key, so **VideoForge.exe** starts as the node from then on.

The icon is gold while the node is connected and gray while it isn't. Its menu shows why, and has:

- **Open the hub**: the hub's page in your browser.
- **Start when I log in**: on if you left it ticked in the window. After an update, start the new version's VideoForge.exe once, and it's the one that starts from then on.
- **Change hub or key…**: paste another command, such as after **New key…** on the hub.
- **Use VideoForge on this computer**: stops being a node and opens the computer's own page and queue again.

The node starts when you log in to Windows, not before. `videoforge node --tray` is the same thing from a terminal.

## How a node gets your files

| Mode | Choose it when | Work folder |
| --- | --- | --- |
| **Same paths** | The node sees your files at the paths the hub uses, such as one network share on every computer | Beside the source |
| **Mapped paths** | It sees the same share under other paths, such as `Z:\media` on the hub and `/mnt/media` on the node | Beside the source |
| **No shared storage** | It can't see your files | On the node |

**Mapped paths:** in **Set up…**, enter each folder as the hub sees it and as the node sees it. **Test** saves the folders and checks that the node has the same folder and can write there. A job with a file outside these folders isn't sent to that node, and neither is one whose custom script or extra arguments name a path that would need changing.

**No shared storage:** the node downloads the source, encodes it, and uploads the finished file. The queue shows both transfers with their speed and time left. Broken transfers go on where they stopped, and the upload is checked before it gets its final name. The node keeps sources and work files so that a job can go on or run again, up to the limit in **Set up…** (200 GB at first); the oldest finished ones go first. The hub serves two transfers at a time.

### Work folders

A node's work folder has a tag for that node, so several machines can work on one source at once: `Movie.mkv.<tag>_tmp/` for a node, next to `Movie.mkv_tmp/` for the hub. Each machine makes its own index. The [global work folder](storage.md#global-work-folder) is the hub's only. Start a node with `--work-dir` to put its work files on a fast local disk, or when it can only read the source folder.

## Choose where jobs run

By default a job runs on **any machine**: the first free one that has the rule set and tools it needs and can reach its files. When several are free, the first in the **Settings → Nodes** list takes the job, unless another free one has already done part of it. Use the arrows to change the order.

To choose a machine:

- For new jobs, use **Run on** on New jobs. **New jobs run on**, in Settings → Nodes, sets what it starts at.
- For jobs in the queue, right-click them and choose **Run on…**. A group's menu and the toolbar's **More actions** have it too.

A job set to a busy machine waits for it, and jobs behind it go on. A queued job that has to wait says why.

Clear **Takes jobs** to stop sending jobs to a machine; one it's already running goes on. Clear it for **This machine** to use the hub only to control the others. A node runs one job at a time until you change **Jobs at once** in **Set up…**. The hub's own limits stay in **Settings → Queue & indexing**.

## When the connection is lost

A node goes on with its job without the hub. The queue shows it as offline; when it's back, it sends what happened meanwhile, including a finished result. Restarting the hub doesn't stop jobs on nodes either.

An offline node's job is never given to another machine by itself, since the node may still be encoding. If it won't come back, choose **Take back**: the job is queued again, and the node stops working on it if it returns.

If the node itself stops, the job is queued again once the node is back, and it skips the steps it had finished there. After three such losses in a row, the job fails.

## Docker

Run the VideoForge image with `videoforge node` as its command. Use the same image version as the hub.

```yaml
services:
  videoforge-node:
    image: ghcr.io/jessielw/videoforge:latest
    command: videoforge node
    environment:
      - PUID=1000
      - PGID=1000
      - VIDEOFORGE_HUB=http://192.168.1.10:8765
      - VIDEOFORGE_NODE_KEY=<key>
      - VIDEOFORGE_NODE_NAME=encoder-1
    volumes:
      - ./data:/data
      - ./tools:/tools
      - /path/to/media:/media
    healthcheck:
      disable: true # it checks the page, which a node doesn't have
    restart: unless-stopped
```

A container's paths are its own, so this node usually needs **Mapped paths**, such as `Z:\media` → `/media`. With **No shared storage**, leave out the media mount and allow space in `./data`.

## Security

!!! warning "A hub can run code on its nodes"
    VapourSynth scripts are Python, so whoever controls the hub can run code on every node connected to it. Connect a node only to a hub you trust, and turn on the hub's [login](login.md) if other people can reach it.

- Each node has its own key, needed even when the login is off. It opens only the node's connection and the files of the jobs sent to that node. The hub stores a hash of it.
- **New key…** and **Remove…** stop the old key at once. Wrong keys count toward the same limit as wrong passwords.
- Over plain `http://`, the key and your files cross the network unencrypted. Use a network you trust, a VPN such as Tailscale, or an HTTPS proxy that forwards WebSocket connections.
- [Custom audio encoders](../usage/commands.md#custom-audio-encoders) come from the hub. They run on a node only when its own configuration has `[actions] commands = true`.
- `--key` can be seen in the computer's process list. Set `VIDEOFORGE_NODE_KEY` instead, or use the Windows tray, to avoid that.
- The tray keeps the key in plain text in `node/settings.json`, in the node's data folder. Keep that file private.

## What stays on the hub

- Previews, indexing from the queue, auto-crop, field scans, test encodes, and CRF searches
- Jobs with [edited commands](../usage/commands.md), since the commands name the hub's tools
- Notifications and actions

The hub doesn't install plugins, rule sets, or tools on a node.
