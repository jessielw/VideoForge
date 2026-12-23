"""What a hub and a node say to each other: JSON messages over one WebSocket the node opens, and HTTP for files.

Node -> hub
  hello     who it is: version, system, tools, rule sets, the runs it holds (active, or not yet confirmed)
  tools     its tools' versions, once read
  usage     its CPU, memory and temperature (usage.py), every few seconds
  events    {run, events: [{seq, kind, ...}]}: what a run did, in order; the node keeps them until forget
  live      {run, kind, ...}: progress; a lost one doesn't matter
  reply     {id, ok, ...}: the answer to a request

Hub -> node
  welcome   {resume: {run: last seq taken in}, drop: [runs it no longer wants]}
  refused   {reason}
  start     a run (server/remote.py builds it, agent.py runs it)
  control   {run, cancel, paused, priority, pause_after_pass1}: how the run should be now
  forget    {run}: its end is saved
  drop      {run}: stop it, and forget it
  request   {id, what, ...}: something about the node's files

Both sides must be the same VideoForge version and build: a job's JSON drops fields it doesn't know, so another version could
run a job without one of its settings.
"""

from __future__ import annotations

import json
import re
from typing import Any

PROTOCOL = 1
CONNECT_PATH = "/api/nodes/connect"
RUNS_PATH = "/api/nodes/runs/"
CHUNK = 16 * 1024 * 1024  # a file travels in pieces of this size: one lost connection costs at most one
MAX_MESSAGE = 16 * 1024 * 1024
BATCH = 200  # events in one message

_KEY = re.compile(r"[0-9a-f]{12}\.[A-Za-z0-9_-]{32,}")


def split_key(key: str) -> tuple[str, str] | None:
    """A node key's (node id, secret); None for anything else."""
    if not _KEY.fullmatch(key):
        return None
    node, _, secret = key.partition(".")
    return node, secret


def dumps(message: dict[str, Any]) -> str:
    return json.dumps(message, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(text: str | bytes) -> dict[str, Any]:
    message = json.loads(text)
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise ValueError("Not a node message")
    return message
