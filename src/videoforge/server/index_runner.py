"""Tools › Batch index's runs: one batch at a time on a thread of its own, beside the queue (never in it).

Each file in turn: the queue lets the tool take its source (JobQueue.claim_source: no job on it is queued,
running or in the index lane, and none can be until the file is done), then each chosen source filter's index
is built in the source's work folder (core/video/batch_index.py), one after the other. An index already there is
kept unless the batch replaces them. The state goes to the page as a "batch-index" event: at once when a file
starts or ends, at most every PROGRESS_S while an index builds.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any

from videoforge.core.config import Tools
from videoforge.core.execute import process
from videoforge.core.pipeline.steps import StepProgress, run_steps
from videoforge.core.video import batch_index
from videoforge.core.video.settings import SourceFilter
from videoforge.core.workdir import plain_work_path, work_dir
from videoforge.server.events import EventHub

if TYPE_CHECKING:
    from videoforge.server.queue import JobQueue

logger = logging.getLogger(__name__)

PROGRESS_S = 0.25


@dataclass(slots=True)
class FileRun:
    path: Path
    work: Path
    status: str = "queued"  # queued, running, done, skipped (a job is on it), failed, canceled
    fraction: float = 0.0
    built: list[SourceFilter] = field(default_factory=list)
    kept: list[SourceFilter] = field(default_factory=list)  # there already
    error: str = ""

    def view(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "status": self.status,
            "fraction": round(self.fraction, 3),
            "built": [f.value for f in self.built],
            "kept": [f.value for f in self.kept],
            "error": self.error,
        }


class IndexRunner:
    def __init__(self, events: EventHub, queue: JobQueue) -> None:
        self._events = events
        self._queue = queue
        self._lock = threading.Lock()
        self._files: list[FileRun] = []
        self._filters: list[SourceFilter] = []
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
                "filters": [f.value for f in self._filters],
                "files": [f.view() for f in self._files],
            }

    def start(self, files: list[Path], filters: list[SourceFilter], replace: bool, tools: Tools) -> None:
        with self._lock:
            if self.running:
                raise RuntimeError("A batch index is running already")
            root = self._queue.work_root
            self._files = [FileRun(p, work_dir(p, root)) for p in files]
            self._filters = list(dict.fromkeys(filters))
            app = self._queue.app  # the Settings' priorities, as the index lane's tools get them
            self._cancel = process.CancelToken(encoder_priority=app.encoder_priority, tool_priority=app.tool_priority)
            self._thread = threading.Thread(
                target=self._run, args=(replace, tools.vspipe, root), name="batch-index", daemon=True
            )
            self._thread.start()
        self._send(force=True)

    def cancel(self) -> None:
        with self._lock:
            if self._cancel is not None:
                self._cancel.cancel()

    def drop(self, path: Path) -> bool:
        """Take a file that is still waiting out of the batch; False when it isn't waiting (started, or not in it)."""
        key = os.path.normcase(os.path.abspath(path))
        with self._lock:
            f = next(
                (f for f in self._files if f.status == "queued" and os.path.normcase(os.path.abspath(f.path)) == key),
                None,
            )
            if f is None:
                return False
            self._files.remove(f)
        self._send(force=True)
        return True

    def _take(self) -> FileRun | None:
        """The next waiting file, marked running (so drop leaves it alone), or None."""
        with self._lock:
            f = next((f for f in self._files if f.status == "queued"), None)
            if f is not None:
                f.status = "running"
            return f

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
        self._events.publish("batch-index", state=self.snapshot())

    def _run(self, replace: bool, vspipe: str, root: Path | None) -> None:
        cancel = self._cancel or process.CancelToken()
        while (f := self._take()) is not None:
            if cancel.cancelled:
                f.status = "canceled"
                continue
            if not f.path.is_file():
                f.status, f.error = "failed", "Not found"
                self._send(force=True)
                continue
            if reason := self._queue.claim_source(f.work):
                f.status, f.error = "skipped", f"{reason}. Index it once that's done"
                self._send(force=True)
                continue
            self._send(force=True)
            try:
                if root is not None and not plain_work_path(root, f.work):
                    raise OSError("The work folder is linked to another location")
                self._index(f, replace, vspipe, cancel)
                f.status, f.fraction = "done", 1.0
            except process.Cancelled:
                f.status = "canceled"
            except (process.ToolError, OSError) as ex:
                f.status, f.error = "failed", str(ex)
                logger.warning("Batch index %s failed: %s", f.path.name, ex)
            except Exception as ex:  # a file's bug must not leave the batch running forever
                f.status, f.error = "failed", f"{type(ex).__name__}: {ex}"
                logger.exception("Batch index %s failed", f.path.name)
            finally:
                self._queue.release_source(f.work)
            self._send(force=True)
        with self._lock:
            self._thread = None
        self._send(force=True)

    def _index(self, f: FileRun, replace: bool, vspipe: str, cancel: process.CancelToken) -> None:
        n = len(self._filters)
        f.work.mkdir(parents=True, exist_ok=True)

        def log(line: str) -> None:
            logger.debug("Batch index %s: %s", f.path.name, line)

        for i, flt in enumerate(self._filters):
            if batch_index.indexed(f.path, flt, f.work) and not replace:
                f.kept.append(flt)
                continue
            batch_index.remove(f.path, flt, f.work)

            def progress(p: StepProgress, i: int = i) -> None:
                f.fraction = (i + p.fraction) / n
                self._send()

            script = batch_index.script_path(f.path, flt, f.work)
            if flt is SourceFilter.BESTSOURCE:
                script.write_text(batch_index.script(f.path, flt, f.work), encoding="utf-8")
            try:
                logger.info("Batch index %s: %s", f.path.name, batch_index.LABELS[flt])
                run_steps(
                    [batch_index.step(f.path, flt, vspipe, f.work)],
                    {},
                    log=log,
                    cancel=cancel,
                    progress=progress,
                    runner=self._queue.services.runner,  # the index lane's (tests fake it)
                )
            finally:
                script.unlink(missing_ok=True)
            if not batch_index.indexed(f.path, flt, f.work):
                raise process.ToolError(f"{batch_index.LABELS[flt]} wrote no index")
            f.built.append(flt)
            f.fraction = (i + 1) / n
