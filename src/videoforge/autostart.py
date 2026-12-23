"""Start with Windows: the user's own Run key, so it needs no administrator. And how to start VideoForge again."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "VideoForge node"


def command(*args: str) -> list[str]:
    """VideoForge with these arguments, without a console: the portable build's VideoForge.exe, else this Python."""
    if (root := os.environ.get("VIDEOFORGE_ROOT")) and (exe := Path(root) / "VideoForge.exe").is_file():
        return [str(exe), *args]
    python = Path(sys.executable)
    windowed = python.with_name("pythonw.exe")
    return [str(windowed if windowed.is_file() else python), "-m", "videoforge", *args]


def start(*args: str) -> None:
    """VideoForge again, on its own: it goes on when this one ends."""
    subprocess.Popen(
        command(*args), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True
    )


def current() -> str | None:
    """What starts at login, or None."""
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, NAME)[0])
    except FileNotFoundError:
        return None


def turn(on: bool, *args: str) -> None:
    """Start VideoForge with these arguments at login, or don't."""
    if sys.platform != "win32":
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command(*args)))
        else:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
