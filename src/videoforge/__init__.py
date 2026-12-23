"""VideoForge: rule-based encode and mux job queue; each group's rules live in a rule set."""

from functools import cache
from hashlib import sha256
from pathlib import Path


def version() -> str:
    """The installed package's version ("unknown" when it isn't installed)."""
    try:
        from importlib.metadata import version as dist_version

        return dist_version("videoforge")
    except Exception:
        return "unknown"


@cache
def build() -> str:
    """The installed code's fingerprint, to tell two builds of one version apart. Read once, so it stays that of the
    code that's running."""
    return fingerprint(Path(__file__).parent)


def fingerprint(root: Path) -> str:
    """A hash of a package's code, the same on every system: line endings (a Windows checkout has CRLF) don't count."""
    digest = sha256()
    for path in sorted((p for p in root.rglob("*") if p.suffix in (".py", ".toml")), key=lambda p: p.as_posix()):
        data = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(f"{path.relative_to(root).as_posix()}\0{len(data)}\0".encode() + data)
    return digest.hexdigest()[:12]


def main() -> int:
    from videoforge.cli import main as cli_main

    return cli_main()
