"""Covers the user saved on this computer, matched to the games of the library.

For sites a tool can't download from: the pictures are saved with a browser
into a folder, and that folder is given with ``--import-covers``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from .gametdb import GameTDB, TdbGame, TdbMatch
from .images import ImageProblem, picture_size
from .names import clean_title, words

PICTURE_ENDINGS = (".jpg", ".jpeg", ".png", ".webp")

_TITLE_ID_RE = re.compile(r"(?<![0-9a-f])0[0-9a-f]{15}(?![0-9a-f])", re.IGNORECASE)
_DISC_PLATFORM = r"(?:(?:nintendo )?(?:wii|gamecube|game cube)|gcn?|ngc)"
_SWITCH_PLATFORM = r"(?:(?:nintendo )?switch(?: 2)?|nsw2?|ns2?|sw2?)"
_PLATFORM = rf"(?:{_SWITCH_PLATFORM}|{_DISC_PLATFORM})"
_DISC_WORD_RE = re.compile(rf"\b{_DISC_PLATFORM}\b")
_SWITCH_WORD_RE = re.compile(rf"\b{_SWITCH_PLATFORM}\b")
_BEFORE_RE = re.compile(rf"^{_PLATFORM} ")
_AFTER_RE = re.compile(
    rf" (?:{_PLATFORM}|covers?|front|full|wrap|case|box|boxart|art|artwork|insert|scan|hq"
    r"|usa?|na|eur?|europe|uk|jpn?|japan|au|pal|ntsc)$"
)


@dataclass
class LibraryGame:
    """A game pictures can be for: ``key`` is the caller's, the rest is what it is known by."""

    key: str
    title_id: str
    code: str
    names: list[str]
    console: str = ""  # "GameCube", "Wii", or "" for the Switch


@dataclass
class ImportedCover:
    path: Path
    key: str
    kind: str  # "wrap" or "front"
    exact: bool
    pixels: int


@dataclass
class ImportPlan:
    pictures: int = 0
    covers: dict[str, dict[str, ImportedCover]] = field(default_factory=dict)  # key -> kind -> picture
    problems: list[str] = field(default_factory=list)


def find_pictures(folder: Path, *, leave_out: Iterable[Path] = ()) -> list[Path]:
    """Pictures in ``folder`` and the folders in it, but for those in ``leave_out``."""
    skipped = {path.resolve() for path in leave_out}
    found: list[Path] = []
    for here, dirs, files in os.walk(folder):
        at = Path(here)
        if at.resolve() in skipped:
            dirs.clear()
            continue
        dirs[:] = sorted(name for name in dirs if not name.startswith("."))
        found.extend(at / name for name in sorted(files) if name.lower().endswith(PICTURE_ENDINGS) and not name.startswith("."))
    return found


def picture_kind(width: int, height: int) -> str:
    """"wrap" (1294x1000; scans are often wider), "front" (615x1000 or near), or '' for another shape."""
    ratio = width / height if height else 0
    if 1.15 <= ratio <= 1.6:
        return "wrap"
    return "front" if 0.55 <= ratio <= 0.8 else ""


def names_in(stem: str) -> list[str]:
    """What game a picture's name may name: as it is, and with one more "nsw_", "_us", "_cover"... off each time.

    Each step counts: "ns2_nintendo_switch_sports_resort_us" is Nintendo Switch Sports Resort's.
    """
    name = " ".join(words(clean_title(stem)))
    ends = [name]
    while _AFTER_RE.search(ends[-1]):
        ends.append(_AFTER_RE.sub("", ends[-1]))
    found = [stem]
    for name in ends:
        found.append(name)
        while _BEFORE_RE.search(name):
            name = _BEFORE_RE.sub("", name)
            found.append(name)
    return list(dict.fromkeys(found))


def plan_import(pictures: list[Path], library: list[LibraryGame]) -> ImportPlan:
    """Which picture is which game's. Of several for one game and kind, the largest."""
    plan = ImportPlan(pictures=len(pictures))
    by_id = {game.title_id.lower(): game.key for game in library if game.title_id}
    by_code = {game.code.upper(): game.key for game in library if game.code}
    # The names are compared as GameTDB's are: the library as such a list, a game's place in it its code.
    def list_of(wanted: Callable[[LibraryGame], bool]) -> GameTDB:
        return GameTDB([
            TdbGame(code=f"{place}A", raw_name=game.names[0], locales={str(k): {"title": name} for k, name in enumerate(game.names)})
            for place, game in enumerate(library) if game.names and wanted(game)
        ])

    every = list_of(lambda game: True)
    # (a game can be there for two consoles: "gc_resident_evil_4_us" is the GameCube's)
    discs, switch = list_of(lambda game: bool(game.console)), list_of(lambda game: not game.console)

    def match(stem: str) -> TdbMatch | None:
        tried = names_in(stem)
        name = " ".join(words(clean_title(stem)))
        own = discs if _DISC_WORD_RE.search(name) else switch if _SWITCH_WORD_RE.search(name) else None
        return (own.match(tried) if own is not None else None) or every.match(tried)

    for path in pictures:
        exact = True
        title_id = _TITLE_ID_RE.search(path.stem)
        if title_id:
            key = by_id.get(title_id.group(0).lower(), "")
        else:
            key = by_code.get(path.stem.strip().upper(), "")
            if not key:
                found = match(path.stem)
                if found:
                    key, exact = library[int(found.code[:-1])].key, found.exact
        if not key:
            plan.problems.append(f"{path.name}: no game of this library goes by that name")
            continue
        try:
            width, height = picture_size(path)
        except ImageProblem as exc:
            plan.problems.append(f"{path.name}: {exc}")
            continue
        kind = picture_kind(width, height)
        if not kind:
            plan.problems.append(f"{path.name}: {width}x{height} is neither the shape of a case wrap nor of a front cover")
            continue
        cover = ImportedCover(path=path, key=key, kind=kind, exact=exact, pixels=width * height)
        kinds = plan.covers.setdefault(key, {})
        other = kinds.get(kind)
        if other is None:
            kinds[kind] = cover
            continue
        better, worse = (cover, other) if (cover.exact, cover.pixels) > (other.exact, other.pixels) else (other, cover)
        kinds[kind] = better
        plan.problems.append(f"{worse.path.name}: not used, {better.path.name} is the same game's")
    return plan
