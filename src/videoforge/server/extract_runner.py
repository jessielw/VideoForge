"""Tools › Batch extract's runs: one batch at a time on a thread of its own, beside the queue (never in it).

Each file is identified again when its turn comes (mkvmerge -J: what's chosen is checked against what's there
now) and extracted (core/extract.py). The state goes to the page as an "extract" event: at once when a file
starts or ends, at most every PROGRESS_S while mkvextract reads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
from pathlib import Path
import threading
import time
from typing import Any

from videoforge.core import extract
from videoforge.core.config import Tools
from videoforge.core.execute import process
from videoforge.server.events import EventHub

logger = logging.getLogger(__name__)

PROGRESS_S = 0.25


@dataclass(slots=True)
class FileRun:
    path: Path
    keys: list[str]
    status: str = "queued"  # queued, running, done, failed, canceled
    fraction: float = 0.0
    result: extract.Result = field(default_factory=extract.Result)
    error: str = ""

    def view(self) -> dict[str, Any]:
        r = self.result
        return {
            "path": str(self.path),
            "keys": self.keys,
            "status": self.status,
            "fraction": round(self.fraction, 3),
            "written": [str(p) for p in r.written],
            "kept": [str(p) for p in r.kept],
            "fell_back": r.fell_back,
            "full_read": r.full_read,
            "error": self.error,
        }


class ExtractRunner:
    def __init__(self, events: EventHub) -> None:
        self._events = events
        self._lock = threading.Lock()
        self._files: list[FileRun] = []
        self._options = extract.Options()
        self._cancel: process.CancelToken | None = None
        self._thread: threading.Thread | None = None
        self._last_sent = 0.0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "folder": str(self._options.folder) if self._options.folder else None,
                "files": [f.view() for f in self._files],
            }

    def start(self, files: list[tuple[Path, list[str]]], options: extract.Options, tools: Tools) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError("A batch extract is running already")
            self._files = [FileRun(path, keys) for path, keys in files]
            self._options = options
            self._cancel = process.CancelToken()
            self._thread = threading.Thread(target=self._run, args=(tools,), name="batch-extract", daemon=True)
            self._thread.start()
        self._send(force=True)

    def cancel(self) -> None:
        with self._lock:
            if self._cancel is not None:
                self._cancel.cancel()

    def close(self) -> None:
        self.cancel()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=10)

    def _send(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_sent < PROGRESS_S:
            return
        self._last_sent = now
        self._events.publish("extract", state=self.snapshot())

    def _run(self, tools: Tools) -> None:
        cancel = self._cancel or process.CancelToken()
        for f in self._files:
            if cancel.cancelled:
                f.status = "canceled"
                continue
            f.status = "running"
            self._send(force=True)

            def progress(fraction: float, f: FileRun = f) -> None:
                f.fraction = fraction
                self._send()

            def log(line: str, f: FileRun = f) -> None:
                logger.info("Batch extract %s: %s", f.path.name, line)

            try:
                source = extract.identify(f.path, tools.mkvmerge)
                f.result = extract.extract(
                    source, f.keys, tools, self._options, log=log, progress=progress, cancel=cancel
                )
                f.status = "done"
                f.fraction = 1.0
            except process.Cancelled:
                f.status = "canceled"
            except (extract.ExtractError, process.ToolError, OSError) as ex:
                f.status = "failed"
                f.error = str(ex)
                logger.warning("Batch extract %s failed: %s", f.path.name, ex)
            except Exception as ex:  # a file's bug must not leave the batch running forever
                f.status = "failed"
                f.error = f"{type(ex).__name__}: {ex}"
                logger.exception("Batch extract %s failed", f.path.name)
            self._send(force=True)
        with self._lock:
            self._thread = None
        self._send(force=True)
