"""Plugin repositories: reading an index, fetching from one safely, and updating plugins and rule sets from it."""

from collections.abc import Iterator
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
import uuid

import pytest
from test_plugin_management import plugin_zip, zip_files
from test_server import make_client

from videoforge.plugins.index import IndexProblem, System, check_url, choose, is_newer, read_index
from videoforge.plugins.manifest import MANIFEST
from videoforge.plugins.repositories import FILE, Repositories

URL = "https://example.com/p/plugins.json"


def file_entry(url="one.zip", **changes):
    return {"url": url, "sha256": "a" * 64, "size": 10} | changes


def version_entry(version, **changes):
    return {"version": version, "api": 1, "files": [file_entry()]} | changes


def entry(*versions, **changes):
    return {"app": "videoforge", "id": "example", "name": "Example", "versions": list(versions)} | changes


def read(*plugins, **changes):
    return read_index(
        json.dumps({"schema": 1, "name": "Mine", "plugins": list(plugins)} | changes).encode(), URL, "videoforge"
    )


# --- the index -----------------------------------------------------------------------------------


def test_an_index_gives_this_apps_plugins_newest_first_with_absolute_addresses():
    index = read(entry(version_entry("1.0"), app="nfoforge"), entry(version_entry("1.9"), version_entry("1.10")))
    assert index.problems == ()
    [plugin] = index.plugins
    assert [v.version for v in plugin.versions] == ["1.10", "1.9"]
    assert plugin.versions[0].files[0].url == "https://example.com/p/one.zip"


def test_what_is_not_described_properly_is_left_out_and_named():
    index = read(
        entry(version_entry("1.0"), id="../up"),
        entry(version_entry("1.0"), version_entry("2.0", api="1")),
        entry(version_entry("1.0")),
        entry(version_entry("1.0", files=[{"url": "x"}]), id="two"),
        "nonsense",
    )
    assert [p.plugin_id for p in index.plugins] == ["example"]
    said = " | ".join(index.problems)
    for part in ("../up", "2.0 does not say", "listed twice", "no sha256", "Plugin 5"):
        assert part in said


@pytest.mark.parametrize("raw", [b"<html>", b"[]", b'{"schema": 1}', b'{"schema": 2, "plugins": []}'])
def test_something_else_is_not_a_repository(raw):
    with pytest.raises(IndexProblem):
        read_index(raw, URL, "videoforge")


def test_the_newest_version_that_fits_is_chosen_and_a_newer_one_is_explained():
    system = System(app_version="0.4.0", api=2, python="3.13", platform="win_amd64")

    def chosen(*versions):
        choice = choose(read(entry(*versions)).plugins[0], system)
        return choice.version and choice.version.version, choice.newer

    # an older API still loads in VideoForge; a newer one doesn't
    assert chosen(version_entry("1.0", api=1)) == ("1.0", "")
    version, newer = chosen(version_entry("1.0"), version_entry("2.0", api=3))
    assert version == "1.0" and "2.0" in newer
    version, newer = chosen(version_entry("1.0"), version_entry("2.0", min_app="0.5"))
    assert version == "1.0" and "needs VideoForge 0.5" in newer
    linux = [file_entry(python="3.13", platform="linux_x86_64")]
    version, newer = chosen(version_entry("1.0", files=linux))
    assert version is None and "no file for this system" in newer


@pytest.mark.parametrize(("newer", "older"), [("1.10", "1.9"), ("1.0", "1.0rc1"), ("v2", "1.9.9")])
def test_versions_compare_by_their_numbers(newer, older):
    assert is_newer(newer, older) and not is_newer(older, newer)


@pytest.mark.parametrize(
    "url", ["ftp://example.com/x", "http://example.com/x", "https://me:pw@example.com/x", "file:///etc/passwd", ""]
)
def test_unsafe_addresses_are_refused(url):
    with pytest.raises(IndexProblem):
        check_url(url)


# --- a repository on this machine ----------------------------------------------------------------


