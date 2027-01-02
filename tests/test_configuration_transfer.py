"""Full configuration backups restore libraries and preferences together, without touching jobs."""

import copy
import json
from pathlib import Path
import sqlite3

import pytest
from test_server import add, make_client, make_files, wait_for

from videoforge.core.config import AppConfig
from videoforge.core.plan_io import from_json
from videoforge.server.configuration import MAX_BYTES, VERSION, read_configuration
from videoforge.server.store import FIRST_PROFILE, Store


def export(client):
    response = client.get("/api/configuration/export")
    assert response.status_code == 200, response.text
    return response.json()


def seed(client, tmp_path):
    settings = {
        "tools": {"x264": "custom-x264", "qaac": "custom-qaac"},
        "roots": [str(tmp_path)],
        "rule_set": "manual",
        "parallel_audio": 4,
        "delete_work_dir": True,
        "index_waits_for_disk": False,
        "index_during_video": False,
        "sample_quality": True,
        "cvvdp_gpu": "Some GPU",
        "cvvdp_screen": "tv",
        "encoder_priority": "idle",
        "tool_priority": "below_normal",
        "notifications": [
            {"name": "Private", "url": "json://localhost/notify", "enabled": False, "events": ["job_done"]}
        ],
        "actions": [
            {
                "name": "Command",
                "kind": "command",
                "target": 'echo "{output}"',
                "enabled": False,
                "events": ["job_done"],
                "overwrite": False,
            }
        ],
        "disabled_plugins": ["missing-plugin"],
        "naming": {"manual": {"file_name": "on", "title": "off"}},
    }
    response = client.put("/api/config", json=settings)
    assert response.status_code == 200, response.text
    client.put("/api/settings", json={"output_dir": str(tmp_path / "output"), "last_dir": str(tmp_path)})
    client.put(
        "/api/presets/template/Feature",
        json={"qpf": False, "video": {"custom": "raise RuntimeError('never during import')"}},
    )
    client.put("/api/presets/template-default/manual", json={"name": "Feature"})
    response = client.put("/api/presets/subs-default", json={"rules": [{"languages": ["en"]}], "name_untitled": True})
    assert response.status_code == 200, response.text
    client.put("/api/presets/video/Processing", json={"custom": "clip = src"})
    for kind, data in (
        ("encoder", {"encoder": "x265", "crf": 19.5, "options": {"ref": "4"}}),
        ("audio", {"action": "aac_ffmpeg", "bitrate_kbps": 128}),
    ):
        response = client.post(f"/api/presets/{kind}", json={"label": "Film", "group": ["1080p", "SDR"], "data": data})
        assert response.status_code == 200, response.text


