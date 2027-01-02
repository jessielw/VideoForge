"""A test encode's quality: SSIMULACRA2 and XPSNR (vszip) of its frames against the frames that went into the
encoder, written as JSON; with --cvvdp, CVVDP (Vship, on the GPU) too. Run out of the server process (the server
never imports VapourSynth):

    python -m videoforge.core.video.metrics [--scenes <block>] [--cvvdp <block> [--on <gpu>]] [--every <n>]
                                            <reference.vpy> <encode.mkv> <out.json>
    python -m videoforge.core.video.metrics --cvvdp-worker <gpu> <screen> <reference.vpy> <encode.mkv>  (--cvvdp starts them)
    python -m videoforge.core.video.metrics --bframes <encode.mkv> <out.json>   (the optimizer does, for x264 and x265)
    python -m videoforge.core.video.metrics --gpus                                             (list_gpus() does)
    python -m videoforge.core.video.metrics --speed <gpu>                                      (find_gpu() does)

The reference is the script the encoder got (the sample's); the encode is opened with FFMS2 as the preview opens
it (script.encoded_script, its index next to it), so frame n of one is frame n of the other. SSIMULACRA2 gets both
as RGBS (the reference's matrix for both; one it doesn't say is guessed from its size), vszip linearises them as
sRGB; its mean and 5th percentile (the worst frames) go out. XPSNR needs YUV at 8 or 10 bits and an even size: a
deeper clip is compared at 10 bits; another (RGB, odd size) gets none. Its luma's average is ffmpeg's (the frames'
weighted distortion averaged, then in dB); frames identical to their reference count no distortion, and a sample
that is all of them has none (None). --every 3 scores SSIMULACRA2 on every 3rd frame, a third of the time for
nearly the same mean, and leaves XPSNR out, which compares each frame with the one before.

--scenes writes what each of the sample's blocks has of it all (Scene): its bytes and its own scores, by which the
optimizer tells a saving from chance, and how much of the grain is left (texture.py).

CVVDP (ColorVideoVDP) models a display and its viewer, HDR ones too, and compares the frames over time, in JOD (10
is identical). It gives one score for a clip, so each of the sample's blocks (<block> frames each) is scored alone:
a cut between two blocks isn't seen as motion, and a bad scene isn't lost in the average. Their mean and the worst
go out. It runs in up to three processes of its own (cvvdp_pool.py), so a GPU driver that crashes costs only this
score: the others are kept, with the reason in cvvdp_error. SSIMULACRA2 follows CVVDP, or runs beside it on a GPU so
slow that the CPU waits for it. With several GPUs the fastest is taken (find_gpu), unless the user picked one; a
software one (Mesa's llvmpipe: the CPU, same scores, some 35 times slower) only when it's picked. Vship's DLL isn't loaded with the
other plugins on Windows (it's named so VapourSynth passes it over): it needs vulkan-1.dll, which comes with a GPU
driver, and without it every vspipe run would warn.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Generator
import contextlib
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from fractions import Fraction
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
from queue import SimpleQueue
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import TYPE_CHECKING, Any, TextIO

from videoforge.core.video import cvvdp_pool, texture

if TYPE_CHECKING:
    import vapoursynth as vs

_PERCENTILE = 5  # the worst frames' SSIMULACRA2
_UNSPECIFIED = (2, 3)  # _Matrix: unspecified, reserved
_PQ, _HLG = 16, 18  # _Transfer
_BT2020 = (9, 10)  # _Matrix
_VSHIP = "vship/libvship.gpu"  # in the plugin folder (vsplugins/manifest.toml)
_GPU_TIMEOUT = 60  # seconds
_SPEED_FRAMES = 12  # that time a GPU, at 1920x1080
_FASTER = 1.25  # a later GPU is taken over an earlier one from here on: a near tie goes the same way every time
_SOFTWARE = ("llvmpipe", "lavapipe", "swiftshader", "basic render")  # in the name of one that's the CPU
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Screen(StrEnum):
    """What CVVDP looks at the picture on."""

    MONITOR = "monitor"  # Vship's own: a 24-inch Full HD or 30-inch 4K one, from twice its height (display())
    TV = "tv"  # a 65-inch one in a dim room (tv())


@dataclass(frozen=True, slots=True)
class Scene:
    """One of the sample's blocks."""

    bytes: int  # its frames in the encode
    ssimulacra2: tuple[float, ...]  # the frames' (every nth one's)
    xpsnr: tuple[float | None, ...] = ()  # the frames', dB; None: identical
    cvvdp: float | None = None
    grain: float | None = None  # of the source's, how much is left (texture.py); None: none to measure


