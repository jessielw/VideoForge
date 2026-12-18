"""The folders picked from most recently in any Browse (newest first), for the file browser's Recent menu.
Machine-local like last_dir: not in configuration exports."""

from typing import Any

KEY = "recent_dirs"
MAX = 12


def clean(value: Any) -> list[str]:
    """A list of folder paths from a request or storage, newest first: duplicates (by case) collapse, capped."""
    if not isinstance(value, list):
        raise ValueError("recent_dirs: expected a list of folder paths")
    seen: set[str] = set()
    out: list[str] = []
    for path in value:
        if not isinstance(path, str) or not path.strip() or path.lower() in seen:
            continue
        seen.add(path.lower())
        out.append(path)
    return out[:MAX]


def remember(folders: list[str], path: str) -> list[str]:
    """The list with `path` used now: moved (or added) to the front."""
    return clean([path, *folders])
