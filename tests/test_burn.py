"""A subtitle track burned into the video (core/video/burn.py): the plan, the script, the extract, a template's rule."""

from __future__ import annotations

from pathlib import Path
import subprocess

from conftest import source, sub
import pytest

from videoforge.core.config import AppConfig, Tools, mkv_ui
from videoforge.core.execute.process import ToolError
from videoforge.core.job import JobSpec
from videoforge.core.jobs import ProbedInputs, plan_job
from videoforge.core.models import (
    Issue,
    JobInputs,
    Overrides,
    Plan,
    Severity,
    SubFormat as F,
    SubRule,
    TemplateSubs,
    TrackOverride,
    VideoInfo,
)
from videoforge.core.pipeline.build import index_steps, indexed
from videoforge.core.template import apply_subs
from videoforge.core.video import burn
from videoforge.core.video.script import build_script, script_parts
from videoforge.core.video.settings import Crop, VideoSettings
from videoforge.rule_sets.manual import ManualRuleSet

BURN = TrackOverride(burn=True)
UI = mkv_ui("mkvextract")  # "en" on Windows, "en_US" elsewhere


def probed(*subs, encode: Path | None = None, external=()) -> ProbedInputs:
    src = source(subs=subs)
    return ProbedInputs(JobInputs(src.path or Path(), encode=encode), src, None, list(external))


def subs_issues(plan: Plan) -> list[Issue]:
    return [i for i in plan.issues if i.code.startswith("subs.")]  # a plan with no encode also says so


def test_the_burned_track_leaves_the_mux():
    en, fr = sub(F.SRT, "en", index=0), sub(F.PGS, "fr", index=1)
    plan = plan_job(ManualRuleSet(), probed(en, fr), overrides=Overrides(tracks={"id:10": BURN}))
    assert plan.burn is en and [s.source.id for s in plan.subs] == [11]
    assert not subs_issues(plan)

    # An added file can be burned; a second marked one warns (the first, in source order, is burned).
    added = sub(F.ASS, "en", external="Movie.en.ass")
    ov = Overrides(tracks={"id:11": BURN, "ext:Movie.en.ass": BURN})
    plan = plan_job(ManualRuleSet(), probed(en, fr, external=[added]), overrides=ov)
    assert plan.burn is fr and [s.source.id for s in plan.subs] == [10, -1]
    assert [i.code for i in subs_issues(plan)] == ["subs.burn_many"]

    # Only an encode burns: a reused one muxes the track as it is.
    plan = plan_job(
        ManualRuleSet(), probed(en, fr, encode=Path("enc.mkv")), overrides=Overrides(tracks={"id:10": BURN})
    )
    assert plan.burn is None and len(plan.subs) == 2


def test_a_format_subtext_cant_draw_blocks():
    plan = plan_job(ManualRuleSet(), probed(sub(F.TX3G, "en")), overrides=Overrides(tracks={"id:10": BURN}))
    assert [(i.severity, i.code) for i in subs_issues(plan)] == [(Severity.BLOCK, "subs.burn_format")]


def test_a_subtitle_with_nothing_in_it_warns_and_stops_the_run_after_its_extract(tmp_path):
    """A short sample's PGS tracks can be empty: the plan warns when the source counts none (a count can be stale,
    so it doesn't block), and the run stops at the extract with what to do, not SubText's "failed to determine
    the dimensions"."""
    empty, unknown = sub(F.PGS, "en", index=0, elements=0), sub(F.PGS, "en", index=1)
    plan = plan_job(ManualRuleSet(), probed(empty, unknown), overrides=Overrides(tracks={"id:10": BURN}))
    assert [(i.severity, i.code) for i in subs_issues(plan)] == [(Severity.WARN, "subs.burn_empty")]
    plan = plan_job(ManualRuleSet(), probed(empty, unknown), overrides=Overrides(tracks={"id:11": BURN}))
    assert not subs_issues(plan)  # not counted: no warning

    job = JobSpec(inputs=JobInputs(tmp_path / "Movie.mkv"), rule_set="manual")
    names = ("mkvmerge", "deezy", "dee", "truehdd", "qaac", "ffmpeg", "mkvextract", "vspipe")
    extract = next(
        s
        for s in index_steps(job, AppConfig(tools=Tools(**{n: n for n in names})), None, empty)
        if s.id == "burn.extract"
    )
    out = burn.file(empty, job.work_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"")
    with pytest.raises(ToolError, match="Subtitle #10 has no subtitles in it.*untick Burn in"):
        extract.finalize()
    out.write_bytes(b"PG")
    extract.finalize()  # one with something in it goes on