@dataclass(frozen=True, slots=True)
class Scores:
    frames: int
    ssimulacra2: float  # the frames' mean; 100 is identical, ~90 visually lossless, ~70 high quality
    ssimulacra2_p5: float  # 5% of the frames score below it
    xpsnr: float | None  # luma, dB; None: not YUV with an even size, or no frame differs
    cvvdp: float | None = None  # JOD, the blocks' mean; 10 is identical. None: not asked for, or it failed
    cvvdp_worst: float | None = None  # the worst block's
    cvvdp_error: str = ""  # why it failed
    scenes: tuple[Scene, ...] = ()  # with --scenes


@dataclass(frozen=True, slots=True)
class Gpu:
    """The GPU CVVDP would run on, or why there's none."""

    name: str = ""
    error: str = ""
    id: int = 0  # Vship's number for it

    @property
    def software(self) -> bool:
        return any(word in self.name.lower() for word in _SOFTWARE)

    def __bool__(self) -> bool:
        return bool(self.name)


NO_GPU = Gpu()


def _matrix(clip: vs.VideoNode, said: int) -> int:
    """The YUV matrix to convert by: the clip's, else BT.709 for HD and BT.601 below it (as zimg's users guess)."""
    if said not in _UNSPECIFIED:
        return said
    return 1 if clip.width > 1024 or clip.height > 576 else 6


def _core() -> Any:
    """vs.core, whose plugins (resize, std, vszip) aren't in the stubs."""
    import vapoursynth as vs

    return vs.core


def _rgbs(clip: vs.VideoNode, matrix: int) -> vs.VideoNode:
    import vapoursynth as vs

    if clip.format.color_family == vs.YUV:
        return _core().resize.Bicubic(clip, format=vs.RGBS, matrix_in=matrix)
    return _core().resize.Bicubic(clip, format=vs.RGBS)


def _xpsnr_input(clip: vs.VideoNode) -> vs.VideoNode | None:
    """The clip as XPSNR takes it (YUV, 8 or 10 bits, even size), or None."""
    import vapoursynth as vs

    f = clip.format
    if f.color_family != vs.YUV or clip.width % 2 or clip.height % 2:
        return None
    if f.sample_type == vs.INTEGER and f.bits_per_sample in (8, 10):
        return clip
    return _core().resize.Point(clip, format=f.replace(sample_type=vs.INTEGER, bits_per_sample=10))


def xpsnr_average(frames: list[float]) -> float | None:
    """ffmpeg's (and vszip's) average of per-frame XPSNR values: their weighted distortion (sqrt of the WSSE,
    10^(-dB/20) of the frame's) averaged, then back to dB. Identical frames (inf) add none; all of them: None."""
    if not frames:
        return None
    mean = sum(0.0 if math.isinf(x) else 10 ** (-x / 20) for x in frames) / len(frames)
    return -20 * math.log10(mean) if mean > 0 else None


