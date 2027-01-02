"""Server settings: where it listens, where it keeps its data, what the folder browser may show."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import ipaddress
import os
from pathlib import Path
import string

from videoforge.core import custom_audio
from videoforge.core.actions import Action, load_actions
from videoforge.core.config import PROJECT_ROOT, AppConfig, app_data_dir, with_tools
from videoforge.core.custom_audio import CustomAudioEncoder
from videoforge.core.execute.control import Priority
from videoforge.core.naming import NamePolicy
from videoforge.core.notify import Destination, load_destinations
from videoforge.core.plan_io import from_json, to_json
from videoforge.core.subtitle_order import SUBS_FIRST, SortPrefs, load_first
from videoforge.core.video.metrics import Screen

MAX_PARALLEL_AUDIO = 8  # the Settings page's limit on audio encodes at once
X265_AVX512 = "x265_avx512"  # Store's installation-wide setting
WORK_ROOT = "work_root"  # Store's installation-wide work folder


def default_roots() -> list[Path]:
    """Every drive on Windows (incl. mapped network drives), / elsewhere."""
    if os.name == "nt":
        return [Path(f"{d}:\\") for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    return [Path("/")]


@dataclass(slots=True)
class ServerSettings:
    host: str = "127.0.0.1"  # one user, this machine: the login is optional, so don't listen beyond it by default
    port: int = 8765
    data_dir: Path = field(default_factory=app_data_dir)  # videoforge.db, logs, kept job records, plugins
    roots: list[Path] = field(default_factory=default_roots)  # what the folder browser offers
    frontend_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "frontend" / "dist")
    probe_workers: int = 2  # concurrent probes (sources are often on a network share)
    allowed_hosts: list[str] = field(default_factory=list)  # extra exact hostnames, without ports
    allowed_origins: list[str] = field(default_factory=list)  # proxy/dev origins when Host is rewritten
    plugin_management: bool | None = None  # None: enable only for a loopback binding; never part of a backup

    @property
    def is_loopback(self) -> bool:
        if self.host == "localhost":
            return True
        try:
            return ipaddress.ip_address(self.host).is_loopback
        except ValueError:
            return False

    @property
    def can_manage_plugins(self) -> bool:
        return self.is_loopback if self.plugin_management is None else self.plugin_management

    @property
    def db_path(self) -> Path:
        return self.data_dir / "videoforge.db"

    @property
    def records_dir(self) -> Path:
        """Job records and logs kept from deleted work folders (workdir.keep_records)."""
        return self.data_dir / "records"

    @property
    def plugins_dir(self) -> Path:
        """A folder per plugin (plugins/loader.py)."""
        return self.data_dir / "plugins"

    @property
    def plugin_data_dir(self) -> Path:
        """A folder per plugin for its own files (PluginContext.data_dir)."""
        return self.data_dir / "plugin-data"


@dataclass(slots=True)
class Appearance:
    """How the page looks. The page knows the choices (frontend/src/lib/appearance.ts) and shows its default for
    one it doesn't."""

    mode: str = "system"  # light, dark or system
    palette: str = "gold"
    radius: str = "default"
    density: str = "default"
    accent: str | None = None  # "#rrggbb"; None = the palette's own
    oled: bool = False


