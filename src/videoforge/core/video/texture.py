"""How much of the source's grain an encode keeps.

The measure is ported from EncodeOptimizer (GrainLab139.spectral_pair's tiles and RMS ratio, GrainGate139B's minimum
coverage) by umbrarum, under the MIT license: licenses/EncodeOptimizer.txt. Changed here: VapourSynth frames instead of
raw files, all the tiles at once, no spectrum (the RMS alone ranked the test encodes the same), and no fixed
thresholds: what an encode keeps only says something next to another encode of the same scenes.

Grain changes from one frame to the next while the picture under it stays. So three pairs of neighbouring frames of
every scene are cut in 32x32 tiles, and where the source's are flat and still, the difference between the two frames is
its grain. The same difference in the encode says how strong what's left is. New noise counts as well, so it's how much
the picture still looks grainy, not whether it's the same grain.

Runs in the quality step's process (metrics.py): the server never imports numpy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import vapoursynth as vs

TILE = 32
MOST_TILES = 256  # of a frame, spread over it
DARKEST, BRIGHTEST = 80, 920  # 10-bit codes: the mean of a tile that counts
FLAT = 6  # codes: how much the tile's 8x8 parts may differ
STILL = 4  # codes: how much they may change
LEAST_GRAIN = 2  # codes RMS: under it there's nothing to keep
LEAST_TILES = 12  # of a scene, in all
LEAST_OF_PAIR, LEAST_PAIRS = 4, 2  # ... and this many of them in this many of its pairs


def _tiles(x: Any) -> Any:
    import numpy as np

    rows, columns = x.shape[0] // TILE, x.shape[1] // TILE
    total = rows * columns
    count = min(total, MOST_TILES)
    at = ((2 * np.arange(count) + 1) * total) // (2 * max(1, count))
    cut = x[: rows * TILE, : columns * TILE].reshape(rows, TILE, columns, TILE).transpose(0, 2, 1, 3)
    return cut[at // max(1, columns), at % max(1, columns)].astype(np.float64)


def kept(a: Any, b: Any, c: Any, d: Any) -> Any:
    """Source frames a and b, the encode's c and d (10-bit luma): the encode's share of the grain in every tile that
    has some to measure."""
    import numpy as np

    a, b, c, d = (_tiles(x) for x in (a, b, c, d))
    ca, cb = (x.reshape(len(x), 4, 8, 4, 8).mean(axis=(2, 4)) for x in (a, b))
    mean = (a.mean(axis=(1, 2)) + b.mean(axis=(1, 2))) / 2
    good = (mean > DARKEST) & (mean < BRIGHTEST) & (ca.std(axis=(1, 2)) < FLAT) & (cb.std(axis=(1, 2)) < FLAT)
    good &= np.sqrt(((cb - ca) ** 2).mean(axis=(1, 2))) <= STILL
    source, encoded = ((y - x)[good].std(axis=(1, 2)) for x, y in ((a, b), (c, d)))
    enough = source >= LEAST_GRAIN
    return encoded[enough] / source[enough]


def _of_scene(pairs: list[Any]) -> float | None:
    import numpy as np

    if sum(map(len, pairs)) < LEAST_TILES or sum(len(p) >= LEAST_OF_PAIR for p in pairs) < LEAST_PAIRS:
        return None
    return float(np.median(np.concatenate(pairs)))


def measure(reference: vs.VideoNode, encoded: vs.VideoNode, blocks: list[tuple[int, int]]) -> list[float | None]:
    """The grain kept in each scene (its first frame and its end), 1 being the source's; None where too little of it is
    flat and still or has grain. Both clips have the same frames and size."""
    import numpy as np
    import vapoursynth as vs

    pairs = [
        [first + int((end - first) / 4 * k) for k in (1, 2, 3)] if end - first >= 8 else [] for first, end in blocks
    ]
    wanted = [n for each in pairs for first in each for n in (first, first + 1)]
    if not wanted or vs.RGB in (reference.format.color_family, encoded.format.color_family):
        return [None] * len(blocks)

    core: Any = vs.core  # the stubs don't know the plugin namespaces

    def frames(clip: vs.VideoNode) -> Any:
        luma = core.resize.Point(core.std.ShufflePlanes(clip, 0, vs.GRAY), format=vs.GRAY10)
        luma = luma.std.SelectEvery(clip.num_frames, wanted, modify_duration=False)
        return (np.array(f[0]) for f in luma.frames(close=True))

    source, test = frames(reference), frames(encoded)

    def one() -> Any:
        a, c, b, d = next(source), next(test), next(source), next(test)
        return kept(a, b, c, d)

    return [_of_scene([one() for _ in each]) for each in pairs]
