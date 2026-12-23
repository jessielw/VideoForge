"""What a run did, kept on the node's disk until the hub has it: a lost connection, a hub restart or a crash here
loses nothing. One folder per run in `<data dir>/node/runs/`, its events one JSON object per line."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import shutil
import threading
from typing import Any

logger = logging.getLogger(__name__)
_RUN_ID = re.compile(r"[0-9a-f]{12,32}")
FILE = "events.jsonl"


class Spool:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._path = folder / FILE
        self._lock = threading.Lock()
        self._events: list[dict[str, Any]] = []  # the ones not sent on this connection yet
        self._seq = 0
        self.finished = False
        folder.mkdir(parents=True, exist_ok=True)
        for event in self._read():
            self._seq = event["seq"]
            self.finished = self.finished or event["kind"] == "finished"
        self._torn = self._path.is_file() and not self._path.read_bytes().endswith(b"\n")

    def _read(self) -> list[dict[str, Any]]:
        out = []
        try:
            with open(self._path, encoding="utf-8") as f:
                for line in f:
                    try:
                        event = json.loads(line)
                    except ValueError:  # cut off by a crash
                        continue
                    out.append(event)
        except OSError:
            pass
        return out

    def add(self, kind: str, **data: Any) -> None:
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "kind": kind, **data}
            self._events.append(event)
            self.finished = self.finished or kind == "finished"
            try:
                with open(self._path, "a", encoding="utf-8") as f:
                    if self._torn:
                        f.write("\n")
                        self._torn = False
                    f.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            except OSError as ex:  # a full disk: the hub still gets it while the connection holds
                logger.warning("Can't keep a run's events in %s: %s", self._path, ex)

    def resume(self, seq: int) -> None:
        """A new connection: everything after seq goes out again."""
        with self._lock:
            saved = {e["seq"]: e for e in self._read()}
            saved.update({e["seq"]: e for e in self._events})
            self._events = [saved[n] for n in sorted(saved) if n > seq]

    def take(self, limit: int) -> list[dict[str, Any]]:
        with self._lock:
            batch, self._events = self._events[:limit], self._events[limit:]
            return batch

    @property
    def waiting(self) -> bool:
        return bool(self._events)

    def delete(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def saved_runs(root: Path) -> dict[str, Spool]:
    """The runs kept from before this start, by id."""
    if not root.is_dir():
        return {}
    return {p.name: Spool(p) for p in sorted(root.iterdir()) if p.is_dir() and _RUN_ID.fullmatch(p.name)}
