"""Plugins that ship with VideoForge. They load like any other (Settings → Plugins can switch one off);
a plugin folder with the same id takes the id first.

MANIFESTS declares their settings, as a folder plugin's videoforge-plugin.toml does, so Settings →
Plugins shows a form for them without importing their code."""

from videoforge.plugins.manifest import Manifest, Setting

MANIFESTS: dict[str, Manifest] = {
    "frameforge": Manifest(
        id="frameforge",
        module="frameforge",
        name="FrameForge indexes",
        version="1.0",
        description=(
            "After a job is done, writes L-SMASH Works indexes of its source and encode into the work folder, "
            "so FrameForge can compare them without indexing them itself."
        ),
        settings=(
            Setting(
                key="index",
                label="Index jobs",
                type="choice",
                help=(
                    "off: none. first: only the lowest episode of each season in the source's folder (E01, or the "
                    "first one a pack has), and every movie. all: every done job. The indexes stay only while "
                    "the job's work folder does (Settings → Work folders)."
                ),
                default="off",
                choices=("off", "first", "all"),
            ),
        ),
    ),
}
