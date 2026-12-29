# Command line

From a source checkout, prefix commands with `uv run`. In a Windows portable build, use `.\videoforge.cmd` in place of `uv run videoforge`.

```sh
uv run videoforge --help
uv run videoforge serve --help
```

## Serve

```sh
uv run videoforge serve --port 8765
```

| Option | Meaning |
| --- | --- |
| `--host` | Listening interface. Defaults to `127.0.0.1` or the saved [Windows tray preference](../getting-started/windows.md#access-from-another-device) |
| `--port` | Listening port; default `8765` |
| `--allow-host` | Additional exact UI hostname or IP, without port; repeatable |
| `--allow-origin` | Additional browser origin such as `https://video.example`; repeatable |
| `--tray` | Run from a tray icon (Open, Quit); requires the `desktop` extra |
| `--data-dir` | Override the queue and application data folder |
| `--plugin-management` / `--no-plugin-management` | Allow or disable plugin ZIP installation, removal and configuration; defaults to the saved [Windows tray preference](../getting-started/windows.md#plugin-changes), else to enabled for loopback bindings only |

Each option except `--tray` also reads a variable: `VIDEOFORGE_HOST`, `VIDEOFORGE_PORT`, `VIDEOFORGE_DATA_DIR`, `VIDEOFORGE_ALLOW_HOST`, `VIDEOFORGE_ALLOW_ORIGIN` and `VIDEOFORGE_PLUGIN_MANAGEMENT` (`true` or `false`). An option on the command line wins over its variable. `--allow-host` and `--allow-origin` add to their variable's list, which is comma- or space-separated. The Docker image sets `VIDEOFORGE_HOST=0.0.0.0` and `VIDEOFORGE_DATA_DIR=/data`; see [Docker environment variables](../getting-started/docker.md#environment-variables).

The [login](../configuration/login.md) is off by default. Changing the host to `0.0.0.0` makes it listen beyond loopback; turn the login on, or provide your own access control, if remote users can reach it.

Requests can use IP addresses, `localhost`, the configured bind hostname, and exact names added with `--allow-host`. Tray instances listening on the network also accept the machine's hostname. Browser mutations and WebSockets must be same-origin, or use an explicit `--allow-origin`. Originless CLI and desktop requests remain supported.

Vite's default proxy preserves Host, so `http://localhost:5173` works without extra flags. For an authenticated reverse proxy, allow its public hostname and, if it rewrites Host or terminates TLS, its browser origin:

```sh
uv run videoforge serve --allow-host video.example --allow-origin https://video.example
```

Forward WebSocket upgrades too. Configure the public address explicitly; forwarded Host headers alone never expand the allowlist.

## Node

Runs jobs for a VideoForge on another computer. **Settings → Nodes** on that one makes the key and shows the whole command; see [Nodes](../configuration/nodes.md).

```sh
uv run videoforge node --hub http://192.168.1.10:8765 --key <key> --name encoder-1
```

| Option | Variable | Meaning |
| --- | --- | --- |
| `--hub` | `VIDEOFORGE_HUB` | The hub's address |
| `--key` | `VIDEOFORGE_NODE_KEY` | The node's key; the variable keeps it out of the process list |
| `--name` | `VIDEOFORGE_NODE_NAME` | Its name in its own log; the queue shows the name set on the hub |
| `--work-dir` | `VIDEOFORGE_NODE_WORK_DIR` | Put work files here instead of beside the source; not used without shared storage |
| `--cache-dir` | `VIDEOFORGE_NODE_CACHE_DIR` | Where a node without shared storage keeps its files; by default in the data folder |
| `--tray` | | Run from a tray icon, and remember the hub and key; without them, it asks for the hub's command (Windows). Requires the `desktop` extra |
| `--data-dir` | `VIDEOFORGE_DATA_DIR` | The VideoForge data folder on this computer, for its tool settings and plugins |

An option wins over its variable. Without `--hub` and `--key`, it uses the ones the tray remembered, if any. `--hub` is an address without a path, such as `https://video.example`.

Ctrl+C stops it and the job it was running. The hub queues that job again once the node is back, or when you choose **Take back**.

## Plan

Pair sources with existing encodes, subtitles, and chapters, then inspect the rule set's track plan:

```sh
uv run videoforge plan "D:\Sources\Season 01" --rule-set manual --orig-lang en --out plan.json
```

`--only` limits sources by substrings in their filenames. `--out` writes serialized plans for `run`. A blocking plan returns exit code **1**; an unblocked set returns **0**.

The CLI plans from discovered inputs and rule set rules. It does not export the queue editor's templates or per-job UI settings. Use the web queue for the full interactive video workflow.

## Run

```sh
uv run videoforge run plan.json --out-dir "D:\Finished" --verbose
```

`--out-dir` is required. `--only` filters by source-name substrings, and `-v` / `--verbose` shows tool output. Each plan runs through its pipeline and output validation.

The command returns **0** when every run is done, **1** for other job results, and **130** when interrupted with Ctrl+C. Configuration comes from the TOML files rather than saved server UI overrides.

## Validate

Run the chosen rule set's release checks on media files or MediaInfo `.txt` reports:

```sh
uv run videoforge validate "D:\Finished\Episode.mkv" --rule-set manual
uv run videoforge validate report.txt --rule-set manual --summary --min-severity block
```

`--summary` prints issue counts instead of per-file details. `--min-severity` accepts `warn` or `block`. A blocking result returns **1**.

Standalone validation uses `RuleSet.validate_release`. The manual rule set's detailed **plan-versus-output** checks happen during job execution; standalone `validate --rule-set manual` does not reconstruct those checks without the original plan. A custom rule set can supply release-wide rules.
