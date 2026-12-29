"""The tray (`serve --tray`): the icon, and the page's Shut down."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from test_server import make_client
import uvicorn

from videoforge import tray
from videoforge.server.settings import ServerSettings


def test_app_icon_is_the_favicon_shape():
    img = tray.app_icon(64)
    assert img.size == (64, 64) and img.mode == "RGBA"
    assert img.getpixel((0, 0))[3] == 0  # transparent corner
    assert img.getpixel((8, 32))[:3] == (0xB3, 0x97, 0x70)  # gold frame
    assert img.getpixel((32, 32))[:3] == (0x1C, 0x19, 0x17)  # play triangle


def test_network_access_preference_requires_confirmation_to_enable(tmp_path, monkeypatch):
    preference = tmp_path / "tray-lan-enabled"
    monkeypatch.setattr(tray, "_message_box", lambda *args, **kwargs: False)
    tray._toggle_network_access(preference)
    assert not preference.exists()

    monkeypatch.setattr(tray, "_message_box", lambda *args, **kwargs: True)
    tray._toggle_network_access(preference)
    assert preference.is_file()

    tray._toggle_network_access(preference)
    assert not preference.exists()


def test_plugin_changes_need_confirmation_and_apply_at_once(tmp_path, monkeypatch):
    preference, settings = tmp_path / "tray-plugin-changes", ServerSettings(host="0.0.0.0")  # noqa: S104
    monkeypatch.setattr(tray, "_message_box", lambda *args, **kwargs: False)
    tray._toggle_plugin_changes(preference, settings)
    assert not preference.exists() and not settings.can_manage_plugins

    monkeypatch.setattr(tray, "_message_box", lambda *args, **kwargs: True)
    tray._toggle_plugin_changes(preference, settings)
    assert preference.is_file() and settings.can_manage_plugins

    tray._toggle_plugin_changes(preference, settings)
    assert not preference.exists() and not settings.can_manage_plugins


def test_the_menu_offers_plugin_changes_only_on_the_network(tmp_path, monkeypatch):
    icons = []

    class Icon:
        def __init__(self, _name, _icon, _title, menu):
            self.menu = {item[0]: SimpleNamespace(click=item[1], **item[2]) for item in menu if item}
            self.redrawn = 0
            icons.append(self)

        def update_menu(self):
            self.redrawn += 1

        def run_detached(self):
            pass

        def stop(self):
            pass

    menu = type("Menu", (), {"__new__": lambda _cls, *items: items, "SEPARATOR": None})
    fake = SimpleNamespace(Icon=Icon, Menu=menu, MenuItem=lambda text, action, **kw: (text, action, kw))
    monkeypatch.setitem(sys.modules, "pystray", fake)
    monkeypatch.setattr(tray, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(tray, "_steady_tray_menu", lambda _: None)
    monkeypatch.setattr(tray, "_message_box", lambda *args, **kwargs: True)
    monkeypatch.setattr(tray, "_in_dialog_thread", lambda _title, action: action())
    monkeypatch.setattr(uvicorn.Server, "run", lambda _: None)
    item, login = "Allow plugin changes from the page", [False]

    def shown(host, preference):
        settings = ServerSettings(host=host)
        app = SimpleNamespace(state=SimpleNamespace(settings=settings))
        starts = (lambda: login[0], lambda on: login.__setitem__(0, on))
        assert tray.run_tray(app, host, 0, "", plugin_preference=preference, autostart=starts) == 0
        return icons[-1]

    local = shown("127.0.0.1", tmp_path / "kept").menu
    assert item not in local
    local["Start when I log in"].click()
    assert login == [True] and local["Start when I log in"].checked(None)

    everywhere = "0.0.0.0"  # noqa: S104 (a setting, not a bind)
    assert not shown(everywhere, None).menu[item].enabled  # an option says
    icon = shown(everywhere, tmp_path / "kept")
    assert icon.menu[item].enabled and not icon.menu[item].checked(None)
    icon.menu[item].click()
    assert icon.menu[item].checked(None) and icon.redrawn == 1  # its tick shows the next time it's opened


def test_one_tray_dialog_at_a_time(monkeypatch):
    import threading

    forward, ran = [], []
    monkeypatch.setattr(tray, "_bring_forward", forward.append)
    release, finished = threading.Event(), threading.Event()

    def first():
        ran.append("first")
        release.wait(5)

    tray._in_dialog_thread("A", first)
    tray._in_dialog_thread("B", lambda: ran.append("second"))  # a click while A is open
    assert forward == ["A"]
    release.set()
    for _ in range(100):
        if not tray._dialog_lock.locked():
            break
        threading.Event().wait(0.05)
    tray._in_dialog_thread("C", finished.set)
    assert finished.wait(5) and ran == ["first"]


def test_shutdown_route(tmp_path):
    with make_client(tmp_path) as client:
        assert client.post("/api/shutdown").status_code == 404  # nothing set up to stop
        stopped = []
        client.app.state.shutdown = lambda: stopped.append(True)
        assert client.post("/api/shutdown").json() == {"ok": True} and stopped == [True]


def test_instance_lock_is_exclusive_until_released(tmp_path):
    from videoforge.instance import InstanceLock

    first, second = InstanceLock(tmp_path / "videoforge.lock"), InstanceLock(tmp_path / "videoforge.lock")
    assert first.acquire()
    assert not second.acquire()  # another holds it
    first.release()
    assert second.acquire()  # released (as the OS does when a process ends)
    second.release()


def test_find_free_port_skips_a_taken_one():
    import socket

    from videoforge.instance import find_free_port

    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        port = taken.getsockname()[1]
        taken.listen()
        assert find_free_port("127.0.0.1", port) != port
    assert find_free_port("127.0.0.1", port) == port  # free again
    assert find_free_port("127.0.0.1", 0) > 0  # the tray can show the assigned port
