"""CVVDP's blocks shared between processes (core/video/cvvdp_pool.py): how many it settles on, and what a failure costs."""

from __future__ import annotations

from queue import SimpleQueue

import pytest

from videoforge.core.video import cvvdp_pool


class Pool:
    """Processes that answer one block a turn each, at the speed total(how many are on a block) gives them all."""

    def __init__(self, blocks: int, total, fails=lambda number, busy: False):
        self.inbox: cvvdp_pool.Inbox = SimpleQueue()
        self.blocks, self.total, self.fails = blocks, total, fails
        self.jobs: dict[int, tuple[int, int] | None] = {}
        self.started = self.most = self.ticks = 0
        self.done: list[tuple[int, int]] = []
        self.settled: list[int] = []

    def spawn(self, number: int):
        pool = self
        self.started += 1
        self.jobs[number] = None

        class Process:
            def give(self, first, end):
                pool.jobs[number] = (first, end)

            def end(self):
                pool.jobs.pop(number, None)

            def kill(self):
                pool.jobs.pop(number, None)

        self.inbox.put((number, {"frames": self.blocks * 48}))
        return Process()

    def turn(self) -> None:
        busy = [n for n, job in self.jobs.items() if job]
        self.most = max(self.most, len(busy))
        for n in busy:
            job = self.jobs[n]
            assert job is not None
            self.jobs[n] = None
            if self.fails(n, len(busy)):
                self.inbox.put((n, {"error": "OutOfVRAM"}))
                continue
            self.done.append(job)
            self.inbox.put((n, {"at": 48}))
            self.inbox.put((n, {"score": 9 + job[0] / 48 / 100, "fps": self.total(len(busy)) / len(busy)}))

    def run(self, **options):
        pool = self

        class Inbox:
            def get(self):
                if pool.inbox.empty():
                    pool.turn()
                return pool.inbox.get(timeout=5)

        def split(frames):
            return [(n, n + 48) for n in range(0, frames, 48)]

        def tick(frames):
            self.ticks += frames

        return cvvdp_pool.run(self.spawn, Inbox(), split, tick=tick, settled=self.settled.append, **options)


def _scored_all(pool: Pool, result: cvvdp_pool.Result) -> None:
    assert sorted(pool.done) == [(n * 48, n * 48 + 48) for n in range(pool.blocks)]
    assert result.worst == 9 and result.mean == pytest.approx(9 + (pool.blocks - 1) / 200)


def test_a_fast_gpu_gets_more_processes_and_a_slow_one_keeps_one():
    fast = Pool(18, lambda n: {1: 8.7, 2: 13.6, 3: 15.8}[n])
    result = fast.run()
    _scored_all(fast, result)
    assert (result.workers, result.timed, fast.settled, fast.most) == (3, True, [3], 3)
    assert fast.ticks == 18 * 48

    slow = Pool(18, lambda n: 2.0)
    result = slow.run()
    _scored_all(slow, result)
    assert (result.workers, result.timed, slow.settled, slow.started) == (1, True, [1], 2)

    two = Pool(18, lambda n: {1: 8, 2: 14, 3: 14}[n])
    result = two.run()
    _scored_all(two, result)
    assert (result.workers, two.settled) == (2, [2])


def test_a_known_count_is_taken_and_a_few_blocks_are_not_worth_timing():
    known = Pool(18, lambda n: 2.0 * n)
    assert known.run(workers=2).workers == 2 and known.settled == [2] and known.started == 2
    few = Pool(3, lambda n: 2.0 * n)
    result = few.run()
    _scored_all(few, result)
    assert not result.timed and few.started == 1 and few.settled == [1]


def test_a_process_that_fails_gives_its_block_back():
    crowded = Pool(18, lambda n: 5.0 * n, fails=lambda number, busy: busy > 1 and number == 1)
    result = crowded.run()
    _scored_all(crowded, result)
    assert not result.timed and crowded.settled == [1]
    together = Pool(6, lambda n: 5.0, fails=lambda number, busy: number < 3)  # none of the three: one more, alone
    result = together.run(workers=3)
    _scored_all(together, result)
    assert result.workers == 0 and together.started == 4


def test_one_that_fails_alone_says_why():
    with pytest.raises(RuntimeError, match="OutOfVRAM"):
        Pool(6, lambda n: 5.0, fails=lambda number, busy: True).run()
    stopped = Pool(6, lambda n: 5.0)
    stopped.inbox.put((-1, None))
    with pytest.raises(cvvdp_pool.Stopped):
        stopped.run()
