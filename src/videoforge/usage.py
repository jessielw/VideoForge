"""How busy this computer is: CPU, memory, and the CPU's temperature where the system tells it."""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

import psutil

logger = logging.getLogger(__name__)
SHORTEST = 1.5  # seconds: asked again sooner, the last answer stands (several pages may ask)
LONGEST = 15.0  # ... and over a longer time the CPU's average says little about now
# Sensors by driver: Intel, AMD (two drivers), ARM boards. The others are drives, network cards or the board.
CPU_SENSORS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "soc_thermal")
WHOLE_CPU = ("Package", "Tdie", "Tctl")  # labels of the whole CPU's sensor, among its cores'
# Parts of cpu_times() that are in another part already
_COUNTED = {"interrupt", "dpc"} if os.name == "nt" else {"guest", "guest_nice"}


class Meter:
    """The CPU's load is measured from one read() to the next."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._at = time.monotonic()
        self._busy, self._total = _cpu_seconds()
        self._last: dict[str, Any] | None = None

    def read(self) -> dict[str, Any]:
        """{cpu: % or None when it isn't known yet, ram_used, ram_total: bytes, temperature: °C or None}."""
        with self._lock:
            now = time.monotonic()
            if self._last is not None and now - self._at < SHORTEST:
                return self._last
            busy, total = _cpu_seconds()
            cpu = None
            if SHORTEST / 2 <= now - self._at <= LONGEST and total > self._total:
                cpu = round(min(max((busy - self._busy) / (total - self._total), 0.0), 1.0) * 100, 1)
            self._at, self._busy, self._total = now, busy, total
            memory = psutil.virtual_memory()
            self._last = {
                "cpu": cpu,
                "ram_used": memory.total - memory.available,
                "ram_total": memory.total,
                "temperature": temperature(),
            }
            return self._last


def _cpu_seconds() -> tuple[float, float]:
    """(busy, all) since the computer started, over all its cores."""
    times = {k: v for k, v in psutil.cpu_times()._asdict().items() if k not in _COUNTED}
    total = sum(times.values())
    return total - times.get("idle", 0.0) - times.get("iowait", 0.0), total


def temperature() -> float | None:
    """The CPU's, in °C. None where the system doesn't tell it: Windows (only to a driver), and most virtual machines."""
    read = getattr(psutil, "sensors_temperatures", None)
    if read is None:
        return None
    try:
        found = read()
    except (OSError, ValueError) as ex:
        logger.debug("No temperatures: %s", ex)
        return None
    for name in CPU_SENSORS:
        sensors = [s for s in found.get(name) or [] if s.current and 0 < s.current < 150]
        if whole := [s for s in sensors if s.label.startswith(WHOLE_CPU)]:
            sensors = whole
        if sensors:
            return round(max(s.current for s in sensors), 1)
    return None