def test_text_and_a_placed_pgs_are_drawn_after_the_crop_and_a_vobsub_before_it():
    s, work = VideoSettings(crop=Crop(0, 140, 0, 140)), Path("w")
    crop = "clip = core.std.Crop(clip, left=0, right=0, top=140, bottom=140)"
    body = script_parts(s, Path("a.mkv"), work, burn=sub(F.SRT, index=2))[1]
    assert body == [crop, f"clip = core.sub.TextFile(clip, file={str(work / 'burn.12.srt')!r})"]
    body = script_parts(s, Path("a.mkv"), work, burn=sub(F.PGS, index=2))[1]
    assert body == [crop, f"clip = core.sub.ImageFile(clip, file={str(work / 'burn.12.place-0-140-0-140.sup')!r})"]
    body = script_parts(s, Path("a.mkv"), work, burn=sub(F.VOBSUB, index=2))[1]
    assert body == [f"clip = core.sub.ImageFile(clip, file={str(work / 'burn.12.idx')!r})", crop]
    # no crop: the track as it is
    body = script_parts(VideoSettings(), Path("a.mkv"), work, burn=sub(F.PGS, index=2))[1]
    assert body == [f"clip = core.sub.ImageFile(clip, file={str(work / 'burn.12.sup')!r})"]

    # An added VobSub is read by its .idx; a custom body gets it last; auto crop's source stage never.
    vobsub = sub(F.VOBSUB, external="D:/subs/Movie.sub")
    custom = VideoSettings(custom="clip = src[1:]")
    assert script_parts(custom, Path("a.mkv"), work, burn=vobsub)[1] == [
        "clip = src[1:]",
        f"clip = core.sub.ImageFile(clip, file={str(Path('D:/subs/Movie.idx'))!r})",
    ]
    assert "core.sub" not in build_script(s, Path("a.mkv"), work, stage="source", burn=vobsub)


def test_a_source_track_is_extracted_with_the_index(tmp_path):
    src = tmp_path / "Movie.mkv"
    job = JobSpec(inputs=JobInputs(src), rule_set="manual")
    names = ("mkvmerge", "deezy", "dee", "truehdd", "qaac", "ffmpeg", "mkvextract", "vspipe")
    app = AppConfig(tools=Tools(**{n: n for n in names}))
    track = sub(F.ASS, index=3)
    steps = index_steps(job, app, None, track)
    assert [s.id for s in steps] == ["script", "burn.extract", "index"]
    out = job.work_dir / "burn.13.ass"
    assert steps[1].argvs == (("mkvextract", *UI, "tracks", str(src), f"13:{out}"),)
    assert repr(str(out)) in (steps[0].key or "")  # the script draws the extracted file

    # The preview waits for it like the index; an added file is read where it is.
    (job.work_dir / "Movie.mkv.ffindex").parent.mkdir(parents=True, exist_ok=True)
    (job.work_dir / "Movie.mkv.ffindex").write_bytes(b"index")
    assert indexed(job, None, None) and not indexed(job, None, track)
    out.write_text("[Script Info]", encoding="utf-8")
    assert indexed(job, None, track)
    added = sub(F.SRT, external=str(tmp_path / "Movie.en.srt"))
    assert [s.id for s in index_steps(job, app, None, added)] == ["script", "index"]
    assert burn.file(added, job.work_dir) == tmp_path / "Movie.en.srt"


