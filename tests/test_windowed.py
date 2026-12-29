"""Started without a console: errors are shown in a box."""

from __future__ import annotations

import sys

import pytest

from videoforge import tray, windowed


@pytest.fixture
def start(monkeypatch):
    """Run `videoforge` with this in place of main: its exit code, and the boxes shown."""
    boxes = []
    monkeypatch.setattr(tray, "say", boxes.append)

    def run(main=None, *argv, console=False):
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(sys, "argv", ["videoforge", *argv])
        if main is not None:
            monkeypatch.setattr(windowed, "main", main)
        if not console:
            monkeypatch.setattr(sys, "stdout", None)
            monkeypatch.setattr(sys, "stderr", None)
        code = windowed.run()
        assert console or (sys.stdout is None and sys.stderr is None)
        return code, boxes

    return run


def test_a_mistyped_option_is_shown(start):
    code, boxes = start(None, "serve", "--tray", "--prot", "9000")
    assert code == 2 and len(boxes) == 1 and "--prot" in boxes[0]


def test_a_crash_and_an_error_without_words_are_shown(start):
    def crash():
        raise RuntimeError("no such luck")

    code, boxes = start(crash)
    assert code == 1 and "no such luck" in boxes[0]
    assert start(lambda: 3)[0] == 3 and "exit code 3" in boxes[1]


def test_only_the_end_of_a_long_text_is_kept(start):
    def talk():
        for n in range(5000):
            print("line", n)
        return 1

    _, boxes = start(talk)
    assert boxes[0].endswith("line 4999") and len(boxes[0]) <= windowed.KEPT


def test_no_box_when_it_ends_well(start):
    def fine():
        print("VideoForge on http://127.0.0.1:8765")
        return 0

    assert start(fine) == (0, [])


def test_no_box_with_a_console(start):
    assert start(lambda: 2, console=True) == (2, [])
