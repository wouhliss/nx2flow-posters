"""Nintendo eShop catalogue by title id: names, icons, banners and screenshots, with no key.

The list is titledb's (github.com/blawar/titledb), which holds both Switch and
Switch 2 titles. GameTDB has no Switch 2 list, so this is what names a Switch 2
game whose own files carry no title, and what gives it pictures.

Nintendo of Europe's own game search is asked for a title id that list lacks,
or when the list can't be had.

The download is large (about 28 MB compressed, 100 MB of JSON), so only the
needed fields are kept, in a small compressed file in the cache folder.
"""

from __future__ import annotations

import gzip
import io
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .gametdb import match_key
from .http import HttpClient, NetworkError
from .nx2flow import atomic_write_bytes

TITLEDB_URL = "https://raw.githubusercontent.com/blawar/titledb/master/{region}.json"
NLIB_URL = "https://api.nlib.cc/nx/{title_id}/{kind}"
EUROPE_URL = (
    "https://searching.nintendo-europe.com/en/select"
    "?q=*&fq=type:GAME%20AND%20application_id_s:{title_id}&rows=1&wt=json"
)
# The first list names nearly everything; the others are only read for a title it lacks.
REGIONS = ("US.en", "GB.en", "JP.ja")
FRENCH_REGIONS = ("FR.fr", *REGIONS)
CACHE_MAX_AGE_DAYS = 7
_CACHE_SCHEMA = 1
_MAX_JSON_BYTES = 400 * 1024 * 1024
_MAX_SCREENSHOTS = 6
_ID_RE = re.compile(r"^0[0-9a-f]{15}$")
_PICTURE_RE = re.compile(r"^https://(?:[a-z0-9.-]+\.nintendo\.net|www\.nintendo\.com)/[A-Za-z0-9/_.-]+$")
_EDITION_RE = re.compile(r"\s*(?:[-\u2013\u2014:]\s*)?\(?Nintendo Switch\s*2 Edition.*$", re.I | re.S)
_TRADEMARKS_RE = re.compile("[\u2122\u00ae\u00a9\u2120]")


def _plain(text: Any) -> str:
    return " ".join(_TRADEMARKS_RE.sub("", text).split()) if isinstance(text, str) else ""


def without_edition(name: str) -> str:
    """'Game – Nintendo Switch 2 Edition + Extra' -> 'Game'."""
    return _EDITION_RE.sub("", name).strip() or name


def base_title_id(title_id: str) -> str:
    """The game a title id belongs to: an update (…800) or DLC is filed under its base game."""
    title_id = title_id.strip().lower()
    if not _ID_RE.match(title_id):
        return ""
    value = int(title_id, 16)
    low = value & 0xFFF
    if low == 0:
        return title_id
    base = value & ~0xFFF
    if low != 0x800 and base & 0x1000:
        base -= 0x1000  # DLC ids start one 0x1000 block above the base game
    return f"{base:016x}"


def listed_ids(title_id: str) -> list[str]:
    """The ids the store may list a game under, the likeliest first.

    A Switch 2 Edition runs as 04...001 and is listed as the Switch game it is an edition of, 01...000 (the menu's ListedId).
    """
    base = base_title_id(title_id)
    if not base:
        return []
    edition = base.startswith("04") and int(title_id.strip(), 16) & 0x7FF == 1
    return [base, "01" + base[2:]] if edition else [base]


@dataclass
class EshopGame:
    id: str
    name: str
    publisher: str = ""
    icon: str = ""
    banner: str = ""
    screenshots: list[str] = field(default_factory=list)
    release_date: str = ""
    genres: list[str] = field(default_factory=list)
    description: str = ""
    language: str = ""  # Of the list it is from, "FR"

    @property
    def is_switch2(self) -> bool:
        return self.id.startswith("04")

    def icon_urls(self) -> list[str]:
        """Where the square icon can be had, best first."""
        return self._with_mirror(self.icon, "icon")

    def backgrounds(self) -> list[tuple[str, list[str]]]:
        """Wide pictures as (file name, where to have it): the store banner, then screenshots."""
        out = [("eshop-banner", self._with_mirror(self.banner, "banner"))]
        out += [(f"eshop-{number}", [url]) for number, url in enumerate(self.screenshots, 1)]
        return [(stem, urls) for stem, urls in out if urls]

    def _with_mirror(self, url: str, kind: str) -> list[str]:
        urls = [url] if url else []
        if not self.is_switch2:  # nlib.cc has no Switch 2 titles
            urls.append(NLIB_URL.format(title_id=self.id.upper(), kind=kind))
        return urls

    def metadata(self) -> dict[str, Any]:
        return {**asdict(self), "platform": "Switch 2" if self.is_switch2 else "Switch"}


