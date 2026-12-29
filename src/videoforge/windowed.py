"""VideoForge without a console (VideoForge.exe, pythonw): what it would have printed is shown in a box when it
ends with an error, such as a mistyped option, or was only asked to print something (--help)."""

from __future__ import annotations

import io
import sys
import traceback

from videoforge import main

KEPT = 3000  # characters, the last ones: a box has no scroll bar


class _Tail(io.TextIOBase):
    """Text written to it, without what no longer fits the box: VideoForge can run for weeks."""

    text = ""

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        self.text = (self.text + s)[-KEPT:]
        return len(s)


def run() -> int:
    """main(), and its exit code."""
    if sys.platform != "win32" or sys.stdout is not None or sys.stderr is not None:
        return main()
    said = _Tail()
    sys.stdout = sys.stderr = said
    asked = False
    try:
        code = main()
    except SystemExit as ex:  # argparse: a bad option, or --help
        code = ex.code if isinstance(ex.code, int) else int(ex.code is not None)
        if isinstance(ex.code, str):
            said.write(ex.code)
        asked = True
    except Exception:
        said.write(traceback.format_exc())
        code = 1
    finally:
        sys.stdout = sys.stderr = None
    if code or asked:
        from videoforge.tray import say

        say(said.text.strip() or f"VideoForge ended with an error (exit code {code}). Its log may say why.")
    return code