def percentile(values: list[float], pct: float) -> float:
    """The nearest-rank pct percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


def _aligned(reference: vs.VideoNode, encoded: vs.VideoNode) -> vs.VideoNode:
    """The encode in the reference's format; RuntimeError when their frames don't pair up."""
    if (reference.width, reference.height) != (encoded.width, encoded.height):
        raise RuntimeError(
            f"The encode is {encoded.width}x{encoded.height} and its script {reference.width}x{reference.height}"
        )
    if reference.num_frames != encoded.num_frames:
        raise RuntimeError(f"The encode has {encoded.num_frames} frames and its script {reference.num_frames}")
    if encoded.format.id != reference.format.id:  # an encoder that writes another depth than it reads
        encoded = _core().resize.Point(encoded, format=reference.format.id)
    return encoded


class _Progress:
    """ "Progress: N%" lines for total frames, which several threads may add to."""

    def __init__(self, out: TextIO, total: int = 0) -> None:
        self.out, self.total, self.done, self.shown = out, total, 0, -1
        self.lock = threading.Lock()

    def add(self, frames: int) -> None:
        with self.lock:
            self.done += frames
            pct = min(100, self.done * 100 // max(1, self.total))
            if pct > self.shown:
                self.shown = pct
                self.out.write(f"Progress: {pct}%\n")
                self.out.flush()


def measure(
    reference: vs.VideoNode,
    encoded: vs.VideoNode,
    progress: _Progress,
    every: int = 1,
    sizes: list[int] | None = None,
    block: int = 0,
) -> Scores:
    """SSIMULACRA2 and XPSNR of both clips, frame by frame; of every nth frame only, without XPSNR. With the encode's
    frame sizes, its blocks' (scenes) too."""
    core = _core()
    encoded = _aligned(reference, encoded)
    said = reference.get_frame(0).props.get("_Matrix", 2)
    matrix = _matrix(reference, said if isinstance(said, int) else 2)
    frames = reference.num_frames
    if every > 1:
        reference, encoded = reference[::every], encoded[::every]
    node = core.vszip.SSIMULACRA2(_rgbs(reference, matrix), _rgbs(encoded, matrix))
    ref_x, enc_x = _xpsnr_input(reference), _xpsnr_input(encoded)
    if every == 1 and ref_x is not None and enc_x is not None:
        xpsnr = core.vszip.XPSNR(ref_x, enc_x, verbose=False)
        node = core.std.CopyFrameProps(node, xpsnr, props=["XPSNR_Y"])
    ssim: list[float] = []
    xp: list[float] = []
    for frame in node.frames(close=True):
        ssim.append(float(frame.props["SSIMULACRA2"]))
        if "XPSNR_Y" in frame.props:
            xp.append(float(frame.props["XPSNR_Y"]))
        progress.add(1)
    if not ssim:
        raise RuntimeError("The encode has no frames")
    whole = len(xp) == len(ssim)
    return Scores(
        frames=frames,
        ssimulacra2=sum(ssim) / len(ssim),
        ssimulacra2_p5=percentile(ssim, _PERCENTILE),
        xpsnr=xpsnr_average(xp) if whole else None,
        scenes=scenes(sizes, block, ssim, xp if whole else [], every) if sizes and len(sizes) == frames else (),
    )


def scenes(sizes: list[int], block: int, ssim: list[float], xpsnr: list[float], every: int = 1) -> tuple[Scene, ...]:
    """The sample's blocks (as CVVDP's) from the frames' sizes and scores; the scores are every nth frame's."""
    out = []
    for first, end in blocks(len(sizes), block):
        scored = slice(math.ceil(first / every), math.ceil(end / every))
        decibels = tuple(None if math.isinf(x) else x for x in xpsnr[scored])
        out.append(Scene(sum(sizes[first:end]), tuple(ssim[scored]), decibels))
    return tuple(out)


def _frame_sizes(mkv: Path) -> list[int] | None:
    """The encode's frames' bytes in display order; None when they can't be read, which only leaves the scenes out."""
    from videoforge.core.matroska import MatroskaFile

    try:
        with MatroskaFile(mkv) as f:
            return f.frame_sizes(f.tracks[0].number)
    except (OSError, ValueError, IndexError) as e:
        print(f"The scenes' sizes can't be read: {e}", file=sys.stderr)
        return None


def colour(props: dict[str, int], width: int, height: int, rgb: bool = False) -> dict[str, int]:
    """The colour props CVVDP reads a clip by: the clip's, with SDR's by its size for the ones it doesn't say.
    ValueError for BT.2020 without a transfer: PQ, HLG and SDR would each score differently."""
    said = {k: v for k in ("_Matrix", "_Transfer", "_Primaries") if (v := props.get(k, 2)) not in _UNSPECIFIED}
    hdr = said.get("_Transfer") in (_PQ, _HLG)
    if "_Transfer" not in said and (said.get("_Matrix") in _BT2020 or said.get("_Primaries") == 9):
        raise ValueError("The script's video is BT.2020 but doesn't say whether it's PQ, HLG or SDR (_Transfer)")
    usual = 9 if hdr else 1 if width > 1024 or height > 576 else 6
    return {"_Matrix": 0 if rgb else usual, "_Transfer": usual, "_Primaries": usual} | said


