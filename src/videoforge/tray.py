"""`videoforge serve --tray`: VideoForge as a tray icon that serves the app to the default browser (the `desktop`
extra, pystray). The way Reclaimerr runs: uvicorn on the main thread, the icon detached.

The icon opens the browser page and, on Windows, can save a choice to allow network access at the next launch,
allow plugin changes while on the network, start VideoForge at login, or make this computer a node of another one. `run_node_tray` is the icon a node has.
Quit, the page's Shut down and Ctrl+C stop everything; the server's shutdown runs to the end (it cancels a
running job, which stays cancelled).
"""

from __future__ import annotations

from collections.abc import Callable
import logging
from pathlib import Path
import sys
import threading
from typing import TYPE_CHECKING, Any
import webbrowser

from PIL import Image, ImageDraw
import uvicorn

if TYPE_CHECKING:
    from videoforge.node.agent import Agent
    from videoforge.server.settings import ServerSettings

logger = logging.getLogger(__name__)


def unavailable() -> str:
    """Why there can't be a tray icon here ("" when there can)."""
    try:
        import pystray  # noqa: F401
    except ImportError:
        return "The tray needs pystray: pip install videoforge[desktop] (or uv sync --extra desktop)"
    except Exception as ex:  # Linux without a desktop: the import opens the display, and fails with Xlib's own error
        return f"The tray needs a desktop, and there is none here ({ex}). Start it without --tray"
    return ""


