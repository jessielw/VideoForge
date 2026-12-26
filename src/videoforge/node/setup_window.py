"""The tray's "Run as a node" window: the hub's command, pasted. Runs as a process of its own (`python -m`), since
Tk wants one thread for its whole life, and the tray's clicks come on others. JSON in on stdin, JSON out."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any

from videoforge.node.saved import NodeSettings, parse_command

TITLE = "Run VideoForge as a node"


def ask(current: NodeSettings | None, autostart: bool) -> tuple[NodeSettings, bool] | None:
    """Show the window: the node to run and whether it starts at login, or None when it was closed."""
    said = json.dumps({"command": current.command() if current else "", "autostart": autostart})
    answer = subprocess.run(
        [sys.executable, "-m", __name__],
        input=said,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    if answer.returncode:
        raise RuntimeError(answer.stderr.strip().rpartition("\n")[2] or "The window didn't open")
    if not answer.stdout.strip():
        return None
    data = json.loads(answer.stdout)
    return NodeSettings(**data["node"]), bool(data["autostart"])


@dataclass
class Window:
    root: Any
    box: Any
    problem: Any
    button: Any
    answer: dict[str, Any] = field(default_factory=dict)  # empty until the button took a good command


# The page's colors (frontend/src/app.css), light and dark: the window follows Windows' mode
_BACKGROUND, _CARD, _BORDER = ("#f5f5f4", "#121214"), ("#ffffff", "#1a1a1d"), ("#dedcda", "#2e2e33")
_TEXT, _MUTED, _PROBLEM = ("#1c1917", "#e7e5e4"), ("#6b6b70", "#a1a1aa"), ("#b91c1c", "#f87171")
_GOLD, _GOLD_HOVER, _ON_GOLD = ("#8a6d3f", "#c9a876"), ("#775d34", "#b8965f"), ("#ffffff", "#1c1917")


def _set_icon(root: Any) -> None:
    """VideoForge's icon on the window and its taskbar button, not Python's."""
    from videoforge.tray import app_icon

    if sys.platform != "win32":
        return
    import ctypes

    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("VideoForge.Node")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "videoforge.ico"
        app_icon().save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (256, 256)])
        root.iconbitmap(str(path))


def window(command: str, autostart: bool) -> Window:
    import tkinter as tk

    import customtkinter as ctk

    from videoforge.tray import app_icon

    root = ctk.CTk(fg_color=_BACKGROUND)
    root.title(TITLE)
    root.resizable(False, False)
    _set_icon(root)
    frame = ctk.CTkFrame(root, fg_color="transparent")
    frame.grid(padx=24, pady=20)
    normal, small = ctk.CTkFont("Segoe UI", 14), ctk.CTkFont("Segoe UI", 13)

    head = ctk.CTkFrame(frame, fg_color="transparent")
    head.grid(sticky="w")
    ctk.CTkLabel(head, text="", image=ctk.CTkImage(app_icon(), size=(36, 36))).grid(row=0, column=0, padx=(0, 12))
    title = ctk.CTkFont("Segoe UI", 18, "bold")
    ctk.CTkLabel(head, text="Run as a node", font=title, text_color=_TEXT).grid(row=0, column=1)
    about: dict[str, Any] = {"font": normal, "justify": "left", "wraplength": 540}
    ctk.CTkLabel(
        frame,
        text="This computer runs jobs for another VideoForge, the hub. Its own page and queue are off meanwhile.",
        text_color=_MUTED,
        **about,
    ).grid(sticky="w", pady=(10, 0))
    ctk.CTkLabel(
        frame,
        text="On the hub, open Settings > Nodes > Add node, copy the command it shows, and paste it here.",
        text_color=_TEXT,
        **about,
    ).grid(sticky="w", pady=(10, 0))
    box = ctk.CTkTextbox(
        frame,
        width=540,
        height=96,
        wrap="char",
        undo=True,
        font=ctk.CTkFont("Consolas", 13),
        fg_color=_CARD,
        text_color=_TEXT,  # ty: ignore[invalid-argument-type] (its default is None, so it's taken for str | None)
        border_color=_BORDER,
        border_width=1,
        corner_radius=8,
    )
    box.grid(pady=(8, 0))
    if not command:
        try:
            copied = root.clipboard_get()
        except tk.TclError:  # empty, or not text
            copied = ""
        command = copied.strip() if "--hub" in copied and "--key" in copied else ""
    box.insert("1.0", command)
    problem = ctk.CTkLabel(frame, text="", font=small, text_color=_PROBLEM, justify="left", wraplength=540)
    problem.grid(sticky="w", pady=(4, 0))
    login = tk.BooleanVar(root, autostart)
    ctk.CTkCheckBox(
        frame,
        text="Start when I log in to Windows",
        variable=login,
        font=normal,
        text_color=_TEXT,
        fg_color=_GOLD,
        hover_color=_GOLD_HOVER,
        checkmark_color=_ON_GOLD,
        border_color=_MUTED,
        border_width=2,
        checkbox_width=20,
        checkbox_height=20,
        corner_radius=5,
    ).grid(sticky="w", pady=(4, 0))
    buttons = ctk.CTkFrame(frame, fg_color="transparent")
    buttons.grid(sticky="e", pady=(16, 0))

    def run() -> None:
        try:
            node = parse_command(box.get("1.0", "end"))
        except ValueError as ex:
            problem.configure(text=str(ex))
            box.focus_set()
            return
        shown.answer.update(node=asdict(node), autostart=login.get())
        root.destroy()

    look: dict[str, Any] = {"font": normal, "height": 34, "corner_radius": 8}
    button = ctk.CTkButton(
        buttons,
        text="Run as a node",
        command=run,
        fg_color=_GOLD,
        hover_color=_GOLD_HOVER,
        text_color=_ON_GOLD,
        **look,
    )
    button.grid(row=0, column=1, padx=(8, 0))
    ctk.CTkButton(
        buttons,
        text="Cancel",
        command=root.destroy,
        width=90,
        fg_color=_CARD,
        hover_color=_BORDER,
        text_color=_TEXT,
        border_color=_BORDER,
        border_width=1,
        **look,
    ).grid(row=0, column=0)
    shown = Window(root, box, problem, button)
    root.bind("<Escape>", lambda _: root.destroy())
    root.attributes("-topmost", True)  # a tray click doesn't bring a new process's window forward
    root.after(100, box.focus_force)  # once it's on screen
    return shown


def main() -> int:
    said = json.loads(sys.stdin.read() or "{}")
    shown = window(said.get("command", ""), bool(said.get("autostart", True)))
    shown.root.mainloop()
    if shown.answer:
        print(json.dumps(shown.answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
