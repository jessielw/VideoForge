# Login

VideoForge can ask for a username and password before it can be used. The login is off by default, because VideoForge listens only on its own computer until you turn on network access (the Windows tray's **Enable network access…**, Docker, or `--host`).

It works the way Sonarr and Radarr do: one username and password, a login page, and an option to skip the login for local addresses. It keeps other people on your network, or the internet, out of VideoForge. It's not meant to put VideoForge on the open web.

## Turn it on

1. Open **Settings › Access**.
2. Choose **Ask for it**:
    - **Except from local addresses** (the default): this computer and private networks (`192.168.x.x`, `10.x.x.x`, `172.16.x.x` to `172.31.x.x`, IPv6 `fc00::/7` and link-local) skip the login. Everyone else logs in.
    - **From every address**: every browser logs in, the home network included.
3. Enter a username and a password of at least 6 characters, then select **Turn on login**.

The browser you're using stays logged in. A login lasts 30 days. Changing the username or password logs out every other browser. **Log out** on the same tab ends this browser's login.

## What it covers

Every page of VideoForge, its API (`/api/...`) and its live updates need the login. Only `/api/health` stays open, which VideoForge uses to find a copy that's already running. The page's own files load either way, so it can show the login form.

A script or another app (a Stream Deck button, Home Assistant) on a local address can still use the API while **Except from local addresses** is chosen. Outside it, the API needs the login's cookie. There's no API key yet.

## Behind a reverse proxy

A request that arrives through a proxy (one carrying `Forwarded`, `X-Forwarded-For` or `X-Real-IP`) never counts as local, even when the proxy runs on the same computer. Without that rule, a proxy on the same machine would let every visitor from the internet skip the login.

Without HTTPS, the password crosses the network as plain text. Put VideoForge behind a proxy with TLS (such as Caddy or nginx) or use Tailscale if it's reachable from outside your home network. The login cookie is marked secure when the page is served over HTTPS, including through a proxy that sends `X-Forwarded-Proto: https`.

## Locked out

The login is kept in `auth.json` in the [data folder](storage.md), not in the database, so a configuration backup never carries it.

1. Close VideoForge (for Docker, stop the container).
2. Delete `auth.json` from the data folder (`%APPDATA%\VideoForge` on Windows, `./data` in the Compose example).
3. Start VideoForge again. The login is off.

If `auth.json` can't be read, VideoForge refuses every login rather than leaving the door open, and its log says so.
