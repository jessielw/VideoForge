"""Build the portable VideoForge folder and its zip (Windows x64 for now).

    uv run python scripts/build_portable.py [--skip-frontend] [--out build/portable]

The folder holds a standalone Python (the python-build-standalone build uv installs) with VideoForge and its
locked dependencies installed in it, the built frontend, videoforge.toml, the free tools, and VideoForge.exe,
which runs `python -m videoforge serve --tray` with VIDEOFORGE_ROOT set to the folder. A real Python is the
point: vspipe embeds it, and the preview worker is `python -m`. Unpacked anywhere, it runs from there. The
VapourSynth plugins and filter scripts of vsplugins/manifest.toml come with it (scripts/fetch_plugins.py), and
the tools in scripts/tools.toml (scripts/fetch_tools.py). The bundled runtime must pass the media
smoke checks before a zip is produced. DEE and Apple CoreAudioToolbox remain user supplied.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.13"
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")

TOOLS_README = """The free tools and VapourSynth plugins are already included.
See THIRD_PARTY.md for versions, sources and licenses; keep the bundled notices.
They cover those tools and plugins only: VideoForge itself is MIT. Vship (vs-plugins\\vship) is MIT NON-AI: not for
training machine learning models.

You supply these only for features that need them:
  DEE\\: the Dolby Encoding Engine 6.7 tools folder (dee_ddp_encoder.exe and the rest) and its
    license.lic, for DDP / Atmos through DeeZy 2. dee_shim is included.
  qaac\\QTfiles64\\: Apple's CoreAudioToolbox runtime for qaac AAC encoding.
The qaac frontend and libsoxr64.dll are included; FFmpeg AAC works without Apple's runtime.

Set custom paths on the Settings page. Other tools/plugins may be added alongside the bundle.
Recheck the tools: runtime\\python.exe scripts\\verify_toolchain.py --smoke (from the app folder).
"""

CONSOLE_CMD = """@echo off
rem The console way in: `videoforge serve` (logs in this window), `videoforge --help`.
set "VIDEOFORGE_ROOT=%~dp0."
"%~dp0runtime\\python.exe" -m videoforge %*
"""


def run(*cmd: str | Path, cwd: Path = ROOT) -> None:
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], cwd=cwd, check=True)


def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def frontend() -> Path:
    npm = shutil.which("npm")
    if not npm:
        sys.exit("npm wasn't found (needed to build the frontend; or pass --skip-frontend after building it)")
    run(npm, "ci", cwd=ROOT / "frontend")
    run(npm, "run", "build", cwd=ROOT / "frontend")
    return ROOT / "frontend" / "dist"


def standalone_python(cache: Path, dest: Path) -> Path:
    """uv's standalone CPython, copied to dest; returns its python.exe."""
    run("uv", "python", "install", PYTHON, "--install-dir", cache, "--no-bin", "--no-registry")
    found = sorted(p for p in cache.glob(f"cpython-{PYTHON}.*-windows-x86_64-none") if p.is_dir())
    if not found:
        sys.exit(f"no CPython {PYTHON} in {cache}")
    shutil.copytree(found[-1], dest)
    # uv marks its Pythons as externally managed; this one is ours to install into.
    (dest / "Lib" / "EXTERNALLY-MANAGED").unlink(missing_ok=True)
    return dest / "python.exe"


def install(python: Path, work: Path) -> None:
    """The locked dependencies (with the desktop and filters extras), then VideoForge itself."""
    reqs = work / "requirements.txt"
    run(
        "uv", "export", "--frozen", "--no-dev", "--extra", "desktop", "--extra", "filters", "--no-hashes",
        "--no-emit-project", "--no-header", "--quiet", "--output-file", reqs,
    )  # fmt: skip
    run("uv", "pip", "install", "--python", python, "--link-mode", "copy", "--requirement", reqs)
    run("uv", "pip", "install", "--python", python, "--link-mode", "copy", "--no-deps", "--reinstall-package",
        "videoforge", ROOT)  # fmt: skip
    # The installer's console-script launchers hold this build's absolute python.exe path and fail once the folder
    # moves ("failed to canonicalize script path"); the app runs `python -m` and the vapoursynth package's vspipe.
    for exe in (python.parent / "Scripts").glob("*.exe"):
        exe.unlink()


def launcher(python: Path, folder: Path, work: Path) -> None:
    if not CSC.is_file():
        sys.exit(f"csc.exe wasn't found at {CSC} (.NET Framework 4, part of Windows)")
    icon = work / "videoforge.ico"
    run(python, "-c", f"from videoforge.tray import app_icon; app_icon().save(r'{icon}', sizes=[(16, 16), "
        "(32, 32), (48, 48), (256, 256)])")  # fmt: skip
    run(CSC, "/nologo", "/optimize", "/target:winexe", f"/win32icon:{icon}", f"/out:{folder / 'VideoForge.exe'}",
        ROOT / "scripts" / "launcher" / "VideoForge.cs")  # fmt: skip
    (folder / "videoforge.cmd").write_text(CONSOLE_CMD.replace("\n", "\r\n"), encoding="ascii")


def main() -> int:
    if sys.platform != "win32":
        sys.exit("the portable build is Windows only for now")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "build" / "portable", help="where the folder and zip go")
    ap.add_argument("--skip-frontend", action="store_true", help="use the frontend/dist already built")
    args = ap.parse_args()

    out: Path = args.out.resolve()
    folder = out / "VideoForge"
    work = out / "work"
    if folder.exists():
        shutil.rmtree(folder)
    work.mkdir(parents=True, exist_ok=True)

    dist = ROOT / "frontend" / "dist" if args.skip_frontend else frontend()
    if not (dist / "index.html").is_file():
        sys.exit(f"no built frontend in {dist}")

    python = standalone_python(work / "python", folder / "runtime")
    install(python, work)
    shutil.copytree(dist, folder / "frontend" / "dist")
    for name in ("videoforge.toml", "README.md", "CHANGELOG.md", "LICENSE"):
        shutil.copy2(ROOT / name, folder / name)
    shutil.copytree(ROOT / "licenses", folder / "licenses")
    (folder / "tools").mkdir()
    run(sys.executable, ROOT / "scripts" / "fetch_plugins.py", "--plugins", folder / "tools" / "vs-plugins",
        "--scripts", folder / "runtime" / "Lib" / "site-packages")  # fmt: skip
    run(sys.executable, ROOT / "scripts" / "fetch_tools.py", "--tools", folder / "tools",
        "--runtime-dir", folder / "runtime")  # fmt: skip
    (folder / "tools" / "README.txt").write_text(TOOLS_README.replace("\n", "\r\n"), encoding="utf-8")
    (folder / "scripts").mkdir()
    for name in ("artifacts.py", "fetch_tools.py", "verify_toolchain.py", "tools.toml"):
        shutil.copy2(ROOT / "scripts" / name, folder / "scripts" / name)
    (folder / "vsplugins").mkdir()
    shutil.copy2(ROOT / "vsplugins" / "manifest.toml", folder / "vsplugins" / "manifest.toml")
    launcher(python, folder, work)
    # Use the shipped Python and copied verification code; no developer Python or tools on PATH.
    run(python, folder / "scripts" / "verify_toolchain.py", "--smoke", cwd=folder)

    zip_base = out / f"VideoForge-{version()}-windows-x64"
    archive = shutil.make_archive(str(zip_base), "zip", out, folder.name)
    size = Path(archive).stat().st_size / 2**20
    print(f"\n{folder}\n{archive} ({size:.0f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
