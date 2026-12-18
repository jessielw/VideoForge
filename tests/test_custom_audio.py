from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shutil
import subprocess

from conftest import audio
import pytest

from videoforge.core.audio_preset import AudioPresetSettings
from videoforge.core.config import Tools
from videoforge.core.custom_audio import CustomAudioEncoder, CustomOption, check, load, register
from videoforge.core.execute.audio import ENCODES, AudioSettings, audio_command, needs_measure
from videoforge.core.execute.process import ToolError
from videoforge.core.models import AudioAction as A, AudioCodec as C, Issue, Layout, PlannedAudio, TrackOverride
from videoforge.core.plan_io import from_json, to_json
from videoforge.rule_sets.manual import audio_output

TOOLS = Tools(mkvmerge="mkvmerge", deezy="deezy", dee="dee", truehdd="truehdd", qaac="qaac64", ffmpeg="ffmpeg")
FLAC24 = (
    "%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 -compression_level %opt:level% %output%"
)


def flac24(**kw) -> CustomAudioEncoder:
    return CustomAudioEncoder(
        **{
            "id": "flac24",
            "label": "FLAC 24-bit",
            "codec": C.FLAC,
            "suffix": ".flac",
            "commands": [FLAC24],
            "options": [CustomOption("level", "Level", "8", ["5", "8", "12"])],
            **kw,
        }
    )


@pytest.fixture(autouse=True)
def _no_custom_encoders():
    yield
    register([])


def planned(action, layout="5.1", out_layout="5.1", bitrate=None, options=None) -> PlannedAudio:
    return PlannedAudio(
        source=audio(C.TRUEHD, layout, index=1),
        action=action,
        out_codec=C.FLAC,
        out_layout=Layout.parse(out_layout),
        out_atmos=False,
        bitrate_kbps=bitrate,
        upmix_50=False,
        language="en",
        title="",
        default=True,
        options=options or {},
    )


def test_a_valid_encoder_has_no_problems():
    assert flac24().problems() == []
    assert check([flac24(), flac24()]) == ["FLAC 24-bit: another custom encoder has the id 'flac24'"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"id": "Bad Id"}, "The id is"),
        ({"suffix": "flac"}, "file extension"),
        ({"layouts": ["5.1", "9.1"]}, "Unknown layouts: 9.1"),
        ({"commands": ["%ffmpeg% -i %sorce% %output%"]}, "unknown macros: %sorce%"),
        ({"commands": ["%ffmpeg% -i %source% -compression_level %opt:depth% %output%"]}, "options it doesn't have"),
        ({"commands": ["%ffmpeg% -i %source% out.flac"]}, "must write %output%"),
        ({"commands": ['%ffmpeg% "-i %output%']}, "unclosed"),
        ({"commands": ["a %output%", "b", "c"]}, "Write one command, or two"),
        ({"bitrate": 4000}, "default bitrate"),
        ({"options": [CustomOption("normalize", "N")]}, "Normalize's"),
        ({"options": [CustomOption("level", "L", "9", ["5", "8"])]}, "default must be one of"),
    ],
)
def test_problems(change, problem):
    assert any(problem in p for p in flac24(**change).problems()), flac24(**change).problems()


def test_another_program_needs_the_commands_switch():
    enc = flac24(commands=["C:/tools/sox.exe %source% %output%"])
    assert any("must start with a tool" in p for p in enc.problems())
    assert enc.problems(allow_commands=True) == []
    register([enc])
    assert A.custom("flac24") not in ENCODES  # left out: a plan naming it is blocked
    register([enc], allow_commands=True)
    assert A.custom("flac24") in ENCODES


def test_registered_encoders_sit_beside_the_built_in_ones():
    register([flac24()])
    enc = ENCODES[A.custom("flac24")]
    assert list(ENCODES)[-1] is A.custom("flac24") and A.FLAC in ENCODES
    assert enc.tools == ("ffmpeg",) and enc.bitrates is None and enc.codec is C.FLAC
    assert [o.key for o in enc.options] == ["level"]
    register([])
    assert A.custom("flac24") not in ENCODES


def test_json_round_trip_and_broken_entries():
    enc = flac24(normalize=True, bitrate=None)
    assert CustomAudioEncoder.from_json(enc.to_json()) == enc
    assert load([enc.to_json(), {"id": "x"}, "junk"]) == [enc]