def test_a_track_of_an_m2ts_is_copied_into_an_mks_for_mkvextract(tmp_path):
    """mkvextract reads Matroska only: from another container, mkvmerge copies the track out first."""
    src = tmp_path / "00005.m2ts"
    job = JobSpec(inputs=JobInputs(src), rule_set="manual")
    names = ("mkvmerge", "deezy", "dee", "truehdd", "qaac", "ffmpeg", "mkvextract", "vspipe")
    app = AppConfig(tools=Tools(**{n: n for n in names}))
    steps = index_steps(job, app, None, sub(F.PGS, index=4))
    assert [s.id for s in steps] == ["script", "burn.remux", "burn.extract", "index"]
    mks, out = job.work_dir / "burn.14.mks", job.work_dir / "burn.14.sup"
    assert steps[1].argvs == (
        ("mkvmerge", *UI, "--output", str(mks), "--no-video", "--subtitle-tracks", "14",
         "--no-audio", "--no-chapters", "--no-attachments", "--no-global-tags", "--no-track-tags", str(src)),
    )  # fmt: skip
    assert steps[2].argvs == (("mkvextract", *UI, "tracks", str(mks), f"0:{out}"),)
    assert steps[2].inputs == (mks,)


def test_a_templates_burn_rule_takes_the_first_track_it_matches():
    """The first match is burned (and not muxed); later ones go on to the next rule."""
    forced, full = sub(F.PGS, "en", index=0, forced=True), sub(F.PGS, "en", index=1)
    rules = TemplateSubs([SubRule(languages=["en"], track=BURN), SubRule(languages=["en"])])
    out = apply_subs(Overrides(), rules, [forced, full])
    assert out.tracks == {"id:10": BURN}
    assert out.order == ["id:11"]


def test_source_burns_shift_but_standalone_files_do_not(tmp_path):
    from test_pipeline import APP

    job = JobSpec(inputs=JobInputs(tmp_path / "source.mkv"), rule_set="manual")
    video = VideoInfo(640, 360, start_ms=500)
    for fmt in (F.SRT, F.ASS, F.PGS, F.VOBSUB):
        steps = index_steps(job, APP, video, sub(fmt))
        remux = next(s for s in steps if s.id == "burn.remux")
        assert remux.argvs[0][-3:] == ("--sync", "10:-500", str(job.inputs.source))
    added = sub(F.SRT, external=str(tmp_path / "extracted.srt"))
    assert burn.shift_ms(added, job.inputs.source, video) == 0
    added.extracted_from = 2
    assert burn.file(added, job.work_dir).parent == job.work_dir
    steps = index_steps(job, APP, video, added)
    assert next(s for s in steps if s.id == "burn.remux").argvs[0][-3:] == (
        "--sync",
        "0:-500",
        str(added.external_path),
    )


def test_real_burn_cue_uses_video_origin(tmp_path):
    from videoforge.core.config import load_app_config
    from videoforge.core.probe import probe
    from videoforge.core.video.vs import configure

    app = load_app_config()
    if not Path(app.tools.mkvmerge).is_file():
        pytest.skip("needs MKVToolNix")
    configure(app.tools.vs_plugins)
    import numpy as np
    import vapoursynth as vs

    cue = tmp_path / "cue.srt"
    cue.write_text("1\n00:00:01,200 --> 00:00:02,000\nTiming cue\n", encoding="utf-8")
    src = tmp_path / "source.mkv"
    subprocess.run([app.tools.mkvmerge, "-o", str(src), str(cue)], check=True, capture_output=True)
    track = probe(src, app.tools.mkvmerge).subs[0]
    job = JobSpec(inputs=JobInputs(src), rule_set="manual")
    job.work_dir.mkdir()
    steps = index_steps(job, app, VideoInfo(640, 360, start_ms=500), track)
    for step in steps:
        if step.id.startswith("burn."):
            for argv in step.argvs:
                subprocess.run(argv, check=True, capture_output=True)
    assert "00:00:00,700 --> 00:00:01,500" in burn.file(track, job.work_dir).read_text(encoding="utf-8")
    plain = vs.core.std.BlankClip(width=640, height=360, length=75, fpsnum=25, format=vs.YUV420P8)
    namespace = {"core": vs.core, "clip": plain}
    exec("\n".join(burn.lines(track, job.work_dir)), namespace)  # noqa: S102 - generated script
    rendered = namespace["clip"]
    for frame, visible in ((17, False), (18, True), (37, True), (38, False)):
        with plain.get_frame(frame) as a, rendered.get_frame(frame) as b:
            assert bool(np.any(np.asarray(a[0]) != np.asarray(b[0]))) is visible


