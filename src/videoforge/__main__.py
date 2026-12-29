"""`python -m videoforge`: the same as the `videoforge` command (the portable build's launcher runs this)."""

from videoforge.windowed import run

if __name__ == "__main__":
    raise SystemExit(run())
