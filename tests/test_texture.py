"""The grain measure (core/video/texture.py) on made-up frames: what it takes for grain, and what's left of it."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from videoforge.core.video import texture

RNG = np.random.default_rng(1)


def _grain(strength: float = 8) -> np.ndarray:
    return RNG.normal(0, strength, (256, 256))


def _kept(flat: np.ndarray, share: float, new: float = 0) -> np.ndarray:
    g = [_grain(), _grain()]
    a, b = (flat + x for x in g)
    c, d = (flat + share * x + _grain(new) for x in g)
    return texture.kept(a, b, c, d)


def test_grain_left_is_told_on_flat_and_still_tiles():
    flat = np.full((256, 256), 500.0)
    assert len(_kept(flat, 1)) == 64 and _kept(flat, 1) == pytest.approx(1)
    for share in (0.8, 0.5, 0.0):
        assert np.median(_kept(flat, share)) == pytest.approx(share, abs=0.01)
    assert np.median(_kept(flat, 0, 8)) == pytest.approx(1, abs=0.1)  # new noise looks grainy too
    for picture in (flat - 450, flat + 450):  # black, white
        assert not len(_kept(picture, 1))
    assert not len(_kept(flat + 20 * (np.arange(256) // 8 % 2), 1))  # a pattern
    assert not len(texture.kept(flat, flat, flat, flat))  # no grain
    moved = flat + _grain()
    assert not len(texture.kept(flat + _grain(), moved + 30 * (np.arange(256) // 8 % 2), flat, flat))
    assert not len(texture.kept(*(np.full((20, 20), 500.0),) * 4))  # smaller than a tile


def test_scenes_with_too_little_to_measure_have_none(tmp_path):
    """Of clips, out of the process as the quality step does it: a scene with half its grain, one without any, one too
    short; RGB isn't measured."""
    out = tmp_path / "out.json"
    code = f"""
import json, numpy as np, vapoursynth as vs
from videoforge.core.video import texture
rng = np.random.default_rng(1)
noise = [rng.normal(0, 8, (256, 256)) if n < 48 else np.zeros((256, 256)) for n in range(100)]
def clip(share):
    def put(n, f):
        f = f.copy()
        np.asarray(f[0])[:] = np.clip(500 + share * noise[n], 0, 1023).astype(np.uint16)
        return f
    blank = vs.core.std.BlankClip(format=vs.YUV420P10, width=256, height=256, length=100)
    return blank.std.ModifyFrame(blank, put)
found = texture.measure(clip(1), clip(0.5), [(0, 48), (48, 96), (96, 100)])
rgb = vs.core.std.BlankClip(format=vs.RGB24, length=100)
json.dump([found, texture.measure(rgb, rgb, [(0, 48)])], open({str(out)!r}, "w"))
"""
    subprocess.run([sys.executable, "-c", code], check=True, cwd=Path(__file__).parent)
    (half, none, short), rgb = json.loads(out.read_text())
    assert half == pytest.approx(0.5, abs=0.03) and none is None and short is None and rgb == [None]
