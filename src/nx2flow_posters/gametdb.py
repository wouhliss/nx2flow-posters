"""GameTDB's public Switch and Wii (with GameCube) databases: names, metadata and offline name index."""

from __future__ import annotations

import difflib
import html
import io
import math
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .http import HttpClient, NetworkError
from .names import clean_title, loose_words, match_key, numbers, without_edition, without_extras, words
from .nx2flow import atomic_write_bytes, atomic_write_text, read_settings

# (no LANG: with one, descriptions in other languages, and the Wii's games not in it, are left out)
GAMETDB_URL = "https://www.gametdb.com/switchtdb.zip"
GAMETDB_WII_URL = "https://www.gametdb.com/wiitdb.zip"
CACHE_MAX_AGE_DAYS = 7
_LANG_SUFFIX_RE = re.compile(r"\s*\([A-Z]{2}(?:,\s*[A-Z]{2})*\)\s*$")
_TRADEMARKS_RE = re.compile(r"[™®©℠]")


class GameTDBError(Exception):
    """The GameTDB list is neither downloadable nor cached."""


def menu_name_key(name: str) -> str:
    """Name matching exactly as nx2-flow's covers.cpp NameKey does it."""
    text = html.unescape(name)
    return "".join(ch.lower() for ch in text if ch.isascii() and ch.isalnum())


def _latin_key(name: str) -> str:
    """The menu's key, unless it dropped most of the name's letters ("Fit Boxing" of a Japanese title)."""
    key = menu_name_key(name)
    return key if len(key) * 2 > len(match_key(name)) else ""


def match_keys(name: str, *, articles: bool = True) -> list[str]:
    """Several sensible keys for a game name, most specific first.

    With ``articles``, also without a leading "The".
    """
    raw = _TRADEMARKS_RE.sub("", html.unescape(name)).strip()
    if not raw:
        return []
    variants = [raw, _LANG_SUFFIX_RE.sub("", raw)]
    # "&" is often written "and" on one side only.
    if "&" in raw:
        variants.append(raw.replace("&", " and "))
        variants.append(_LANG_SUFFIX_RE.sub("", raw).replace("&", " and "))
    out: list[str] = []
    for variant in variants:
        key = match_key(variant)
        if key and key not in out:
            out.append(key)
        if articles and key.startswith("the") and len(key) > 3:
            shorter = key[3:]
            if shorter not in out:
                out.append(shorter)
    return out


def clean_display_name(name: str) -> str:
    return _LANG_SUFFIX_RE.sub("", name).strip() or name.strip()


def iso_date(year: str, month: str = "", day: str = "") -> str:
    """'2017-03-03' when known, else '2017-03' or '2017' or ''."""
    year, month, day = year.strip(), month.strip(), day.strip()
    if not year:
        return ""
    parts = [year]
    if month:
        parts.append(month.zfill(2))
        if day:
            parts.append(day.zfill(2))
    return "-".join(parts)


