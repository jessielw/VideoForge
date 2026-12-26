"""The plugin repositories somebody added, and fetching from them.

Kept in one file in the data folder, outside every profile and configuration backup: a repository's token is a
credential. None is there until somebody adds one, since adding one is trusting whoever runs it.
"""

from __future__ import annotations

from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin

from videoforge.plugins.index import (
    MAX_INDEX_BYTES,
    IndexProblem,
    PluginFile,
    RepositoryIndex,
    check_url,
    origin,
    read_index,
)

if TYPE_CHECKING:
    import niquests

APP = "videoforge"  # what an index calls this program
FILE = "plugin-repositories.json"
FRESH_SECONDS = 60 * 60
BACKGROUND_SECONDS = 24 * 60 * 60  # between two looks for updates that nobody asked for
_TIMEOUT = 20
_MAX_REDIRECTS = 5
_CHUNK = 64 * 1024


@dataclass(frozen=True, slots=True)
class Repository:
    url: str
    name: str = ""  # what its index called itself when it was added
    token: str = field(default="", repr=False)


@dataclass(slots=True)
class RepositorySettings:
    repositories: list[Repository] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    """Installed plugin id -> the address of the repository it came from. Only that one updates it."""


class RepositoriesFile:
    """`plugin-repositories.json`, read each time it is asked for."""

    _lock = threading.RLock()

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / FILE

    def read(self) -> RepositorySettings:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return RepositorySettings(
                [Repository(**item) for item in data.get("repositories", [])],
                {str(pid): str(url) for pid, url in data.get("sources", {}).items()},
            )
        except FileNotFoundError:
            return RepositorySettings()
        except (OSError, ValueError, TypeError, AttributeError) as ex:
            # not taken for empty: the next change would then write over it
            raise IndexProblem(f"{self.path} can't be read: {type(ex).__name__}") from None

    @contextmanager
    def change(self) -> Generator[RepositorySettings]:
        """The settings to change; written when the block ends without an error."""
        with self._lock:
            settings = self.read()
            yield settings
            self.path.parent.mkdir(parents=True, exist_ok=True)
            partial = self.path.with_name(f"{FILE}.part")
            partial.unlink(missing_ok=True)
            # created for its owner only: it holds the tokens
            with open(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "repositories": [asdict(r) for r in settings.repositories],
                        "sources": dict(sorted(settings.sources.items())),
                    },
                    f,
                    indent=2,
                )
            os.replace(partial, self.path)


def _new_session() -> niquests.Session:
    import niquests  # only when a repository is read

    return niquests.Session(disable_http3=True)


@dataclass(frozen=True, slots=True)
class Read:
    """One repository, as it was last read."""

    repository: Repository
    index: RepositoryIndex | None = None
    problem: str = ""
    at: float = 0.0