def display(transfer: int, width: int, height: int) -> str:
    """The display CVVDP judges by (Vship's names): an HDR one for PQ and HLG, else a 4K or Full HD SDR one."""
    if transfer == _PQ:
        return "standard_hdr_pq"
    if transfer == _HLG:
        return "standard_hdr_hlg"
    return "standard_4k" if width > 1920 or height > 1080 else "standard_fhd"


def tv(transfer: int, width: int, height: int) -> dict[str, Any]:
    """The TV, as Vship reads a display: EncodeOptimizer's (licenses/EncodeOptimizer.txt), so a target means about the
    same in both. It scales the picture to 4K first, which takes 3 to 5 times as long for the same score within 0.03.
    Here the screen has the picture's own pixels, as many as fill it without the black bars."""
    wide = max(width, math.ceil(height * 16 / 9))
    hdr = {_PQ: "BT.2020-PQ", _HLG: "BT.2020-HLG"}.get(transfer)
    return {
        "name": "65-inch TV from 1.98 m, in a dim room",
        "resolution": [wide, round(wide * 9 / 16)],
        "colorspace": hdr or "sRGB",
        "diagonal_size_inches": 65,
        "viewing_distance_meters": 1.98,
        "max_luminance": 1000 if hdr else 100,
        "contrast": 1_000_000,
        "E_ambient": 5,
        "k_refl": 0.005,
        "exposure": 1,
    }


@contextlib.contextmanager
def _model(screen: Screen, transfer: int, width: int, height: int) -> Generator[dict[str, str]]:
    """Vship's arguments for the screen; it reads one of our own from a file."""
    if screen is Screen.MONITOR:
        yield {"model_name": display(transfer, width, height)}
        return
    with tempfile.TemporaryDirectory(prefix="videoforge-") as folder:
        path = Path(folder) / "screen.json"
        path.write_text(json.dumps({"tv": tv(transfer, width, height)}), encoding="utf-8")
        yield {"model_name": "tv", "model_config_json": str(path)}


def _load_vship() -> Any:
    """core.vship: loaded with the other plugins (Docker, one of the user's), else from the plugin folder."""
    from videoforge.core.video.vs import PLUGIN_ENV

    core = _core()
    if not hasattr(core, "vship"):
        library = Path(os.environ.get(PLUGIN_ENV) or ".") / _VSHIP
        if not library.is_file():
            raise RuntimeError("Vship isn't in the VapourSynth plugin folder")
        try:
            core.std.LoadPlugin(str(library.resolve()))
        except Exception as e:
            raise RuntimeError(f"Vship can't load, which usually means there's no Vulkan GPU driver ({e})") from e
    return core.vship


def _plain(e: BaseException) -> str:
    """An error in one line, without the place in Vship's source."""
    lines = [line.strip() for line in str(e).splitlines()]
    kept = [line for line in lines if line and line != "VshipException" and not line.startswith("- At line")]
    return " ".join(kept)[:400] or type(e).__name__


def blocks(frames: int, block: int) -> list[tuple[int, int]]:
    """The sample's blocks as (first, end) frames. What's left at the end counts from half a block on: a few frames
    score lower than their scene does, and would pass for the worst block. A shorter sample is one block."""
    found = [(n, min(n + block, frames)) for n in range(0, frames, block)]
    return [(a, b) for a, b in found if (b - a) * 2 >= block] or found


