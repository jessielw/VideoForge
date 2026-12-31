"""A test encode's quality: SSIMULACRA2 and XPSNR (vszip) of its frames against the frames that went into the
encoder, written as JSON; with --cvvdp, CVVDP (Vship, on the GPU) too. Run out of the server process (the server
never imports VapourSynth):

    python -m videoforge.core.video.metrics [--cvvdp <block>] <reference.vpy> <encode.mkv> <out.json>
    python -m videoforge.core.video.metrics --cvvdp-only <block> <reference.vpy> <encode.mkv>   (--cvvdp starts it)
    python -m videoforge.core.video.metrics --gpu                                               (find_gpu() does)

The reference is the script the encoder got (the sample's); the encode is opened with FFMS2 as the preview opens
it (script.encoded_script, its index next to it), so frame n of one is frame n of the other. SSIMULACRA2 gets both
as RGBS (the reference's matrix for both; one it doesn't say is guessed from its size), vszip linearises them as
sRGB; its mean and 5th percentile (the worst frames) go out. XPSNR needs YUV at 8 or 10 bits and an even size: a
deeper clip is compared at 10 bits; another (RGB, odd size) gets none. Its luma's average is ffmpeg's (the frames'
weighted distortion averaged, then in dB); frames identical to their reference count no distortion, and a sample
that is all of them has none (None).

CVVDP (ColorVideoVDP) models a display and its viewer, HDR ones too, and compares the frames over time, in JOD (10
is identical). It gives one score for a clip, so each of the sample's blocks (<block> frames each) is scored alone:
a cut between two blocks isn't seen as motion, and a bad scene isn't lost in the average. Their mean and the worst
go out. It runs in a process of its own, so a GPU driver that crashes
costs only this score: the others are kept, with the reason in cvvdp_error. Vship's DLL isn't loaded with the
other plugins on Windows (it's named so VapourSynth passes it over): it needs vulkan-1.dll, which comes with a GPU
driver, and without it every vspipe run would warn.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import TYPE_CHECKING, Any, TextIO

if TYPE_CHECKING:
    import vapoursynth as vs

_PERCENTILE = 5  # the worst frames' SSIMULACRA2
_UNSPECIFIED = (2, 3)  # _Matrix: unspecified, reserved
_PQ, _HLG = 16, 18  # _Transfer
_BT2020 = (9, 10)  # _Matrix
_VSHIP = "vship/libvship.gpu"  # in the plugin folder (vsplugins/manifest.toml)
_CVVDP_FROM = 70  # the step's percent where CVVDP starts, when it's asked for
_GPU_TIMEOUT = 60  # seconds
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True, slots=True)
class Scores:
    frames: int
    ssimulacra2: float  # the frames' mean; 100 is identical, ~90 visually lossless, ~70 high quality
    ssimulacra2_p5: float  # 5% of the frames score below it
    xpsnr: float | None  # luma, dB; None: not YUV with an even size, or no frame differs
    cvvdp: float | None = None  # JOD, the blocks' mean; 10 is identical. None: not asked for, or it failed
    cvvdp_worst: float | None = None  # the worst block's
    cvvdp_error: str = ""  # why it failed


@dataclass(frozen=True, slots=True)
class Gpu:
    """The GPU CVVDP would run on, or why there's none."""

    name: str = ""
    error: str = ""

    def __bool__(self) -> bool:
        return bool(self.name)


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
    """ "Progress: N%" lines for total frames, from first to last percent."""

    def __init__(self, out: TextIO, total: int, first: int = 0, last: int = 100) -> None:
        self.out, self.total, self.first, self.span, self.shown = out, total, first, last - first, -1

    def __call__(self, done: int) -> None:
        pct = self.first + done * self.span // self.total
        if pct != self.shown:
            self.shown = pct
            self.out.write(f"Progress: {pct}%\n")
            self.out.flush()


