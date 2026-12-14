"""Show a file or folder in the computer's file manager: only for a browser on the machine the server runs on
(a remote browser, or one outside a Docker container, would open nothing it can see)."""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import subprocess
import sys

from fastapi import Request


def in_container() -> bool:
    return Path("/.dockerenv").exists()


def local(request: Request) -> bool:
    """The browser is on this machine, and this machine has a desktop to show a folder on."""
    host = request.client.host if request.client else ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    return loopback and not in_container()


def reveal(path: Path) -> None:
    """Open the file manager at `path`: a file is selected in its folder (Windows, macOS), a folder opened."""
    if sys.platform == "win32":
        if path.is_file():
            # explorer wants /select,"path" as one argument, quoted its own way (a list would quote it whole)
            subprocess.Popen(f'explorer /select,"{path}"')  # no shell: explorer parses its own line
        else:
            os.startfile(path)  # noqa: S606 - a folder path, opened by its default app
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)] if path.is_file() else ["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path if path.is_dir() else path.parent)])
