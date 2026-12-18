"""Sorting subtitle tracks: the languages listed first (Settings -> Jobs -> Subtitle sort, English by
default) lead in that list's order, then the rest A-Z by language name or by title.

By language, a region sorts with its language (en-US as English). By title, a track with no title sorts
by its language name; a pinned language's tracks stay together and sort by title among themselves.
Tracks without a language go last. With `kinds`, one language's tracks go forced, full, SDH, commentary;
otherwise (and among equals) they keep their current order. The track editor's Sort, the queue's batch
Sort and a template's `subs.sort` all use this."""

from __future__ import annotations

from dataclasses import dataclass, field

from videoforge.core import lang
from videoforge.core.models import SubSort

SUBS_FIRST = ("en",)  # the languages first until the user sets theirs
MAX_SUBS_FIRST = 32
_UNKNOWN = {"", "und", "mis", "mul", "zxx"}


@dataclass(slots=True)
class SortPrefs:
    """Settings' side of the sort: the languages first, and whether a language's tracks go by kind."""

    first: list[str] = field(default_factory=lambda: list(SUBS_FIRST))
    kinds: bool = False


@dataclass(slots=True)
class SortItem:
    key: str  # track key
    language: str  # as it will be written
    title: str  # likewise
    forced: bool = False
    hearing_impaired: bool = False
    commentary: bool = False

    @property
    def kind(self) -> int:
        """Forced 0, full 1, SDH 2, commentary 3 (commentary wins: an SDH commentary is a commentary)."""
        return 3 if self.commentary else 0 if self.forced else 2 if self.hearing_impaired else 1


def language_matches(language: str, wanted: str) -> bool:
    """A listed language against a track's: "en" takes en-US too; a region or script ("es-419") only itself."""
    w = lang.normalize(wanted.strip()) if wanted.strip() else ""
    if not w:
        return False
    t = lang.normalize(language.strip()) if language.strip() else ""
    return t.lower() == w.lower() if "-" in w else t.split("-")[0].lower() == w.split("-")[0].lower()


def language_name(language: str) -> str:
    """The name a track sorts by: its language without region or script ("English" for en-US)."""
    from videoforge.core.template import sub_title  # its names: Cantonese is yue's, not Chinese

    tag = lang.normalize(language.strip()) if language.strip() else "und"
    return sub_title(tag.split("-")[0])


def unknown(language: str) -> bool:
    return (lang.normalize(language.strip()) if language.strip() else "").lower() in _UNKNOWN


def load_first(value: object) -> list[str]:
    """Languages first as saved or sent: trimmed, without repeats, at most MAX_SUBS_FIRST; others dropped."""
    out: list[str] = []
    for tag in value if isinstance(value, list) else []:
        if isinstance(tag, str) and tag.strip() and tag.strip().lower() not in {t.lower() for t in out}:
            out.append(tag.strip())
    return out[:MAX_SUBS_FIRST]


def sort_subs(items: list[SortItem], by: SubSort, prefs: SortPrefs) -> list[str]:
    """The items' keys in sorted order (by RULES: as given)."""
    if by is SubSort.RULES:
        return [i.key for i in items]
    pins = [w for w in prefs.first if w.strip()]

    def rank(pos: int, item: SortItem) -> tuple:
        pin = next((n for n, w in enumerate(pins) if language_matches(item.language, w)), len(pins))
        kind = item.kind if prefs.kinds else 0
        name = language_name(item.language).casefold()
        title = item.title.strip().casefold() or name
        if by is SubSort.LANGUAGE:
            return (pin, unknown(item.language), name, kind, "", pos)
        if pin < len(pins):  # a pinned language's tracks stay together, by kind, then title
            return (pin, False, "", kind, title, pos)
        return (pin, unknown(item.language), title, kind, "", pos)

    return [item.key for _, item in sorted(enumerate(items), key=lambda p: rank(*p))]