def pgs_job(tmp_path: Path, crop: Crop) -> tuple[JobSpec, object, Path]:
    """A job burning source PGS track 13 (its extract already in the work folder: a caption in the bottom bar)."""
    from test_pgs import box, display_set

    from videoforge.core import pgs

    job = JobSpec(inputs=JobInputs(tmp_path / "Movie.mkv"), rule_set="manual")
    job.video.crop = crop
    job.work_dir.mkdir(parents=True)
    track = sub(F.PGS, index=3)
    sets = [
        pgs.DisplaySet(9000, display_set([(0, 100, 1000, False, box(40, 10))])),
        pgs.DisplaySet(18000, display_set(number=1)),
    ]
    extract = burn.file(track, job.work_dir)
    extract.write_bytes(pgs.write_sup(sets))
    return job, track, extract


def test_a_pgs_track_is_placed_on_the_cropped_picture_after_its_extract(tmp_path):
    from videoforge.core import pgs

    job, track, extract = pgs_job(tmp_path, Crop(0, 140, 0, 140))
    names = ("mkvmerge", "deezy", "dee", "truehdd", "qaac", "ffmpeg", "mkvextract", "vspipe")
    app = AppConfig(tools=Tools(**{n: n for n in names}))
    steps = index_steps(job, app, VideoInfo(1920, 1080), track)
    assert [s.id for s in steps] == ["script", "burn.extract", "burn.place", "index"]
    out = job.work_dir / "burn.13.place-0-140-0-140.sup"
    place = steps[2]
    assert place.outputs == (out,) and repr(str(out)) in (steps[0].key or "")
    assert out.is_file()  # writing the script placed it already: the extract was there
    lines: list[str] = []
    place.call(lines.append)
    assert lines == ["Subtitle #13 placed on the cropped 1920x800 picture: 1 of 1 captions moved"]
    [cap] = pgs.captions(pgs.read_sup(out.read_bytes()))
    assert (cap.video_width, cap.video_height, cap.box) == (1920, 800, (100, 774, 40, 10))

    # no crop, a custom body, or a VobSub: nothing to place
    job.video.crop = Crop()
    assert "burn.place" not in [s.id for s in index_steps(job, app, VideoInfo(1920, 1080), track)]
    job.video.crop = Crop(0, 140, 0, 140)
    job.video.custom = "clip = src"
    assert "burn.place" not in [s.id for s in index_steps(job, app, VideoInfo(1920, 1080), track)]

    # a track that isn't PGS stops the run with its name
    job.video.custom = None
    extract.write_bytes(b"this is not a PGS stream at all")
    place = next(s for s in index_steps(job, app, VideoInfo(1920, 1080), track) if s.id == "burn.place")
    with pytest.raises(ToolError, match="Subtitle #13 can.t be placed"):
        place.call(lines.append)


def test_real_placed_pgs_is_drawn_inside_the_cropped_picture(tmp_path):
    from videoforge.core.config import load_app_config
    from videoforge.core.video.vs import configure

    app = load_app_config()
    configure(app.tools.vs_plugins)
    import numpy as np
    import vapoursynth as vs

    if not hasattr(vs.core, "sub"):
        pytest.skip("needs SubText")
    job, track, _extract = pgs_job(tmp_path, Crop(0, 140, 0, 140))
    burn.place(track, job.work_dir, job.video.crop, VideoInfo(1920, 1080))
    plain = vs.core.std.BlankClip(width=1920, height=800, length=50, fpsnum=25, format=vs.YUV420P8)
    namespace = {"core": vs.core, "clip": plain}
    exec("\n".join(burn.lines(track, job.work_dir, job.video.crop)), namespace)  # noqa: S102 - generated script
    with namespace["clip"].get_frame(3) as f:  # 120 ms: the caption shows from 100 to 200
        luma = np.asarray(f[0])
    rows = np.flatnonzero(luma.max(axis=1) > 128)
    assert rows.size and 770 <= rows.min() and rows.max() < 790  # the 10-line caption at 774, not cut off