class Repositories:
    def __init__(self, data_dir: Path, new_session: Callable[[], niquests.Session] = _new_session) -> None:
        self.file = RepositoriesFile(data_dir)
        self._new_session = new_session
        self._cache: dict[Repository, Read] = {}

    def add(self, url: str, token: str = "") -> Read:
        """Add a repository, or change one's token, once it could be read."""
        url = check_url(url.strip())
        found = self._fetch_index(Repository(url, token=token.strip()))
        if found.index is None:
            raise IndexProblem(found.problem)
        repository = replace(found.repository, name=found.index.name)
        with self.file.change() as settings:
            at = next((i for i, r in enumerate(settings.repositories) if r.url == url), None)
            if at is None:
                settings.repositories.append(repository)
            else:
                settings.repositories[at] = repository
        found = replace(found, repository=repository)
        self._cache[repository] = found
        return found

    def remove(self, url: str) -> None:
        """Its plugins stay; they just aren't updated any more."""
        with self.file.change() as settings:
            kept = [r for r in settings.repositories if r.url != url]
            if len(kept) == len(settings.repositories):
                raise IndexProblem("There is no such repository")
            settings.repositories = kept

    def read_all(self, *, fresh: bool = False, background: bool = False) -> list[Read]:
        """Every repository's index, in the order they were added. One read in the last hour is not read again
        unless `fresh`. In the `background` it is once a day, and once an hour for one that couldn't be read."""
        repositories = self.file.read().repositories
        now = time.monotonic()

        def current(repository: Repository) -> Read:
            known = self._cache.get(repository)
            if known and not fresh:
                if known.index:
                    lasts = BACKGROUND_SECONDS if background else FRESH_SECONDS
                else:
                    lasts = FRESH_SECONDS if background else 0
                if now - known.at < lasts:
                    return known
            read = self._fetch_index(repository)
            self._cache[repository] = read
            return read

        if not repositories:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(repositories))) as pool:
            return list(pool.map(current, repositories))

    def download(self, repository: Repository, file: PluginFile, max_bytes: int) -> bytes:
        """A plugin's ZIP, once it is known to be the one the index means."""
        if file.size > max_bytes:
            raise IndexProblem("The file is larger than a plugin may be")
        raw = bytearray()
        for chunk in self._stream(repository, file.url):
            raw += chunk
            if len(raw) > file.size:
                break
        if len(raw) != file.size or hashlib.sha256(raw).hexdigest() != file.sha256:
            raise IndexProblem(
                "What was downloaded is not the file the repository describes (its size or sha256 differs), "
                "so it was not opened"
            )
        return bytes(raw)

    def _fetch_index(self, repository: Repository) -> Read:
        try:
            raw = bytearray()
            for chunk in self._stream(repository, repository.url):
                raw += chunk
                if len(raw) > MAX_INDEX_BYTES:
                    raise IndexProblem("The file is too large for a repository's index")
            index = read_index(bytes(raw), repository.url, APP)
        except IndexProblem as ex:
            return Read(repository, problem=str(ex), at=time.monotonic())
        return Read(repository, index, at=time.monotonic())

    def _stream(self, repository: Repository, url: str) -> Iterator[bytes]:
        """What is at `url`. Redirects are followed by hand: the token goes to the repository's own host and no
        other, and HTTPS is never left."""
        import niquests

        home = origin(repository.url)
        try:
            with self._new_session() as session:
                for _ in range(_MAX_REDIRECTS + 1):
                    check_url(url)
                    if home[0] == "https" and origin(url)[0] != "https":
                        raise IndexProblem("The repository leads away from https://")
                    headers = {"Accept-Encoding": "identity", "User-Agent": "VideoForge"}
                    if repository.token and origin(url) == home:
                        headers["Authorization"] = f"Bearer {repository.token}"
                    with session.get(
                        url, headers=headers, timeout=_TIMEOUT, allow_redirects=False, stream=True
                    ) as response:
                        if response.is_redirect:
                            url = urljoin(url, str(response.headers.get("location") or ""))
                            continue
                        if response.status_code != 200:
                            raise IndexProblem(_refusal(response.status_code))
                        yield from response.iter_content(_CHUNK)
                        return
        except niquests.exceptions.RequestException as ex:
            # its text may hold a signed address
            raise IndexProblem(f"It couldn't be reached ({type(ex).__name__})") from None
        raise IndexProblem("It leads from one address to another without end")


def _refusal(status: int | None) -> str:
    if status in (401, 403):
        return f"It asks for a token, or refuses the one given (HTTP {status})"
    if status == 404:
        return "There is nothing at its address (HTTP 404); a private one needs a token"
    return f"It answered with HTTP {status}"


def as_public(read: Read) -> dict[str, Any]:
    """A repository for showing: whether it has a token, never the token."""
    index = read.index
    return {
        "url": read.repository.url,
        "name": (index and index.name) or read.repository.name or read.repository.url,
        "token_set": bool(read.repository.token),
        "problem": read.problem,
        "left_out": list(index.problems) if index else [],
        "plugins": len(index.plugins) if index else 0,
    }
