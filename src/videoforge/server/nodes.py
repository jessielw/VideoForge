"""The machines jobs run on: this one, and the nodes that connect to it (`videoforge node`, node/agent.py).

Nodes keeps who they are (saved), who is connected, and an Inbox per run on one, where its events wait for the
queue's thread for that run (server/remote.py). A node connects to us, so only this side needs an address.

A run belongs to the hub: whatever a node holds that has no Inbox here is dropped when it connects, and a run that
has one but isn't on the node any more is lost, and starts again.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import hmac
import logging
import queue
import secrets
import threading
import time
from typing import Any
import uuid

from videoforge import build, version
from videoforge.core.job import RemoteRun
from videoforge.core.path_map import Access, PathMap, PathRule, absolute
from videoforge.core.plan_io import from_json, to_json
from videoforge.node.protocol import PROTOCOL, split_key
from videoforge.rule_sets import installed
from videoforge.server.concurrency import Concurrency
from videoforge.server.events import EventHub
from videoforge.server.store import Store
from videoforge.server.takes import Takes
from videoforge.usage import Meter

logger = logging.getLogger(__name__)

LOCAL = "local"  # this machine's id
LOCAL_NAME = "This machine"
SETTING = "nodes"  # the store's: every machine, in the user's order (which one takes a job first)
CLEANUPS = "node_cleanups"  # the store's: folders to delete on nodes that weren't connected
MAX_NAME = 60
Send = Callable[[dict[str, Any]], None]


@dataclass(slots=True)
class Node:
    id: str
    name: str
    key: str = ""  # its secret's SHA-256 (32 random bytes: nothing to guess, so no slow hash)
    enabled: bool = True
    access: Access = Access.SAME
    rules: list[PathRule] = field(default_factory=list)
    concurrency: dict[str, Any] | None = None  # Concurrency's fields; None: one job at a time
    takes: Takes = field(default_factory=Takes)  # the jobs set to any machine that it runs
    cache_gb: float = 200  # what a node without shared storage may keep
    windows: bool | None = None  # its system, as it last said; None: it never connected

    @property
    def local(self) -> bool:
        return self.id == LOCAL

    @property
    def tag(self) -> str:
        """Its part of the work folders' names (core/workdir.py)."""
        return "" if self.local else self.id[:6]


@dataclass(eq=False)
class Link:
    """A node's open connection, and what it said about itself."""

    send: Send
    close: Callable[[str], None]
    hello: dict[str, Any]
    since: float = field(default_factory=time.time)
    versions: dict[str, str] = field(default_factory=dict)
    usage: dict[str, Any] | None = None  # the newest (usage.py); None until it's told

    @property
    def rule_sets(self) -> dict[str, dict[str, str]]:
        """The node's: id -> its version and build (rule_sets.installed)."""
        return self.hello.get("rule_sets") or {}


@dataclass(eq=False)
class Inbox:
    """A run on a node, from this side: its events in order, until the run's thread takes them in."""

    node: str
    ref: RemoteRun
    events: queue.SimpleQueue[dict[str, Any]] = field(default_factory=queue.SimpleQueue)
    seq: int = 0  # the last event put in
    control: Callable[[], dict[str, Any]] | None = None  # how the run should be now, for a node that connects
    save: Callable[[], None] | None = None  # saves the job; None until the run's thread is there (after a restart)
    lock: threading.Lock = field(default_factory=threading.Lock)  # the upload
    upload_digest: Any = None  # the checksum of the first upload_size bytes
    upload_size: int = 0


