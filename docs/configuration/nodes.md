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

The dialog says when the node is connected. It keeps reconnecting by itself until you stop it. If it doesn't connect, see [Troubleshooting](../reference/troubleshooting.md#a-node-doesnt-connect). [Command line](../reference/cli.md#node) has every option.

A node uses the tool paths and rule set plugins of the VideoForge on its own computer. Set them there, then start the node again. **Set up…** on the hub lists the rule sets and tools it found.

A job isn't sent to a node that lacks an encoder, audio tool, or muxer it needs. The hub can do without them: it queues a job that only a node has the tools for. It doesn't check two things:

- **VapourSynth plugins:** install the ones you added yourself on every machine. Without them, a job whose script uses one fails on that node.
- **Tool versions:** two machines may encode with different builds of x265. The [job record](../job-record.md) names the machine and the versions it used.

### Rule sets

A rule set's checks and audio settings run on the node, so a job goes only to a node with the same version of its rule set, and the same code. If they differ, **Settings → Nodes** says which version each side has, and that rule set's jobs run on the other machines meanwhile. Install the same ZIP on both (**Settings → Plugins**), then restart both. A rule set shipped [without source](../plugins.md#ship-it-without-source) is compared by its version number and its settings files, since compiled code differs between systems.

A node has no page to install a ZIP from. On Windows, choose **Use VideoForge on this computer** in the tray, install it there, then choose **Run as a node…** again. On a Docker or terminal node, copy the rule set's folder from `plugins/` in the hub's [data folder](storage.md#application-data) to `plugins/` in the node's, then restart the node. A compiled rule set needs the build made for the node's system.

## See how busy the machines are

**Settings → Nodes** shows each connected machine's CPU and memory use, the hub's included, and updates every few seconds while the page is open. In Docker, these are the whole computer's.

The CPU temperature shows where the system reports it: usually Linux on real hardware. Windows gives it only to programs with their own driver, and virtual machines rarely have it, so it's left out there.

## In the Windows tray

**Run as a node…** closes VideoForge on that computer and starts it again as a node. Its own page and queue are off meanwhile, but nothing in them is lost. It remembers the hub and key, so **VideoForge.exe** starts as the node from then on.

The icon is gold while the node is connected and gray while it isn't. Its menu shows why, and has:

- **Open the hub**: the hub's page in your browser.
- **Start when I log in**: on if you left it ticked in the window. After an update, start the new version's VideoForge.exe once, and it's the one that starts from then on.
- **Change hub or key…**: paste another command, such as after **New key…** on the hub. You can add `--work-dir` or `--cache-dir` to it here too.
- **Use VideoForge on this computer**: stops being a node and starts the computer's own VideoForge again. If **Start when I log in** is on, that's what starts from then on.

The node starts when you log in to Windows, not before. `videoforge node --tray` is the same thing from a terminal.

## How a node gets your files

| Mode | Choose it when | Work folder |
| --- | --- | --- |
| **Same paths** | The node sees your files at the paths the hub uses, such as one network share on every computer | Beside the source |
| **Mapped paths** | It sees the same share under other paths, such as `Z:\media` on the hub and `/mnt/media` on the node | Beside the source |
| **No shared storage** | It can't see your files | On the node |

**Same paths** needs the same kind of system on both sides. A Windows hub and a Linux or Docker node always need one of the other two.

**Mapped paths:** in **Set up…**, enter each folder as the hub sees it and as the node sees it. **Test** saves the folders and checks that the node has the same folder and can write there. When a file is in several of these folders, the longest one is used. A job with a file outside these folders isn't sent to that node, and neither is one whose custom script or extra arguments name a path that would need changing. Before it encodes, the node checks that each file has the size the hub sees, so a wrong folder fails the job at once.

**No shared storage:** the node downloads the source, encodes it, and uploads the finished file. The queue shows both transfers with their speed and time left. Broken transfers go on where they stopped, and the upload is checked before it gets its final name. The node keeps sources and work files so that a job can go on or run again, up to the limit in **Set up…** (200 GB at first); the oldest finished ones go first. The hub serves two transfers at a time. `--cache-dir` puts these files on another disk of the node.

### Work folders

A node's work folder has a tag for that node, so several machines can work on one source at once: `Movie.mkv.<tag>_tmp/` for a node, next to `Movie.mkv_tmp/` for the hub. Each machine makes its own index. The [global work folder](storage.md#global-work-folder) is the hub's only. Start a node with `--work-dir` to put its work files on a fast local disk, or when it can only read the source folder. It has no effect with **No shared storage**, where `--cache-dir` decides.

Deleting a job's work folder from the Queue (**Remove and delete work folders**) or with the [automatic cleanup](storage.md#cleanup) also deletes the ones nodes made for that source, unless another job still uses them. An offline node does it once it's back.

## Choose where jobs run

By default a job runs on **any machine**: the first free one that has the rule set and tools it needs and can reach its files. When several are free, the first in the **Settings → Nodes** list takes the job, unless another free one has already done part of it. Use the arrows to change the order.

To choose a machine:

- For new jobs, use **Run on** on New jobs. **New jobs run on**, in Settings → Nodes, sets what it starts at.
- For jobs in the queue, right-click them and choose **Run on…**. A group's menu and the toolbar's **More actions** have it too.

A job set to a busy machine waits for it, and jobs behind it go on. A queued job that has to wait says why. While it runs and afterwards, its row names the machine.

Clear **Takes jobs** to stop sending jobs to a machine; one it's already running goes on. Clear it for **This machine** to use the hub only to control the others. A node runs one job at a time until you change **Jobs at once** in **Set up…**. The hub's own limits stay in **Settings → Queue & indexing**.

### Limit a machine to some jobs

**Set up…** has **Jobs it takes**: the encoders and the output resolutions a machine runs. For example, give your fastest computer x265 at 2160p, and another one x264 up to 1080p, then queue everything for any machine. Once there's a node, **This machine** has it too.

- It applies to jobs set to **Any machine**, including ones already in the queue. A job set to a machine with **Run on** runs there whatever its limits are, and so do new jobs when **New jobs run on** names a machine.
- The resolution is the finished video's, after the crop and the resize filter: a 2160p source resized to 1080p counts as 1080p. A crop to a wide picture keeps its class, so 3840x1600 is 2160p. A resize in a custom script isn't seen.
- **Remux / reuse** is every job that doesn't encode video.
- A machine doesn't take other jobs when it has nothing to do. If no machine takes a job, it waits, and the queue says why.

### Pause, cancel, and priority

The Queue page controls jobs on nodes like its own: **Cancel job**, **Pause**, **Resume**, **Priority**, and **Pause after pass 1** all reach them, and the job's **Log** tab shows the node's output live. **Pause** holds every machine. [Start when idle](../usage/queue.md#start-when-idle) watches only the hub's keyboard and mouse, and its **Pause while I'm using the computer** pauses only the hub's jobs. Nothing pauses a node while someone uses it.

### Whose settings a job uses

| From the hub | From the node's own VideoForge |
| --- | --- |
| Everything in the job: template, encoder, tracks, output name | Tool paths, from its active profile |
| Encoder and tool priority, audio encodes at once | VapourSynth plugins, rule sets |
| [Custom audio encoders](../usage/commands.md#custom-audio-encoders) | Whether those may run a command |
| Which jobs a node takes, how many it runs at once, its folders, its storage limit | The free space to keep (`min_free_gb`) |

## When the connection is lost

A node goes on with its job without the hub. The queue shows it as offline; when it's back, it sends what happened meanwhile, including a finished result. Restarting the hub doesn't stop jobs on nodes either.

An offline node's job is never given to another machine by itself, since the node may still be encoding. If it won't come back, choose **Take back** on its row: the job is queued again for any machine, and the node stops working on it if it returns. **Cancel job** works on an offline node's job too.

To hear about it when you're not looking at the page, tick **Node offline during a job** on a [notification](../actions.md#notifications). It's sent once the node has been away for 2 minutes, so a short cut or a hub restart says nothing.

If the node itself stops, the job is queued again once the node is back, and it skips the steps it had finished there. After three such losses in a row, the job fails.

## Update

The hub refuses a node on another version, so update them together:

1. On the hub, choose **Stop after active jobs** and let the running jobs finish. A node stopped during a job loses the step it was on.
2. Update the hub as usual ([Windows](../getting-started/windows.md#update), [Docker](../getting-started/docker.md#update-and-inspect-logs)).
3. Update each node:
    - **Windows tray:** choose **Quit**, extract the new ZIP, and start its VideoForge.exe once. It still knows the hub and key.
    - **Docker:** pull the new image and start the container again.
4. Check that **Settings → Nodes** says **Online** for each, then start the queue.

A node still on the old version finishes the job it's on, but gets no more until it's updated.

## Change or remove a node

**Set up…** changes its name, folders, and limits at any time. How it gets your files can't change while it runs a job, and it can't be removed then either: cancel the job first, or take it back if the node is offline.

**Remove…** stops its key. Jobs set to run on it can then run on any machine, and files it made stay where they are. On the computer itself, choose **Use VideoForge on this computer** in the tray, or stop the command or container.

## Docker

### A node in Docker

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

DEE and qaac go in `./tools`, as for [the full app](../getting-started/docker.md#add-dee-or-qaac). For other settings of its own, mount a [`videoforge.local.toml`](settings.md) at `/app/videoforge.local.toml`. `docker logs` shows whether it's connected.

On **Unraid**, add a second container from the same image. Set **Post Arguments** to `videoforge node`, add the three `VIDEOFORGE_` settings above as **Variables**, and put `--no-healthcheck` in **Extra Parameters**.

### The hub in Docker

The Compose example publishes the port to the Docker host only (`127.0.0.1:8765:8765`), so no other computer can connect. Publish `8765:8765`, and read [Network access](../getting-started/docker.md#network-access) first. Use the Docker host's address in `--hub`, not the container's.

## Behind a reverse proxy

A node can connect through the proxy in front of the hub: use its `https://` address in `--hub`. The proxy has to:

- serve VideoForge at the root of a hostname, not under a path such as `/videoforge`
- forward WebSocket connections
- let `/api/nodes/connect` and `/api/nodes/runs/` through without a login of its own, since a node has only its key
- accept request bodies of 16 MiB, for nodes with **No shared storage**. nginx allows 1 MB unless you set `client_max_body_size 20m;`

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

- Previews, indexing from the queue, auto-crop, field scans, test encodes, CRF searches, and the settings optimizer
- Jobs with [edited commands](../usage/commands.md), since the commands name the hub's tools
- Notifications and actions

The hub doesn't install plugins, rule sets, or tools on a node.

## Logs

A job's log is on the hub, wherever the job ran. A node also keeps a log of its own, about its connection and the jobs it took: `node/<id>/logs/` in its [data folder](storage.md#application-data), where `<id>` is the part of the key before the dot. In a terminal or Docker, the same lines are printed.