class Site:
    """An HTTP server with paths to serve, that records the Authorization each request brought."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.redirects: dict[str, str] = {}
        self.token = ""
        self.seen: list[tuple[str, str | None]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                given = self.headers.get("Authorization")
                site.seen.append((self.path, given))
                if target := site.redirects.get(self.path):
                    self.send_response(302)
                    self.send_header("Location", target)
                    body = b""
                elif site.token and given != f"Bearer {site.token}":
                    self.send_response(401)
                    body = b""
                else:
                    body = site.files.get(self.path)
                    self.send_response(404 if body is None else 200)
                    body = body or b""
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.url = f"{self.base}/plugins.json"

    def publish(self, *versions: tuple[str, bytes], pid="example", changes="") -> None:
        listed = []
        for version, raw in versions:
            name = f"{pid}-{version}.zip"
            self.files[f"/{name}"] = raw
            listed.append(
                version_entry(
                    version,
                    changes=changes,
                    files=[file_entry(name, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))],
                )
            )
        document = {"schema": 1, "name": "Mine", "plugins": [entry(*listed, id=pid)]}
        self.files["/plugins.json"] = json.dumps(document).encode()


@pytest.fixture
def site() -> Iterator[Site]:
    made = Site()
    yield made
    made.server.shutdown()
    made.server.server_close()


def add(client, site, token=""):
    return client.post("/api/plugins/repositories", json={"url": site.url, "token": token})


def install(client, site, version, pid="example"):
    return client.post("/api/plugins/catalog/install", json={"repository": site.url, "id": pid, "version": version})


def offered(client, fresh=True):
    [row] = client.get(f"/api/plugins/catalog?fresh={str(fresh).lower()}").json()["plugins"]
    return row


def test_install_then_update_from_a_repository_across_restarts(tmp_path, site):
    module = f"vf_test_{uuid.uuid4().hex}"
    one, two = (plugin_zip(version=v, module=module) for v in ("1.0", "1.1"))
    site.publish(("1.0", one))
    with make_client(tmp_path) as client:
        added = add(client, site)
        assert added.status_code == 200, added.text
        assert added.json()["repositories"][0]["name"] == "Mine"
        assert offered(client)["state"] == "new"
        assert client.get("/api/plugins/updates").json() == []
        staged = install(client, site, "1.0")
        assert staged.status_code == 200, staged.text
        assert staged.json()["items"][0]["pending"] == "install" and staged.json()["restart"]
        assert offered(client)["state"] == "pending"
        assert install(client, site, "1.0").status_code == 422
    with make_client(tmp_path) as client:
        assert offered(client)["state"] == "current"
        site.publish(("1.0", one), ("1.1", two), changes="Faster")
        assert offered(client, fresh=False)["state"] == "current"  # read within the hour
        row = offered(client)
        assert (row["state"], row["installed"], row["version"], row["changes"]) == ("update", "1.0", "1.1", "Faster")
        assert [u["id"] for u in client.get("/api/plugins/updates").json()] == ["example"]
        client.put("/api/plugins/enabled", json={"id": "example", "enabled": False})
        assert install(client, site, "1.0").status_code == 422  # not the version it has now
        assert install(client, site, "1.1").json()["items"][0]["pending"] == "replace"
        assert client.get("/api/plugins/updates").json() == []  # it only waits for the restart
    with make_client(tmp_path) as client:
        [item] = client.get("/api/plugins").json()["items"]
        assert item["version"] == "1.1" and not item["enabled"]  # an update keeps the switch
        assert offered(client)["state"] == "current"


def rule_set_zip(version, module):
    manifest = (
        f'id = "mygroup"\nmodule = "{module}"\nrule_set = "MyRules"\nname = "My group"\n'
        f'version = "{version}"\napi_version = 1\n'
    )
    code = (
        "from videoforge.rule_sets.manual import ManualRuleSet\n"
        f"class MyRules(ManualRuleSet):\n    name = 'My group {version}'\n"
    )
    return zip_files({MANIFEST: manifest, f"{module}/__init__.py": code})


def test_a_rule_set_updates_the_same_way(tmp_path, site):
    # a module name of its own per version: one process can't import the same name twice, a restart does
    one, two = (rule_set_zip(v, f"vf_test_{uuid.uuid4().hex}") for v in ("1.0", "2.0"))
    site.publish(("1.0", one), pid="mygroup")
    with make_client(tmp_path) as client:
        add(client, site)
        assert install(client, site, "1.0", "mygroup").status_code == 200
    with make_client(tmp_path) as client:
        assert {"id": "mygroup", "name": "My group 1.0"} in client.get("/api/config").json()["rule_sets"]
        site.publish(("2.0", two), pid="mygroup")
        assert offered(client)["state"] == "update"
        assert install(client, site, "2.0", "mygroup").status_code == 200
    with make_client(tmp_path) as client:
        assert {"id": "mygroup", "name": "My group 2.0"} in client.get("/api/config").json()["rule_sets"]


def test_a_plugin_installed_by_hand_is_taken_over_once_and_given_up_by_a_later_zip(tmp_path, site):
    def by_hand(client, raw):
        revision = client.post("/api/plugins/preview", content=raw).json()["revision"]
        r = client.post(f"/api/plugins/import?revision={revision}&replace=true", content=raw)
        assert r.status_code == 200, r.text

    site.publish(("1.1", plugin_zip(version="1.1")))
    with make_client(tmp_path) as client:
        by_hand(client, plugin_zip())
    with make_client(tmp_path) as client:
        add(client, site)
        assert offered(client)["state"] == "replace"
        assert client.get("/api/plugins/updates").json() == []  # not this repository's to update yet
        assert install(client, site, "1.1").status_code == 200
    with make_client(tmp_path) as client:
        assert offered(client)["state"] == "current"
        by_hand(client, plugin_zip(version="1.0"))
    with make_client(tmp_path) as client:
        assert offered(client)["state"] == "replace"


def test_only_the_repository_a_plugin_came_from_updates_it(tmp_path, site):
    other = Site()
    try:
        site.publish(("1.0", plugin_zip()))
        other.publish(("9.0", plugin_zip(version="9.0")))
        with make_client(tmp_path) as client:
            add(client, site)
            install(client, site, "1.0")
        with make_client(tmp_path) as client:
            assert add(client, other).status_code == 200
            states = {r["repository"]: r["state"] for r in client.get("/api/plugins/catalog").json()["plugins"]}
            assert states == {site.url: "current", other.url: "elsewhere"}
            assert client.get("/api/plugins/updates").json() == []
            refused = install(client, other, "9.0")
            assert refused.status_code == 422 and "another repository" in refused.json()["detail"]
            # removing its repository doesn't hand it to the other one
            client.post("/api/plugins/repositories/remove", json={"url": site.url})
            assert offered(client)["state"] == "elsewhere"
            revision = client.get("/api/plugins").json()["items"][0]["revision"]
            client.post("/api/plugins/remove", json={"id": "example", "revision": revision})
        with make_client(tmp_path) as client:
            assert offered(client)["state"] == "new"
    finally:
        other.server.shutdown()
        other.server.server_close()


def test_a_changed_download_is_never_opened(tmp_path, site):
    site.publish(("1.0", plugin_zip()))
    site.files["/example-1.0.zip"] = plugin_zip()  # another module name: another file
    with make_client(tmp_path) as client:
        add(client, site)
        refused = install(client, site, "1.0")
        assert refused.status_code == 422 and "not opened" in refused.json()["detail"]
        assert client.get("/api/plugins").json()["items"] == []
        assert not list((tmp_path / "data").glob("plugin-staging/*"))


@pytest.mark.parametrize("inside", [{"pid": "other"}, {"version": "0.9"}])
def test_a_zip_that_is_not_what_the_index_says_is_refused(tmp_path, site, inside):
    site.publish(("1.0", plugin_zip(**inside)))
    with make_client(tmp_path) as client:
        add(client, site)
        assert install(client, site, "1.0").status_code == 422


def test_a_token_is_sent_to_its_own_host_only_and_never_shown(tmp_path, site):
    elsewhere = Site()
    try:
        raw = plugin_zip()
        site.token = "s3cret-token"  # noqa: S105
        site.publish(("1.0", raw))
        elsewhere.files["/file.zip"] = raw
        site.redirects["/example-1.0.zip"] = f"{elsewhere.base}/file.zip"
        with make_client(tmp_path) as client:
            refused = add(client, site)
            assert refused.status_code == 422 and "asks for a token" in refused.json()["detail"]
            assert client.get("/api/plugins/catalog").json()["repositories"] == []  # only added once it was read
            added = add(client, site, site.token)
            assert added.status_code == 200, added.text
            assert added.json()["repositories"][0]["token_set"] is True
            assert install(client, site, "1.0").status_code == 200
            for path in ("/api/plugins/catalog", "/api/plugins", "/api/config", "/api/configuration"):
                assert site.token not in client.get(path).text
        assert elsewhere.seen == [("/file.zip", None)]
        if os.name != "nt":
            assert (tmp_path / "data" / FILE).stat().st_mode & 0o077 == 0
    finally:
        elsewhere.server.shutdown()
        elsewhere.server.server_close()


def test_changing_plugins_from_a_repository_obeys_the_management_gate(tmp_path, site):
    site.publish(("1.0", plugin_zip()))
    with make_client(tmp_path) as client:
        add(client, site)
        client.app.state.settings.plugin_management = False
        site.seen.clear()
        assert add(client, site).status_code == 403
        assert install(client, site, "1.0").status_code == 403
        assert client.post("/api/plugins/repositories/remove", json={"url": site.url}).status_code == 403
        assert client.get("/api/plugins/catalog?fresh=true").status_code == 403
        assert client.get("/api/plugins/updates").json() == []
        assert site.seen == []


def test_a_repository_that_is_down_says_so_and_a_broken_file_is_not_overwritten(tmp_path, site):
    site.publish(("1.0", plugin_zip()))
    with make_client(tmp_path) as client:
        add(client, site)
        site.files.clear()
        shown = client.get("/api/plugins/catalog?fresh=true").json()
        assert shown["plugins"] == [] and "404" in shown["repositories"][0]["problem"]
        path = tmp_path / "data" / FILE
        path.write_text("{broken", encoding="utf-8")
        assert client.get("/api/plugins/catalog").status_code == 422
        site.publish(("1.0", plugin_zip()))
        assert add(client, site).status_code == 422
        assert path.read_text(encoding="utf-8") == "{broken"
    with make_client(tmp_path) as client:
        assert client.get("/api/health").status_code == 200


def test_updates_are_looked_for_once_a_day(tmp_path, site, monkeypatch):
    from videoforge.plugins import repositories as module

    now = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    site.publish(("1.0", plugin_zip()))
    repositories = Repositories(tmp_path)
    repositories.add(site.url)

    def reads(**how):
        before = len(site.seen)
        repositories.read_all(**how)
        return len(site.seen) - before

    assert reads(background=True) == 0
    now[0] += 2 * 3600
    assert reads(background=True) == 0 and reads() == 1
    now[0] += 25 * 3600
    assert reads(background=True) == 1 and reads(background=True) == 0
    assert reads(fresh=True) == 1