def _picture(url: Any) -> str:
    return url if isinstance(url, str) and _PICTURE_RE.match(url) else ""


def _date(value: Any) -> str:
    text = str(value or "")
    return f"{text[:4]}-{text[4:6]}-{text[6:]}" if re.fullmatch(r"\d{8}", text) else ""


def parse_titledb(listed: Any, *, language: str = "", describe_all: bool = False) -> list[EshopGame]:
    """Base games of one titledb region file, one per title id."""
    if not isinstance(listed, dict):
        return []
    best: dict[str, tuple[tuple[bool, bool, bool], EshopGame]] = {}
    for entry in listed.values():
        if not isinstance(entry, dict):
            continue
        title_id = str(entry.get("id") or "").lower()
        full_name = _plain(entry.get("name"))
        if not _ID_RE.match(title_id) or not title_id.endswith("000") or not full_name:
            continue
        name = without_edition(full_name)
        icon = _picture(entry.get("iconUrl"))
        # A demo or a "Switch 2 Edition" can share the game's own id: the game itself wins.
        rank = (bool(entry.get("isDemo")), name != full_name, not icon)
        if title_id in best and best[title_id][0] <= rank:
            continue
        shots = entry.get("screenshots")
        genres = entry.get("category")
        best[title_id] = rank, EshopGame(
            id=title_id,
            name=name,
            publisher=_plain(entry.get("publisher")),
            icon=icon,
            banner=_picture(entry.get("bannerUrl")),
            screenshots=[u for u in map(_picture, shots if isinstance(shots, list) else []) if u][:_MAX_SCREENSHOTS],
            release_date=_date(entry.get("releaseDate")),
            genres=[g for g in (genres if isinstance(genres, list) else []) if isinstance(g, str)],
            # GameTDB already describes Switch games in English; keeping only these keeps the cache small.
            description=str(entry.get("description") or "").strip() if describe_all or title_id.startswith("04") else "",
            language=language,
        )
    return [game for _, game in best.values()]


def _europe_game(raw: Any, title_id: str, language: str = "") -> EshopGame | None:
    try:
        found = raw["response"]["docs"][0]
        name = without_edition(_plain(found["title"]))
        if not name or str(found["application_id_s"]).lower() != title_id:
            return None
    except (KeyError, IndexError, TypeError):
        return None
    genres = found.get("pretty_game_categories_txt")
    return EshopGame(
        id=title_id,
        name=name,
        publisher=_plain(found.get("publisher")),
        icon=_picture(found.get("image_url_sq_s")),
        banner=_picture(found.get("image_url_h16x9_s")),
        release_date=str(found.get("date_from") or "")[:10],
        genres=[g for g in genres if isinstance(g, str)] if isinstance(genres, list) else [],
        description=str(found.get("excerpt") or "").strip(),
        language=language,
    )


