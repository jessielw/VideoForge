"""The server CLI: its settings from flags and VIDEOFORGE_* variables, and a clean exit after Uvicorn shuts down."""

from contextlib import asynccontextmanager
import io
import signal
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import uvicorn

from videoforge import autostart, cli


@pytest.fixture(autouse=True)
def run_key(monkeypatch):
    """What starts at login, without touching this computer's."""
    lines: list[str | None] = [None]
    monkeypatch.setattr(autostart, "current", lambda: lines[-1])
    monkeypatch.setattr(autostart, "_set", lines.append)
    return lines


@pytest.mark.parametrize("interrupt", [True, False], ids=["ctrl-c", "api-shutdown"])
def test_serve_runs_lifespan_cleanup_before_exiting(tmp_path, monkeypatch, interrupt):
    lifecycle = []
    replayed = []

    @asynccontextmanager
    async def lifespan(app):
        lifecycle.append("started")
        try:
            yield
        finally:
            lifecycle.append("stopped")

    app = FastAPI(lifespan=lifespan)

    async def stop(server):
        if interrupt:
            server.handle_exit(signal.SIGINT, None)
        else:
            app.state.shutdown()

    def replay(sig):
        # Exercise Uvicorn's signal replay without sending a signal to pytest.
        replayed.append(sig)
        assert lifecycle == ["started", "stopped"]
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_already_running", lambda *args, **kwargs: False)
    monkeypatch.setattr("videoforge.applog.setup", lambda *args: None)
    monkeypatch.setattr("videoforge.server.app.create_app", lambda settings: app)
    monkeypatch.setattr(uvicorn.Server, "main_loop", stop)
    monkeypatch.setattr(signal, "raise_signal", replay)

    try:
        result = cli.main(["serve", "--port", "0", "--data-dir", str(tmp_path)])
    except KeyboardInterrupt:
        pytest.fail("Ctrl+C escaped the server CLI after shutdown")

    assert result == 0
    assert lifecycle == ["started", "stopped"]
    assert replayed == ([signal.SIGINT] if interrupt else [])


def _serve_settings(monkeypatch, argv):
    """The ServerSettings `videoforge serve` builds, without starting the server."""
    seen = []

    def app(settings):
        seen.append(settings)
        return FastAPI()

    monkeypatch.setattr(cli, "_already_running", lambda *args, **kwargs: False)
    monkeypatch.setattr("videoforge.applog.setup", lambda *args: None)
    monkeypatch.setattr("videoforge.server.app.create_app", app)
    monkeypatch.setattr(uvicorn.Server, "run", lambda self: None)
    assert cli.main(["serve", *argv]) == 0
    return seen[0]


@pytest.mark.parametrize("flags", [[], ["--no-browser"]], ids=["plain", "older-command"])
def test_serve_prints_its_address_and_opens_no_browser(tmp_path, monkeypatch, capsys, flags):
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    monkeypatch.setattr("threading.Timer", lambda *args: opened.append(args) or SimpleNamespace(start=lambda: None))

    _serve_settings(monkeypatch, ["--port", "9001", "--data-dir", str(tmp_path), *flags])

    assert "http://127.0.0.1:9001" in capsys.readouterr().out
    assert not opened


@pytest.mark.parametrize("flags", [[], ["--tray"]], ids=["plain", "tray"])
def test_a_second_serve_prints_the_running_address_and_opens_no_browser(tmp_path, monkeypatch, capsys, flags):
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: io.BytesIO(b'{"ok": true}'))

    assert cli.main(["serve", "--port", "9001", "--data-dir", str(tmp_path), *flags]) == 0

    assert "already running on http://127.0.0.1:9001" in capsys.readouterr().out
    assert not opened


def test_serve_takes_its_settings_from_videoforge_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_HOST", "0.0.0.0")  # noqa: S104 (a setting, not a bind)
    monkeypatch.setenv("VIDEOFORGE_PORT", "9000")
    monkeypatch.setenv("VIDEOFORGE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VIDEOFORGE_ALLOW_HOST", "192.168.1.50, tower.local")
    monkeypatch.setenv("VIDEOFORGE_ALLOW_ORIGIN", "https://video.example")
    monkeypatch.setenv("VIDEOFORGE_PLUGIN_MANAGEMENT", "true")

    settings = _serve_settings(monkeypatch, [])

    assert (settings.host, settings.port, settings.data_dir) == ("0.0.0.0", 9000, tmp_path)  # noqa: S104
    assert settings.allowed_hosts == ["192.168.1.50", "tower.local"]
    assert settings.allowed_origins == ["https://video.example"]
    assert settings.can_manage_plugins


