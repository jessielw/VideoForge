"""A run's files between the hub and a node that can't see them: inputs down, the output up.

In pieces (protocol.CHUNK), each its own request: a lost connection repeats one piece, and either side can restart
in between. The node names files by their place in the run's list, never by path. It waits out a hub that's away for
as long as it takes: an encode of hours is worth it.
"""

from __future__ import annotations

from collections.abc import Callable
import hashlib
import logging
import os
from pathlib import Path
import time
from typing import Any

import niquests

from videoforge.core.execute.process import Cancelled, CancelToken
from videoforge.node.protocol import CHUNK, RUNS_PATH

logger = logging.getLogger(__name__)
_RETRY, _RETRY_MAX = 1.0, 30.0  # seconds between tries, doubling from the first to the second
_LATER = {429, 502, 503, 504}

Progress = Callable[[int, int], None]  # bytes done, of how many


class TransferError(RuntimeError):
    """The hub refused: trying again won't help."""


class HubFiles:
    def __init__(self, hub: str, key: str, run: str, cancel: CancelToken) -> None:
        self._url = hub.rstrip("/") + RUNS_PATH + run
        self._cancel = cancel
        self._session = niquests.Session()
        self._session.headers["Authorization"] = f"Bearer {key}"

    def close(self) -> None:
        self._session.close()

    def _wait(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check()
            time.sleep(min(0.2, seconds))

    def _check(self) -> None:
        while self._cancel.paused and not self._cancel.cancelled:
            time.sleep(0.2)
        if self._cancel.cancelled:
            raise Cancelled()

    def _call(self, method: str, path: str, **kwargs: Any) -> niquests.Response:
        delay, said = _RETRY, False
        while True:
            self._check()
            try:
                r = self._session.request(method, self._url + path, timeout=60, allow_redirects=False, **kwargs)
                if r.status_code is not None and r.status_code < 300:
                    r.content  # noqa: B018 (read it here, where a cut connection is retried)
                    return r
                reason = _reason(r)
                if r.status_code not in _LATER:
                    raise TransferError(reason)
            except niquests.exceptions.RequestException as ex:
                reason = str(ex) or type(ex).__name__
            if not said:
                logger.warning("The hub can't be reached for a file (%s): trying again until it can", reason)
                said = True
            self._wait(delay)
            delay = min(delay * 2, _RETRY_MAX)

    def download(self, n: int, size: int, mtime_ns: int, to: Path, progress: Progress) -> None:
        """Input n of the run into `to`, going on with a part left from before. A copy that's there already, as the
        hub's file is now, is used as it is."""
        if _is_copy(to, size, mtime_ns):
            progress(size, size)
            return
        to.parent.mkdir(parents=True, exist_ok=True)
        part = to.with_name(f"{to.name}.{size}-{mtime_ns}.part")
        for old in to.parent.glob("*.part"):  # of the file as it was before
            if old != part and old.name.startswith(to.name + "."):
                old.unlink(missing_ok=True)
        with open(part, "ab") as f:
            done = f.tell()
            if done > size:
                f.truncate(0)
                done = 0
            progress(done, size)
            while done < size:
                r = self._call("GET", f"/inputs/{n}", params={"offset": str(done), "length": str(CHUNK)})
                piece = r.content or b""
                if not piece or done + len(piece) > size:
                    raise TransferError(f"The hub sent the wrong amount of {to.name}")
                f.write(piece)
                f.flush()
                done += len(piece)
                progress(done, size)
        os.utime(part, ns=(mtime_ns, mtime_ns))  # its time is part of what a finished step is known by
        os.replace(part, to)

    def upload(self, path: Path, rejected: str | None, progress: Progress) -> dict[str, Any]:
        """The output, going on where an earlier try stopped; then the hub checks and places it. rejected: the name
        to keep an output under that failed its checks. The hub's answer: {name, error}."""
        size, digest = path.stat().st_size, hashlib.sha256()
        done = int(self._call("GET", "/output").json()["size"])
        with open(path, "rb") as f:
            if done > size:
                done = 0
            left = done
            while left:  # the part that's there already counts in the checksum
                self._check()
                piece = f.read(min(CHUNK, left))
                digest.update(piece)
                left -= len(piece)
            progress(done, size)
            while piece := f.read(CHUNK):
                self._call("PUT", "/output", params={"offset": str(done)}, data=piece)
                digest.update(piece)
                done += len(piece)
                progress(done, size)
        body = {"size": size, "sha256": digest.hexdigest(), "rejected": rejected}
        return self._call("POST", "/output/finish", json=body).json()


def _reason(r: niquests.Response) -> str:
    try:
        return str(r.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return f"HTTP {r.status_code}"


def _is_copy(path: Path, size: int, mtime_ns: int) -> bool:
    try:
        st = path.stat()
    except OSError:
        return False
    return st.st_size == size and abs(st.st_mtime_ns - mtime_ns) < 2_000_000_000  # some file systems keep 2 s steps