@pytest.mark.parametrize("two_pass", [False, True])
@pytest.mark.parametrize("fmt", [F.SRT, F.VOBSUB])
def test_editing_burn_inputs_invalidates_video_and_preview(tmp_path, two_pass, fmt):
    from test_pipeline import APP, make_plan, video_job

    from videoforge.core.pipeline.build import build_steps
    from videoforge.core.video.settings import RateControl

    plan = make_plan(tmp_path)
    job = video_job(plan, tmp_path)
    if two_pass:
        job.encoder.rate_control = RateControl.TWO_PASS
    added = tmp_path / ("sub.idx" if fmt is F.VOBSUB else "sub.srt")
    added.write_bytes(b"original")
    payload = added.with_suffix(".sub") if fmt is F.VOBSUB else added
    payload.write_bytes(b"subtitle payload")
    plan.burn = sub(fmt, external=str(added))

    def video_steps():
        return [
            s
            for s in build_steps(job, plan, ManualRuleSet(), APP, tmp_path / "out.mkv").steps
            if s.id == "video" or s.id.startswith("video.")
        ]

    old = [s.fingerprint() for s in video_steps()]
    script = build_script(job.video, job.inputs.source, job.work_dir, burn=plan.burn)
    payload.write_bytes(b"changed subtitle payload")
    assert all(a != b.fingerprint() for a, b in zip(old, video_steps(), strict=True))
    assert script != build_script(job.video, job.inputs.source, job.work_dir, burn=plan.burn)
    assert burn.present(plan.burn, job.work_dir)
    payload.unlink()
    assert not burn.present(plan.burn, job.work_dir)


def test_vobsub_extract_records_both_files(tmp_path):
    from test_pipeline import APP

    job = JobSpec(inputs=JobInputs(tmp_path / "source.mkv"), rule_set="manual")
    track = sub(F.VOBSUB)
    extract = next(s for s in index_steps(job, APP, None, track) if s.id == "burn.extract")
    assert extract.outputs == (job.work_dir / "burn.10.idx", job.work_dir / "burn.10.sub")


def test_a_crop_edit_keeps_the_newest_placed_files_and_reads_the_track_once(tmp_path, monkeypatch):
    from videoforge.core import pgs

    job, track, _extract = pgs_job(tmp_path, Crop(0, 140, 0, 140))
    reads = []
    real = pgs.read_sup
    monkeypatch.setattr(pgs, "read_sup", lambda data: reads.append(1) or real(data))
    burn._read.clear()
    for top in range(2, 2 + 2 * (burn.KEEP_PLACED + 2), 2):  # a crop dragged through six values
        assert burn.place(track, job.work_dir, Crop(0, top, 0, top), VideoInfo(1920, 1080)) is not None
    kept = sorted(p.name for p in job.work_dir.glob("burn.13.place-*.sup"))
    assert len(kept) == burn.KEEP_PLACED and "burn.13.place-0-12-0-12.sup" in kept
    assert len(reads) == 1


def test_pruning_keeps_a_placed_file_that_work_under_way_reads(tmp_path, monkeypatch):
    job, track, _extract = pgs_job(tmp_path, Crop(0, 140, 0, 140))
    encoding = burn.placed(track, job.work_dir, Crop(0, 2, 0, 2))
    monkeypatch.setattr(burn, "in_use", lambda: {encoding})  # a 2-pass encode of that crop, between its passes
    for top in range(2, 2 + 2 * (burn.KEEP_PLACED + 2), 2):
        burn.place(track, job.work_dir, Crop(0, top, 0, top), VideoInfo(1920, 1080))
    kept = list(job.work_dir.glob("burn.13.place-*.sup"))
    assert encoding in kept and len(kept) == burn.KEEP_PLACED + 1

    # a hook that fails deletes nothing
    def broken():
        raise RuntimeError("queue gone")

    monkeypatch.setattr(burn, "in_use", broken)
    burn.place(track, job.work_dir, Crop(0, 40, 0, 40), VideoInfo(1920, 1080))
    assert len(list(job.work_dir.glob("burn.13.place-*.sup"))) == burn.KEEP_PLACED + 2
