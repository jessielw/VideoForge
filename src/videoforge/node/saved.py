"""The hub this computer runs jobs for, kept for the tray (`node --tray`): <data dir>/node/settings.json, with the
key in it, so it's private like auth.json."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
import json
import logging
import os
from pathlib import Path
import re

from videoforge.node.protocol import split_key

logger = logging.getLogger(__name__)


@dataclass
class NodeSettings:
    hub: str = ""
    key: str = ""
    name: str = ""
    work_dir: str = ""
    cache_dir: str = ""
    on: bool = True  # VideoForge.exe starts as this node; False: as itself, and this waits to be used again

    def problem(self) -> str:
        if not re.fullmatch(r"https?://[^/\s?#@]+/?", self.hub):
            return "--hub is the address of your VideoForge, e.g. http://192.168.1.10:8765"
        if split_key(self.key) is None:
            return "--key is the node's key: add a node in VideoForge (Settings, Nodes) to get one"
        return ""

    def command(self) -> str:
        """The command it was read from, as the hub shows it."""
        said = [("hub", self.hub), ("key", self.key), ("name", self.name.replace('"', ""))]
        said += [("work-dir", self.work_dir), ("cache-dir", self.cache_dir)]
        return "videoforge node " + " ".join(
            f'--{option} "{value}"' if option not in ("hub", "key") else f"--{option} {value}"
            for option, value in said
            if value
        )


def parse_command(text: str) -> NodeSettings:
    """The command the hub shows, pasted: whatever starts it (videoforge, .\\videoforge.cmd, uv run ...) is skipped.
    ValueError says what's wrong with it."""
    given: dict[str, str] = {}
    # Quoted or plain values; a backslash is a Windows path's, never an escape
    for option, quoted, plain in re.findall(r'(?:^|\s)--([a-z-]+)(?:=|\s+)(?:"([^"]*)"|([^\s"]+))', text):
        given[option.replace("-", "_")] = (quoted or plain).strip()
    known = {f.name for f in fields(NodeSettings)} - {"on"}
    if unknown := sorted(set(given) - known):
        raise ValueError(f"--{unknown[0].replace('_', '-')} can't be used here")
    if not given:
        raise ValueError("Paste the whole command that the hub shows after Add node")
    settings = replace(NodeSettings(), **given)
    if problem := settings.problem():
        raise ValueError(problem)
    return settings


def _path(data_dir: Path) -> Path:
    return data_dir / "node" / "settings.json"


def load(data_dir: Path) -> NodeSettings | None:
    """None when there's none, or it can't be used."""
    try:
        data = json.loads(_path(data_dir).read_text(encoding="utf-8"))
        settings = NodeSettings(**{f.name: data[f.name] for f in fields(NodeSettings) if f.name in data})
        return None if settings.problem() else settings
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError) as ex:
        logger.warning("The saved node can't be read: %s", ex)
        return None


def save(data_dir: Path, settings: NodeSettings) -> None:
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    if os.name != "nt":
        tmp.chmod(0o600)
    tmp.replace(path)