def measure(reference: vs.VideoNode, encoded: vs.VideoNode, out: TextIO = sys.stdout, until: int = 100) -> Scores:
    """Both clips frame by frame, printing "Progress: N%" lines up to `until`."""
    core = _core()
    encoded = _aligned(reference, encoded)
    said = reference.get_frame(0).props.get("_Matrix", 2)
    matrix = _matrix(reference, said if isinstance(said, int) else 2)
    node = core.vszip.SSIMULACRA2(_rgbs(reference, matrix), _rgbs(encoded, matrix))
    ref_x, enc_x = _xpsnr_input(reference), _xpsnr_input(encoded)
    if ref_x is not None and enc_x is not None:
        xpsnr = core.vszip.XPSNR(ref_x, enc_x, verbose=False)
        node = core.std.CopyFrameProps(node, xpsnr, props=["XPSNR_Y"])
    progress = _Progress(out, node.num_frames, last=until)
    ssim: list[float] = []
    xp: list[float] = []
    for n, frame in enumerate(node.frames(close=True)):
        ssim.append(float(frame.props["SSIMULACRA2"]))
        if "XPSNR_Y" in frame.props:
            xp.append(float(frame.props["XPSNR_Y"]))
        progress(n + 1)
    if not ssim:
        raise RuntimeError("The encode has no frames")
    return Scores(
        frames=len(ssim),
        ssimulacra2=sum(ssim) / len(ssim),
        ssimulacra2_p5=percentile(ssim, _PERCENTILE),
        xpsnr=xpsnr_average(xp) if len(xp) == len(ssim) else None,
    )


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


def measure_cvvdp(
    reference: vs.VideoNode, encoded: vs.VideoNode, block: int, out: TextIO = sys.stdout
) -> tuple[float, float]:
    """The CVVDP of the clips' blocks: their mean and the worst. Each frame's _CVVDP is its block's score so far, so
    the last is the block's. The frames are asked for one by one: Vship takes them as they come, and its score
    depends on their order."""
    import vapoursynth as vs

    core, vship = _core(), _load_vship()
    encoded = _aligned(reference, encoded)
    fmt = reference.format
    first = {k: v for k, v in reference.get_frame(0).props.items() if isinstance(v, int)}
    props = colour(first, reference.width, reference.height, fmt.color_family == vs.RGB)
    # A rate for both: Vship refuses clips whose rates differ, and has none for a variable one
    fps = reference.fps or encoded.fps or Fraction(24000, 1001)

    def ready(clip: vs.VideoNode) -> vs.VideoNode:
        if fmt.color_family == vs.RGB and fmt.sample_type == vs.FLOAT:  # Vship would take RGBS as BT.709 as it is
            clip = core.resize.Point(clip, format=vs.RGB48)
        return core.std.AssumeFPS(core.std.SetFrameProps(clip, **props), fpsnum=fps.numerator, fpsden=fps.denominator)

    model = display(props["_Transfer"], reference.width, reference.height)
    source, encode = ready(reference), ready(encoded)
    parts = blocks(reference.num_frames, block)
    total, done = sum(b - a for a, b in parts), 0
    progress = _Progress(out, total, first=_CVVDP_FROM)
    scores: list[float] = []
    for a, b in parts:
        node = vship.CVVDP(source[a:b], encode[a:b], model_name=model)  # a new one starts its score over
        score = math.nan
        for n in range(b - a):
            with node.get_frame(n) as frame:
                score = float(frame.props["_CVVDP"])
            done += 1
            progress(done)
        if not math.isfinite(score):
            raise RuntimeError("Vship gave no score")
        scores.append(score)
    mean = sum(score * (b - a) for score, (a, b) in zip(scores, parts, strict=True)) / total
    return mean, min(scores)


def _gpu_name() -> str:
    """The GPU Vship uses (its first); RuntimeError without one, or with only a software one."""
    lines = _load_vship().GpuInfo().splitlines()
    name = lines[0].partition(":")[2].strip() if lines else ""
    if not name:
        raise RuntimeError("Vship found no GPU")
    if "llvmpipe" in name.lower():
        raise RuntimeError(f"There's no Vulkan GPU, only a software one ({name}), which is too slow")
    return name