def test_command_from_the_templates():
    register([flac24()])
    p = planned(A.custom("flac24"), "7.1", options={"level": "12"})
    cmd = audio_command(p, 2, Path("in.mkv"), Path("tmp"), AudioSettings(), TOOLS)
    assert cmd.output == Path("tmp/audio2_en.flac")
    assert cmd.argvs == (
        ("ffmpeg", "-i", "in.mkv", "-map", "0:a:1", "-af", "aformat=channel_layouts=5.1", "-c:a", "flac",
         "-sample_fmt", "s32", "-compression_level", "12", str(cmd.output)),
    )  # fmt: skip


def test_two_commands_are_piped():
    enc = flac24(
        id="qaac-hq",
        codec=C.AAC,
        suffix=".m4a",
        bitrate=256,
        bitrate_max=512,
        options=[],
        commands=["%ffmpeg% -i %source% -map 0:a:%track% -f wav -", "%qaac% --cvbr %bitrate% -o %output% -"],
    )
    register([enc])
    p = planned(A.custom("qaac-hq"), "2.0", "2.0", bitrate=320)
    first, second = audio_command(p, 0, Path("in.mkv"), Path("tmp"), AudioSettings(), TOOLS).argvs
    assert first[0] == "ffmpeg" and second == ("qaac64", "--cvbr", "320", "-o", str(Path("tmp/audio0_en.m4a")), "-")
    assert ENCODES[enc.action].tools == ("ffmpeg", "qaac")


def test_normalize_uses_the_measure_step():
    register([flac24(normalize=True)])
    p = planned(A.custom("flac24"), options={"normalize": "loudnorm"})
    assert needs_measure(p)
    measured = {"input_i": -20.0, "input_tp": -1.0, "input_lra": 5.0, "input_thresh": -30.0, "target_offset": 0.1}
    (argv,) = audio_command(p, 0, Path("in.mkv"), Path("tmp"), AudioSettings(), TOOLS, measured).argvs
    assert "measured_I=-20.00" in argv[argv.index("-af") + 1]


def test_a_gone_encoder():
    p = planned(A.custom("gone"))
    with pytest.raises(ToolError, match="'gone' is gone"):
        audio_command(p, 0, Path("in.mkv"), Path("tmp"), AudioSettings(), TOOLS)
    issues: list[Issue] = []
    out = audio_output(audio(C.TRUEHD, "5.1"), TrackOverride(action=A.custom("gone")), issues)
    assert out["action"] is A.COPY and [i.code for i in issues] == ["audio.encoder"]
    # kept as saved (a backup's presets are read before its custom encoders); applied, it blocks the plan
    assert AudioPresetSettings(A.custom("gone"), options={"x": "1"}).options == {"x": "1"}


def test_planned_and_saved_with_the_rule_set():
    register([flac24()])
    issues: list[Issue] = []
    ov = TrackOverride(action=A.custom("flac24"), options={"level": "5"})
    out = audio_output(audio(C.TRUEHD, "7.1"), ov, issues)
    assert not issues and out["action"] is A.custom("flac24") and out["out_codec"] is C.FLAC
    assert out["out_layout"] == Layout.parse("7.1") and out["bitrate_kbps"] is None
    assert from_json(TrackOverride, to_json(ov)) == ov  # plans and jobs keep "custom:flac24"
    bad = TrackOverride(action=A.custom("flac24"), options={"level": "7"})
    audio_output(audio(C.TRUEHD, "7.1"), bad, issues)
    assert [i.code for i in issues] == ["audio.option"]
    assert AudioPresetSettings(A.custom("flac24"), options={"level": "12"}).options == {"level": "12"}


FFMPEG = shutil.which("ffmpeg")


@pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
def test_for_real(tmp_path):
    src = tmp_path / "src.wav"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1", "-c:a", "pcm_s16le", str(src)],
                   check=True)  # fmt: skip
    register([flac24(commands=[FLAC24.replace("%ffmpeg%", "%ffmpeg% -v error")])])
    p = planned(A.custom("flac24"), "1.0", "1.0")
    p.source.index = 0
    tools = Tools(mkvmerge="", deezy="", dee="", truehdd="", qaac="", ffmpeg=FFMPEG)
    cmd = audio_command(p, 0, src, tmp_path, AudioSettings(), tools)
    subprocess.run(cmd.argvs[0], check=True)
    probe = subprocess.run([FFMPEG, "-hide_banner", "-i", str(cmd.output)], capture_output=True, text=True).stderr
    assert "flac" in probe and "(24 bit)" in probe


