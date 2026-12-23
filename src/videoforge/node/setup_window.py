"""The tray's "Run as a node" window: the hub's command, pasted. Runs as a process of its own (`python -m`), since
Tk wants one thread for its whole life, and the tray's clicks come on others. JSON in on stdin, JSON out."""

from __future__ import annotations

from dataclasses import asdict
import json
import subprocess
import sys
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


def window(command: str, autostart: bool) -> tuple[Any, Any, dict[str, Any]]:
    """The window, its button, and the answer: empty until the button took a good command."""
    import tkinter as tk
    from tkinter import ttk

    root = tk.Tk()
    root.title(TITLE)
    root.resizable(False, False)
    answer: dict[str, Any] = {}
    frame = ttk.Frame(root, padding=16)
    frame.grid()
    ttk.Label(
        frame,
        text="This computer runs jobs for another VideoForge, the hub. Its own page and queue are off meanwhile.\n\n"
        "On the hub, open Settings > Nodes > Add node, copy the command it shows, and paste it here.",
        wraplength=520,
    ).grid(sticky="w")
    box = tk.Text(frame, width=72, height=4, wrap="char", undo=True)
    box.grid(pady=(12, 0), sticky="we")
    if not command:
        try:
            copied = root.clipboard_get()
        except tk.TclError:  # empty, or not text
            copied = ""
        command = copied.strip() if "--hub" in copied and "--key" in copied else ""
    box.insert("1.0", command)
    problem = ttk.Label(frame, foreground="#b91c1c", wraplength=520)
    problem.grid(sticky="w", pady=(6, 0))
    login = tk.BooleanVar(root, autostart)
    ttk.Checkbutton(frame, text="Start when I log in to Windows", variable=login).grid(sticky="w", pady=(4, 0))
    buttons = ttk.Frame(frame)
    buttons.grid(sticky="e", pady=(12, 0))

    def run() -> None:
        try:
            node = parse_command(box.get("1.0", "end"))
        except ValueError as ex:
            problem.configure(text=str(ex))
            box.focus_set()
            return
        answer.update(node=asdict(node), autostart=login.get())
        root.destroy()

    button = ttk.Button(buttons, text="Run as a node", command=run)
    button.grid(row=0, column=0, padx=(0, 8))
    ttk.Button(buttons, text="Cancel", command=root.destroy).grid(row=0, column=1)
    root.bind("<Escape>", lambda _: root.destroy())

    # Tab goes on to the next control: the box is one field, not an editor
    def next_control(_: Any) -> str:
        if following := box.tk_focusNext():
            following.focus_set()
        return "break"

    box.bind("<Tab>", next_control)
    root.attributes("-topmost", True)  # a tray click doesn't bring a new process's window forward
    box.focus_force()
    return root, button, answer


def main() -> int:
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # sharp text on a scaled screen
        except (AttributeError, OSError):
            pass
    said = json.loads(sys.stdin.read() or "{}")
    root, _, answer = window(said.get("command", ""), bool(said.get("autostart", True)))
    root.mainloop()
    if answer:
        print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
