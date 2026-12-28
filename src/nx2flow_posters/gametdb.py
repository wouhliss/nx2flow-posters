"""GameTDB's public Switch database: names, metadata and offline name index."""

from __future__ import annotations

import difflib
import html
import io
import re
import time
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .http import HttpClient, NetworkError
from .nx2flow import atomic_write_bytes, atomic_write_text, read_settings

GAMETDB_URL = "https://www.gametdb.com/switchtdb.zip?LANG=EN"
CACHE_MAX_AGE_DAYS = 7
_LANG_SUFFIX_RE = re.compile(r"\s*\([A-Z]{2}(?:,[A-Z]{2})*\)\s*$")
_TRADEMARKS_RE = re.compile(r"[™®©℠]")


class GameTDBError(Exception):
    """The GameTDB list is neither downloadable nor cached."""


def menu_name_key(name: str) -> str:
    """Name matching exactly as nx2-flow's covers.cpp NameKey does it."""
    text = html.unescape(name)
    return "".join(ch.lower() for ch in text if ch.isascii() and ch.isalnum())


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def match_key(name: str) -> str:
    """Unicode-aware matching key: accents folded, punctuation and spaces dropped."""
    text = _TRADEMARKS_RE.sub("", html.unescape(name)).strip()
    text = _strip_accents(text).casefold()
    return "".join(ch for ch in text if ch.isalnum())


def match_keys(name: str) -> list[str]:
    """Several sensible keys for a game name, most specific first."""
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
        if key.startswith("the") and len(key) > 3:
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

    def metadata(self) -> dict[str, Any]:
        """JSON-serializable metadata shown/stored by the tool."""
        return {
            "source": "GameTDB",
            "code": self.code,
            "title": self.title,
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
            "synopsis": self.synopsis,
            "locales": self.locales,
        }


def _parse_xml(xml_bytes: bytes) -> list[TdbGame]:
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise GameTDBError(f"GameTDB sent XML that could not be read: {exc}") from exc

    games: list[TdbGame] = []
    for node in root.iter("game"):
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


def _code_rank(code: str) -> int:
    last = code[-1] if code else " "
    return {"A": 0, "E": 1, "P": 2}.get(last, 3)


def _words(text: str) -> list[str]:
    """Lower-case accent-free words for fuzzy/interactive search."""
    text = _TRADEMARKS_RE.sub("", html.unescape(text))
    text = _strip_accents(text).casefold()
    return [word for word in re.split(r"[^0-9a-z\u00c0-\uffff]+", text) if word]


class GameTDB:
    """Parsed GameTDB Switch list with lookup indexes."""

    def __init__(self, games: list[TdbGame], *, version: str = "") -> None:
        self.games = games
        self.version = version
        self.by_code: dict[str, TdbGame] = {}
        self.match_index: dict[str, list[str]] = {}
        self.menu_index: dict[str, list[str]] = {}
        self._search_rows: list[tuple[TdbGame, list[tuple[str, list[str]]]]] | None = None
        for game in games:
            self.by_code.setdefault(game.code, game)
            names: list[str] = []
            if game.raw_name:
                names.append(game.raw_name)
                names.append(clean_display_name(game.raw_name))
            names.extend(loc.get("title", "") for loc in game.locales.values())
            for name in names:
                for key in match_keys(name):
                    bucket = self.match_index.setdefault(key, [])
                    if game.code not in bucket:
                        bucket.append(game.code)
                mkey = menu_name_key(name)
                if mkey:
                    bucket = self.menu_index.setdefault(mkey, [])
                    if game.code not in bucket:
                        bucket.append(game.code)

    def __len__(self) -> int:
        return len(self.games)

    def get(self, code: str) -> TdbGame | None:
        return self.by_code.get(code.upper())

    def match_title(self, title: str) -> str:
        """Best GameTDB code for a game title, or '' when nothing matches exactly."""
        for key in match_keys(title):
            codes = self.match_index.get(key)
            if codes:
                return sorted(codes, key=_code_rank)[0]
        key = menu_name_key(title)
        if key:
            codes = self.menu_index.get(key)
            if codes:
                return sorted(codes, key=_code_rank)[0]
        return ""

    def _ensure_search_rows(self) -> list[tuple[TdbGame, list[tuple[str, list[str]]]]]:
        if self._search_rows is None:
            rows: list[tuple[TdbGame, list[tuple[str, list[str]]]]] = []
            for game in self.games:
                titles: list[str] = []
                for title in (
                    game.title,
                    clean_display_name(game.raw_name),
                    game.raw_name,
                    *(loc.get("title", "") for loc in game.locales.values()),
                ):
                    title = title.strip()
                    if title and title not in titles:
                        titles.append(title)
                candidates: list[tuple[str, list[str]]] = []
                for title in titles:
                    key = match_key(title)
                    if key:
                        candidates.append((key, _words(title)))
                rows.append((game, candidates))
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
        qwords = _words(query)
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
                for ckey, cwords in candidates:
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
    if len(code) == 6:
        # Wii / GameCube disc id: RMCE01. 4th letter is region.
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


def cache_path_for(cache_dir: Path) -> Path:
    return cache_dir / "gametdb" / "switchtdb.zip"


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
) -> GameTDB:
    """Load GameTDB, downloading ``switchtdb.zip`` only when needed.

    In offline mode the cached ZIP must already exist; no network call is made.
    """
    zip_path = cache_path_for(cache_dir)
    has_cache = zip_path.is_file()
    age = _zip_age_seconds(zip_path) if has_cache else float("inf")
    stale = refresh or not has_cache or age > max_age_days * 86400
    downloaded = False

    if not offline and stale:
        if http is None:
            http = HttpClient()
        if log:
            log("Downloading GameTDB's Switch game list...")
        try:
            response = http.get(GAMETDB_URL)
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
