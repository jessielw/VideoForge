"""Added audio files probed with the real tools: raw streams get their codec, and the file name
gives a missing language and an eac3to-style delay. Skips without tools/MKVToolNix and ffmpeg."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from videoforge.core.config import PROJECT_ROOT
from videoforge.core.jobs import external_audio_tracks
from videoforge.core.models import AudioCodec, JobInputs, Layout
from videoforge.server.routes.jobs import _inputs

MKVMERGE = PROJECT_ROOT / "tools" / "MKVToolNix" / "mkvmerge.exe"
FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not MKVMERGE.exists() or FFMPEG is None, reason="needs tools/MKVToolNix and ffmpeg")


def test_raw_audio_files(tmp_path):
    ac3 = tmp_path / "Commentary.en DELAY 100ms.ac3"
    flac = tmp_path / "German.de.flac"
    subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-ac", "2", "-c:a", "ac3", str(ac3)], check=True
    )
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-filter_complex",
                    "[0]asplit=6[a][b][c][d][e][f];[a][b][c][d][e][f]join=inputs=6:channel_layout=5.1(side)",
                    "-c:a", "flac", str(flac)], check=True)  # fmt: skip
    tracks, issues = external_audio_tracks([ac3, flac], str(MKVMERGE))
    got = [(t.external_path.name, t.codec, t.layout, t.language, t.delay_ms) for t in tracks]
    assert got == [
        (ac3.name, AudioCodec.AC3, Layout(2, 0), "en", 100),
        (flac.name, AudioCodec.FLAC, Layout(5, 1), "de", 0),
    ]
    assert not issues
    # At a glance: rate, depth (lossless only), duration.
    assert [(t.sample_rate, t.bit_depth) for t in tracks] == [(44100, None), (44100, 16)]
    assert all(t.duration_ms and 900 <= t.duration_ms <= 1100 for t in tracks)


@pytest.mark.parametrize("suffix", [".mkv", ".mp4"])
def test_video_containers_supply_all_their_audio_tracks(tmp_path, suffix):
    source = tmp_path / "source.mkv"
    donors = tmp_path / "donors"
    donors.mkdir()
    donor = donors / f"alternate{suffix}"
    subprocess.run(
        [
            FFMPEG, "-v", "error",
            "-f", "lavfi", "-i", "color=s=64x64:d=1",
            "-f", "lavfi", "-i", "sine=frequency=440:d=1",
            "-f", "lavfi", "-i", "sine=frequency=880:d=1",
            "-map", "0:v", "-map", "1:a", "-map", "2:a",
            "-c:v", "mpeg4", "-c:a", "aac",
            "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=jpn",
            str(donor),
        ],
        check=True,
    )  # fmt: skip

    inputs = _inputs(JobInputs(source), {"audio": [str(donors)]})
    assert inputs.audio == [donor]
    tracks, issues = external_audio_tracks(inputs.audio, str(MKVMERGE))
    assert not issues
    assert [(t.external_path, t.id, t.index, t.language, t.codec) for t in tracks] == [
        (donor, 1, 0, "en", AudioCodec.AAC),
        (donor, 2, 1, "ja", AudioCodec.AAC),
    ]