@dataclass(slots=True)
class SavedSettings:
    """What the Settings page changed, kept in the store and layered over videoforge.toml at startup.
    Anything left out (an empty value) falls back to the toml / the defaults."""

    tools: dict[str, str] = field(default_factory=dict)  # Tools field -> path
    roots: list[str] | None = None  # folder-browser roots; None = every drive
    rule_set: str | None = None  # default rule set for new jobs
    index_waits_for_disk: bool = True  # batch indexing holds a job back while an encode reads its disk
    notifications: list[Destination] = field(default_factory=list)  # where job and queue news goes
    actions: list[Action] = field(default_factory=list)  # what runs after a job ends or the queue finishes
    disabled_plugins: list[str] = field(default_factory=list)  # plugin ids not loaded on the next start
    parallel_audio: int | None = None  # audio encodes alongside the video; None = videoforge.toml's
    delete_work_dir: bool | None = None  # delete a done job's work folder; None = videoforge.toml's
    encoder_priority: Priority | None = None  # the video encode's process priority; None = videoforge.toml's
    tool_priority: Priority | None = None  # every other tool's; None = videoforge.toml's
    plugin_settings: dict[str, dict] = field(default_factory=dict)
    sample_quality: bool = False  # a test encode measures its quality (SSIMULACRA2, XPSNR, CVVDP) after it
    auto_index: bool = True  # a new job is put in the index lane as soon as it's probed
    auto_crop: bool = True  # ... and its crop detected (which indexes it first)
    index_during_video: bool = True  # index_waits_for_disk lets a job go while the encode is only encoding video
    naming: dict[str, NamePolicy] = field(default_factory=dict)  # rule set id -> the name template's switches
    custom_audio: list[CustomAudioEncoder] = field(default_factory=list)  # the user's own audio encoders
    # the track editor's subtitle sort puts these languages first, in this order ("en" takes en-US too)
    subs_first: list[str] = field(default_factory=lambda: list(SUBS_FIRST))
    subs_kinds: bool = False  # ... and goes forced, full, SDH, commentary within a language
    appearance: Appearance | None = None  # None = never chosen in this profile
    cvvdp_gpu: str = ""  # the GPU quality scores measure CVVDP on, by name; "" = the fastest
    cvvdp_screen: Screen = Screen.MONITOR  # what CVVDP looks at the picture on

    @classmethod
    def load(cls, store) -> SavedSettings:
        tools = store.get_setting("tools") or {}
        return cls(
            {k: v for k, v in tools.items() if isinstance(v, str) and v},
            store.get_setting("roots"),
            store.get_setting("rule_set"),
            bool(store.get_setting("index_waits_for_disk", True)),
            load_destinations(store.get_setting("notifications") or []),
            load_actions(store.get_setting("actions") or []),
            [str(i) for i in store.get_setting("disabled_plugins") or []],
            store.get_setting("parallel_audio"),
            store.get_setting("delete_work_dir"),
            _priority(store.get_setting("encoder_priority")),
            _priority(store.get_setting("tool_priority")),
            store.get_setting("plugin_settings") or {},
            bool(store.get_setting("sample_quality", False)),
            auto_index=bool(store.get_setting("auto_index", True)),
            auto_crop=bool(store.get_setting("auto_crop", True)),
            index_during_video=bool(store.get_setting("index_during_video", True)),
            naming=load_naming(store.get_setting("naming")),
            custom_audio=custom_audio.load(store.get_setting("custom_audio")),
            subs_first=load_first(store.get_setting("subs_first", list(SUBS_FIRST))),
            subs_kinds=bool(store.get_setting("subs_kinds", False)),
            appearance=from_json(Appearance | None, store.get_setting("appearance")),
            cvvdp_gpu=str(store.get_setting("cvvdp_gpu") or ""),
            cvvdp_screen=Screen(store.get_setting("cvvdp_screen") or Screen.MONITOR),
        )

    @property
    def sub_sort(self) -> SortPrefs:
        return SortPrefs(list(self.subs_first), self.subs_kinds)

    def save(self, store) -> None:
        store.set_settings(to_json(self))

    def app_config(self, base: AppConfig, rule_set: str, *, x265_avx512: bool = False) -> AppConfig:
        """base (videoforge.toml) with these settings over it."""
        cfg = replace(with_tools(base, self.tools), rule_set=rule_set, x265_avx512=x265_avx512)
        if self.parallel_audio is not None:
            cfg = replace(cfg, parallel_audio=self.parallel_audio)
        if self.delete_work_dir is not None:
            cfg = replace(cfg, delete_work_dir=self.delete_work_dir)
        if self.encoder_priority is not None:
            cfg = replace(cfg, encoder_priority=self.encoder_priority)
        if self.tool_priority is not None:
            cfg = replace(cfg, tool_priority=self.tool_priority)
        return cfg


def installed_config(settings: ServerSettings) -> AppConfig:
    """What this machine's own VideoForge runs with (its tools and plugins), for a node: videoforge.toml, with its
    Settings page's changes when it has been used. Loads its rule sets and VapourSynth plugins too."""
    from videoforge.core.config import load_app_config
    from videoforge.core.video import vs as vsx
    from videoforge.rule_sets import use_folder
    from videoforge.server.store import Store

    app, saved = load_app_config(), SavedSettings()
    if settings.db_path.is_file():
        store = Store(settings.db_path)
        try:
            if base := store.get_setting("configuration_base"):
                app = from_json(AppConfig, base)
            saved = SavedSettings.load(store)
            app = saved.app_config(app, app.rule_set or "", x265_avx512=store.get_global(X265_AVX512) is True)
        finally:
            store.close()
    use_folder(settings.plugins_dir, saved.disabled_plugins)
    vsx.configure(app.tools.vs_plugins)
    vsx.ensure_vspipe(app.tools.vspipe)
    return app


def load_naming(value: object) -> dict[str, NamePolicy]:
    """Saved naming policies; a broken one (hand-edited, or from a newer version) is left out."""
    out: dict[str, NamePolicy] = {}
    for rule_set, policy in (value if isinstance(value, dict) else {}).items():
        try:
            out[str(rule_set)] = from_json(NamePolicy, policy)
        except (ValueError, TypeError, KeyError):
            continue
    return out


def _priority(value: object) -> Priority | None:
    return Priority(value) if value in tuple(Priority) else None
