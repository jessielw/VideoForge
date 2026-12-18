from conftest import sub
from test_server import add, make_client, make_files, wait_for

from videoforge.core.models import OtherTracks, Overrides, SubFormat, SubRule, SubSort, TemplateSubs, TrackOverride
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.subtitle_order import SortItem, SortPrefs, language_matches, sort_subs
from videoforge.core.template import apply_subs

I = SortItem
TRACKS = [
    I("es", "es", ""),
    I("und", "und", ""),
    I("de", "de", "Deutsch"),
    I("en-sdh", "en-US", "English SDH", hearing_impaired=True),
    I("en", "en", "English"),
    I("en-forced", "en", "English Forced", forced=True),
    I("yue", "yue", "Chinese (Cantonese)"),
    I("ca", "ca", "Catalan"),
]


def test_by_language_puts_the_listed_languages_first_then_a_to_z():
    # en-US counts as English; one language keeps its order; Cantonese is yue's own name; no language last
    assert sort_subs(TRACKS, SubSort.LANGUAGE, SortPrefs()) == [
        "en-sdh",
        "en",
        "en-forced",
        "yue",
        "ca",
        "de",
        "es",
        "und",
    ]
    assert sort_subs(TRACKS, SubSort.LANGUAGE, SortPrefs(["de", "en"]))[:4] == ["de", "en-sdh", "en", "en-forced"]
    assert sort_subs(TRACKS, SubSort.LANGUAGE, SortPrefs([]))[:3] == ["yue", "ca", "en-sdh"]


def test_by_kind_puts_a_language_forced_full_sdh_commentary():
    commentary = I("en-comm", "en", "Commentary", forced=True, commentary=True)
    got = sort_subs([commentary, *TRACKS], SubSort.LANGUAGE, SortPrefs(kinds=True))
    assert got[:4] == ["en-forced", "en", "en-sdh", "en-comm"]


def test_by_title_follows_the_users_names():
    # Catalan before Chinese (Cantonese) by title; Cantonese before Catalan by language
    assert sort_subs(TRACKS, SubSort.TITLE, SortPrefs([])) == [
        "ca",
        "yue",
        "de",
        "en",
        "en-forced",
        "en-sdh",
        "es",  # untitled: its language name
        "und",
    ]
    # a listed language's tracks stay together, by kind and then by title
    assert sort_subs(TRACKS, SubSort.TITLE, SortPrefs(kinds=True))[:4] == ["en-forced", "en", "en-sdh", "ca"]
    assert sort_subs(TRACKS, SubSort.RULES, SortPrefs()) == [t.key for t in TRACKS]


def test_a_base_language_takes_its_regions_and_a_region_only_itself():
    assert language_matches("en-US", "en") and language_matches("eng", "en") and language_matches("EN", "en")
    assert language_matches("es-419", "es-419") and not language_matches("es-ES", "es-419")
    assert not language_matches("en", "") and not language_matches("", "en")


def test_a_template_can_sort_its_kept_subtitles():
    german, english = sub(SubFormat.SRT, "de", index=0), sub(SubFormat.SRT, "en", index=1)
    forced = sub(SubFormat.PGS, "en", "English (Forced)", index=2)  # forced by its title
    spanish = sub(SubFormat.SRT, "es", index=3)
    rules = TemplateSubs([SubRule(languages=["es"]), SubRule(languages=["de"])], others=OtherTracks.KEEP)
    tracks = [german, english, forced, spanish]
    assert apply_subs(Overrides(), rules, tracks).order == ["id:13", "id:10", "id:11", "id:12"]  # by rule
    rules.sort = SubSort.LANGUAGE
    assert apply_subs(Overrides(), rules, tracks).order == ["id:11", "id:12", "id:10", "id:13"]  # Settings' default
    prefs = SortPrefs(["de"], kinds=True)
    assert apply_subs(Overrides(), rules, tracks, prefs).order == ["id:10", "id:12", "id:11", "id:13"]
    # a rule's title and flags count; a left-out track isn't in the order
    rules.rules[1] = SubRule(languages=["de"], track=TrackOverride(title="Zzz"))
    rules.rules.append(SubRule(languages=["en"], forced=True, track=TrackOverride(exclude=True)))
    rules.sort = SubSort.TITLE
    assert apply_subs(Overrides(), rules, tracks, SortPrefs([])).order == ["id:11", "id:13", "id:10"]
    # saved templates without a sort read as by rule
    data = to_json(TemplateSubs())
    del data["sort"]
    assert from_json(TemplateSubs, data).sort is SubSort.RULES


