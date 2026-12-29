# Windows portable

Use the portable ZIP to run VideoForge without a separate Python or Node.js installation.

## Install and launch

1. Download `VideoForge-<version>-windows-x64.zip` from [GitHub Releases](https://github.com/jessielw/VideoForge/releases).
2. Extract it to a folder where you can write files.
3. Run **VideoForge.exe** and check the tool status on **Settings**.

The ZIP includes Python, the built web app, VapourSynth and plugins, MKVToolNix, FFmpeg/ffprobe, MP4Box, x264, x265, SVT-AV1, SVT-AV1-HDR (needs an AVX2 CPU), opusenc, DeeZy, truehdd, dee_shim, qaac's frontend, HDR metadata tools and app-local Microsoft C++ runtime DLLs. See `tools/THIRD_PARTY.md` for versions, sources and licenses.

<!-- prettier-ignore -->
!!! tip "Optional user-supplied components"
    DDP / Atmos through DeeZy requires the Dolby Encoding Engine 6.7 tools folder and its license in `tools/DEE/`. Apple AAC through qaac requires Apple's CoreAudioToolbox in `tools/qaac/QTfiles64/`. FFmpeg AAC works without it.

The release builder runs indexing, preview, video/audio encoding and MKV/MP4 muxing checks before creating the ZIP. Recheck an extracted release from its folder with:

```powershell
.\runtime\python.exe scripts\verify_toolchain.py --smoke
```

## Tray and console

VideoForge.exe starts VideoForge in the tray. Choose **Open VideoForge** from the tray icon to open the page in your default browser, or **Quit** to stop it. Closing the browser tab leaves it running, including its active encodes. Starting VideoForge.exe again changes nothing: use the icon that's already in the tray.

Tick **Start when I log in** in the tray menu to have VideoForge start with Windows. It starts with the options it had when you ticked it. After an update, start the new version's VideoForge.exe once, and it's the one that starts from then on.

VideoForge.exe takes the [options of `serve`](../reference/cli.md#serve), such as `VideoForge.exe --port 9000`, and always runs in the tray. If it can't start, it shows why.

A browser does not reveal a dropped file's path. In Explorer select the files, press **Ctrl+Shift+C** (Copy as path), then **Ctrl+V** in a path field.

For a console session, open a terminal in the extracted folder:

```powershell
.\videoforge.cmd serve
```

To inspect the command line:

```powershell
.\videoforge.cmd --help
```

## Access from another device

VideoForge starts with access limited to this PC. To share it on a trusted network:

1. Right-click the VideoForge tray icon, choose **Enable network access…**, and confirm.
2. Quit and reopen VideoForge when your current jobs finish. If Windows Firewall prompts you about the bundled `pythonw.exe`, allow it on **Private networks** only. See [Windows Firewall network profiles](https://support.microsoft.com/en-us/windows/security/windows-security/firewall-and-network-protection-in-the-windows-security-app).
3. Open the address shown in the tray, such as `http://desktop-pc:8765`, on the other device. If that device cannot resolve the PC name, run `ipconfig` on the VideoForge PC and use its LAN IPv4 address with the same port.

The [login](../configuration/login.md) is off by default: anyone who can reach the port can control VideoForge and browse the files available to it. Turn it on under Settings › Access, keep VideoForge on a trusted network, and avoid forwarding its port through your router. To return to access from this PC only, choose **Disable network access…** and restart VideoForge.

The tray remembers your choice as an empty file named `tray-lan-enabled` in the VideoForge data folder (`%APPDATA%\VideoForge` unless you moved it with `--data-dir`). Creating or deleting that file while VideoForge is closed does the same as the menu. If you already set `VIDEOFORGE_HOST` or launch with `--host`, that setting controls the listening address. The network-enabled tray accepts the PC's hostname automatically. For other names such as a custom DNS alias, use `VIDEOFORGE_ALLOW_HOST` or `--allow-host`.

### Plugin changes

While VideoForge listens on the network, plugins can't be installed, removed or configured from the page, on this PC either. To allow it, turn on the [login](../configuration/login.md), then tick **Allow plugin changes** in the tray menu and reload the page. Plugins run their own code on this PC, so without the login anyone who can reach the port could install one.

It applies at once and is remembered, as an empty file named `tray-plugin-changes` in the data folder, also when you turn network access off and on again. The item is greyed out when `--plugin-management`, `--no-plugin-management` or `VIDEOFORGE_PLUGIN_MANAGEMENT` decides it.

## Run as a node

To have this PC run jobs for a VideoForge on another computer, right-click the tray icon and choose **Run as a node…**. See [Nodes](../configuration/nodes.md#in-the-windows-tray).

## Update

Stop VideoForge before updating. Extract a new release into a new folder and transfer your tool user-supplied files (DEE, its license, Apple runtime, custom plugins) and `videoforge.local.toml` if you use one. Keep the new release's bundled tools and notices. The queue, templates, and saved settings normally live separately in `%APPDATA%\VideoForge`.

If you use nodes, [update them together](../configuration/nodes.md#update) with the hub. Back up that data folder before changing versions; see [Storage and backups](../configuration/storage.md).

## Build your own ZIP

From a source checkout with the [development prerequisites](source.md):

```powershell
uv run python scripts/build_portable.py
```

The result is written under `build/portable/`.

Next: [create your first job](first-job.md).