class Nodes:
    def __init__(self, store: Store, events: EventHub) -> None:
        self.store, self.events = store, events
        build()  # read now: files updated later aren't the code that's running
        self.rule_sets = installed()
        self._meter = Meter()
        self._lock = threading.RLock()
        self.changed: Callable[[], None] = lambda: None  # the queue's: who can take a job may have changed
        self._nodes: dict[str, Node] = {}
        self._links: dict[str, Link] = {}
        self._problems: dict[str, str] = {}  # why a node's last try to connect was refused
        self._seen: dict[str, float] = {}
        self._inboxes: dict[str, Inbox] = {}
        self._replies: dict[str, queue.SimpleQueue[dict[str, Any]]] = {}
        self._detached = False  # VideoForge is stopping: the runs go on without it
        for data in store.get_global(SETTING) or []:
            try:
                node = from_json(Node, data)
            except (ValueError, TypeError, KeyError):  # hand-edited, or from a newer version
                logger.warning("A saved node couldn't be read, so it's left out: %s", data.get("name"))
                continue
            self._nodes[node.id] = node
        if LOCAL not in self._nodes:
            self._nodes = {LOCAL: Node(LOCAL, LOCAL_NAME), **self._nodes}

    # --- who they are --------------------------------------------------------------------

    def all(self) -> list[Node]:
        """Every machine, this one too, in the user's order."""
        with self._lock:
            return list(self._nodes.values())

    def get(self, node_id: str) -> Node:
        with self._lock:
            return self._nodes[node_id]

    def find(self, node_id: str) -> Node | None:
        with self._lock:
            return self._nodes.get(node_id)

    @property
    def remote(self) -> bool:
        """Whether any machine besides this one is set up."""
        return len(self._nodes) > 1

    def _save(self) -> None:
        self.store.set_global(SETTING, [to_json(n) for n in self._nodes.values()])

    def _tell(self) -> None:
        self.events.publish("nodes")
        self.changed()

    def _name(self, name: object, node_id: str = "") -> str:
        text = " ".join(name.split()) if isinstance(name, str) else ""
        if not 1 <= len(text) <= MAX_NAME:
            raise ValueError(f"A machine's name is 1 to {MAX_NAME} characters")
        if any(n.name.casefold() == text.casefold() and n.id != node_id for n in self._nodes.values()):
            raise ValueError(f"There's already a machine named {text}")
        return text

    def add(self, name: object, access: Access = Access.SAME) -> tuple[Node, str]:
        """A new node and its key, which is shown this once."""
        with self._lock:
            name = self._name(name)
            tags = {n.tag for n in self._nodes.values()}
            node_id = next(i for i in iter(lambda: uuid.uuid4().hex[:12], "") if i[:6] not in tags)
            node = Node(node_id, name, access=access)
            key = self._new_key(node)
            self._nodes[node.id] = node
            self._save()
        self._tell()
        return node, key

    @staticmethod
    def _new_key(node: Node) -> str:
        secret = secrets.token_urlsafe(32)
        node.key = hashlib.sha256(secret.encode()).hexdigest()
        return f"{node.id}.{secret}"

    def new_key(self, node_id: str) -> str:
        """Another key; the old one stops working at once."""
        with self._lock:
            node = self._remote(node_id)
            key = self._new_key(node)
            self._save()
        self._disconnect(node_id, "Its key was replaced")
        return key

    def _remote(self, node_id: str) -> Node:
        node = self._nodes[node_id]
        if node.local:
            raise ValueError("This machine has no key and can't be removed")
        return node

    def update(self, node_id: str, changes: dict[str, Any]) -> Node:
        """name, enabled, takes, access, rules, concurrency, cache_gb: the given ones. ValueError for a bad one."""
        with self._lock:
            node = self._nodes[node_id]
            allowed = {"enabled", "takes"}
            if not node.local:
                allowed |= {"name", "access", "rules", "concurrency", "cache_gb"}
            if unknown := changes.keys() - allowed:
                raise ValueError(f"{node.name} has no setting {', '.join(sorted(unknown))}")
            new = from_json(Node, to_json(node))
            if "name" in changes:
                new.name = self._name(changes["name"], node_id)
            if "enabled" in changes:
                new.enabled = changes["enabled"] is True
            if "takes" in changes:
                new.takes = Takes.parse(changes["takes"])
            if "access" in changes:
                new.access = Access(changes["access"])
                if new.access is not node.access and any(box.node == node_id for box in self._inboxes.values()):
                    raise ValueError(f"{node.name} is running a job. Change how it gets files once that's done")
            if "rules" in changes:
                new.rules = _rules(changes["rules"], node.windows)
            if "concurrency" in changes:
                given = changes["concurrency"]
                new.concurrency = None if given is None else Concurrency.model_validate(given).model_dump()
            if "cache_gb" in changes:
                size = changes["cache_gb"]
                if isinstance(size, bool) or not isinstance(size, int | float) or not 1 <= size <= 1_000_000:
                    raise ValueError("The cache size is 1 GB or more")
                new.cache_gb = float(size)
            self._nodes[node_id] = new
            self._save()
        self._tell()
        return new

    def reorder(self, ids: list[str]) -> None:
        with self._lock:
            known = [i for i in dict.fromkeys(ids) if i in self._nodes]
            self._nodes = {i: self._nodes[i] for i in [*known, *(i for i in self._nodes if i not in known)]}
            self._save()
        self._tell()

    def remove(self, node_id: str) -> None:
        with self._lock:
            node = self._remote(node_id)
            if any(box.node == node_id for box in self._inboxes.values()):
                raise ValueError(f"{node.name} is running a job. Cancel it or take it back first")
            del self._nodes[node_id]
            self._save()
        self._disconnect(node_id, "It was removed")
        self._tell()

    def by_key(self, key: str) -> Node | None:
        """The node a key belongs to."""
        parts = split_key(key)
        node = self.find(parts[0]) if parts else None
        if parts is None or node is None or node.local:
            return None
        given = hashlib.sha256(parts[1].encode()).hexdigest()
        return node if hmac.compare_digest(given, node.key) else None

    # --- who is connected -------------------------------------------------------------------

    def connect(self, node_id: str, link: Link) -> str:
        """Take a node's connection: "" once it's in (it was sent its welcome), else why not."""
        hello = link.hello
        with self._lock:
            node = self._nodes[node_id]
            old = self._links.get(node_id)
            reason = ""
            if hello.get("version") != version() or hello.get("protocol") != PROTOCOL:
                reason = f"It runs VideoForge {hello.get('version')}, and this is {version()}. Both must be the same"
            elif hello.get("build") != build():
                reason = f"It runs another build of VideoForge {version()}. Install the same one on both machines"
            elif old is not None and old.hello.get("instance") != hello.get("instance"):
                reason = "Another machine is connected with this node's key"
            self._seen[node_id] = time.time()
            if reason:
                if old is None:
                    self._problems[node_id] = reason
                    self.events.publish("nodes")
                return reason
            self._problems.pop(node_id, None)
            if node.windows is not (windows := bool(hello.get("windows"))):
                node.windows = windows
                self._save()
            held = [str(r) for r in hello.get("runs") or []]
            resume, controls = {}, []
            for run_id, box in self._inboxes.items():
                if box.node != node_id:
                    continue
                if run_id in held:
                    resume[run_id] = box.seq
                    if box.control is not None:
                        controls.append({"type": "control", "run": run_id, **box.control()})
                else:
                    box.events.put({"kind": "finished", "status": "lost", "error": f"{node.name} no longer has it"})
            link.send(
                {
                    "type": "welcome",
                    "name": node.name,
                    "resume": resume,
                    "drop": [r for r in held if r not in resume],
                }
            )
            for control in controls:
                link.send(control)
            self._links[node_id] = link
        if old is not None:
            old.close("It connected again")
        logger.info("Node %s connected", node.name)
        self._clean_up(node_id)
        self._tell()
        return ""

    def disconnected(self, node_id: str, link: Link) -> None:
        with self._lock:
            if self._links.get(node_id) is not link:
                return
            del self._links[node_id]
            self._seen[node_id] = time.time()
            node = self._nodes.get(node_id)
        logger.info("Node %s disconnected", node.name if node else node_id)
        self._tell()

    def _disconnect(self, node_id: str, reason: str) -> None:
        with self._lock:
            link = self._links.pop(node_id, None)
        if link is not None:
            link.close(reason)
            self._tell()

    def close(self) -> None:
        with self._lock:
            links, self._links = list(self._links.values()), {}
        for link in links:
            link.close("VideoForge is stopping")

    def link(self, node_id: str) -> Link | None:
        with self._lock:
            return self._links.get(node_id)

    def online(self, node_id: str) -> bool:
        return node_id == LOCAL or self.link(node_id) is not None

    def send(self, node_id: str, message: dict[str, Any]) -> bool:
        """False when it isn't connected."""
        link = self.link(node_id)
        if link is None:
            return False
        link.send(message)
        return True

    def received(self, node_id: str, link: Link, message: dict[str, Any]) -> None:
        kind = message["type"]
        if kind in ("events", "live"):
            with self._lock:
                box = self._inboxes.get(str(message.get("run")))
                if box is None or box.node != node_id:
                    return
                if kind == "live":
                    box.events.put({k: v for k, v in message.items() if k not in ("type", "run")})
                    return
                for event in message.get("events") or []:
                    if event["seq"] > box.seq:  # one sent again after a lost connection
                        box.seq = event["seq"]
                        box.events.put(event)
        elif kind == "tools":
            link.versions = {str(k): str(v) for k, v in (message.get("versions") or {}).items()}
            self.events.publish("nodes")
        elif kind == "usage":
            link.usage = {k: message.get(k) for k in ("cpu", "ram_used", "ram_total", "temperature")}
        elif kind == "reply" and (waiting := self._replies.get(str(message.get("id")))):
            waiting.put(message)

    def request(self, node_id: str, what: str, timeout: float = 20, **data: Any) -> dict[str, Any]:
        """Ask a node something and wait for its answer. Raises OSError (not there, no answer, or its error)."""
        request_id = uuid.uuid4().hex
        answer: queue.SimpleQueue[dict[str, Any]] = queue.SimpleQueue()
        self._replies[request_id] = answer
        try:
            if not self.send(node_id, {"type": "request", "id": request_id, "what": what, **data}):
                raise OSError("It isn't connected")
            try:
                reply = answer.get(timeout=timeout)
            except queue.Empty:
                raise OSError("It didn't answer") from None
        finally:
            del self._replies[request_id]
        if not reply.get("ok"):
            raise OSError(reply.get("error") or "It couldn't")
        return reply

    # --- what it can do -------------------------------------------------------------------------

    @staticmethod
    def path_map(node: Node) -> PathMap:
        return PathMap(node.access, tuple(node.rules), node.windows is True)

    def concurrency(self, node: Node) -> Concurrency:
        return Concurrency() if node.concurrency is None else Concurrency.model_validate(node.concurrency)

    def unavailable(self, node: Node) -> str:
        """Why a machine takes no job at all now, "" when it does."""
        if not node.enabled:
            return f"{node.name} is turned off"
        if not self.online(node.id):
            return self._problems.get(node.id) or f"{node.name} is offline"
        return ""

    def refused(self, node_id: str) -> str:
        """Why a node's last try to connect was refused, "" when it wasn't."""
        with self._lock:
            return self._problems.get(node_id, "")

    def rule_set_problem(self, node: Node, link: Link | None, rule_set: str) -> str:
        """Why a node can't run a rule set's jobs: it isn't there, or isn't the one here (its checks and audio settings
        would be other ones). "" when it can."""
        theirs, ours = (link.rule_sets if link else {}).get(rule_set), self.rule_sets.get(rule_set)
        if theirs is None:
            return f"{node.name} doesn't have the rule set {rule_set}"
        if ours is None or theirs == ours:
            return ""
        there, here = theirs.get("version") or "no version", ours["version"] or "no version"
        if there != here:
            return f"{node.name} has the rule set {rule_set} {there}, and this machine has {here}. Install the same one on both"
        return f"{node.name} has another build of the rule set {rule_set} {here}. Install the same one on both"

    def usage(self) -> dict[str, dict[str, Any] | None]:
        """How busy each connected machine is; None for one that hasn't told yet."""
        with self._lock:
            return {LOCAL: self._meter.read()} | {i: link.usage for i, link in self._links.items()}

    def view(self) -> list[dict[str, Any]]:
        """Every machine for the page."""
        out = []
        with self._lock:
            for n in self._nodes.values():
                link = self._links.get(n.id)
                hello = link.hello if link else {}
                out.append(
                    {
                        "id": n.id,
                        "name": n.name,
                        "local": n.local,
                        "enabled": n.enabled,
                        "takes": to_json(n.takes),
                        "online": n.local or link is not None,
                        "problem": self._problems.get(n.id, ""),
                        "seen": self._seen.get(n.id),
                        "tag": n.tag,
                        "access": n.access.value,
                        "rules": [to_json(r) for r in n.rules],
                        "concurrency": None if n.local else self.concurrency(n).model_dump(),
                        "cache_gb": n.cache_gb,
                        "version": version() if n.local else hello.get("version"),
                        "windows": n.windows,
                        "work_root": hello.get("work_root"),
                        "rule_sets": [
                            {
                                "id": i,
                                "version": r.get("version", ""),
                                "problem": self.rule_set_problem(n, link, i),
                            }
                            for i, r in (link.rule_sets if link else {}).items()
                        ],
                        "tools": link.versions | {t: link.versions.get(t, "") for t in hello.get("tools") or []}
                        if link
                        else {},
                    }
                )
        return out

    # --- runs ------------------------------------------------------------------------------------

    def open(self, ref: RemoteRun) -> Inbox:
        """The inbox of a new run, or of one from before a restart (its node may be back before its job is)."""
        with self._lock:
            box = self._inboxes.get(ref.run)
            if box is None:
                box = self._inboxes[ref.run] = Inbox(ref.node, ref, seq=ref.seq)
                if self._detached:
                    box.events.put({"kind": "detach"})
            return box

    def detach(self) -> None:
        """VideoForge is stopping: let go of every run. The nodes go on, and the next start finds them again."""
        with self._lock:
            self._detached = True
            for box in self._inboxes.values():
                box.events.put({"kind": "detach"})

    @property
    def detached(self) -> bool:
        return self._detached

    def take_back(self, run_id: str) -> None:
        """Give a run up for its job to run elsewhere."""
        with self._lock:
            if box := self._inboxes.get(run_id):
                box.events.put({"kind": "taken"})

    def tell(self, run_id: str) -> None:
        """Send a run's node how the run should be now."""
        with self._lock:
            box = self._inboxes.get(run_id)
        if box is not None and box.control is not None:
            self.send(box.node, {"type": "control", "run": run_id, **box.control()})

    def inbox(self, run_id: str, node_id: str) -> Inbox | None:
        with self._lock:
            box = self._inboxes.get(run_id)
            return box if box is not None and box.node == node_id else None

    def forget(self, run_id: str) -> None:
        """A run is over and its job saved: the node can delete what it kept of it."""
        with self._lock:
            box = self._inboxes.pop(run_id, None)
        if box is not None:
            self.send(box.node, {"type": "forget", "run": run_id})

    def drop(self, run_id: str) -> None:
        """Give a run up: its node stops it, now or when it's back."""
        with self._lock:
            box = self._inboxes.pop(run_id, None)
        if box is not None:
            self.send(box.node, {"type": "drop", "run": run_id})

    # --- work folders on nodes ------------------------------------------------------------------------

    def clean(self, node: Node, what: dict[str, Any]) -> None:
        """Delete a source's work folder on a node, now or once it's connected."""
        with self._lock:
            pending = [c for c in self.store.get_global(CLEANUPS) or [] if c != {"node": node.id, **what}]
            self.store.set_global(CLEANUPS, [*pending, {"node": node.id, **what}])
        if self.online(node.id):
            self._clean_up(node.id)

    def keep(self, node_id: str, what: dict[str, Any]) -> None:
        """A job uses that folder again: don't delete it after all."""
        with self._lock:
            pending = self.store.get_global(CLEANUPS) or []
            if (left := [c for c in pending if c != {"node": node_id, **what}]) != pending:
                self.store.set_global(CLEANUPS, left)

    def _clean_up(self, node_id: str) -> None:
        mine = [c for c in self.store.get_global(CLEANUPS) or [] if c.get("node") == node_id]
        if mine:
            threading.Thread(target=self._clean_all, args=(node_id, mine), name="node-clean", daemon=True).start()

    def _clean_all(self, node_id: str, mine: list[dict[str, Any]]) -> None:
        for item in mine:
            what = {k: v for k, v in item.items() if k != "node"}
            try:
                self.request(node_id, "clean", timeout=120, **what)
            except OSError as ex:
                logger.warning("A work folder on a node wasn't deleted: %s", ex)
                if not self.online(node_id):
                    return  # again when it's back
            try:
                self.keep(node_id, what)
            except Exception:  # the store closed: VideoForge is stopping
                return


def _rules(value: Any, node_windows: bool | None) -> list[PathRule]:
    here = PathMap().hub_windows
    out = []
    for item in value if isinstance(value, list) else []:
        hub, node = (str(item.get(k, "")).strip() for k in ("hub", "node")) if isinstance(item, dict) else ("", "")
        if not hub and not node:
            continue
        if not absolute(hub, here):
            raise ValueError(f"{hub or 'An empty folder'} isn't a full path on this machine")
        there = [node_windows] if node_windows is not None else [True, False]  # not connected: either will do
        if not any(absolute(node, w) for w in there):
            raise ValueError(f"{node or 'An empty folder'} isn't a full path on the node")
        out.append(PathRule(hub, node))
    return out