@dataclass
class TdbGame:
    code: str
    raw_name: str
    type: str = ""
    region: str = ""
    languages: list[str] = field(default_factory=list)
    locales: dict[str, dict[str, str]] = field(default_factory=dict)
    developer: str = ""
    publisher: str = ""
    release_date: str = ""
    regional_dates: dict[str, str] = field(default_factory=dict)
    genres: list[str] = field(default_factory=list)
    players_input: str = ""
    players_wifi: str = ""
    modes: list[str] = field(default_factory=list)
    ratings: dict[str, str] = field(default_factory=dict)
    descriptors: dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str:
        english = self.locales.get("EN", {}).get("title", "").strip()
        if english:
            return english
        for locale in self.locales.values():
            title = locale.get("title", "").strip()
            if title:
                return title
        return clean_display_name(self.raw_name) or self.code

    def title_in(self, language: str) -> str:
        """The title in this language ("FR"), or '' when the list doesn't have it. ``title`` is what games are matched by."""
        return self.locales.get(language, {}).get("title", "").strip()

    @property
    def synopsis(self) -> str:
        english = self.locales.get("EN", {}).get("synopsis", "").strip()
        if english:
            return english
        for locale in self.locales.values():
            synopsis = locale.get("synopsis", "").strip()
            if synopsis:
                return synopsis
        return ""

    def metadata(self, language: str = "EN") -> dict[str, Any]:
        """JSON-serializable metadata shown/stored by the tool, in this language where the list has it."""
        return {
            "source": "GameTDB",
            "code": self.code,
            "title": self.title_in(language) or self.title,
            "name": self.raw_name,
            "type": self.type,
            "region": self.region,
            "languages": self.languages,
            "publisher": self.publisher,
            "developer": self.developer,
            "release_date": self.release_date,
            "regional_dates": self.regional_dates,
            "genres": self.genres,
            "players": {"input": self.players_input, "wifi": self.players_wifi},
            "modes": self.modes,
            "ratings": self.ratings,
            "descriptors": self.descriptors,
            "synopsis": self.locales.get(language, {}).get("synopsis", "").strip() or self.synopsis,
            "locales": self.locales,
        }


_CONTROL_BYTES_RE = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMPERSAND_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")
_GAME_NODE_RE = re.compile(r"<game\b(?![^>]*/>).*?</game>", re.S)


def _game_nodes(xml_bytes: bytes) -> list[ET.Element]:
    """The list's <game> elements. One malformed entry loses that entry, not the list."""
    try:
        return list(ET.fromstring(xml_bytes).iter("game"))
    except ET.ParseError as exc:
        error = exc
    text = _CONTROL_BYTES_RE.sub(b"", xml_bytes).decode("utf-8", errors="replace")
    nodes: list[ET.Element] = []
    for match in _GAME_NODE_RE.finditer(text):
        try:
            nodes.append(ET.fromstring(_BARE_AMPERSAND_RE.sub("&amp;", match.group(0))))
        except ET.ParseError:
            continue
    if not nodes:
        raise GameTDBError(f"GameTDB sent XML that could not be read: {error}") from error
    return nodes


def _parse_xml(xml_bytes: bytes) -> list[TdbGame]:
    games: list[TdbGame] = []
    for node in _game_nodes(xml_bytes):
        code = (node.findtext("id") or "").strip()
        if not code or not code.isalnum() or len(code) > 16:
            continue
        game = TdbGame(code=code, raw_name=(node.attrib.get("name") or "").strip())
        game.type = (node.findtext("type") or "").strip()
        game.region = (node.findtext("region") or "").strip()
        languages = (node.findtext("languages") or "").strip()
        game.languages = [part.strip() for part in languages.split(",") if part.strip()]
        game.developer = (node.findtext("developer") or "").strip()
        game.publisher = (node.findtext("publisher") or "").strip()
        genres = (node.findtext("genre") or "").strip()
        game.genres = [part.strip() for part in genres.split(",") if part.strip()]

        for child in node:
            tag = child.tag
            if tag == "locale":
                lang = (child.attrib.get("lang") or "").strip().upper()
                if not lang:
                    continue
                title = (child.findtext("title") or "").strip()
                synopsis = (child.findtext("synopsis") or "").strip()
                if title or synopsis:
                    existing = game.locales.setdefault(lang, {})
                    if title:
                        existing["title"] = title
                    if synopsis:
                        existing["synopsis"] = synopsis
            elif tag == "date":
                game.release_date = iso_date(
                    child.attrib.get("year", ""),
                    child.attrib.get("month", ""),
                    child.attrib.get("day", ""),
                )
            elif tag.startswith("date_"):
                value = iso_date(
                    child.attrib.get("year", ""),
                    child.attrib.get("month", ""),
                    child.attrib.get("day", ""),
                )
                if value:
                    game.regional_dates[tag[5:]] = value
            elif tag == "input":
                game.players_input = (child.attrib.get("players") or "").strip()
            elif tag == "wi-fi":
                game.players_wifi = (child.attrib.get("players") or "").strip()
            elif tag == "mode":
                game.modes = [key for key, value in child.attrib.items() if value.strip().lower() == "true"]
            elif tag.startswith("rating_"):
                value = (child.attrib.get("value") or child.text or "").strip()
                if value:
                    game.ratings[tag[7:]] = value
            elif tag.startswith("descriptor_"):
                value = (child.attrib.get("value") or child.text or "").strip()
                if value:
                    game.descriptors[tag[11:]] = value
        games.append(game)
    return games


