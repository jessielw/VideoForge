"""Custom audio encoders: the user's own encodes, written as command templates with macros.

One is saved in the server's settings and offered beside the built-in encodes (execute.audio.ENCODES), as the
action "custom:<id>" (models.AudioAction.custom). Its commands are filled in by execute.audio.audio_macros:
`%ffmpeg% -i %source% -map 0:a:%track% %filters% -c:a flac -sample_fmt s32 %output%`. Two commands are piped,
the first one's stdout into the second (ffmpeg | an encoder reading stdin). The mux applies the source delay.

Each command starts with a tool macro (%ffmpeg%, %qaac%, %opusenc%, %deezy%): the tool set in Settings › Tools.
Any other program needs videoforge.toml's `[actions] commands = true`, the same switch as the command actions:
the server may be reachable by others, who must not run a program of their choosing on it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
import re

from videoforge.core.arguments import split_args
from videoforge.core.config import in_tools_dir, tools_dir
from videoforge.core.execute.audio import (
    ALL_LAYOUTS,
    AUDIO_MACROS,
    NORMALIZE_OPTIONS,
    AudioEncode,
    EncodeOption,
    set_custom_encodes,
)
from videoforge.core.macros import names, unknown
from videoforge.core.models import CUSTOM_ENCODER_ID, AudioAction, AudioCodec, Layout
from videoforge.core.plan_io import from_json, to_json

TOOL_MACROS = ("ffmpeg", "qaac", "opusenc", "deezy")  # each a Tools field
MAX_COMMANDS = 2
_OPTION_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
_SUFFIX = re.compile(r"\.[A-Za-z0-9]{1,8}")
_RESERVED_KEYS = frozenset(o.key for o in NORMALIZE_OPTIONS)


@dataclass(slots=True)
class CustomOption:
    """A setting of a custom encoder, shown in the track's Settings and filled in as %opt:<key>%."""

    key: str
    label: str
    default: str = ""
    choices: list[str] = field(default_factory=list)  # a pick list when set; free text otherwise
    help: str = ""

    def encode_option(self) -> EncodeOption:
        return EncodeOption(self.key, self.label, self.default, tuple((c, c) for c in self.choices), help=self.help)