class EshopCatalog:
    """Looks titles up by id (or exact name), reading further regions only when needed."""

    def __init__(
        self,
        cache_dir: Path,
        http: HttpClient | None,
        *,
        refresh: bool = False,
        offline: bool = False,
        max_age_days: int = CACHE_MAX_AGE_DAYS,
        log: Callable[[str], None] | None = None,
        language: str = "EN",
    ) -> None:
        self.language = language
        self.regions = FRENCH_REGIONS if language == "FR" else REGIONS
        self._europe = "europe" if language == "EN" else f"europe-{language.lower()}"  # the file its answers are kept in
        self.cache_dir = cache_dir / "eshop"
        self.http = None if offline else http
        self.refresh = refresh
        self.max_age = max_age_days * 86400
        self.log = log or (lambda text: None)
        self._regions: dict[str, dict[str, EshopGame]] = {}
        self._europe_down = False
        self._by_name: dict[str, dict[str, EshopGame]] = {}

    def __len__(self) -> int:
        return len(self._region(self.regions[0]))

    def get(self, title_id: str) -> EshopGame | None:
        """The game with this title id (or whose update/DLC it is)."""
        ids = listed_ids(title_id)
        for region in self.regions:
            for wanted in ids:
                game = self._region(region).get(wanted)
                if game is not None:
                    return game
        for wanted in ids:
            game = self._ask_europe(wanted)
            if game is not None:
                return game
        return None

    def english_name(self, title_id: str) -> str:
        """The name other lists know a game by, when this one names it in another language."""
        listed = self._region(REGIONS[0])
        return next((listed[wanted].name for wanted in listed_ids(title_id) if wanted in listed), "")

    def _ask_europe(self, title_id: str) -> EshopGame | None:
        """One title from Nintendo of Europe's search; what it told is kept for offline runs."""
        path = self.cache_dir / f"{self._europe}.json.gz"
        if self._europe not in self._regions:
            self._regions[self._europe] = {game.id: game for game in self._read_cache(path)}
        known = self._regions[self._europe]
        if title_id in known or self.http is None or self._europe_down:
            return known.get(title_id)
        try:
            raw = self.http.get_json(EUROPE_URL.format(title_id=title_id).replace("/en/", f"/{self.language.lower()}/", 1))
        except NetworkError as exc:
            self._europe_down = True  # not asked again for every game
            self.log(f"Warning: could not ask Nintendo of Europe's game search ({exc})")
            return None
        game = _europe_game(raw, title_id, self.language)
        if game is not None:
            known[title_id] = game
            self._write_cache(path, list(known.values()))
        return game

    def match_title(self, titles: Iterable[str]) -> EshopGame | None:
        """The game with exactly one of these names (case, accents and punctuation aside)."""
        keys = [key for title in titles if (key := match_key(without_edition(title)))]
        for region in self.regions[: self.regions.index(REGIONS[0]) + 1]:  # (this language's, then the English one)
            by_name = self._names_of(region) if keys else {}
            for key in keys:
                if key in by_name:
                    # (found by its English name: told of in this language, if it can be)
                    return self._region(self.regions[0]).get(by_name[key].id, by_name[key])
        return None

    def _names_of(self, region: str) -> dict[str, EshopGame]:
        if region not in self._by_name:
            names = self._by_name[region] = {}
            for game in self._region(region).values():
                key = match_key(game.name)
                known = names.get(key)
                if key and (known is None or (not known.icon and game.icon)):
                    names[key] = game
        return self._by_name[region]

    # -- loading ------------------------------------------------------------

    def _region(self, region: str) -> dict[str, EshopGame]:
        if region not in self._regions:
            self._regions[region] = {game.id: game for game in self._load(region)}
        return self._regions[region]

    def _load(self, region: str) -> list[EshopGame]:
        path = self.cache_dir / f"{region}.json.gz"
        cached = self._read_cache(path)
        try:
            fresh = time.time() - path.stat().st_mtime <= self.max_age
        except OSError:
            fresh = False
        if self.http is None or (cached and fresh and not self.refresh):
            return cached
        self.log(f"Downloading the Nintendo eShop title list ({region}, about 28 MB)...")
        try:
            games = self._download(region)
        except (NetworkError, OSError, ValueError, EOFError) as exc:
            using = "using the cached copy" if cached else "continuing without it"
            self.log(f"Warning: could not get the eShop title list ({exc}); {using}")
            return cached
        self._write_cache(path, games)
        return games

    def _write_cache(self, path: Path, games: list[EshopGame]) -> None:
        body = json.dumps({"schema": _CACHE_SCHEMA, "games": [asdict(g) for g in games]}, ensure_ascii=False)
        try:
            atomic_write_bytes(path, gzip.compress(body.encode("utf-8"), 6))
        except OSError as exc:
            self.log(f"Warning: could not save the eShop title list ({exc})")

    def _download(self, region: str) -> list[EshopGame]:
        assert self.http is not None
        response = self.http.get(
            TITLEDB_URL.format(region=region),
            headers={"Accept-Encoding": "gzip"},
            max_bytes=_MAX_JSON_BYTES,
        )
        if not response.ok:
            raise NetworkError(f"HTTP {response.status} from titledb")
        body = response.body
        if body[:2] == b"\x1f\x8b":
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as packed:
                body = packed.read(_MAX_JSON_BYTES + 1)
            if len(body) > _MAX_JSON_BYTES:
                raise NetworkError("the title list is unexpectedly large")
        language = region[-2:].upper()
        games = parse_titledb(json.loads(body), language=language, describe_all=language == "FR")
        if not games:
            raise NetworkError("the title list has no games in it")
        return games

    @staticmethod
    def _read_cache(path: Path) -> list[EshopGame]:
        try:
            raw = json.loads(gzip.decompress(path.read_bytes()))
            if raw["schema"] != _CACHE_SCHEMA:
                return []
            return [EshopGame(**game) for game in raw["games"]]
        except (OSError, EOFError, ValueError, KeyError, TypeError):
            return []