def _is_disc_code(code: str) -> bool:
    """RMCE01 (a disc) or WALE (WiiWare); a Switch game's has five letters."""
    return len(code) in (4, 6)


def _code_rank(code: str) -> int:
    last = code[3] if _is_disc_code(code) else code[-1] if code else " "
    return {"A": 0, "E": 1, "P": 2}.get(last, 3)


def _is_typo(a: str, b: str) -> bool:
    """One letter more, less or other, or two swapped ("baseball" and "basketball" differ by more)."""
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    start = next((at for at, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    a, b = a[start:], b[start:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[:2][::-1] and a[2:] == b[2:])


@dataclass(frozen=True)
class TdbMatch:
    """A code found for a title, and how sure that is."""

    code: str
    exact: bool  # False: the names differ (edition, series name, a typo); worth a look.
    query: str = ""


@dataclass(frozen=True)
class _SearchTitle:
    key: str
    words: list[str]
    loose: tuple[str, ...]


class GameTDB:
    """A parsed GameTDB list with lookup indexes."""

    def __init__(self, games: list[TdbGame], *, version: str = "") -> None:
        self.games = games
        self.version = version
        self.by_code: dict[str, TdbGame] = {}
        self.match_index: dict[str, list[str]] = {}
        self.menu_index: dict[str, list[str]] = {}
        self._short_index: dict[str, list[str]] = {}  # Titles without their "The".
        self._loose_index: dict[str, list[str]] = {}
        self._edition_index: dict[str, list[str]] = {}
        self._search_rows: list[tuple[TdbGame, list[_SearchTitle]]] | None = None
        self._word_games: dict[str, int] = {}

        def add(index: dict[str, list[str]], key: str, code: str) -> None:
            if key:
                bucket = index.setdefault(key, [])
                if code not in bucket:
                    bucket.append(code)

        for game in games:
            self.by_code.setdefault(game.code.upper(), game)
            if game.type == "CUSTOM":
                continue  # (mods named like the game they change: known by their code alone)
            for name in self._names_of(game):
                own_keys = match_keys(name, articles=False)
                for key in match_keys(name):
                    add(self.match_index if key in own_keys else self._short_index, key, game.code)
                add(self.menu_index, _latin_key(name), game.code)
                loose = loose_words(name)
                add(self._loose_index, "".join(loose), game.code)
                add(self._edition_index, "".join(without_edition(loose)), game.code)

    @staticmethod
    def _names_of(game: TdbGame) -> list[str]:
        """Every name of a game, its own first, each once."""
        names = [game.title, clean_display_name(game.raw_name), game.raw_name]
        names.extend(loc.get("title", "") for loc in game.locales.values())
        return list(dict.fromkeys(name.strip() for name in names if name.strip()))

    def __len__(self) -> int:
        return len(self.games)

    def get(self, code: str) -> TdbGame | None:
        return self.by_code.get(code.upper())

    def other_regions(self, code: str) -> list[str]:
        """The codes of a disc's game in other regions (RMCE01 for RMCP01): their first three letters are the same."""
        code = code.upper()
        if not _is_disc_code(code):
            return []
        same = [
            game.code.upper() for game in self.games
            if game.type != "CUSTOM" and len(game.code) == len(code) and game.code.upper().startswith(code[:3])
        ]
        return sorted((other for other in dict.fromkeys(same) if other != code), key=lambda other: (_code_rank(other), other))

    def match_disc(self, titles: Iterable[str], console: str = "", region: str = "") -> TdbMatch | None:
        """As ``match``, then of the games of that very name the one for this console and region ("E", "P", "J")."""
        found = self.match(titles)
        game = self.get(found.code) if found else None
        if found is None or game is None:
            return None
        key = match_key(game.title)
        same = [other for other in self.games if other.type != "CUSTOM" and match_key(other.title) == key] or [game]
        best = min(same, key=lambda other: (
            bool(console) and (other.type == "GameCube") != (console == "GameCube"),
            other.type not in ("", "GameCube"),  # (a disc before a download)
            bool(region) and other.code[3:4] != region,
            _code_rank(other.code),
        ))
        return TdbMatch(code=best.code, exact=found.exact, query=found.query)

    def match_title(self, title: str) -> str:
        """Best GameTDB code for a game title, or '' when nothing matches surely."""
        found = self.match([title])
        return found.code if found else ""

    def match(self, titles: Iterable[str]) -> TdbMatch | None:
        """The game that goes by one of ``titles`` (the likeliest first), or None.

        Every title is tried strictly before any is tried less strictly. The
        steps from ``_match_edition`` on accept only one possible game, and
        never one with another number: "Splatoon 2" is not "Splatoon 3".
        """
        queries = [title for title in dict.fromkeys(t.strip() for t in titles) if match_key(title)]
        cleaned = list(dict.fromkeys(queries + [clean_title(title) for title in queries]))
        for step, exact in (
            (self._match_name, True),
            (self._match_loose, True),
            (self._match_edition, False),
            (self._match_series, False),
            (self._match_typo, False),
        ):
            for query in cleaned:
                code = step(query)
                if code:
                    return TdbMatch(code=code, exact=exact, query=query)
        return None

    def _best(self, codes: Iterable[str]) -> str:
        return min(codes, key=_code_rank, default="")

    def _only_game(self, codes: Iterable[str]) -> str:
        """The best of ``codes`` when all of them are one game (its regions), else ''."""
        by_title: dict[str, list[str]] = {}
        for code in codes:
            title = "".join(loose_words(self.by_code[code.upper()].title))
            by_title.setdefault(title, []).append(code)
        return self._best(next(iter(by_title.values()))) if len(by_title) == 1 else ""

    def _match_name(self, query: str) -> str:
        keys = match_keys(query)
        for index in (self.match_index, self._short_index):
            for key in keys:
                if key in index:
                    return self._best(index[key])
        return self._best(self.menu_index.get(_latin_key(query), ()))

    def _match_loose(self, query: str) -> str:
        return self._only_game(self._loose_index.get("".join(loose_words(query)), ()))

    def _match_edition(self, query: str) -> str:
        """"Mario Kart 8" for "Mario Kart 8 Deluxe", and the other way round."""
        for name in (query, without_extras(query)):
            key = "".join(without_edition(loose_words(name))) if name else ""
            # (the plain game before its other editions, of those the plainest)
            code = self._only_game(self._loose_index.get(key, ())) or min(
                self._edition_index.get(key, ()),
                key=lambda code: (len(self.by_code[code.upper()].title), _code_rank(code)),
                default="",
            )
            if code:
                return code
        return ""

    def _match_series(self, query: str) -> str:
        """"Zelda Breath of the Wild": the end of one title, its series' name cut short.

        Only the end: "Hollow Knight" begins "Hollow Knight: Silksong", another game.
        """
        wanted = loose_words(query)
        if len(wanted) < 3:
            return ""  # ("Bridge 3" may well be another game than "Poly Bridge 3")
        found = []
        for game, titles in self._ensure_search_rows():
            for title in titles:
                if (
                    len(title.loose) > len(wanted)
                    and title.loose[-len(wanted):] == wanted
                    and numbers(title.loose) == numbers(wanted)
                ):
                    found.append(game.code)
                    break
        return self._only_game(found)

    def _match_typo(self, query: str) -> str:
        """One word spelled a little differently, the rest the same."""
        wanted = loose_words(query)
        if sum(map(len, wanted)) < 8:
            return ""
        found = []
        for game, titles in self._ensure_search_rows():
            for title in titles:
                if len(title.loose) != len(wanted) or numbers(title.loose) != numbers(wanted):
                    continue
                other = [(a, b) for a, b in zip(title.loose, wanted) if a != b]
                if len(other) == 1 and _is_typo(*other[0]):
                    found.append(game.code)
                    break
        return self._only_game(found)

    def suggest(self, titles: Iterable[str], *, limit: int = 5) -> list[TdbGame]:
        """Games that may be meant when ``match`` was not sure, the likeliest first."""
        found: dict[str, TdbGame] = {}
        for title in dict.fromkeys(clean_title(t) for t in titles if match_key(t)):
            for game in self.search(title, limit=limit) or self._sharing_words(title, limit):
                found.setdefault(match_key(game.title), game)  # (one of its regions is enough)
        return list(found.values())[:limit]

    def _sharing_words(self, title: str, limit: int) -> list[TdbGame]:
        """Games that share most of a title's words, by how rare those are."""
        rows = self._ensure_search_rows()
        wanted = set(loose_words(title))
        weights = {word: math.log((len(rows) + 1) / (self._word_games.get(word, 0) + 0.5)) for word in wanted}
        total = sum(weights.values())
        if total <= 0:
            return []
        scored = []
        for order, (game, names) in enumerate(rows):
            best = 0.0
            for name in names:
                shared = wanted.intersection(name.loose)
                if shared:
                    score = sum(weights[word] for word in shared) / total
                    if len(name.loose) >= 2 and wanted.issuperset(name.loose):
                        score = max(score, 0.6)  # (the whole of its name is in the title asked for)
                    if score >= 0.5:
                        best = max(best, score - 0.01 * len(set(name.loose) - wanted))
            if best > 0:
                scored.append((-best, order, game))
        scored.sort(key=lambda item: item[:2])
        return [item[2] for item in scored[:limit]]

    def _ensure_search_rows(self) -> list[tuple[TdbGame, list[_SearchTitle]]]:
        if self._search_rows is None:
            rows: list[tuple[TdbGame, list[_SearchTitle]]] = []
            for game in self.games:
                if game.type == "CUSTOM":
                    continue
                titles = [
                    _SearchTitle(match_key(name), words(name), loose_words(name))
                    for name in self._names_of(game)
                    if match_key(name)
                ]
                rows.append((game, titles))
                for word in {word for title in titles for word in title.loose}:
                    self._word_games[word] = self._word_games.get(word, 0) + 1
            self._search_rows = rows
        return self._search_rows

    def search(self, query: str, *, limit: int = 10) -> list[TdbGame]:
        """Find games by (partial) name or code for interactive matching.

        Results are ranked: exact code, exact title, prefix, substring, all
        query words, then a similarity fallback for typos. Empty query: [].
        """
        query = query.strip()
        qkey = match_key(query)
        qcode = query.upper()
        qwords = words(query)
        if not qkey and not qcode:
            return []
        scored: list[tuple[float, int, int, str, TdbGame]] = []
        for order, (game, candidates) in enumerate(self._ensure_search_rows()):
            score = 0.0
            if qcode and game.code.upper() == qcode:
                score = 3000.0
            elif qcode and qcode.isalnum() and len(qcode) >= 3 and game.code.upper().startswith(qcode):
                score = 1200.0
            else:
                for title in candidates:
                    ckey, cwords = title.key, title.words
                    title_score = 0.0
                    if ckey == qkey:
                        title_score = 1000.0
                    elif ckey.startswith(qkey):
                        title_score = 860.0 - min(len(ckey) - len(qkey), 60)
                    elif qkey in ckey:
                        title_score = 760.0 - min(ckey.find(qkey), 60) - min(len(ckey) - len(qkey), 60)
                    elif qwords and all(any(word.startswith(qw) for word in cwords) for qw in qwords):
                        title_score = 650.0 + 10.0 * len(qwords) - min(len(cwords), 30)
                    elif qwords and all(qw in ckey for qw in qwords):
                        title_score = 600.0 - min(len(ckey) - len(qkey), 60)
                    elif len(qkey) >= 4 and 2 * min(len(qkey), len(ckey)) / (len(qkey) + len(ckey)) >= 0.78:
                        ratio = difflib.SequenceMatcher(None, qkey, ckey).ratio()
                        if ratio >= 0.78:
                            title_score = 480.0 * ratio
                    if title_score > score:
                        score = title_score
            if score > 0:
                scored.append((score, len(game.title), order, game.code, game))
        scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        return [item[4] for item in scored[:limit]]

    def names_file_text(self) -> str:
        """Same format as the menu's NamesFromXml: ``<code>\\t<name key>`` lines."""
        lines: list[str] = []
        for game in self.games:
            keys: set[str] = set()
            raw_key = menu_name_key(game.raw_name)
            if raw_key:
                keys.add(raw_key)
            for locale in game.locales.values():
                key = menu_name_key(locale.get("title", ""))
                if key:
                    keys.add(key)
            for key in sorted(keys):
                lines.append(f"{game.code}\t{key}\n")
        return "".join(lines)


def regions_for(code: str, preferred: str = "auto") -> list[str]:
    """GameTDB regions to try, in order (port of nx2-flow's RegionsFor)."""
    code = code.strip()
    preferred = preferred.strip()
    if _is_disc_code(code):
        # Wii / GameCube disc id: RMCE01 (WiiWare: WALE). 4th letter is region.
        out = {
            "J": ["JA", "US", "EN"],
            "K": ["KO", "US", "EN"],
            "Q": ["KO", "US", "EN"],
            "T": ["KO", "US", "EN"],
            "D": ["DE", "EN", "US"],
            "F": ["FR", "EN", "US"],
            "S": ["ES", "EN", "US"],
            "I": ["IT", "EN", "US"],
            "H": ["NL", "EN", "US"],
            "U": ["AU", "EN", "US"],
            "P": ["EN", "US", "JA"],
            "X": ["EN", "US", "JA"],
            "Y": ["EN", "US", "JA"],
            "Z": ["EN", "US", "JA"],
            "L": ["EN", "US", "JA"],
            "M": ["EN", "US", "JA"],
        }.get(code[3], ["US", "EN", "JA"])
    else:
        out = {
            "J": ["JA", "US", "EN"],
            "P": ["EN", "US", "JA"],
            "X": ["EN", "US", "JA"],
            "Y": ["EN", "US", "JA"],
            "Z": ["EN", "US", "JA"],
            "D": ["EN", "US", "JA"],
            "F": ["EN", "US", "JA"],
            "S": ["EN", "US", "JA"],
            "I": ["EN", "US", "JA"],
            "K": ["KO", "US", "EN"],
        }.get(code[-1] if code else " ", ["US", "EN", "JA"])
    if preferred and preferred.lower() != "auto":
        preferred = preferred.upper()
        out = [preferred] + [region for region in out if region != preferred]
    return out


def cache_path_for(cache_dir: Path, site: str = "switch") -> Path:
    return cache_dir / "gametdb" / f"{site}tdb.zip"


def _zip_age_seconds(path: Path) -> float:
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return float("inf")


def _load_zip(path: Path) -> tuple[bytes, str]:
    try:
        with zipfile.ZipFile(path) as archive:
            xml_names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
            if not xml_names:
                raise GameTDBError(f"{path} has no XML file in it")
            with archive.open(xml_names[0]) as handle:
                return handle.read(), ""
    except (OSError, zipfile.BadZipFile) as exc:
        raise GameTDBError(f"could not read GameTDB cache {path}: {exc}") from exc


def parse_xml_version(xml_bytes: bytes) -> str:
    match = re.search(rb'<(?:SwitchTDB|WiiTDB|PS3TDB|Xbox360TDB)[^>]*\bversion="([^"]+)"', xml_bytes[:8192])
    return match.group(1).decode("ascii", errors="ignore") if match else ""


def load_gametdb(
    cache_dir: Path,
    http: HttpClient | None = None,
    *,
    refresh: bool = False,
    offline: bool = False,
    max_age_days: int = CACHE_MAX_AGE_DAYS,
    log: Callable[[str], None] | None = None,
    site: str = "switch",
) -> GameTDB:
    """Load GameTDB's list of ``site`` ("switch", or "wii": GameCube too), downloading it only when needed.

    In offline mode the cached ZIP must already exist; no network call is made.
    """
    zip_path = cache_path_for(cache_dir, site)
    has_cache = zip_path.is_file()
    age = _zip_age_seconds(zip_path) if has_cache else float("inf")
    stale = refresh or not has_cache or age > max_age_days * 86400
    downloaded = False

    if not offline and stale:
        if http is None:
            http = HttpClient()
        if log:
            log(f"Downloading GameTDB's {'GameCube and Wii' if site == 'wii' else 'Switch'} game list...")
        try:
            response = http.get(GAMETDB_WII_URL if site == "wii" else GAMETDB_URL)
            if response.status == 304 and has_cache:
                # Server said unchanged; just touch the cache by rewriting it.
                atomic_write_bytes(zip_path, zip_path.read_bytes())
            elif not response.ok:
                raise NetworkError(f"HTTP {response.status} from GameTDB")
            elif not response.body.startswith(b"PK"):
                raise NetworkError("GameTDB did not return a ZIP file")
            else:
                try:
                    atomic_write_bytes(zip_path, response.body)
                    has_cache = True
                    downloaded = True
                except OSError as exc:
                    if log:
                        log(f"Warning: could not save GameTDB cache ({exc}); using the downloaded copy in memory")
                    xml_bytes, _ = _load_zip_bytes(response.body)
                    games = _parse_xml(xml_bytes)
                    if not games:
                        raise GameTDBError("GameTDB's list has no games in it")
                    return GameTDB(games, version=parse_xml_version(xml_bytes))
        except (NetworkError, GameTDBError, OSError) as exc:
            if has_cache:
                if log:
                    log(f"Warning: could not refresh GameTDB ({exc}); using the cached copy")
            else:
                raise GameTDBError(
                    f"Could not download GameTDB's game list ({exc}) and no cached copy exists at {zip_path}. "
                    "Connect to the internet once, or pass --cache-dir pointing at an existing cache."
                ) from exc

    if not has_cache:
        raise GameTDBError(
            f"No cached GameTDB list at {zip_path}. Run once without --offline (or pass --cache-dir)."
        )
    xml_bytes, version = _load_zip(zip_path)
    games = _parse_xml(xml_bytes)
    if not games:
        raise GameTDBError("GameTDB's list has no games in it")
    if downloaded and log:
        log(f"GameTDB list updated ({len(games)} games).")
    return GameTDB(games, version=version or parse_xml_version(xml_bytes))


def _load_zip_bytes(data: bytes) -> tuple[bytes, str]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".xml")]
            if not names:
                raise GameTDBError("GameTDB ZIP has no XML file")
            return archive.read(names[0]), ""
    except zipfile.BadZipFile as exc:
        raise GameTDBError(f"GameTDB ZIP is invalid: {exc}") from exc


def write_names_file(db: GameTDB, path: Path) -> bool:
    """Write covers/gametdb-names.txt for the console. Returns True if changed."""
    text = db.names_file_text()
    try:
        current = path.read_text(encoding="utf-8", errors="replace")
        if current == text:
            return False
    except OSError:
        pass
    atomic_write_text(path, text)
    return True


def read_card_sgdb_key(data_dir: Path) -> str:
    """A SteamGridDB key the user already stored in nx2-flow's menu.cfg, if any."""
    return read_settings(data_dir / "menu.cfg").get("sgdb_key", "").strip()
