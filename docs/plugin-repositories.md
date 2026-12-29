# Plugin repositories

A plugin repository is a web address with a list of plugins and rule sets. Add one, and VideoForge can install from it and tells you when there is a newer version. The format is the one [NfoForge](https://github.com/jesterr0/NfoForge) uses, so one address can serve both programs; each shows only its own plugins.

!!! warning "A plugin can do whatever VideoForge can"

    Plugins and rule sets run inside VideoForge, with its access to your files and network. VideoForge checks that a download is the file the repository describes, not that it is harmless. Add only a repository whose maker you trust. VideoForge comes with none.

## Add a repository

1. Open **Settings → Plugins** and find **Repositories**.
2. Paste the address of its `plugins.json`, and a token if it is private.
3. Choose **Add repository**. It is saved only if it could be read.
4. Under **Available from repositories**, choose **Install…**, then **Install on restart**.
5. Restart VideoForge.

Get the address from the repository's maker. It usually looks like one of these:

| Kept on | Address | Token |
| --- | --- | --- |
| [Enc0re](#on-an-enc0re-site) site | `https://SITE/api/v1/plugins.json` | Always: a **read-only** one, from **Account → API tokens** on the site |
| GitHub | `https://raw.githubusercontent.com/OWNER/REPOSITORY/main/plugins/plugins.json` | If private: a fine-grained one for that repository, with **Contents: Read-only** |
| Gitea | `https://HOST/OWNER/REPOSITORY/raw/branch/main/plugins/plugins.json` | If private: one with **repository: Read** |
| A web server | Where `plugins.json` is | None |

On a server that other devices reach, including Docker, plugins can't be changed from the page until you allow it. Set up a [login](configuration/login.md) first. Then tick **Allow plugin changes from the page** in the [Windows tray](getting-started/windows.md#plugin-changes), start VideoForge with `--plugin-management`, or set `VIDEOFORGE_PLUGIN_MANAGEMENT=true`.

## Update

VideoForge looks for updates by itself, and installs them when you say so:

1. While its page is open, VideoForge reads your repositories once a day. When an installed plugin or rule set has a newer version, a notice names it on every page.
2. Choose **Review**, then **Update…**. The dialog shows both versions and what changed.
3. Choose **Update on restart**, and restart VideoForge when the queue suits you. A running encode is not touched.

**Check for updates** reads the repositories right away. **Dismiss** hides the notice until there is another version.

An update keeps the plugin's settings, its data and whether it is enabled. [Presets it ships](plugins.md#ship-presets-with-a-plugin) are brought up to date by the same restart.

### If you installed the plugin from a ZIP

VideoForge doesn't know where a ZIP came from, so it doesn't point out updates for it. Add the repository and choose **Replace…** once; from then on the plugin gets its updates from there. Installing a ZIP over it by hand undoes that.

## What the list says

| It says | Meaning |
| --- | --- |
| 1.0 installed, 1.1 available | **Update…** installs it |
| 1.1 installed, up to date | Nothing to do |
| 1.0 installed from a ZIP | See [above](#if-you-installed-the-plugin-from-a-zip) |
| Changes on next start | Restart VideoForge to finish it |
| Installed from another repository | Only the repository a plugin came from updates it. To switch, remove the plugin, restart, and install it from here |
| Does not fit | It needs a newer VideoForge, or was built for another Python version or system; the text says which |

## What VideoForge checks

- Addresses must use HTTPS. Plain HTTP only works for this machine and the local network.
- A download must have the size and SHA-256 the repository lists, or it is not opened. Then it goes through the same checks as [a ZIP you choose yourself](plugins.md#install-and-configure), and must hold the plugin and version that was offered.
- Nothing in a plugin runs before the restart.
- A token is sent only to the repository's own host, not to one it redirects to, and is never shown again.

Repositories and tokens are kept in `plugin-repositories.json` in the [data folder](configuration/storage.md#application-data), as plain text. They are shared by all profiles and are not part of a configuration backup. Don't share that file.

## Publish your own

A repository is one JSON file and the plugins' ZIPs. [Make the ZIP](plugins.md#package-a-plugin) as usual, for a plugin or a [rule set](plugins.md#a-rule-set-as-a-plugin). These manifest keys are for repositories, on top of the ones a ZIP needs:

```toml
summary = "What it does, in a line"      # shown in the list
author = "You"
homepage = "https://example.com/my-plugin"
min_app = "0.4.0"                        # the oldest VideoForge it works with
```

Set `min_app` for a rule set in particular: rule sets use VideoForge's own types, which can change between versions. It is checked when installing from a repository, not for a ZIP chosen by hand.

In a repository, a plugin's id is lowercase letters and digits, with single `_` or `-` between them.

### On an Enc0re site

[Enc0re](https://github.com/jesterr0/enc0re) is a site for a group's claims. From version 0.5.0 it is also a plugin repository for the group's members, and writes the JSON file itself.

As a manager of the site:

1. On its **Tools** page, add a tool for the plugin, once. If there is no Tools page, an admin turns it on under **Settings → Modules**.
2. Choose **New release** and pick the ZIP. The version is filled in from its manifest.
3. Write what changed, which VideoForge shows with the update, and publish.

The site reads the Python version and system of `.pyd` and `.so` files from their names. It can't tell for `.pyc` files, and offers them to everyone; VideoForge refuses them when installing if they are for another Python version.

Members add the address the **Tools** page shows, with a read-only token of their own. If they use NfoForge with the same site, the address is the same there. Revoking a member's token stops their installs and updates; what they already installed keeps working.

### Anywhere else

Put `plugins.json` and the ZIPs together on a web server or in a git repository:

```json
{
  "schema": 1,
  "name": "My plugins",
  "plugins": [
    {
      "app": "videoforge",
      "id": "library_scan",
      "name": "Library scan",
      "summary": "Scan the library after encoding",
      "versions": [
        {
          "version": "1.1",
          "api": 1,
          "min_app": "0.4.0",
          "date": "2026-12-22",
          "changes": "What changed",
          "files": [
            { "url": "library_scan-1.1.zip", "sha256": "…", "size": 20480 }
          ]
        }
      ]
    }
  ]
}
```

- `app` must be `videoforge`. Entries for other programs are passed over.
- `version` and `api` are the manifest's `version` and `api_version`.
- `url` may be relative to the JSON file.
- `size` is in bytes. This prints it with the SHA-256:

  ```sh
  python -c "import hashlib,sys; d=open(sys.argv[1],'rb').read(); print(hashlib.sha256(d).hexdigest(), len(d))" library_scan-1.1.zip
  ```

- For a plugin [without source](plugins.md#ship-it-without-source), say what it was built for. Bytecode (`.pyc`) needs `python` only. For compiled modules, list one file per system, each with `python` (such as `"3.13"`) and `platform` (`"win_amd64"` or `"linux_x86_64"`). Leave both out for one that runs anywhere.

To publish an update, add the new ZIP and version beside the old ones. Never replace a published ZIP: a new version is only seen by its number. Keep older versions for people whose VideoForge is too old for the newest.

## When something does not work

| What it says | What to do |
| --- | --- |
| It asks for a token, or refuses the one given | The token is missing, expired, revoked, or can't read this repository. Add the address again with a new token |
| There is nothing at its address (HTTP 404) | Check the address: on GitHub and Gitea it must be the **raw** file's. Many hosts also say this for a private repository without a token. An Enc0re site says it while its Tools module is off |
| This is not a plugin repository (no JSON) | The address is that of a web page. Use the raw file's |
| Its size or sha256 differs | The ZIP was changed after the JSON file was written. Its maker has to publish it again |
| Left out: … | The repository describes that plugin or version wrongly; the text says how |
| The buttons are greyed out | Plugin management is off on this server; see [Add a repository](#add-a-repository) |
| A new version does not show | Choose **Check for updates**. Some hosts keep a raw file for a few minutes |

If an update doesn't work for you, install the older version's ZIP over it with **Install ZIP…**.
