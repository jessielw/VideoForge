"""A node in the Windows tray: the hub's command pasted and kept, starting at login, and switching to and fro."""

from __future__ import annotations

from dataclasses import replace
import gc
import sys
from types import SimpleNamespace

import pytest

from videoforge import autostart, cli, tray
from videoforge.node import saved, setup_window
from videoforge.node.saved import NodeSettings, parse_command
from videoforge.node.spool import Spool

KEY = "0123456789ab." + "s" * 43
HUB = "http://192.168.1.10:8765"
NODE = NodeSettings(HUB, KEY, "encoder 1")


@pytest.mark.parametrize(
    "start", ["videoforge node", r".\videoforge.cmd node", "uv run videoforge node", "  \n> videoforge node"]
)
def test_the_hubs_command_is_read_however_it_starts(start):
    assert parse_command(f'{start} --hub {HUB} --key {KEY} --name "encoder 1"\n') == NODE
    assert parse_command(NODE.command()) == NODE


def test_a_pasted_command_keeps_windows_paths():
    node = parse_command(f'videoforge node --hub={HUB} --key {KEY} --work-dir "D:\\new work" --cache-dir D:\\temp')
    assert (node.work_dir, node.cache_dir) == ("D:\\new work", "D:\\temp")
    assert parse_command(node.command()) == node


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("", "whole command"),
        ("hello", "whole command"),
        (f"videoforge node --key {KEY}", "--hub is"),
        (f"videoforge node --hub {HUB}", "--key is"),
        (f"videoforge node --hub {HUB}/#/settings --key {KEY}", "--hub is"),
        (f"videoforge node --hub {HUB} --key {KEY} --port 80", "--port can't"),
    ],
)
def test_a_bad_command_says_what_is_wrong(text, says):
    with pytest.raises(ValueError, match=says):
        parse_command(text)


def test_the_node_is_kept(tmp_path):
    assert saved.load(tmp_path) is None
    saved.save(tmp_path, replace(NODE, on=False))
    assert saved.load(tmp_path) == replace(NODE, on=False)
    (tmp_path / "node" / "settings.json").write_text("{", encoding="utf-8")
    assert saved.load(tmp_path) is None


@pytest.fixture
def registry(monkeypatch):
    """The Run key, without touching this computer's."""
    values: dict[str, str] = {}

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    def query(_key, name):
        if name not in values:
            raise FileNotFoundError
        return values[name], 1

    def delete(_key, name):
        if name not in values:
            raise FileNotFoundError
        del values[name]

    fake = SimpleNamespace(
        HKEY_CURRENT_USER=0,
        REG_SZ=1,
        OpenKey=lambda *_: Key(),
        CreateKey=lambda *_: Key(),
        QueryValueEx=query,
        SetValueEx=lambda _k, name, _r, _t, value: values.__setitem__(name, value),
        DeleteValue=delete,
    )
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(autostart, "sys", SimpleNamespace(platform="win32", executable=sys.executable))
    return values


def test_start_at_login(registry, tmp_path, monkeypatch):
    autostart.turn(False)  # already off
    assert autostart.current() is None
    (tmp_path / "My Apps").mkdir()
    exe = tmp_path / "My Apps" / "VideoForge.exe"
    exe.touch()
    monkeypatch.setenv("VIDEOFORGE_ROOT", str(exe.parent))
    autostart.turn(True, "node", "--tray")
    assert autostart.current() == f'"{exe}" node --tray'
    autostart.turn(False)
    assert registry == {}
    monkeypatch.delenv("VIDEOFORGE_ROOT")
    assert autostart.command("serve")[1:] == ["-m", "videoforge", "serve"]


