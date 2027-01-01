"""CVVDP's blocks shared between processes on one GPU (core/video/metrics.py). Each block is scored alone, so the scores
don't depend on who scored which; a fast GPU is kept busier by two or three processes than by one (on an RTX 4080
SUPER at 3840x2160: 8.7, 13.6 and 15.8 fps), a slow one is busy with one. So it starts with one, adds another as long as that
makes the whole at least GAIN faster, and takes the last one away when it didn't. Processes, because two Vship filters
in one process can wait for each other forever.

A process that fails gives its block back to the others; with none left, one more is tried alone (memory enough for
one isn't always enough for three).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from queue import SimpleQueue
from typing import Any, Protocol

MAX_WORKERS = 3
GAIN = 1.1  # the speed another process has to bring, as a factor

Inbox = SimpleQueue[tuple[int, dict[str, Any] | None]]
# A process's messages, each with its number: {"frames": n} once it's ready, {"at": frames} as it goes, {"score": x,
# "fps": y} for a block, {"error": text}; None when it ended


class Worker(Protocol):
    def give(self, first: int, end: int) -> None: ...
    def end(self) -> None:
        """No more blocks: it ends by itself."""

    def kill(self) -> None: ...


@dataclass(slots=True)
class _State:
    worker: Worker
    ready: bool = False
    block: int | None = None  # the one it's on
    round: int = 0  # when it got it
    fps: float | None = None  # its last whole block's in this round


@dataclass(frozen=True, slots=True)
class Result:
    mean: float
    worst: float
    workers: int  # that were fastest
    timed: bool  # False: too few blocks to tell
    scores: tuple[float, ...] = ()  # the blocks', in order


class Stopped(Exception):
    pass


def run(
    spawn: Callable[[int], Worker],
    inbox: Inbox,
    split: Callable[[int], list[tuple[int, int]]],
    *,
    workers: int = 0,
    tick: Callable[[int], None] = lambda _frames: None,
    settled: Callable[[int], None] = lambda _workers: None,
) -> Result:
    """Score every block of the clip, split(frames) giving them. spawn(n) starts process n, whose messages go to inbox
    with that number; (-1, None) there stops everything (Stopped). workers: how many, when it's known from before; 0
    finds out. tick hears the frames done, settled the number of processes once it's decided. RuntimeError with the
    reason when it can't be done."""
    alive: dict[int, _State] = {}
    parts: list[tuple[int, int]] = []
    todo: deque[int] = deque()
    scores: dict[int, float] = {}
    started = rounds = 0
    rate = 0.0  # all of them together, before the last one came
    growing, timed, crowded, again, told = workers == 0, False, False, False, False

    def start() -> None:
        nonlocal started, crowded
        alive[started] = _State(spawn(started))
        started += 1
        crowded = crowded or len(alive) > 1

    def decide(count: int) -> None:
        nonlocal growing, told
        growing = False
        if not told:
            told = True
            settled(count)

    def feed(state: _State) -> None:
        if state.ready and state.block is None and todo:
            state.block, state.round = todo.popleft(), rounds
            state.worker.give(*parts[state.block])

    def retire(number: int) -> None:
        alive.pop(number).worker.end()

    def consider() -> None:
        """Once every process has done a whole block beside the others: one more, this many, or one fewer."""
        nonlocal rate, timed
        if not growing or any(not s.ready or s.fps is None for s in alive.values()):
            return
        total = sum(s.fps or 0.0 for s in alive.values())
        if len(alive) > 1 and total < rate * GAIN:
            timed = True
            newest = max(alive)
            if alive[newest].block is None:
                retire(newest)
            else:  # it ends after the block it's on
                alive[newest].ready = False
            decide(len(alive) - (newest in alive))
        elif len(alive) >= MAX_WORKERS:
            timed = True
            decide(len(alive))
        elif len(todo) < 2 * (len(alive) + 1):
            decide(len(alive))
        else:
            rate = total
            start()

    try:
        for _ in range(max(1, min(workers, MAX_WORKERS))):
            start()
        if workers:
            decide(len(alive))
        while not parts or len(scores) < len(parts):
            number, message = inbox.get()
            if number < 0:
                raise Stopped
            state = alive.get(number)
            if state is None:  # one that was sent away
                continue
            if message is None or "error" in message:
                reason = str((message or {}).get("error") or "Vship stopped without an answer")
                del alive[number]
                state.worker.kill()
                if state.block is not None:
                    todo.appendleft(state.block)
                if not alive:
                    if not crowded or again:
                        raise RuntimeError(reason)
                    again = True
                    start()
                decide(len(alive))
            elif "frames" in message:
                if not parts:
                    parts = split(int(message["frames"]))
                    todo.extend(range(len(parts)))
                state.ready = True
                rounds += 1
                for other in alive.values():
                    other.fps = None
            elif "at" in message:
                tick(int(message["at"]))
            elif "score" in message and state.block is not None:
                scores[state.block] = float(message["score"])
                state.block = None
                if state.round == rounds:
                    state.fps = float(message["fps"])
                if state.ready:
                    consider()
                else:
                    retire(number)
            for other in list(alive.values()):
                feed(other)
    finally:
        for state in alive.values():
            state.worker.kill()
    frames = sum(b - a for a, b in parts)
    mean = sum(scores[n] * (b - a) for n, (a, b) in enumerate(parts)) / frames
    count = 0 if again else _count(alive, timed, workers)
    ordered = tuple(scores[n] for n in range(len(parts)))
    return Result(mean, min(ordered), count, timed or bool(workers), ordered)


def _count(alive: dict[int, _State], timed: bool, workers: int) -> int:
    return sum(s.ready for s in alive.values()) if timed or workers else 1