def _block_scorer(
    reference: vs.VideoNode, encoded: vs.VideoNode, gpu: int = 0, screen: Screen = Screen.MONITOR
) -> Callable[[int, int, Callable[[int], None]], tuple[float, float]]:
    """What scores frames first to end as one clip: its CVVDP, and the frames a second it ran at, without the first
    frame, which sets it up. Each frame's _CVVDP is its block's score so far, so the last is the block's. The frames
    are asked for one by one: Vship takes them as they come, and its score depends on their order."""
    import vapoursynth as vs

    core, vship = _core(), _load_vship()
    encoded = _aligned(reference, encoded)
    fmt = reference.format
    first_props = {k: v for k, v in reference.get_frame(0).props.items() if isinstance(v, int)}
    props = colour(first_props, reference.width, reference.height, fmt.color_family == vs.RGB)
    # A rate for both: Vship refuses clips whose rates differ, and has none for a variable one
    fps = reference.fps or encoded.fps or Fraction(24000, 1001)

    def ready(clip: vs.VideoNode) -> vs.VideoNode:
        if fmt.color_family == vs.RGB and fmt.sample_type == vs.FLOAT:  # Vship would take RGBS as BT.709 as it is
            clip = core.resize.Point(clip, format=vs.RGB48)
        return core.std.AssumeFPS(core.std.SetFrameProps(clip, **props), fpsnum=fps.numerator, fpsden=fps.denominator)

    source, encode = ready(reference), ready(encoded)

    def score(first: int, end: int, tick: Callable[[int], None]) -> tuple[float, float]:
        with _model(screen, props["_Transfer"], reference.width, reference.height) as model:
            node = vship.CVVDP(source[first:end], encode[first:end], gpu_id=gpu, **model)  # a score of its own
        value, began = math.nan, 0.0
        for n in range(end - first):
            with node.get_frame(n) as frame:
                value = float(frame.props["_CVVDP"])
            if n == 0:
                began = time.perf_counter()
            tick(1)
        if not math.isfinite(value):
            raise RuntimeError("Vship gave no score")
        return value, (end - first - 1) / max(time.perf_counter() - began, 1e-6)

    return score


def _names(info: str) -> dict[int, str]:
    """Vship's GPUs by number, from its list ("GPU 0: name" lines)."""
    found = re.findall(r"^GPU (\d+):[ \t]*(\S.*?)[ \t]*$", info, re.MULTILINE)
    return {int(number): name for number, name in found}


def _speed(gpu: int) -> float:
    """The frames a second CVVDP runs at on a GPU, at 1920x1080; the first, which also sets it up, isn't counted."""
    import vapoursynth as vs

    core, vship = _core(), _load_vship()

    def stripes(add: int) -> vs.VideoNode:
        sizes = {"format": vs.YUV420P10, "width": 48, "height": 1080, "length": _SPEED_FRAMES, "fpsnum": 24}
        pair = [core.std.BlankClip(color=[400 + n, 512, 512], keep=True, **sizes) for n in (0, add)]
        return core.std.SetFrameProps(core.std.StackHorizontal(pair * 20), _Matrix=1, _Transfer=1, _Primaries=1)

    node = vship.CVVDP(stripes(0), stripes(20), model_name="standard_fhd", gpu_id=gpu)
    node.get_frame(0).close()
    start = time.perf_counter()
    for n in range(1, _SPEED_FRAMES):
        with node.get_frame(n) as frame:
            score = float(frame.props["_CVVDP"])
    if not math.isfinite(score):
        raise RuntimeError("Vship gave no score")
    return (_SPEED_FRAMES - 1) / max(time.perf_counter() - start, 1e-6)


def _answer(lines: list[str], returncode: int) -> dict[str, Any]:
    """A child's answer: its last line, as JSON; one that died before it has an error."""
    try:
        data = json.loads(lines[-1])
        if isinstance(data, dict):
            return data
    except (IndexError, ValueError):
        pass
    return {"error": f"Vship stopped without an answer (exit code {returncode})"}


