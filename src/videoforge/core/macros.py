"""Command templates: an argv written as text, with %name% macros filled in.

A template is split into arguments first, by the same Windows double-quote rules as the extra-arguments fields
(core/arguments.py), and the macros are filled in after: a path with spaces stays one argument, whatever it
holds. %% is a literal %. A macro whose value is a tuple (a list macro) must be a whole argument, and becomes
that many arguments, none for an empty one: `%filters%` is `-af <chain>` or nothing.

The macros themselves belong to what fills them in (execute/audio.py's audio_macros); this module knows none.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import re

from videoforge.core.arguments import split_args

MacroValue = str | tuple[str, ...]
_MACRO = re.compile(r"%%|%([A-Za-z_][A-Za-z0-9_:.\-]*)%")


@dataclass(frozen=True, slots=True)
class MacroDoc:
    """One macro, for the UI's list: its name (without the %s) and what it holds."""

    name: str
    help: str
    list: bool = False  # a list macro: a whole argument, which becomes 0..n arguments

    @property
    def token(self) -> str:
        return f"%{self.name}%"


def names(template: str) -> list[str]:
    """The macros a template uses, in order, once each."""
    found: dict[str, None] = {}
    for m in _MACRO.finditer(template):
        if m.group(1):
            found[m.group(1)] = None
    return list(found)


def unknown(template: str, known: Iterable[str]) -> list[str]:
    """The macros a template uses that aren't in known."""
    known = set(known)
    return [n for n in names(template) if n not in known and not _option_key(n)]


def _option_key(name: str) -> str:
    """The option key of an %opt:<key>% macro ("" for another): they're checked against the encode's options."""
    return name.partition(":")[2] if name.startswith("opt:") else ""


def expand(template: str, values: Mapping[str, MacroValue]) -> tuple[str, ...]:
    """The argv a template makes with these macro values. Raises ValueError for an unknown macro, a list macro
    inside a longer argument, an unclosed quote or an empty template."""
    try:
        words = split_args(template)
    except ValueError:
        raise ValueError("The command has an unclosed double quote") from None
    if not words:
        raise ValueError("The command is empty")
    out: list[str] = []
    for word in words:
        whole = _MACRO.fullmatch(word)
        if whole and whole.group(1):
            value = _value(whole.group(1), values)
            out.extend(value if isinstance(value, tuple) else (value,))
            continue

        def fill(m: re.Match[str], word: str = word) -> str:
            if not m.group(1):
                return "%"
            value = _value(m.group(1), values)
            if isinstance(value, tuple):
                raise ValueError(f"%{m.group(1)}% is a list of arguments: give it an argument of its own, not {word}")
            return value

        out.append(_MACRO.sub(fill, word))
    return tuple(out)


def fill(text: str, values: Mapping[str, MacroValue]) -> str:
    """The macros in one piece of text (not split into words, e.g. an ffmpeg filter). A list macro isn't allowed."""

    def one(m: re.Match[str]) -> str:
        if not m.group(1):
            return "%"
        value = _value(m.group(1), values)
        if isinstance(value, tuple):
            raise ValueError(f"%{m.group(1)}% is a list of arguments: it can't be used in {text}")
        return value

    return _MACRO.sub(one, text)


def _value(name: str, values: Mapping[str, MacroValue]) -> MacroValue:
    if name in values:
        return values[name]
    if key := _option_key(name):
        raise ValueError(f"%{name}%: this encoder has no option {key!r}")
    raise ValueError(f"Unknown macro %{name}%")
