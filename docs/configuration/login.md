# Login

VideoForge can ask for a username and password before it can be used. The login is off by default, because VideoForge listens only on its own computer until you turn on network access (the Windows tray's **Enable network access…**, Docker, or `--host`).

It works the way Sonarr and Radarr do: one username and password, a login page, and an option to skip the login for local addresses. It keeps other people on your network, or the internet, out of VideoForge. It's not meant to put VideoForge on the open web.

## Turn it on

1. Open **Settings › Access**.
2. Choose **Ask for it**:
    - **Except from local addresses** (the default): this computer and private networks (`192.168.x.x`, `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, IPv6 `fc00::/7` and link-local) skip the login. Everyone else logs in. Tick **Count VPN addresses (100.64.x.x) as local** to add `100.64.0.0/10`, the range Tailscale, Headscale and NetBird give your devices. Leave it off otherwise: some internet providers use that range for their customers. WireGuard and ZeroTier usually hand out private addresses, which count as local already.
    - **From every address**: every browser logs in, the home network included.
3. Enter a username and a password of at least 6 characters, then select **Turn on login**.

The browser you're using stays logged in. A login lasts 30 days. Changing the username or password logs out every other browser. **Log out**, in the sidebar or on the same tab, ends this browser's login. The login page has the theme button too, top right.

## What it covers

Every page of VideoForge, its API (`/api/...`) and its live updates need the login. Only `/api/health` stays open, which VideoForge uses to find a copy that's already running. [Nodes](nodes.md#security) use a key of their own in place of the login. The page's own files load either way, so it can show the login form.

A script or another app on a local address can still use the whole API while **Except from local addresses** is chosen. Anywhere else, it needs the API key.

After 10 wrong passwords from one address within 15 minutes, that address has to wait until the oldest of them is 15 minutes old. Other addresses can still log in.

## API key

The API key lets an app or script control the queue without the login: a Stream Deck button, Home Assistant, a scheduled task on another computer. VideoForge makes one when you turn the login on. Copy it from **Settings › Access**; **New key** replaces it, and the old one stops working at once. Changing the password keeps the key.

It reaches only the queue's state and controls:

| Request | Does |
| --- | --- |
| `GET /api/queue` | The queue's state: running, paused, the current job, how many are queued |
| `POST /api/queue/start` | Starts the queued jobs |
| `POST /api/queue/stop` | Stops after the current job |
| `POST /api/queue/cancel` | Cancels the running job |
| `POST /api/queue/pause` / `resume` | Pauses or resumes the running job's tools |
| `POST /api/queue/schedule` | Starts the queue at a time (`{"at": <epoch seconds>}`, or `null` to cancel) |
| `POST /api/queue/idle-start` | The Start when idle rule |

Everything else, such as files, jobs, templates and settings, still needs the login. Send the key in an `X-Api-Key` header:

```sh
curl -X POST -H "X-Api-Key: <key>" http://192.168.1.50:8765/api/queue/start
```

An app that can only call a URL (a webhook) can put it in the URL instead: `http://192.168.1.50:8765/api/queue/start?apikey=<key>`. Prefer the header where you can: a URL can end up in logs and browser history.

Use VideoForge's IP address, or add the hostname with `--allow-host` / `VIDEOFORGE_ALLOW_HOST`, or the request gets _Host is not allowed_.

## Behind a reverse proxy

A request that arrives through a proxy (one carrying `Forwarded`, `X-Forwarded-For` or `X-Real-IP`) never counts as local, even when the proxy runs on the same computer. Without that rule, a proxy on the same machine would let every visitor from the internet skip the login.

Without HTTPS, the password crosses the network as plain text. Put VideoForge behind a proxy with TLS (such as Caddy or nginx) or use Tailscale if it's reachable from outside your home network. The login cookie is marked secure when the page is served over HTTPS, including through a proxy that sends `X-Forwarded-Proto: https`.

## Locked out

The login is kept in `auth.json` in the [data folder](storage.md), not in the database, so a configuration backup never carries it.

1. Close VideoForge (for Docker, stop the container).
2. Delete `auth.json` from the data folder (`%APPDATA%\VideoForge` on Windows, `./data` in the Compose example).
3. Start VideoForge again. The login is off.

If `auth.json` can't be read, VideoForge refuses every login rather than leaving the door open, and its log says so.