def test_serve_flags_win_over_variables_and_add_to_their_lists(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_PORT", "9000")
    monkeypatch.setenv("VIDEOFORGE_ALLOW_HOST", "192.168.1.50")
    monkeypatch.setenv("VIDEOFORGE_PLUGIN_MANAGEMENT", "on")

    settings = _serve_settings(
        monkeypatch,
        ["--port", "9001", "--data-dir", str(tmp_path), "--allow-host", "tower.local", "--no-plugin-management"],
    )

    assert settings.port == 9001
    assert settings.allowed_hosts == ["192.168.1.50", "tower.local"]
    assert not settings.can_manage_plugins


def test_serve_refuses_an_unreadable_plugin_management_variable(tmp_path, monkeypatch):
    monkeypatch.setenv("VIDEOFORGE_PLUGIN_MANAGEMENT", "maybe")
    monkeypatch.setattr(cli, "_already_running", lambda *args, **kwargs: False)

    assert cli.main(["serve", "--data-dir", str(tmp_path)]) == 2


@pytest.mark.parametrize("mode", ["default", "enabled", "host-override", "legacy-env"])
def test_windows_tray_network_access(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "795S7.home.arpa")
    monkeypatch.setattr(cli, "_already_running", lambda *args, **kwargs: False)
    monkeypatch.setattr("videoforge.applog.setup", lambda *args: None)
    monkeypatch.setattr("videoforge.instance.find_free_port", lambda host, port: port + 1)
    monkeypatch.delenv("VIDEOFORGE_HOST", raising=False)
    monkeypatch.delenv("VIDEOFORGE_PLUGIN_MANAGEMENT", raising=False)
    preference = tmp_path / "tray-lan-enabled"
    if mode in {"enabled", "host-override"}:
        preference.touch()
    if mode == "legacy-env":
        monkeypatch.setenv("VIDEOFORGE_HOST", "0.0.0.0")  # noqa: S104
    network = mode in {"enabled", "legacy-env"}
    seen = []

    def run_tray(app, host, port, url, *, lan_preference, network_url, **_):
        seen.append(host)
        assert port == 8766 and url == "http://127.0.0.1:8766"
        assert lan_preference == (None if mode in {"host-override", "legacy-env"} else preference)
        assert network_url == ("http://795s7:8766" if network else None)
        assert app.state.settings.can_manage_plugins == (not network)
        with TestClient(app, base_url=url) as client:
            for name in ("795s7", "795s7.home.arpa"):
                assert client.get("/api/health", headers={"Host": f"{name}:8766"}).status_code == (
                    200 if network else 400
                )
            assert client.get("/api/health", headers={"Host": "foreign.example:8766"}).status_code == 400
            assert client.get("/api/health").json()["ok"] is True
            if network:
                assert (
                    client.post(
                        "/api/shutdown", headers={"Host": "795s7:8766", "Origin": "http://foreign.example:8766"}
                    ).status_code
                    == 403
                )
        return 0

    monkeypatch.setattr("videoforge.tray.run_tray", run_tray)
    argv = ["serve", "--tray", "--data-dir", str(tmp_path), "--port", "8765"]
    if mode == "host-override":
        argv.extend(["--host", "127.0.0.1"])
    assert cli.main(argv) == 0
    assert seen == (["0.0.0.0"] if network else ["127.0.0.1"])  # noqa: S104


@pytest.fixture
def tray_run(tmp_path, monkeypatch):
    """`serve --tray` on Windows with these options: its settings, and what the tray was given."""
    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="win32"))
    for name in ("HOST", "PORT", "DATA_DIR", "PLUGIN_MANAGEMENT"):
        monkeypatch.delenv(f"VIDEOFORGE_{name}", raising=False)
    monkeypatch.setattr("videoforge.instance.find_free_port", lambda host, port: port)
    given = {}
    monkeypatch.setattr("videoforge.tray.run_tray", lambda *_, **kw: given.update(kw) or 0)

    def run(*options):
        return _serve_settings(monkeypatch, ["--tray", "--data-dir", str(tmp_path), *options]), given

    return run


def test_the_tray_keeps_allowing_plugin_changes_on_the_network(tray_run, tmp_path):
    network = ("--host", "0.0.0.0")  # noqa: S104 (a setting, not a bind)
    preference = tmp_path / "tray-plugin-changes"
    settings, given = tray_run(*network)
    assert not settings.can_manage_plugins and given["plugin_preference"] == preference
    preference.touch()
    assert tray_run(*network)[0].can_manage_plugins
    settings, given = tray_run(*network, "--no-plugin-management")  # an option wins, and the tray can't change it
    assert not settings.can_manage_plugins and given["plugin_preference"] is None


def test_the_tray_starts_at_login_with_its_options(tray_run, tmp_path, run_key):
    is_on, turn = tray_run("--port", "9001", "--allow-host", "tower.local", "--plugin-management")[1]["autostart"]
    assert not is_on()
    turn(True)
    options = f"--port 9001 --allow-host tower.local --plugin-management --data-dir {tmp_path}"
    assert is_on() and run_key[-1].endswith(f" serve --tray {options}")

    # An update is in another folder: its first start takes over, and keeps the options
    run_key.append(f'"C:\\Old one\\VideoForge.exe" serve --tray {options}')
    tray_run()
    assert "Old one" not in run_key[-1] and run_key[-1].endswith(f" serve --tray {options}")
    turn(False)
    tray_run()
    assert run_key[-1] is None
