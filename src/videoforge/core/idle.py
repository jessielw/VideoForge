"""Start when idle: how long since the last keyboard or mouse input on this machine, and the rule that
starts the queue once that's long enough (inside a time window).

`idle_seconds()` is None where the input time can't be read: Linux without X11's `xprintidle` (Wayland),
Docker (the container sees no input), or a failure. A video watched without touching anything counts as
idle: the window is how the user keeps the rule to the hours they're away.
"""

from __future__ import annotations

from datetime import time as clock_time
import logging
import os
import re
import shutil
import subprocess
import sys

from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

IN_USE = 60.0  # input within this many seconds: someone's using the computer (pause_in_use pauses)
RESUME_IDLE = 300.0  # ... and a run paused for that resumes after this long without input
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


class IdleStart(BaseModel):
    """Start the queue when the computer has had no input for `minutes`, at a time inside `start_from` -
    `until` (local "HH:MM", both or neither; a window past midnight wraps), with jobs queued. A standing
    rule: it starts the queue again whenever that's true and the queue isn't running."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    minutes: int = Field(default=60, ge=1, le=24 * 60)
    start_from: str | None = None
    until: str | None = None
    pause_in_use: bool = True  # a run this rule started pauses while the computer's used, resumes once idle

    @model_validator(mode="after")
    def window(self) -> IdleStart:
        if (self.start_from is None) != (self.until is None):
            raise ValueError("Give both ends of the time window, or neither")
        for end in (self.start_from, self.until):
            if end is not None and not _HHMM.match(end):
                raise ValueError(f"Not a time (HH:MM): {end}")
        return self

    def in_window(self, now: clock_time) -> bool:
        if self.start_from is None or self.until is None or self.start_from == self.until:
            return True
        start, end, t = self.start_from, self.until, f"{now.hour:02d}:{now.minute:02d}"
        return start <= t < end if start < end else t >= start or t < end


def idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input, or None where that can't be read."""
    try:
        if sys.platform == "win32":
            return _windows()
        if sys.platform == "darwin":
            return _macos()
        return _x11()
    except Exception as ex:  # an odd system: the rule just doesn't apply
        logger.debug("Idle time not readable: %s", ex)
        return None


def _windows() -> float | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class LastInputInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LastInputInfo(cbSize=ctypes.sizeof(LastInputInfo))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF  # dwTime is the 32-bit tick: wraps together
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000


def _macos() -> float | None:
    out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True, timeout=5).stdout
    m = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


def _x11() -> float | None:
    if not os.environ.get("DISPLAY") or (tool := shutil.which("xprintidle")) is None:
        return None
    out = subprocess.run([tool], capture_output=True, text=True, timeout=5)
    return int(out.stdout.strip()) / 1000 if out.returncode == 0 else None
