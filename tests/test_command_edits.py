from __future__ import annotations

from pathlib import Path

import pytest

from videoforge.core.job import CommandEdit
from videoforge.core.pipeline import edits
from videoforge.core.pipeline.steps import Step

OUT = Path("work/audio0_en.flac")
FFMPEG = ("C:/Program Files/ffmpeg/ffmpeg.exe", "-i", "in.mkv", "-c:a", "flac", str(OUT))


def audio(argvs=(FFMPEG,), **kw) -> Step:
    return Step("audio.1", "Encode audio 1: English", argvs=argvs, outputs=(OUT,), **kw)


def test_parse_and_apply():
    step = audio()
    line = edits.command_line(step.argvs)[0]
    assert line.startswith('"C:/Program Files/ffmpeg/ffmpeg.exe" -i in.mkv')
    edit, warnings = edits.parse([line.replace("-c:a flac", "-c:a flac -sample_fmt s16")], step)
    assert not warnings and edit.base == edits.fingerprint(step.argvs)
    assert edit.argvs[0][4:7] == ("flac", "-sample_fmt", "s16")
    steps = [Step("index", "Index"), step]
    generated, stale = edits.apply(steps, {"audio.1": edit})
    assert steps[1].argvs == edit.argvs and generated == {"audio.1": step} and stale == []
    assert steps[1].fingerprint() != step.fingerprint()  # a reused result isn't taken for the edited command


def test_a_changed_command_drops_the_edit():
    edit, _ = edits.parse([edits.command_line((FFMPEG,))[0] + " -compression_level 5"], audio())
    changed = audio(argvs=((*FFMPEG[:-1], "-compression_level", "12", str(OUT)),))
    steps = [changed]
    generated, stale = edits.apply(steps, {"audio.1": edit})
    assert generated == {} and stale == [changed] and steps[0] is changed


def test_what_cant_be_edited():
    assert edits.not_editable(Step("index", "Index", argvs=(("ffmsindex",),)))
    assert edits.not_editable(Step("video.info", "Info", argvs=(("vspipe",),)))  # not a prefix: "video" is an id
    assert not edits.not_editable(Step("mux", "Mux", argvs=(("mkvmerge",),)))  # a remux's
    mux = Step("mux", "Mux", argvs=(("mkvmerge",),), refresh=lambda: mux)  # a video encode's: frame rate comes later
    assert "after the video encode" in edits.not_editable(mux)
    assert edits.not_editable(Step("audio.1", "Encode", call=lambda _log: None))
    measured = audio(refresh=lambda: audio())
    assert "when its turn comes" in edits.not_editable(measured)
    with pytest.raises(ValueError, match="when its turn comes"):
        edits.parse(["x"], measured)
    # an edit saved before its step got a measure step (normalize was turned on) is stale
    edit = CommandEdit(edits.fingerprint(measured.argvs), measured.argvs)
    assert edits.apply([measured], {"audio.1": edit})[1] == [measured]


def test_parse_problems():
    step = audio()
    with pytest.raises(ValueError, match="unclosed"):
        edits.parse(['ffmpeg "-i'], step)
    with pytest.raises(ValueError, match="empty"):
        edits.parse(["  "], step)
    with pytest.raises(ValueError, match="keep the pipe"):
        edits.parse(["a", "b"], step)
    with pytest.raises(ValueError, match="must still run"):
        edits.parse([f"sox in.mkv {OUT}"], step)
    edit, _ = edits.parse([f"sox in.mkv {OUT}"], step, allow_commands=True)
    assert edit.argvs[0][0] == "sox"
    _, warnings = edits.parse(['"C:/Program Files/ffmpeg/ffmpeg.exe" -i in.mkv other.flac'], step)
    assert warnings == ["No command writes audio0_en.flac any more: the step will fail"]


def test_piped_commands_are_edited_one_line_each():
    qaac = ("qaac64", "--tvbr", "127", "-o", str(OUT), "-")
    step = audio(argvs=(FFMPEG[:-1] + ("-f", "wav", "-"), qaac))
    lines = edits.command_line(step.argvs)
    edit, _ = edits.parse([lines[0], lines[1].replace("127", "91")], step)
    assert edit.argvs[1][2] == "91" and edit.argvs[0] == step.argvs[0]


def test_a_program_in_the_tools_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_TOOLS_DIR", str(tmp_path / "tools"))
    sox = tmp_path / "tools" / "sox" / "sox.exe"
    edit, _ = edits.parse([f'"{sox}" in.mkv {OUT}'], audio())
    assert edit.argvs[0][0] == str(sox)
    with pytest.raises(ValueError, match="tools folder"):
        edits.parse([f'"{tmp_path / "tools" / ".." / "sox.exe"}" in.mkv {OUT}'], audio())


def test_video_steps_and_a_rule_set_that_refuses_edits():
    vspipe = ("vspipe", "-c", "y4m", "video.vpy", "-")
    x265 = ("x265.exe", "--y4m", "--crf", "18", "--output", str(Path("work/video.hevc")), "-")
    for sid in ("video", "video.pass1", "video.pass2"):
        assert not edits.not_editable(Step(sid, "Video", argvs=(vspipe, x265)))
    video = Step("video", "Video (x265)", argvs=(vspipe, x265), outputs=(Path("work/video.hevc"),))
    lines = edits.command_line(video.argvs)
    edit, warnings = edits.parse([lines[0], lines[1].replace("--crf 18", "--crf 18 --aq-mode 3")], video)
    assert not warnings and edit.argvs[1][4:6] == ("--aq-mode", "3")

    class Strict:
        name = "Strict"
        command_edits = False

    strict = Strict()
    assert "Strict rule set doesn't allow" in edits.not_editable(video, strict)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="doesn't allow"):
        edits.parse(lines, video, rule_set=strict)  # type: ignore[arg-type]
    steps = [video]
    assert edits.apply(steps, {"video": edit}, strict)[1] == [video] and steps[0] is video  # type: ignore[arg-type]
