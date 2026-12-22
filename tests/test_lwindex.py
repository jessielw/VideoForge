"""The L-SMASH Works index helper."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from videoforge.core.video import lwindex


def test_size_matches(tmp_path: Path) -> None:
    media = tmp_path / "a.mkv"
    media.write_bytes(b"0123456789")
    index = tmp_path / "a.mkv.lwi"
    index.write_bytes(b"<LSMASHWorksIndexVersion=0.0.3.0>\n<FileSize=10>\n")
    assert lwindex.size_matches(index, media)
    index.write_bytes(b"<LSMASHWorksIndexVersion=0.0.3.0>\n<FileSize=11>\n")
    assert not lwindex.size_matches(index, media)
    assert not lwindex.size_matches(tmp_path / "missing.lwi", media)


def _has_lsmas() -> bool:
    try:
        import vapoursynth as vs

        return hasattr(vs.core, "lsmas")
    except Exception:
        return False


@pytest.mark.skipif(not _has_lsmas(), reason="needs VapourSynth with L-SMASH Works")
def test_lwindex_builds_and_then_keeps_an_index(tmp_path: Path) -> None:
    width, height, frames = 64, 48, 24
    media = tmp_path / "clip.y4m"
    with media.open("wb") as f:
        f.write(f"YUV4MPEG2 W{width} H{height} F24:1 Ip A1:1 C420jpeg\n".encode())
        for n in range(frames):
            f.write(b"FRAME\n" + bytes([n * 8 % 256]) * (width * height) + b"\x80" * (width * height // 2))
    index = tmp_path / "work" / "clip.y4m.lwi"
    index.parent.mkdir()
    command = [sys.executable, "-m", "videoforge.core.video.lwindex", str(media), str(index)]

    first = subprocess.run(command, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr
    assert f"{frames} frames" in first.stdout
    assert lwindex.size_matches(index, media)
    assert not list(index.parent.glob("*.partial"))

    second = subprocess.run(command, capture_output=True, text=True, check=False)
    assert "already there" in second.stdout