def test_a_program_in_the_tools_folder_runs_without_the_commands_switch(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_TOOLS_DIR", str(tmp_path / "tools"))
    ok = flac24(commands=["%tools_dir%/sox/sox.exe %source% %output%"])
    assert ok.problems() == []
    for bad in ("%tools_dir%/../sox.exe", "%tools_dir%/%opt:level%.exe", "%tools_dir%", "C:/sox.exe"):
        assert any("must start with a tool" in p for p in flac24(commands=[f"{bad} %output%"]).problems()), bad
    register([ok])
    p = planned(A.custom("flac24"), "2.0", "2.0")
    (argv,) = audio_command(p, 0, Path("in dir/in.mkv"), Path("tmp"), AudioSettings(), TOOLS).argvs
    assert argv[:2] == (str(tmp_path / "tools") + "/sox/sox.exe", "in dir/in.mkv".replace("/", str(Path("/"))))


def test_path_macros():
    from videoforge.core.config import PROJECT_ROOT
    from videoforge.core.execute.audio import audio_macros

    p = planned(A.FLAC)
    values = audio_macros(p, Path("D:/Movies/A Film.mkv"), Path("tmp/audio0_en.flac"), Path("tmp"), TOOLS)
    assert values["source_dir"] == str(Path("D:/Movies")) and values["source_name"] == "A Film"
    assert values["output_name"] == "audio0_en" and values["app_dir"] == str(PROJECT_ROOT)
    assert values["tools_dir"] == str(PROJECT_ROOT / "tools")


DITHER_DTS = "aresample=48000:osf=s16:filter_size=32:dither_method=triangular_hp"


def flac16(tools_dir: Path) -> CustomAudioEncoder:
    """A 16-bit FLAC encoder as a user's script makes it: ffmpeg dithers, flac (from the tools folder) encodes."""
    return flac24(
        id="flac16-dts",
        options=[],
        filter=DITHER_DTS,
        commands=[
            "%ffmpeg% -hide_banner -v error -i %source% -map 0:a:%track% %filters% -c:a pcm_s16le -f wav -",
            "%tools_dir%/flac/flac.exe -8 -e -f --verify -j 0 --ignore-chunk-sizes -o %output% -",
        ],
    )


def test_own_filter_goes_last_in_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_TOOLS_DIR", str(tmp_path / "tools"))
    enc = flac16(tmp_path)
    assert enc.problems() == []
    register([enc])
    p = planned(A.custom("flac16-dts"), "7.1", "5.1")
    ffmpeg, flac = audio_command(p, 0, Path("in.mkv"), Path("tmp"), AudioSettings(), TOOLS).argvs
    assert ffmpeg[ffmpeg.index("-af") + 1] == f"aformat=channel_layouts=5.1,{DITHER_DTS}"
    assert flac[0].endswith("flac.exe") and flac[-3:] == ("-o", str(Path("tmp/audio0_en.flac")), "-")
    assert any(
        "needs %filters%" in x for x in flac24(filter="volume=2", commands=["%ffmpeg% -i %source% %output%"]).problems()
    )
    assert any("unknown macros" in x for x in flac24(filter="aresample=%rate%", commands=[FLAC24]).problems())


@pytest.mark.skipif(FFMPEG is None, reason="needs ffmpeg")
def test_own_filter_for_real(tmp_path):
    """The ffmpeg half: a 24-bit 44.1 kHz source comes out 16-bit 48 kHz, dithered."""
    src = tmp_path / "src.wav"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:sample_rate=44100", "-c:a",
                    "pcm_s24le", str(src)], check=True)  # fmt: skip
    enc = flac24(id="dither", filter=DITHER_DTS, options=[], commands=[
        "%ffmpeg% -v error -i %source% -map 0:a:%track% %filters% -c:a pcm_s16le %output%"])  # fmt: skip
    register([replace(enc, suffix=".wav")])
    p = planned(A.custom("dither"), "1.0", "1.0")
    p.source.index = 0
    cmd = audio_command(
        p, 0, src, tmp_path, AudioSettings(), Tools(mkvmerge="", deezy="", dee="", truehdd="", qaac="", ffmpeg=FFMPEG)
    )
    subprocess.run(cmd.argvs[0], check=True)
    probe = subprocess.run([FFMPEG, "-hide_banner", "-i", str(cmd.output)], capture_output=True, text=True).stderr
    assert "pcm_s16le" in probe and "48000 Hz" in probe