def test_export_preview_restore_and_restart_preserve_entire_configuration(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        original = export(client)
        assert {kind: len(entries) for kind, entries in original["presets"].items()} == {
            "template": 1,
            "video": 1,
            "encoder": 1,
            "audio": 1,
        }
        original["application"]["matching"]["encode_suffixes"] = ["_custom", ""]
        original["application"]["plugins"] = {"library": {"token": "secret", "nested": {"enabled": True}}}
        original["application"]["allow_commands"] = True
        client.put("/api/presets/template/Local", json={})
        before = export(client)
        preview = client.post("/api/configuration/preview", json=original)
        assert preview.status_code == 200, preview.text
        assert preview.json()["counts"] == {"template": 1, "video": 1, "encoder": 1, "audio": 1}
        assert preview.json()["profile_counts"][client.app.state.store.profile]["template"] == 2
        assert export(client) == before
        response = client.post("/api/configuration/import", json=original)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["presets"]["template_defaults"] == {"manual": "Feature"}
        assert result["presets"]["subs_default"]["rules"][0]["languages"] == ["en"]
        assert result["presets"]["subs_default"]["name_untitled"] is True
        assert result["config"]["parallel_audio"] == 4
        assert result["config"]["allow_commands"] is True
        assert any("plugin settings" in text for text in result["config"]["restart"])
        assert client.app.state.actions.allow_commands is True
        assert client.app.state.queue.app.matching.encode_suffixes == ("_custom", "")
        assert export(client) == original
    with make_client(tmp_path) as client:
        assert export(client) == original
        assert client.app.state.config.plugins == original["application"]["plugins"]
        assert client.app.state.config.matching.encode_suffixes == ("_custom", "")
        assert client.get("/api/config").json()["restart"] == []
        saved = client.get("/api/settings").json()
        assert {k: saved[k] for k in original["folders"]} == original[
            "folders"
        ]  # the output folders list isn't exported


def test_a_version_2_backup_has_no_default_subtitle_rules(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        old = export(client)
        old["version"] = 2
        del old["settings"]["custom_audio"]  # version 10 added it
        del old["settings"]["subs_first"], old["settings"]["subs_kinds"]  # version 11 added them
        del old["settings"]["appearance"]  # version 12 added it
        del old["settings"]["cvvdp_gpu"]  # version 13 added it
        del old["settings"]["cvvdp_screen"]  # version 14 added it
        del old["profile"]  # version 6
        with pytest.raises(ValueError, match="missing or unknown fields"):
            read_configuration(old)  # version 2 had no subs_default
        del old["subs_default"]
        del (
            old["settings"]["sample_quality"],
            old["settings"]["auto_index"],
            old["settings"]["auto_crop"],
            old["settings"]["index_during_video"],
            old["settings"]["naming"],
        )
        assert read_configuration(old)["subs_default"] is None
        assert client.post("/api/configuration/import", json=old).json()["presets"]["subs_default"] is None


def test_a_version_3_backup_has_no_quality_score_setting(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        old = export(client)
        assert old["version"] == VERSION and old["settings"]["sample_quality"] is True
        old["version"] = 3
        del old["settings"]["custom_audio"]  # version 10 added it
        del old["settings"]["subs_first"], old["settings"]["subs_kinds"]  # version 11 added them
        del old["settings"]["appearance"]  # version 12 added it
        del old["settings"]["cvvdp_gpu"]  # version 13 added it
        del old["settings"]["cvvdp_screen"]  # version 14 added it
        del old["profile"]  # version 6
        with pytest.raises(ValueError, match="missing or unknown fields"):
            read_configuration(old)  # version 3 had no sample_quality
        del (
            old["settings"]["sample_quality"],
            old["settings"]["auto_index"],
            old["settings"]["auto_crop"],
            old["settings"]["index_during_video"],
            old["settings"]["naming"],
        )
        assert read_configuration(old)["settings"]["sample_quality"] is False
        assert client.post("/api/configuration/import", json=old).json()["config"]["sample_quality"] is False
        assert client.app.state.queue.sample_quality is False


def test_a_version_4_backup_names_the_rule_set_profile(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        old = export(client)
        old["version"] = 4
        del old["settings"]["custom_audio"]  # version 10 added it
        del old["settings"]["subs_first"], old["settings"]["subs_kinds"]  # version 11 added them
        del old["settings"]["appearance"]  # version 12 added it
        del old["settings"]["cvvdp_gpu"]  # version 13 added it
        del old["settings"]["cvvdp_screen"]  # version 14 added it
        del (
            old["settings"]["auto_index"],
            old["settings"]["auto_crop"],
            old["settings"]["index_during_video"],
            old["settings"]["naming"],
        )  # version 7
        del old["profile"]  # version 6
        for section in ("application", "settings"):
            old[section] = {("profile" if k == "rule_set" else k): v for k, v in old[section].items()}
        read = read_configuration(old)
        assert read["application"]["rule_set"] == export(client)["application"]["rule_set"]
        assert read["settings"]["rule_set"] == export(client)["settings"]["rule_set"]
        assert "profile" not in read["settings"]
        assert client.post("/api/configuration/import", json=old).status_code == 200


def test_a_version_5_backup_has_no_profile_name(tmp_path):
    with make_client(tmp_path) as client:
        old = export(client)
        assert old["profile"] == FIRST_PROFILE
        old["version"] = 5
        del old["settings"]["custom_audio"]  # version 10 added it
        del old["settings"]["subs_first"], old["settings"]["subs_kinds"]  # version 11 added them
        del old["settings"]["appearance"]  # version 12 added it
        del old["settings"]["cvvdp_gpu"]  # version 13 added it
        del old["settings"]["cvvdp_screen"]  # version 14 added it
        del (
            old["settings"]["auto_index"],
            old["settings"]["auto_crop"],
            old["settings"]["index_during_video"],
            old["settings"]["naming"],
        )  # version 7
        with pytest.raises(ValueError, match="missing or unknown fields"):
            read_configuration(old)
        del old["profile"]
        assert read_configuration(old)["profile"] is None
        assert client.post("/api/configuration/import", json=old).status_code == 200


def test_a_version_8_backup_has_no_naming_policies(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        old = export(client)
        assert old["settings"]["naming"] == {"manual": {"file_name": "on", "title": "off"}}
        old["version"] = 8
        del old["settings"]["custom_audio"]  # version 10 added it
        del old["settings"]["subs_first"], old["settings"]["subs_kinds"]  # version 11 added them
        del old["settings"]["appearance"]  # version 12 added it
        del old["settings"]["cvvdp_gpu"]  # version 13 added it
        del old["settings"]["cvvdp_screen"]  # version 14 added it
        with pytest.raises(ValueError, match="missing or unknown fields"):
            read_configuration(old)  # version 8 had no naming
        del old["settings"]["naming"]
        assert read_configuration(old)["settings"]["naming"] == {}
        assert client.post("/api/configuration/import", json=old).json()["config"]["naming"] == {}
        assert client.app.state.queue.name_policies == {}


def test_custom_audio_encoders_travel_with_a_backup(tmp_path):
    from videoforge.core.custom_audio import register

    flac24 = {
        "id": "flac24",
        "label": "FLAC 24-bit",
        "codec": "flac",
        "suffix": ".flac",
        "commands": ["%ffmpeg% -i %source% -map 0:a:%track% -c:a flac -sample_fmt s32 %output%"],
    }
    try:
        with make_client(tmp_path) as client:
            client.put("/api/config", json={"custom_audio": [flac24]})
            backup = export(client)
            assert [e["id"] for e in backup["settings"]["custom_audio"]] == ["flac24"]
            client.put("/api/config", json={"custom_audio": []})
            restored = client.post("/api/configuration/import", json=backup).json()["config"]
            assert [e["id"] for e in restored["custom_audio"]] == ["flac24"]
            assert "custom:flac24" in {e["id"] for e in client.get("/api/config/encoders").json()}
            broken = backup | {"settings": backup["settings"] | {"custom_audio": [flac24 | {"suffix": "x"}]}}
            with pytest.raises(ValueError, match="file extension"):
                read_configuration(broken)
            old = backup | {"version": 9}
            newer = ("custom_audio", "subs_first", "subs_kinds", "appearance", "cvvdp_gpu", "cvvdp_screen")
            old["settings"] = {k: v for k, v in backup["settings"].items() if k not in newer}
            assert read_configuration(old)["settings"]["custom_audio"] == []
    finally:
        register([])


def test_subtitles_first_is_a_setting_that_travels_with_a_backup(tmp_path):
    with make_client(tmp_path) as client:
        assert client.get("/api/config").json()["subs_first"] == ["en"]  # until the user sets theirs
        got = client.put("/api/config", json={"subs_first": [" ja ", "en", "EN", ""]}).json()
        assert got["subs_first"] == ["ja", "en"]  # trimmed, a repeat and a blank dropped
        assert client.put("/api/config", json={"subs_first": "en"}).status_code == 422
        assert client.get("/api/config").json()["subs_kinds"] is False
        assert client.put("/api/config", json={"subs_kinds": True}).json()["subs_kinds"] is True
        assert client.app.state.queue.sub_sort.kinds and client.app.state.queue.sub_sort.first == ["ja", "en"]
        backup = export(client)
        assert backup["settings"]["subs_first"] == ["ja", "en"]
        client.put("/api/config", json={"subs_first": []})
        assert client.get("/api/config").json()["subs_first"] == []  # none: a plain A-Z sort
        assert client.post("/api/configuration/import", json=backup).json()["config"]["subs_first"] == ["ja", "en"]
        old = backup | {"version": 10}
        newer = ("subs_first", "subs_kinds", "appearance", "cvvdp_gpu", "cvvdp_screen")
        old["settings"] = {k: v for k, v in backup["settings"].items() if k not in newer}
        assert read_configuration(old)["settings"]["subs_first"] == ["en"]
        with pytest.raises(ValueError, match="subs_first"):
            read_configuration(backup | {"settings": backup["settings"] | {"subs_first": ["en", "en"]}})


def test_appearance_travels_with_a_backup(tmp_path):
    with make_client(tmp_path) as client:
        assert export(client)["settings"]["appearance"] is None  # until the user chooses one
        look = client.put("/api/config", json={"appearance": {"palette": "ocean", "oled": True}}).json()["appearance"]
        assert look["palette"] == "ocean" and look["oled"] is True and look["mode"] == "system"
        for bad in ("ocean", {"palette": 1}, {"pallete": "ocean"}):
            assert client.put("/api/config", json={"appearance": bad}).status_code == 422
        assert client.put("/api/config", json={"auto_crop": False}).json()["appearance"] == look
        backup = export(client)
        client.post("/api/configuration/reset", json={"settings": True})
        assert client.get("/api/config").json()["appearance"] is None
        assert client.post("/api/configuration/import", json=backup).json()["config"]["appearance"] == look
        old = backup | {"version": 11}
        old["settings"] = {
            k: v for k, v in backup["settings"].items() if k not in ("appearance", "cvvdp_gpu", "cvvdp_screen")
        }
        assert read_configuration(old)["settings"]["appearance"] is None


def test_restore_empty_libraries_preserves_jobs_and_queue_bookkeeping(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        empty = export(client)
        seed(client, tmp_path)
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn", "blocked")
        before = client.get(f"/api/jobs/{job}").json()["spec"]
        client.app.state.store.set_setting("queue-order-test", [job])
        response = client.post("/api/configuration/import", json=empty)
        assert response.status_code == 200, response.text
        for kind in empty["presets"]:
            assert response.json()["presets"][kind] == []
        assert response.json()["presets"]["template_defaults"] == {}
        assert client.get(f"/api/jobs/{job}").json()["spec"] == before
        assert client.app.state.store.get_setting("queue-order-test") == [job]
        assert client.app.state.store.load_jobs()[0].spec.id == job


@pytest.mark.parametrize(
    "location,value",
    [
        (("version",), True),
        (("version",), VERSION + 1),
        (("settings", "index_during_video"), "true"),
        (("profile",), ""),
        (("profile",), "x" * 81),
        (("subs_default",), {"rules": [], "others": "everything"}),
        (("settings", "parallel_audio"), True),
        (("settings", "parallel_audio"), 99),
        (("settings", "actions"), [{"name": "bad"}]),
        (("settings", "notifications"), [{"name": "bad", "url": "invalid"}]),
        (("settings", "index_waits_for_disk"), "false"),
        (("settings", "sample_quality"), "true"),
        (("settings", "cvvdp_gpu"), 1),
        (("settings", "cvvdp_screen"), "cinema"),
        (("settings", "disabled_plugins"), "plugin"),
        (("application", "matching", "encode_suffixes"), [4]),
        (("application", "plugins"), {"bad": []}),
        (("application", "parallel_audio"), 9),
        (("template_defaults",), {"manual": "Missing"}),
        (("folders", "output_dir"), 4),
        (("presets", "template"), [{"name": "bad", "data": {"qpf": "false"}}]),
        (("presets", "encoder"), [{"name": "id", "label": "Bad", "group": ["a/b"], "data": {}}]),
        (
            ("presets", "audio"),
            [{"name": "id", "label": "Bad", "group": [], "data": {"action": "copy", "bitrate_kbps": 128}}],
        ),
    ],
)
def test_invalid_backup_is_rejected_without_partial_changes(tmp_path, location, value):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        before = export(client)
        bad = copy.deepcopy(before)
        target = bad
        for key in location[:-1]:
            target = target[key]
        target[location[-1]] = value
        for action in ("preview", "import"):
            response = client.post(f"/api/configuration/{action}", json=bad)
            assert response.status_code == 422, response.text
        assert export(client) == before


def test_missing_rule_sets_and_folders_are_previewed_and_can_be_restored(tmp_path):
    with make_client(tmp_path) as client:
        doc = export(client)
        doc["settings"]["rule_set"] = "not-installed"
        doc["settings"]["roots"] = [str(tmp_path / "not-mounted")]
        result = client.post("/api/configuration/preview", json=doc)
        assert result.status_code == 200, result.text
        assert any("not-installed" in warning for warning in result.json()["warnings"])
        assert any("not-mounted" in warning for warning in result.json()["warnings"])
        assert client.post("/api/configuration/import", json=doc).status_code == 200
        assert client.get("/api/config").json()["rule_set"] == "manual"
        assert export(client)["settings"]["rule_set"] == "not-installed"


def test_legacy_grouped_presets_and_deleted_defaults_export_cleanly(tmp_path):
    with make_client(tmp_path) as client:
        client.put("/api/presets/encoder/Legacy", json={"crf": 22})
        client.put("/api/presets/audio/Legacy", json={"action": "copy"})
        client.app.state.store.set_setting("template_defaults", {"manual": "Deleted template"})
        doc = export(client)
        assert doc["template_defaults"] == {}
        assert doc["presets"]["encoder"][0]["label"] == "Legacy"
        assert doc["presets"]["audio"][0]["group"] == []
        assert client.post("/api/configuration/import", json=doc).status_code == 200
        assert export(client) == doc


def test_unknown_fields_duplicates_and_unsupported_files_are_rejected(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        original = export(client)
        for modify in (
            lambda doc: doc.update(jobs=[]),
            lambda doc: doc["settings"].update(unknown=True),
            lambda doc: doc["presets"]["encoder"].append(copy.deepcopy(doc["presets"]["encoder"][0])),
            lambda doc: doc["presets"]["audio"].append(doc["presets"]["audio"][0] | {"name": "other-id"}),
        ):
            bad = copy.deepcopy(original)
            modify(bad)
            with pytest.raises(ValueError):
                read_configuration(bad)
        for raw in (b"{broken", b"\xff", b"[" * 2000):
            assert client.post("/api/configuration/import", content=raw).status_code == 422
        assert client.post("/api/configuration/import", content=b" " * (MAX_BYTES + 1)).status_code == 413
        assert export(client) == original


def test_storage_rolls_back_libraries_and_settings_on_failure():
    store = Store(":memory:")
    try:
        store.save_preset("encoder", "original", {"crf": 18})
        store.set_setting("rule_set", "manual")
        store._db.execute(
            "CREATE TRIGGER reject_restore BEFORE INSERT ON settings WHEN NEW.key = 'fail' "
            "BEGIN SELECT RAISE(ABORT, 'forced failure'); END"
        )
        with pytest.raises(sqlite3.IntegrityError):
            store.restore_configuration({"rule_set": "other", "fail": True}, {"encoder": {"new": {"crf": 22}}})
        assert store.presets("encoder") == {"original": {"crf": 18}}
        assert store.get_setting("rule_set") == "manual"
    finally:
        store.close()


def test_configuration_codec_restores_matching_rules_as_tuples(tmp_path):
    with make_client(tmp_path) as client:
        doc = export(client)
    app = from_json(AppConfig, doc["application"])
    assert isinstance(app.matching.encode_extensions, tuple)


def test_reset_backs_up_then_restores_defaults_and_keeps_jobs_and_bookkeeping(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        defaults = export(client)
        seed(client, tmp_path)
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn", "blocked")
        seeded = export(client)
        client.app.state.store.set_setting("queue-order-test", [job])
        response = client.post("/api/configuration/reset", json={"settings": True, "presets": True})
        assert response.status_code == 200, response.text
        result = response.json()
        backup = json.loads(Path(result["backup"]).read_text(encoding="utf-8"))
        assert backup == seeded
        assert result["removed"] == []
        assert result["config"]["parallel_audio"] == defaults["application"]["parallel_audio"]
        assert result["config"]["notifications"] == [] and result["config"]["actions"] == []
        assert all(t["custom"] is None for t in result["config"]["tools"])
        assert result["presets"]["template_defaults"] == {} and result["presets"]["subs_default"] is None
        assert export(client) == defaults
        assert client.app.state.queue.sample_quality is False
        assert client.app.state.store.get_setting("queue-order-test") == [job]
        assert client.get("/api/jobs").json()[0]["id"] == job
        assert client.post("/api/configuration/import", json=backup).status_code == 200
        assert export(client) == seeded


def test_reset_one_scope_leaves_the_others(tmp_path):
    make_files(tmp_path)
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        job = add(client, tmp_path)[0]
        wait_for(client, job, "ready", "warn", "blocked")
        response = client.post("/api/configuration/reset", json={"presets": True})
        assert response.status_code == 200, response.text
        assert all(response.json()["presets"][kind] == [] for kind in ("template", "video", "encoder", "audio"))
        assert response.json()["config"]["parallel_audio"] == 4
        response = client.post("/api/configuration/reset", json={"jobs": True})
        assert response.status_code == 200, response.text
        assert response.json()["removed"] == [job]
        assert client.get("/api/jobs").json() == []
        assert client.app.state.store.load_jobs() == []
        assert client.get("/api/config").json()["parallel_audio"] == 4


@pytest.mark.parametrize("body", [{}, {"settings": False}, {"settings": "yes"}])
def test_reset_needs_a_scope(tmp_path, body):
    with make_client(tmp_path) as client:
        assert client.post("/api/configuration/reset", json=body).status_code == 422
        assert not (tmp_path / "data" / "backups").exists()


def test_reset_is_refused_while_the_queue_runs(tmp_path):
    with make_client(tmp_path) as client:
        seed(client, tmp_path)
        before = export(client)
        client.app.state.queue._active = True
        try:
            assert client.post("/api/configuration/reset", json={"settings": True}).status_code == 409
        finally:
            client.app.state.queue._active = False
        assert export(client) == before