def _answer(lines: list[str], returncode: int) -> dict[str, Any]:
    """A child's answer: its last line, as JSON; one that died before it has an error."""
    try:
        data = json.loads(lines[-1])
        if isinstance(data, dict):
            return data
    except (IndexError, ValueError):
        pass
    return {"error": f"Vship stopped without an answer (exit code {returncode})"}


@lru_cache(maxsize=8)
def find_gpu(plugin_dir: str) -> Gpu:
    """Whether CVVDP can run here, with the plugin folder: asked once per folder, in a process of its own."""
    from videoforge.core.video.vs import PLUGIN_ENV

    env = dict(os.environ) | ({PLUGIN_ENV: plugin_dir} if plugin_dir else {})
    try:
        done = subprocess.run(
            [sys.executable, "-m", "videoforge.core.video.metrics", "--gpu"],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=_GPU_TIMEOUT,
            env=env,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return Gpu(error=f"Vship didn't start: {e}")
    data = _answer(done.stdout.decode("utf-8", "replace").splitlines(), done.returncode)
    return Gpu(str(data.get("gpu", "")), str(data.get("error", "")))


def _cvvdp_apart(scores: Scores, script: Path, mkv: Path, block: int) -> Scores:
    """scores with CVVDP's, or why there's none: measure_cvvdp in a process of its own, its progress passed on."""
    with subprocess.Popen(
        [sys.executable, "-m", "videoforge.core.video.metrics", "--cvvdp-only", str(block), str(script), str(mkv)],
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        creationflags=_NO_WINDOW,
    ) as child:
        lines: list[str] = []
        for raw in child.stdout or ():
            line = raw.decode("utf-8", "replace").rstrip()
            if line.startswith("Progress:"):
                print(line, flush=True)
            elif line:
                lines.append(line)
    data = _answer(lines, child.returncode)
    mean, worst = data.get("cvvdp"), data.get("worst")
    if mean is None or worst is None:
        return replace(scores, cvvdp_error=str(data.get("error") or "Vship gave no score"))
    return replace(scores, cvvdp=float(mean), cvvdp_worst=float(worst))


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
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _child(argv: list[str]) -> None:
    """--gpu, --cvvdp-only: the answer or the error is the last line, as JSON."""
    try:
        if argv[0] == "--gpu":
            answer: dict[str, Any] = {"gpu": _gpu_name()}
        else:
            from videoforge.core.video.script import encoded_script
            from videoforge.core.video.vs import load_clip

            block, script, mkv = int(argv[1]), Path(argv[2]), Path(argv[3])
            reference = load_clip(script.read_text(encoding="utf-8"))
            mean, worst = measure_cvvdp(reference, load_clip(encoded_script(mkv, mkv.parent)), block)
            answer = {"cvvdp": mean, "worst": worst}
    except Exception as e:
        answer = {"error": _plain(e)}
    print(json.dumps(answer), flush=True)


def main() -> None:
    argv = sys.argv[1:]
    if argv == ["--gpu"] or (len(argv) == 4 and argv[0] == "--cvvdp-only"):
        _child(argv)
        return
    block = 0  # frames; 0: no CVVDP
    if argv[:1] == ["--cvvdp"] and len(argv) > 1 and argv[1].isdigit():
        block, argv = int(argv[1]), argv[2:]
    if len(argv) != 3:
        sys.exit(
            "usage: python -m videoforge.core.video.metrics [--cvvdp <block>] <reference.vpy> <encode.mkv> <out.json>"
        )
    from videoforge.core.video.script import encoded_script
    from videoforge.core.video.vs import load_clip

    script, mkv, result = (Path(a) for a in argv)
    try:
        reference = load_clip(script.read_text(encoding="utf-8"))
        until = _CVVDP_FROM if block else 100
        scores = measure(reference, load_clip(encoded_script(mkv, mkv.parent)), until=until)
        if block:
            scores = _cvvdp_apart(scores, script, mkv, block)
        partial = result.with_name(result.name + ".partial")
        partial.write_text(json.dumps(asdict(scores), indent=2), encoding="utf-8")
        os.replace(partial, result)
    except Exception as e:  # the message is the step's error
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