def _ask(plugin_dir: str, *args: str) -> dict[str, Any]:
    """A child's answer (_child), with the plugin folder; one that doesn't start or end has an error."""
    from videoforge.core.video.vs import PLUGIN_ENV

    env = dict(os.environ) | ({PLUGIN_ENV: plugin_dir} if plugin_dir else {})
    try:
        done = subprocess.run(
            [sys.executable, "-m", "videoforge.core.video.metrics", *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_GPU_TIMEOUT,
            env=env,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": f"Vship didn't start: {e}"}
    return _answer(done.stdout.decode("utf-8", "replace").splitlines(), done.returncode)


@lru_cache(maxsize=8)
def list_gpus(plugin_dir: str) -> tuple[tuple[Gpu, ...], str]:
    """The GPUs Vship finds, with the plugin folder, or none and why: asked once per folder. Of several with the
    same name, the first."""
    data = _ask(plugin_dir, "--gpus")
    names: dict[str, int] = {}
    for number, name in (data.get("gpus") or {}).items():
        names.setdefault(str(name), int(number))
    gpus = tuple(Gpu(name, id=number) for name, number in names.items())
    return gpus, "" if gpus else str(data.get("error") or "Vship found no GPU")


@lru_cache(maxsize=8)
def _fastest(plugin_dir: str) -> Gpu:
    """The fastest GPU that isn't a software one, each timed once per folder, in a process of its own (a driver that
    crashes loses only its GPU). One alone isn't timed."""
    gpus, error = list_gpus(plugin_dir)
    real = [g for g in gpus if not g.software]
    if not real:
        if gpus:
            error = f"There's no Vulkan GPU, only a software one ({gpus[0].name}), which is used only when it's picked"
        return Gpu(error=error)
    if len(real) == 1:
        return real[0]
    best, speed = NO_GPU, 0.0
    for gpu in real:
        data = _ask(plugin_dir, "--speed", str(gpu.id))
        error = str(data.get("error") or error)
        if (fps := float(data.get("fps") or 0)) > speed * (_FASTER if best else 1):
            best, speed = gpu, fps
    return best or Gpu(error=f"No GPU could measure CVVDP: {error}")


def find_gpu(plugin_dir: str, wanted: str = "") -> Gpu:
    """The GPU CVVDP runs on, with the plugin folder: the one with the wanted name, or the fastest without one, or
    when it's gone."""
    if wanted:
        for gpu in list_gpus(plugin_dir)[0]:
            if gpu.name == wanted:
                return gpu
    return _fastest(plugin_dir)


class _Child:
    """A process that scores the blocks it's given (--cvvdp-worker), its messages put in inbox."""

    def __init__(self, number: int, inbox: cvvdp_pool.Inbox, gpu: int, screen: Screen, script: Path, mkv: Path) -> None:
        args = ("--cvvdp-worker", str(gpu), screen.value, str(script), str(mkv))
        self.process = subprocess.Popen(
            [sys.executable, "-m", "videoforge.core.video.metrics", *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        threading.Thread(target=self._read, args=(number, inbox), daemon=True).start()

    def _read(self, number: int, inbox: cvvdp_pool.Inbox) -> None:
        for raw in self.process.stdout or ():
            try:
                message = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue  # a plugin's own line
            if isinstance(message, dict):
                inbox.put((number, message))
        code = self.process.wait()
        inbox.put((number, {"error": f"Vship stopped without an answer (exit code {code})"} if code else None))

    def give(self, first: int, end: int) -> None:
        self._write(f"{first} {end}\n")

    def end(self) -> None:
        self._write("end\n")

    def _write(self, line: str) -> None:
        if self.process.stdin is not None:
            with contextlib.suppress(OSError):  # it died: its end is on the way
                self.process.stdin.write(line.encode())
                self.process.stdin.flush()

    def kill(self) -> None:
        with contextlib.suppress(OSError):
            self.process.kill()
        self.process.wait()


class _Cvvdp(threading.Thread):
    """The sample's CVVDP (cvvdp_pool), in processes of its own. alone is set once the CPU is free for the other
    scores: the GPU is the slow part (one process keeps it busy), or CVVDP is done. How many processes were fastest
    is kept next to the script, for the next encode of it."""

    def __init__(
        self, script: Path, mkv: Path, block: int, gpu: int, screen: Screen, progress: _Progress, every: int
    ) -> None:
        super().__init__(daemon=True)
        self.screen = screen
        self.script, self.mkv, self.block, self.gpu, self.progress, self.every = (
            script,
            mkv,
            block,
            gpu,
            progress,
            every,
        )
        self.alone = threading.Event()
        self.inbox: cvvdp_pool.Inbox = SimpleQueue()
        self.children: list[_Child] = []
        self.result: cvvdp_pool.Result | None = None
        self.error = ""
        self.note = script.with_name(script.stem + ".cvvdp.json")

    def _spawn(self, number: int) -> _Child:
        child = _Child(number, self.inbox, self.gpu, self.screen, self.script, self.mkv)
        self.children.append(child)
        return child

    def _split(self, frames: int) -> list[tuple[int, int]]:
        parts = blocks(frames, self.block)
        self.progress.total = sum(b - a for a, b in parts) + math.ceil(frames / self.every)
        return parts

    def _stamp(self) -> str:
        text = self.script.read_bytes() + str(self.gpu).encode()
        return hashlib.sha1(text, usedforsecurity=False).hexdigest()

    def _known(self) -> int:
        try:
            note = json.loads(self.note.read_text(encoding="utf-8"))
            return int(note["workers"]) if note["for"] == self._stamp() else 0
        except (OSError, ValueError, KeyError, TypeError):
            return 0

    def run(self) -> None:
        try:
            self.result = cvvdp_pool.run(
                self._spawn,
                self.inbox,
                self._split,
                workers=self._known(),
                tick=self.progress.add,
                settled=lambda count: self.alone.set() if count == 1 else None,
            )
            if self.result.timed and self.result.workers:
                with contextlib.suppress(OSError):
                    note = {"for": self._stamp(), "workers": self.result.workers}
                    self.note.write_text(json.dumps(note), encoding="utf-8")
        except cvvdp_pool.Stopped:
            self.error = "Stopped"
        except Exception as e:
            self.error = _plain(e)
        finally:
            for child in self.children:
                child.kill()
            self.alone.set()

    def stop(self) -> None:
        self.inbox.put((-1, None))
        self.join()

    def added(self, scores: Scores) -> Scores:
        """scores with CVVDP's, or why there's none."""
        self.join()
        if self.result is None:
            return replace(scores, cvvdp_error=self.error or "Vship gave no score")
        each = scores.scenes
        if len(each) == len(self.result.scores):
            each = tuple(replace(s, cvvdp=v) for s, v in zip(each, self.result.scores, strict=True))
        return replace(scores, cvvdp=self.result.mean, cvvdp_worst=self.result.worst, scenes=each)


def read(path: Path) -> Scores | None:
    """The scores a quality step wrote; None when they aren't there or can't be read."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Scores(
            data["frames"],
            data["ssimulacra2"],
            data["ssimulacra2_p5"],
            data["xpsnr"],
            data.get("cvvdp"),
            data.get("cvvdp_worst"),
            data.get("cvvdp_error", ""),
            tuple(
                Scene(s["bytes"], tuple(s["ssimulacra2"]), tuple(s["xpsnr"]), s["cvvdp"], s.get("grain"))
                for s in data.get("scenes", ())
            ),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _child(argv: list[str]) -> None:
    """--gpus, --speed: the answer or the error is the last line, as JSON."""
    try:
        if argv[0] == "--gpus":
            answer: dict[str, Any] = {"gpus": _names(_load_vship().GpuInfo())}
        else:
            answer = {"fps": _speed(int(argv[1]))}
    except Exception as e:
        answer = {"error": _plain(e)}
    print(json.dumps(answer), flush=True)


def _work(argv: list[str]) -> None:
    """--cvvdp-worker: "first end" lines in, each block's messages out (cvvdp_pool), until "end" or no more input."""

    def say(**message: object) -> None:
        print(json.dumps(message), flush=True)

    try:
        from videoforge.core.video.script import encoded_script
        from videoforge.core.video.vs import load_clip

        gpu, screen, script, mkv = int(argv[1]), Screen(argv[2]), Path(argv[3]), Path(argv[4])
        reference = load_clip(script.read_text(encoding="utf-8"))
        score = _block_scorer(reference, load_clip(encoded_script(mkv, mkv.parent)), gpu, screen)
        say(frames=reference.num_frames)
        for line in iter(sys.stdin.readline, ""):
            if line.strip() == "end":
                break
            first, end = map(int, line.split())
            value, fps = score(first, end, lambda frames: say(at=frames))
            say(score=value, fps=fps)
    except Exception as e:
        say(error=_plain(e))


def bframe_shares(types: str) -> list[float]:
    """The encoders' "consecutive B-frames" statistic, from the frames' types in display order ("IBBPBP"): the percent
    of the frames in runs of 0, 1, 2... B-frames with the I or P they lead to."""
    counts: dict[int, int] = {}
    run = total = 0
    for kind in types.upper():
        if kind == "B":
            run += 1
            continue
        counts[run] = counts.get(run, 0) + run + 1
        total += run + 1
        run = 0
    return [100 * counts.get(n, 0) / total for n in range(max(counts) + 1)] if total else []


def _bframes(mkv: Path, out: Path) -> None:
    from videoforge.core.video.script import encoded_script
    from videoforge.core.video.vs import load_clip

    clip = load_clip(encoded_script(mkv, mkv.parent))
    progress = _Progress(sys.stdout, clip.num_frames)
    types = ""
    for frame in clip.frames(close=True):
        kind = frame.props.get("_PictType", "?")
        types += kind.decode() if isinstance(kind, bytes) else str(kind)
        progress.add(1)
    out.write_text(json.dumps({"shares": bframe_shares(types)}), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m videoforge.core.video.metrics")
    parser.add_argument(
        "--cvvdp", type=int, default=0, metavar="BLOCK", help="CVVDP too, in blocks of this many frames"
    )
    parser.add_argument("--on", type=int, default=0, metavar="GPU")
    parser.add_argument("--screen", type=Screen, default=Screen.MONITOR, help="what CVVDP looks at it on")
    parser.add_argument(
        "--scenes", type=int, default=0, metavar="BLOCK", help="the scores and bytes of each block of this many frames"
    )
    parser.add_argument("--every", type=int, default=1, help="SSIMULACRA2 on every nth frame, and no XPSNR")
    parser.add_argument("script", type=Path)
    parser.add_argument("mkv", type=Path)
    parser.add_argument("result", type=Path)
    argv = sys.argv[1:]
    if argv[:1] == ["--cvvdp-worker"] and len(argv) == 5:
        _work(argv)
        return
    if argv[:1] == ["--bframes"] and len(argv) == 3:
        try:
            _bframes(Path(argv[1]), Path(argv[2]))
        except Exception as e:  # the message is the step's error
            print(e, file=sys.stderr)
            sys.exit(1)
        return
    if (argv[:1], len(argv)) in ((["--gpus"], 1), (["--speed"], 2)):
        _child(argv)
        return
    args = parser.parse_args(argv)
    from videoforge.core.video.script import encoded_script
    from videoforge.core.video.vs import load_clip

    script, mkv, result = args.script, args.mkv, args.result
    progress = _Progress(sys.stdout)
    cvvdp = None
    try:
        reference = load_clip(script.read_text(encoding="utf-8"))
        encoded = load_clip(encoded_script(mkv, mkv.parent))  # makes its index, which CVVDP's processes then read
        every = max(1, args.every)
        if args.cvvdp > 0:
            cvvdp = _Cvvdp(script, mkv, args.cvvdp, args.on, args.screen, progress, every)
            cvvdp.start()
            cvvdp.alone.wait()
        if cvvdp is None or cvvdp.error:  # with CVVDP, its share is counted too
            progress.total = math.ceil(reference.num_frames / every)
        sizes = _frame_sizes(mkv) if args.scenes > 0 else None
        scores = measure(reference, encoded, progress, every, sizes, args.scenes)
        if cvvdp is not None:
            scores = cvvdp.added(scores)
        if scores.scenes:
            grain = texture.measure(reference, _aligned(reference, encoded), blocks(scores.frames, args.scenes))
            each = tuple(replace(s, grain=g) for s, g in zip(scores.scenes, grain, strict=True))
            scores = replace(scores, scenes=each)
        partial = result.with_name(result.name + ".partial")
        partial.write_text(json.dumps(asdict(scores)), encoding="utf-8")
        os.replace(partial, result)
    except Exception as e:  # the message is the step's error
        if cvvdp is not None:
            cvvdp.stop()
        print(e, file=sys.stderr)
        sys.exit(1)
    print(
        f"SSIMULACRA2 {scores.ssimulacra2:.2f} (5% of frames below {scores.ssimulacra2_p5:.2f})"
        + (f", XPSNR {scores.xpsnr:.2f} dB" if scores.xpsnr is not None else "")
        + (f", CVVDP {scores.cvvdp:.3f} (worst block {scores.cvvdp_worst:.3f})" if scores.cvvdp is not None else "")
        + (f"\nCVVDP failed: {scores.cvvdp_error}" if scores.cvvdp_error else "")
    )


if __name__ == "__main__":
    main()