def app_icon(size: int = 256, color: str = "#b39770") -> Image.Image:
    """The favicon (a gold frame with a play triangle), drawn for the tray. A node without its hub has a gray one."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    s = size / 32
    d.rounded_rectangle((2 * s, 6 * s, 30 * s, 26 * s), radius=4 * s, fill=color)
    d.polygon([(13 * s, 11 * s), (13 * s, 21 * s), (21 * s, 16 * s)], fill="#1c1917")
    return img


def _message_box(title: str, text: str, *, confirm: bool = False) -> bool:
    """A Windows message box shown in front of other windows after a tray click."""
    if sys.platform != "win32":
        return False
    import ctypes

    mb_okcancel, mb_iconwarning, mb_iconinformation = 0x1, 0x30, 0x40
    mb_setforeground, mb_topmost, idok = 0x10000, 0x40000, 1
    buttons = mb_okcancel | mb_iconwarning if confirm else mb_iconinformation
    return ctypes.windll.user32.MessageBoxW(None, text, title, buttons | mb_setforeground | mb_topmost) == idok


def say(text: str) -> None:
    """Told in a box on Windows, where the tray has no console."""
    print(text) if sys.platform != "win32" else _message_box("VideoForge", text)


_dialog_lock = threading.Lock()
_dialog_title = ""


def _bring_forward(title: str) -> None:
    """Puts the open message box titled `title` in front of other windows."""
    if sys.platform != "win32":
        return
    import ctypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = ctypes.c_void_p
    if hwnd := user32.FindWindowW(None, title):
        user32.SetForegroundWindow(ctypes.c_void_p(hwnd))


def _in_dialog_thread(title: str, action: Any) -> None:
    """Runs `action` (which shows message boxes titled `title`) on its own thread, one at a time.

    A message box shown from a tray click runs a message loop of its own, and the tray stays clickable
    under it: a second click opened a second, identical box over the first, so the box seemed to come
    back after OK, Cancel or the X. Now the tray's loop isn't held up, and a click while a box is open
    brings that box to the front instead."""
    global _dialog_title
    if not _dialog_lock.acquire(blocking=False):
        _bring_forward(_dialog_title)
        return
    _dialog_title = title

    def run() -> None:
        try:
            action()
        except Exception:
            logger.exception("Tray: dialog %r failed", title)
        finally:
            _dialog_lock.release()

    threading.Thread(target=run, name="tray-dialog", daemon=True).start()


def _confirm_quit() -> bool:
    return sys.platform != "win32" or _message_box(
        "Quit VideoForge",
        "A job is running. Stop it and quit?\n\nStarted again, it skips the steps it finished.",
        confirm=True,
    )


_NETWORK_TITLE = "VideoForge network access"


def _toggle_network_access(preference: Path) -> None:
    title = _NETWORK_TITLE
    try:
        if preference.is_file():
            preference.unlink(missing_ok=True)
            _message_box(
                title,
                "Network access will be off the next time you start VideoForge.\n\n"
                "Quit and reopen VideoForge when you're ready.",
            )
            return
        # One box: OK saves and closes it (a second box with the same title looked like this one not closing).
        if _message_box(
            title,
            "Allow access from other devices? Unless you turn on the login (Settings > Access), anyone who "
            "can reach its port can control it and browse files available to it. Enable this only on a "
            "trusted network.\n\n"
            "OK turns it on the next time you start VideoForge: quit and reopen it when you're ready. "
            "Windows may then ask whether to allow VideoForge through its firewall.",
            confirm=True,
        ):
            preference.touch()
    except OSError as exc:
        logger.warning("Could not save the network access setting: %s", exc)
        _message_box(title, f"Could not save the network access setting.\n\n{exc}")


_PLUGINS_TITLE = "VideoForge plugin changes"


def _toggle_plugin_changes(preference: Path, settings: ServerSettings) -> None:
    """Kept for the next start, and at once: the server asks its settings at each request."""
    title = _PLUGINS_TITLE
    try:
        if settings.can_manage_plugins:
            settings.plugin_management = None  # off while on the network; first, whatever becomes of the file
            preference.unlink(missing_ok=True)
        elif _message_box(
            title,
            "Allow plugins to be installed, removed and configured from the page while network access is on?\n\n"
            "Plugins run their own code on this computer. Unless you turn on the login (Settings > Access), anyone "
            "who can reach VideoForge's port can install one.\n\n"
            "OK allows it now and the next time you start VideoForge. Reload the page to see it.",
            confirm=True,
        ):
            preference.touch()
            settings.plugin_management = True
    except OSError as exc:
        logger.warning("Could not save the plugin changes setting: %s", exc)
        _message_box(title, f"Could not save the plugin changes setting.\n\n{exc}")


NODE_TITLE = "Run VideoForge as a node"  # setup_window's too: a second click finds it by this


def _told(action: Callable[[], None]) -> Callable[[], None]:
    """action, with a failure shown: a click that does nothing says nothing."""

    def run() -> None:
        try:
            action()
        except Exception as ex:
            logger.exception("Tray: a change failed")
            _message_box("VideoForge", f"That didn't work: {ex}")

    return run


def node_status(agent: Agent) -> str:
    if agent.connected.is_set():
        return f"Connected to {agent.hub}" + (", running a job" if agent.busy else "")
    return agent.trouble or f"Connecting to {agent.hub}…"


def run_node_tray(
    agent: Agent,
    *,
    change: Callable[[], bool] | None = None,
    leave: Callable[[], None] | None = None,
    autostart: tuple[Callable[[], bool], Callable[[bool], None]] | None = None,
) -> bool:
    """A node's tray icon, until Quit or Ctrl+C. True when VideoForge is to start again as something else.
    change: asks for another hub or key (True once set). leave: be this computer's own VideoForge again.
    autostart: whether it starts at login, and to set that."""
    import pystray

    stop, again = threading.Event(), threading.Event()

    def ends_job(text: str) -> bool:
        """Whether to go on when that stops a running job."""
        return (
            sys.platform != "win32"
            or not agent.busy
            or _message_box(
                "VideoForge node",
                f"A job is running here. {text}\n\nThe hub queues it again once this node is back.",
                confirm=True,
            )
        )

    def quit_node() -> None:
        if ends_job("Stop it and quit?"):
            stop.set()

    def change_hub() -> None:
        if change is not None and ends_job("Stop it to change the hub or key?") and change():
            again.set()
            stop.set()

    def stop_being_one() -> None:
        if leave is not None and ends_job("Stop it to use VideoForge on this computer?"):
            leave()
            again.set()
            stop.set()

    items = [
        pystray.MenuItem(lambda _: node_status(agent)[:100], None, enabled=False),
        pystray.MenuItem("Open the hub", lambda: webbrowser.open(agent.hub), default=True),
        pystray.Menu.SEPARATOR,
    ]
    if autostart is not None:
        is_on, turn = autostart
        items.append(
            pystray.MenuItem(
                "Start when I log in", lambda: _told(lambda: turn(not is_on()))(), checked=lambda _: is_on()
            )
        )
    if change is not None:
        items.append(pystray.MenuItem("Change hub or key…", lambda: _in_dialog_thread(NODE_TITLE, _told(change_hub))))
    if leave is not None:
        items.append(
            pystray.MenuItem(
                "Use VideoForge on this computer", lambda: _in_dialog_thread("VideoForge node", _told(stop_being_one))
            )
        )
    items += [
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", lambda: _in_dialog_thread("VideoForge node", quit_node)),
    ]
    icons = {True: app_icon(64), False: app_icon(64, "#8a8a8a")}
    tray: Any = pystray.Icon("VideoForge node", icons[False], "VideoForge node", pystray.Menu(*items))
    _steady_tray_menu(tray)
    try:
        tray.run_detached()
    except Exception as ex:  # no tray (e.g. some Linux desktops): it still runs jobs
        logger.warning("No tray icon (%s); use Ctrl+C to stop", ex)
        tray = None
    shown = ""
    try:
        while not stop.wait(1):
            if tray is None or (status := node_status(agent)) == shown:
                continue
            if agent.refused:
                tray.notify(status[:250], "VideoForge node")
            tray.icon = icons[agent.connected.is_set()]
            tray.title = f"VideoForge node: {status}"[:127]  # Windows' limit
            tray.update_menu()
            shown = status
    except KeyboardInterrupt:
        pass
    finally:
        if tray is not None:
            tray.stop()
    return again.is_set()


def _steady_tray_menu(tray: Any) -> None:
    """pystray's right-click menu on Windows, with what it lacks (Microsoft's KB135788): a WM_NULL posted
    after the menu, without which the next one may close or drop its click; and a log line with what the
    menu returned (a Quit that did nothing left no line at all). Left as pystray's when its internals aren't
    the expected ones."""
    if sys.platform != "win32":
        return
    import ctypes
    import ctypes.wintypes as wt

    try:
        from pystray._util import win32 as pw

        original = tray._on_notify
        handlers = tray._message_handlers
    except (ImportError, AttributeError):
        return
    kernel32 = ctypes.windll.kernel32

    def on_notify(wparam: int, lparam: int) -> int:
        if lparam != pw.WM_RBUTTONUP or not tray._menu_handle:
            return original(wparam, lparam)
        front = pw.SetForegroundWindow(tray._hwnd)  # or the menu doesn't close when clicked away from
        point = wt.POINT()
        pw.GetCursorPos(ctypes.byref(point))
        hmenu, callbacks = tray._menu_handle
        flags = pw.TPM_RIGHTALIGN | pw.TPM_BOTTOMALIGN | pw.TPM_RETURNCMD
        index = pw.TrackPopupMenuEx(hmenu, flags, point.x, point.y, tray._menu_hwnd, None)
        error = 0 if index else kernel32.GetLastError()
        pw.PostMessage(tray._hwnd, 0, 0, 0)  # WM_NULL
        logger.info("Tray: menu closed (item %s, in front %s, error %s)", index, bool(front), error)
        if index > 0:
            callbacks[index - 1](tray)
        return 0

    handlers[pw.WM_NOTIFY] = on_notify


def run_tray(
    app: Any,
    host: str,
    port: int,
    url: str,
    *,
    lan_preference: Path | None = None,
    plugin_preference: Path | None = None,
    network_url: str | None = None,
    as_node: Callable[[], bool] | None = None,
    autostart: tuple[Callable[[], bool], Callable[[bool], None]] | None = None,
) -> int:
    """Serve `app` with a tray icon until Quit, the page's Shut down or Ctrl+C. Returns the exit code.
    plugin_preference: where allowing plugin changes on the network is kept; None when an option or variable says.
    as_node: asks which node to run as; True once it's set, and this ends for it.
    autostart: whether it starts at login, and to set that."""
    if problem := unavailable():
        print(problem)
        return 1
    import pystray

    # Open connections get 5 s to close before the app's shutdown runs (it cancels a running job: up to 10 s).
    config = uvicorn.Config(
        app, host=host, port=port, log_level="warning", log_config=None, timeout_graceful_shutdown=5
    )
    server = uvicorn.Server(config)  # log_config=None: its loggers go to the app log (applog)
    app.state.shutdown = lambda: setattr(server, "should_exit", True)  # the page's Shut down

    def open_page(*_: Any) -> None:
        webbrowser.open(url)

    def quit_app(*_: Any) -> None:
        logger.info("Tray: Quit (thread %s)", threading.current_thread().name)
        if sys.platform != "win32" or not app.state.queue.queue_state()["running"]:
            server.should_exit = True
            return

        def confirm() -> None:
            if _confirm_quit():
                server.should_exit = True
            else:
                logger.info("Tray: Quit canceled (a job is running)")

        _in_dialog_thread("Quit VideoForge", confirm)

    def ask(title: str, action: Callable[[], None]) -> None:
        """A dialog's change, then the menu again: pystray only redraws it as the click returns."""

        def run() -> None:
            action()
            if tray is not None:
                tray.update_menu()

        _in_dialog_thread(title, run)

    menu = [pystray.MenuItem("Open VideoForge", open_page, default=True)]
    if network_url and network_url != url:
        menu.append(pystray.MenuItem(f"Open {network_url}", lambda: webbrowser.open(network_url)))
    if lan_preference is not None:
        menu.append(
            pystray.MenuItem(
                lambda _: "Disable network access…" if lan_preference.is_file() else "Enable network access…",
                lambda: ask(_NETWORK_TITLE, lambda: _toggle_network_access(lan_preference)),
            )
        )
    if sys.platform == "win32" and not app.state.settings.is_loopback:  # always allowed on this computer only
        settings = app.state.settings

        def plugin_changes() -> None:
            if plugin_preference is not None:
                _toggle_plugin_changes(plugin_preference, settings)

        menu.append(
            pystray.MenuItem(
                "Allow plugin changes from the page",
                lambda: ask(_PLUGINS_TITLE, plugin_changes),
                checked=lambda _: settings.can_manage_plugins,
                enabled=plugin_preference is not None,
            )
        )
    if autostart is not None:
        is_on, turn = autostart
        menu.append(
            pystray.MenuItem(
                "Start when I log in", lambda: _told(lambda: turn(not is_on()))(), checked=lambda _: is_on()
            )
        )
    if as_node is not None:

        def switch() -> None:
            if app.state.queue.queue_state()["running"] and not _message_box(
                "VideoForge", "A job is running. Stop it to run as a node?", confirm=True
            ):
                return
            if as_node():
                server.should_exit = True

        menu.append(pystray.MenuItem("Run as a node…", lambda: _in_dialog_thread(NODE_TITLE, _told(switch))))
    tray: Any = pystray.Icon(
        "VideoForge",
        app_icon(64),
        "VideoForge",
        pystray.Menu(
            *menu,
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", quit_app),
        ),
    )
    _steady_tray_menu(tray)
    try:
        tray.run_detached()
    except Exception as ex:  # no tray (e.g. some Linux desktops): the page's Shut down or Ctrl+C stops it
        logger.warning("No tray icon (%s); use the page's Shut down or Ctrl+C", ex)
        print(f"No tray icon ({ex}); use the page's Shut down or Ctrl+C to stop VideoForge")
        tray = None

    try:
        server.run()
    except KeyboardInterrupt:
        pass  # uvicorn re-raises SIGINT after its graceful shutdown
    finally:
        if tray is not None:
            tray.stop()
    return 0