@dataclass(slots=True)
class CustomAudioEncoder:
    id: str  # "custom:<id>" is its action
    label: str
    codec: AudioCodec  # what it makes: the mux and the names use it
    suffix: str  # of the file it writes, e.g. ".flac"
    commands: list[str]  # 1, or 2 piped
    layouts: list[str] = field(default_factory=lambda: [str(lay) for lay in ALL_LAYOUTS])
    bitrate: int | None = None  # the default kb/s; None: it takes no bitrate (lossless, or its own quality mode)
    bitrate_min: int = 8
    bitrate_max: int = 2048
    options: list[CustomOption] = field(default_factory=list)
    normalize: bool = False  # offers Normalize (peak, loudness, dynamic), applied in %filters%
    filter: str = ""  # its own ffmpeg filter (macros allowed), last in %filters%: e.g. a dither to 16-bit

    @property
    def action(self) -> AudioAction:
        return AudioAction.custom(self.id)

    def problems(self, *, allow_commands: bool = False) -> list[str]:
        """What keeps it from being used ([] when it can be)."""
        out = []
        if not CUSTOM_ENCODER_ID.fullmatch(self.id):
            out.append("The id is 1 to 48 lower-case letters, digits, - and _, starting with a letter or digit")
        if not self.label.strip():
            out.append("Give it a name")
        if not _SUFFIX.fullmatch(self.suffix):
            out.append("The file extension is a dot and 1 to 8 letters or digits, e.g. .flac")
        known = {str(lay) for lay in ALL_LAYOUTS}
        if not self.layouts:
            out.append("Choose at least one channel layout")
        if bad := [lay for lay in self.layouts if lay not in known]:
            out.append(f"Unknown layouts: {', '.join(bad)} (it takes {', '.join(sorted(known))})")
        if self.bitrate is not None and not (0 < self.bitrate_min <= self.bitrate <= self.bitrate_max):
            out.append("The default bitrate must be within its range, and the range above 0")
        keys = [o.key for o in self.options]
        for o in self.options:
            if not _OPTION_KEY.fullmatch(o.key):
                out.append(f"Option key {o.key!r}: lower-case letters, digits and _, starting with a letter")
            if o.key in _RESERVED_KEYS:
                out.append(f"Option key {o.key!r} is Normalize's")
            if not o.label.strip():
                out.append(f"Option {o.key!r} needs a name")
            if o.choices and o.default not in o.choices:
                out.append(f"Option {o.key!r}: its default must be one of its choices")
        if dupes := sorted({k for k in keys if keys.count(k) > 1}):
            out.append(f"Option keys used twice: {', '.join(dupes)}")
        if not 1 <= len(self.commands) <= MAX_COMMANDS:
            out.append("Write one command, or two to pipe the first into the second")
        macros = [d.name for d in AUDIO_MACROS] + [f"opt:{k}" for k in keys]
        macros += [f"opt:{o.key}" for o in NORMALIZE_OPTIONS] if self.normalize else []
        for n, command in enumerate(self.commands, 1):
            where = f"Command {n}" if len(self.commands) > 1 else "The command"
            try:
                words = split_args(command)
            except ValueError:
                out.append(f"{where} has an unclosed double quote")
                continue
            if not words:
                out.append(f"{where} is empty")
                continue
            if bad := unknown(command, macros):
                out.append(f"{where} uses unknown macros: {', '.join(f'%{b}%' for b in bad)}")
            options = [n.removeprefix("opt:") for n in re.findall(r"%(opt:[^%]*)%", command)]
            if missing := [k for k in options if f"opt:{k}" not in macros]:
                out.append(f"{where} uses options it doesn't have: {', '.join(missing)}")
            if not allow_commands and not program_allowed(words[0]):
                out.append(
                    f"{where} must start with a tool ({', '.join(f'%{t}%' for t in TOOL_MACROS)}) or a program in "
                    "%tools_dir%. Another program needs `[actions] commands = true` in videoforge.toml"
                )
        if bad := [n for n in unknown(self.filter, macros) if n not in ("filters", "af")]:
            out.append(f"The filter uses unknown macros: {', '.join(f'%{b}%' for b in bad)}")
        if any(f"%{n}%" in self.filter for n in ("filters", "af")):
            out.append("The filter can't use %filters% or %af%: it is part of them")
        if self.filter.strip() and not any("%filters%" in c or "%af%" in c for c in self.commands):
            out.append("A filter needs %filters% (or %af%) in a command, where it goes")
        if self.commands and not any("%output%" in c for c in self.commands):
            out.append("A command must write %output%: the file the job muxes")
        return out

    def encode(self) -> AudioEncode:
        """It as an AudioEncode, the shape every built-in one has."""
        tools = tuple(t for t in TOOL_MACROS if any(f"%{t}%" in c for c in self.commands))
        return AudioEncode(
            self.action,
            self.label.strip(),
            self.codec,
            self.suffix,
            tuple(Layout.parse(lay) for lay in self.layouts),
            tools,
            bitrates=None if self.bitrate is None else {2: self.bitrate},
            bitrate_range=None if self.bitrate is None else (self.bitrate_min, self.bitrate_max),
            options=(
                *(o.encode_option() for o in self.options),
                *(NORMALIZE_OPTIONS if self.normalize else ()),
            ),
            templates=tuple(self.commands),
            filter=self.filter.strip(),
        )

    def to_json(self) -> dict:
        return to_json(self)

    @staticmethod
    def from_json(data: object) -> CustomAudioEncoder:
        if not isinstance(data, dict):
            raise ValueError("A custom audio encoder is an object")
        try:
            enc = from_json(CustomAudioEncoder, data)
        except (KeyError, TypeError) as e:
            raise ValueError(f"A custom audio encoder is missing {e}") from None
        return replace(enc, id=str(enc.id).strip(), suffix=str(enc.suffix).strip())


def program_allowed(word: str) -> bool:
    """True when a command's first word runs a tool, or a program in the tools folder (%tools_dir%\\sox\\sox.exe):
    the programs a command may run without `[actions] commands = true`. Another macro in a tools-folder path
    isn't allowed, since its value could lead out of the folder."""
    if word in {f"%{t}%" for t in TOOL_MACROS}:
        return True
    rest = word.removeprefix("%tools_dir%")
    return rest != word and not names(rest) and "%" not in rest and in_tools_dir(str(tools_dir()) + rest)


def load(value: object) -> list[CustomAudioEncoder]:
    """Saved custom encoders; a broken one (hand-edited, or from a newer version) is left out."""
    out = []
    for item in value if isinstance(value, list) else []:
        try:
            out.append(CustomAudioEncoder.from_json(item))
        except ValueError:
            continue
    return out


def check(encoders: Iterable[CustomAudioEncoder], *, allow_commands: bool = False) -> list[str]:
    """Every problem with a list of custom encoders, each named; [] when they can all be saved."""
    out, ids = [], []
    for e in encoders:
        name = e.label.strip() or e.id or "A custom encoder"
        out += [f"{name}: {p}" for p in e.problems(allow_commands=allow_commands)]
        if e.id in ids:
            out.append(f"{name}: another custom encoder has the id {e.id!r}")
        ids.append(e.id)
    return out


def register(encoders: Iterable[CustomAudioEncoder], *, allow_commands: bool = False) -> None:
    """Offer these custom encoders beside the built-in ones (execute.audio.ENCODES). One with a problem is left
    out, so a plan that names it is blocked (e.g. one running another program once [actions] commands is off)."""
    set_custom_encodes(e.encode() for e in encoders if not e.problems(allow_commands=allow_commands))