@pytest.fixture
def switching(registry, tmp_path, monkeypatch):
    """What the tray would do, with the icon, the window and the new process stood in for."""
    did = SimpleNamespace(started=[], said=[], agents=[], answer=(NODE, True), tray=lambda _agent, **_: False)

    class FakeAgent:
        def __init__(self, hub, key, name, *_, **__):
            did.agents.append((hub, name))

        def serve(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(cli, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr("videoforge.applog.setup", lambda *_: None)
    monkeypatch.setattr("videoforge.node.agent.Agent", FakeAgent)
    monkeypatch.setattr(autostart, "start", lambda *args: did.started.append(args))
    monkeypatch.setattr(setup_window, "ask", lambda *_: did.answer)
    monkeypatch.setattr(tray, "say", did.said.append)
    monkeypatch.setattr(tray, "unavailable", lambda: "")  # Linux without a desktop, or without pystray
    monkeypatch.setattr(tray, "run_node_tray", lambda agent, **kw: did.tray(agent, **kw))
    did.where = ["--data-dir", str(tmp_path)]
    did.registry = registry
    return did


def test_the_tray_becomes_a_node_and_goes_back(switching, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_already_running", lambda *_, **__: False)
    monkeypatch.setattr("videoforge.server.app.create_app", lambda _: None)
    monkeypatch.setattr(tray, "run_tray", lambda *_, as_node, **__: 0 if as_node() else 1)
    serve = ["serve", "--tray", *switching.where]
    assert cli.main(serve) == 0
    assert switching.started == [("node", "--tray", *switching.where)]
    assert saved.load(tmp_path) == NODE and list(switching.registry) == [autostart.NAME]

    def leave(_agent, *, leave, **_):
        leave()
        return True

    # Started again, however: it's the node, and going back is remembered
    switching.tray = leave
    assert cli.main(serve) == 0
    assert switching.agents == [(HUB, "encoder 1")]
    assert switching.started[1:] == [("serve", "--tray", *switching.where)]
    assert saved.load(tmp_path) == replace(NODE, on=False)
    assert " serve --tray " in switching.registry[autostart.NAME]  # it started at login, and still does
    switching.answer = None  # the window closed: it stays VideoForge
    assert cli.main(serve) == 1 and len(switching.started) == 2


def test_leaving_a_node_that_does_not_start_at_login(switching, tmp_path):
    saved.save(tmp_path, NODE)
    switching.tray = lambda _agent, *, leave, **_: leave() or True
    assert cli.main(["node", "--tray", *switching.where]) == 0
    assert switching.started and switching.registry == {}


def test_a_node_started_in_the_tray(switching, tmp_path):
    node = ["node", "--tray", *switching.where]
    switching.answer = None
    assert cli.main(node) == 0 and switching.agents == []  # the window was closed
    assert cli.main([*node, "--hub", "nope", "--key", KEY]) == 2
    assert cli.main([*node, "--hub", HUB, "--key", KEY, "--name", "encoder 1"]) == 0
    assert saved.load(tmp_path) == NODE and switching.registry == {}  # not started at login unless asked for

    from videoforge.instance import InstanceLock

    lock = InstanceLock(tmp_path / "videoforge.lock")
    assert lock.acquire()
    assert cli.main(node) == 0 and "already running" in switching.said[0]
    lock.release()
    assert len(switching.agents) == 1 and switching.started == []


def test_no_tray_without_a_desktop(tmp_path, monkeypatch, capsys):
    """On Linux without a display the import itself fails, and not with an ImportError."""

    class NoDisplay:
        def find_spec(self, name, *_):
            if name == "pystray":
                raise RuntimeError('Bad display name ""')

    monkeypatch.delitem(sys.modules, "pystray", raising=False)
    monkeypatch.setattr(sys, "meta_path", [NoDisplay(), *sys.meta_path])
    assert "needs a desktop" in tray.unavailable()
    assert cli.main(["node", "--tray", "--data-dir", str(tmp_path)]) == 1
    assert "without --tray" in " ".join(capsys.readouterr().out.split())
    monkeypatch.setitem(sys.modules, "pystray", None)
    assert "pip install" in tray.unavailable()


def test_status_and_busy(tmp_path):
    from videoforge.core.config import load_app_config
    from videoforge.node.agent import Agent, Run

    agent = Agent(HUB + "/", KEY, "one", load_app_config(), tmp_path)
    assert tray.node_status(agent) == f"Connecting to {HUB}…"
    agent.trouble = "The hub refused this node's key"
    assert tray.node_status(agent) == "The hub refused this node's key"
    agent.trouble = ""
    agent.connected.set()
    assert tray.node_status(agent) == f"Connected to {HUB}"
    agent._runs["r"] = Run("r", Spool(tmp_path / "r"), done=False)
    assert agent.busy and tray.node_status(agent).endswith("running a job")


@pytest.fixture
def tk_cleanup():
    """Collect the window's Tk objects here, on Tk's own thread. Collected on another one, each holds that thread up
    for a second, waiting for a main loop that isn't running: a later test's node then seems to hang."""
    yield
    gc.collect()
    tk = sys.modules.get("tkinter")
    assert tk is None or not [o for o in gc.get_objects() if isinstance(o, tk.Variable)]


@pytest.mark.skipif(sys.platform != "win32", reason="the window is Windows'")
def test_the_window_shows_a_mistake_and_takes_the_fix(tk_cleanup):
    pytest.importorskip("customtkinter")
    shown = setup_window.window("videoforge node --hub nope", autostart=False)
    try:
        shown.root.withdraw()
        shown.button.invoke()
        assert not shown.answer and shown.problem.cget("text").startswith("--hub is")
        shown.box.delete("1.0", "end")
        shown.box.insert("1.0", NODE.command())
        shown.button.invoke()
        assert NodeSettings(**shown.answer["node"]) == NODE and shown.answer["autostart"] is False
    finally:
        if not shown.answer:
            shown.root.destroy()