def test_sort_subs_endpoint_orders_each_job_and_skips_the_rest(tmp_path):
    make_files(tmp_path, "S01E01", "S01E02")
    with make_client(tmp_path) as client:
        ids = add(client, tmp_path)
        for job_id in ids:
            wait_for(client, job_id, "ready")
        client.put("/api/config", json={"subs_first": ["de"]})
        r = client.post("/api/jobs/sort-subs", json={"ids": [*ids, "nope"], "by": "language"}).json()
        assert r == {"updated": ids, "skipped": ["nope"]}
        for job_id in ids:
            job = client.get(f"/api/jobs/{job_id}").json()
            # the audio keeps the plan's order; German first, then both English tracks as they were
            name = job["name"].removesuffix(".mkv")
            assert job["spec"]["overrides"]["order"] == ["id:1", "id:2", "id:11", "id:10", f"ext:{name}.en.srt"]
            assert [s["source"]["id"] for s in job["plan"]["subs"]] == [11, 10, -1]
        assert client.post("/api/jobs/sort-subs", json={"ids": ids, "by": "rules"}).status_code == 422
        client.put("/api/config", json={"subs_first": []})
        got = client.post(f"/api/jobs/{ids[0]}/track-order", json={"kind": "sub", "by": "title"}).json()
        assert got["keys"] == ["id:10", "ext:Show.S01E01.en.srt", "id:11"]  # English (its title; untitled), German
        assert client.get(f"/api/jobs/{ids[0]}").json()["spec"]["overrides"]["order"][2] == "id:11"  # not saved
        assert client.post("/api/jobs/nope/track-order", json={"by": "title"}).status_code == 404
        assert client.post(f"/api/jobs/{ids[0]}/track-order", json={"kind": "x", "by": "title"}).status_code == 422
        # audio: ja FLAC and en TrueHD; English first, then Japanese, a copy beside its source
        client.put("/api/config", json={"subs_first": ["en"]})
        client.patch(f"/api/jobs/{ids[0]}", json={"overrides": {"copies": ["id:1+1"]}})
        got = client.post(f"/api/jobs/{ids[0]}/track-order", json={"kind": "audio", "by": "language"}).json()
        assert got["keys"] == ["id:2", "id:1", "id:1+1"]


def test_a_default_track_of_another_language_than_the_first_warns_once_reordered():
    from types import SimpleNamespace as NS

    from videoforge.core.job import default_issues

    def job(order, audio, subs=()):
        t = lambda lang_default: NS(language=lang_default[0], default=lang_default[1])
        return NS(overrides=Overrides(order=order)), NS(audio=[t(a) for a in audio], subs=[t(s) for s in subs])

    # English moved on top, Default left on Japanese: warned
    issues = default_issues(*job(["id:2", "id:1"], [("en", False), ("ja", True)]))
    assert [(i.code, i.message) for i in issues] == [
        (
            "audio.default_not_first",
            "Default audio is Japanese (track 2), but English is first. Players pick the Default track: move Default "
            "if the first track should play",
        )
    ]
    assert not default_issues(*job(None, [("en", False), ("ja", True)]))  # the rule set's order: not ours to judge
    assert not default_issues(*job(["id:1"], [("ja", True), ("en", False)]))  # Default is first
    assert not default_issues(*job(["id:1"], [("en", False), ("en-US", True)]))  # one language: any order
    assert not default_issues(*job(["id:1"], [("en", False), ("ja", False)]))  # no Default at all
    # forced English first, Default on full English: fine; Default on Spanish below English: warned
    assert not default_issues(*job(["id:1"], [], [("en", False), ("en", True)]))
    assert [i.code for i in default_issues(*job(["id:1"], [], [("en", False), ("es", True)]))] == [
        "subs.default_not_first"
    ]
