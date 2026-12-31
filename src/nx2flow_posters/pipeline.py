"""Scan games, download artwork and metadata, and write everything nx2-flow needs offline."""

from __future__ import annotations

import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import APP_NAME, __version__
from .byhand import ask_for_covers
from .discs import codes_in_names, disc_folders, installed_plugins, scan_discs
from .eshop import EshopCatalog, EshopGame
from .gametdb import (
    GameTDB,
    GameTDBError,
    TdbGame,
    load_gametdb,
    match_keys,
    regions_for,
    write_names_file,
)
from .http import HttpClient, NetworkError
from .images import (
    DISC_CASE,
    SWITCH_CASE,
    CaseShape,
    ImageProblem,
    compose_wrap,
    ensure_compatible_image,
    front_from_wrap,
    looks_like_image,
    make_background,
    make_front,
    make_icon,
    make_poster,
    make_square_png,
    make_wrap,
    picture_size,
)
from .importer import ImportPlan, LibraryGame, find_pictures, picture_kind, plan_import
from .nx2flow import (
    Layout,
    atomic_write_bytes,
    atomic_write_text,
    folder_icon_name,
    parse_settings,
    read_settings,
    safe_name,
    settings_text,
    update_cfg_lines,
    window_safe_filename,
)
from .scanner import Game, is_update_or_dlc_folder, scan_games, title_is_placeholder
from .sgdb import SgdbError, SgdbImage, SteamGridDB
from .steam import Steam, SteamArt

ART_KINDS = ("wrap", "front", "icon", "background")
SKIP_CHOICES = ("wrap", "front", "icon", "background", "metadata", "folder-pictures")
PICTURE_EXTS = (".jpg", ".jpeg", ".png")
MENU_PICTURE_EXTS = (".jpg", ".png", ".gif", ".jpeg")
_SAFE_CODE_RE = re.compile(r"^[A-Za-z0-9]{1,16}$")
_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class Reporter:
    """Thread-safe console reporting; tests can use quiet=True and inspect lists."""

    def __init__(self, *, quiet: bool = False, verbose: bool = False, stdout: Any = None, stderr: Any = None) -> None:
        self.quiet = quiet
        self.verbose = verbose
        self.stdout = stdout or sys.stdout
        self.stderr = stderr or sys.stderr
        self.messages: list[str] = []
        self.warnings: list[str] = []
        self.errors: list[str] = []
        self._lock = threading.Lock()

    def _say(self, text: str) -> None:
        with self._lock:
            self.messages.append(text)
            if not self.quiet:
                print(text, file=self.stdout, flush=True)

    def info(self, text: str) -> None:
        self._say(text)

    def always(self, text: str) -> None:
        self._say(text)

    def detail(self, text: str) -> None:
        if self.verbose:
            self._say(text)

    def warn(self, text: str) -> None:
        with self._lock:
            self.warnings.append(text)
            if not self.quiet:
                print(f"warning: {text}", file=self.stderr, flush=True)

    def error(self, text: str) -> None:
        with self._lock:
            self.errors.append(text)
            print(f"error: {text}", file=self.stderr, flush=True)


@dataclass
class Options:
    layout: Layout
    cache_dir: Path
    sgdb_key: str = ""
    backgrounds: int = 1
    quality: str = "high"
    region: str = ""  # Covers of this GameTDB region first; "auto": by the code; "": the language's
    language: str = "FR"  # Of covers, titles and descriptions, where there is one: "FR" or "EN"
    skip: set[str] = field(default_factory=set)
    force: bool = False
    refresh_gametdb: bool = False
    offline: bool = False
    assign: dict[str, str] = field(default_factory=dict)
    rematch_ids: bool = False
    update_info_txt: bool = False
    nsp_facts: bool = True
    folder_pictures: bool = True
    offline_menu_cfg: bool = False
    interactive: bool = False
    jobs: int = 4
    quiet: bool = False
    verbose: bool = False
    import_covers: Path | None = None  # Folder of cover pictures saved by the user
    ask_covers: bool = True  # When interactive: ask for covers saved by hand, for games without a real one

    @property
    def art_region(self) -> str:
        return self.region or ("auto" if self.language == "EN" else self.language)


@dataclass
class Target:
    index: int
    key: str  # 16-hex title id, or "noid:<n>"
    title_id: str
    art_id: str
    title: str
    titles: list[str]
    games: list[Game]
    primary: Game
    code: str = ""
    match_method: str = ""  # assigned, ids.txt, gametdb-name, gametdb-close, manual-search, manual, sgdb-search, ""
    persist_code: bool = False
    sgdb_game_id: int | None = None
    imported: dict[str, Path] = field(default_factory=dict)  # "wrap"/"front" -> the user's own picture
    display_title: str = ""  # Title chosen in search, or saved from SteamGridDB
    local_title: str = ""  # Title in the language asked for, when a list has it; what is shown and written
    english_title: str = ""  # Its English name, when that was looked up
    eshop: EshopGame | None = None  # Found by title id (or exact name) in the eShop list

    console: str = ""  # "GameCube" or "Wii": filed under its disc's code, not a title id
    background_name: str = ""  # What its background's folder is called, when not art_id

    @property
    def has_id(self) -> bool:
        return bool(_ID_RE.match(self.title_id))

    @property
    def case(self) -> CaseShape:
        return DISC_CASE if self.console else SWITCH_CASE

    def set_code(self, code: str, method: str) -> None:
        self.code, self.match_method, self.persist_code = code, method, self.has_id
        if self.console:
            self.art_id = code


def _display_title(target: Target) -> str:
    return target.local_title or target.display_title or target.title


def _source_lines(target: Target, *, full_path: bool = False) -> list[str]:
    """Where a game lives on this computer, for prompts and verbose logs."""
    lines: list[str] = []
    for game in target.games:
        label = "Folder" if game.form == "folder" else "File"
        shown = game.host_path if full_path else game.host_path.name
        line = f"{label}: {shown}"
        if line not in lines:
            lines.append(line)
    return lines


@dataclass
class TargetResult:
    target: Target
    art: dict[str, Any]
    errors: list[str] = field(default_factory=list)
    sgdb_game_id: int | None = None
    gametdb: TdbGame | None = None


@dataclass
class RunReport:
    games_found: int = 0
    targets: int = 0
    matched: int = 0
    sgdb_matched: int = 0
    eshop_matched: int = 0
    unmatched: list[str] = field(default_factory=list)
    close: list[str] = field(default_factory=list)  # Matched, but under a somewhat different name
    suggestions: dict[str, list[TdbGame]] = field(default_factory=dict)  # Unmatched title -> what it may be
    art_downloaded: int = 0
    art_imported: int = 0
    import_problems: list[str] = field(default_factory=list)
    art_kept: int = 0
    art_failed: int = 0
    metadata_written: int = 0
    info_updated: int = 0
    nsp_facts_written: int = 0
    folder_pictures_written: int = 0
    results: list[TargetResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Small path helpers


def _rel(layout: Layout, path: Path) -> str:
    try:
        return path.relative_to(layout.data_dir).as_posix()
    except ValueError:
        return path.as_posix()


def _picture_files(folder: Path, exts: Iterable[str] = PICTURE_EXTS) -> list[Path]:
    exts_tuple = tuple(exts)
    if not folder.is_dir():
        return []
    try:
        found = [
            entry for entry in folder.iterdir()
            if entry.is_file() and entry.name.lower().endswith(exts_tuple) and not entry.name.startswith(".")
        ]
    except OSError:
        return []
    return sorted(found, key=lambda p: p.name.lower())


def _first_existing_bases(bases: Iterable[Path], exts: Iterable[str] = PICTURE_EXTS) -> Path | None:
    ext_list = tuple(exts)
    for base in bases:
        for ext in ext_list:
            candidate = Path(str(base) + ext)
            try:
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate
            except OSError:
                continue
    return None


def _cover_bases(layout: Layout, target: Target, *, full: bool) -> list[Path]:
    folder = layout.data_dir / "covers" / ("full" if full else "")
    if full:
        folder = layout.data_dir / "covers" / "full"
    names: list[str] = [target.art_id, target.art_id.upper()]
    if target.code:
        names.extend([target.code, target.code.upper(), target.code.lower()])
    out: list[Path] = []
    for name in names:
        candidate = folder / name
        if candidate not in out:
            out.append(candidate)
    return out


def _remove_other_pictures(bases: Iterable[Path], keep: Path, exts: Iterable[str] = PICTURE_EXTS) -> None:
    keep_resolved = keep.resolve() if keep.exists() else keep
    for base in bases:
        for ext in tuple(exts):
            candidate = Path(str(base) + ext)
            try:
                if candidate == keep or (candidate.exists() and candidate.resolve() == Path(str(keep_resolved))):
                    continue
                candidate.unlink(missing_ok=True)
            except OSError:
                continue


def _read_bytes(path: Path) -> bytes | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return data or None


# ---------------------------------------------------------------------------
# Target construction


def _target_priority(game: Game) -> tuple[int, int, int]:
    form_order = {"folder": 0, "nup": 1, "nsp": 2, "xci": 3}.get(game.form, 9)
    # A game that told its own title/publisher beats a bare archive name.
    informative = 0 if (game.own_title or game.publisher or game.version) else 1
    return form_order, informative, 0


def _build_targets(
    games: list[Game],
    existing_ids: dict[str, str],
    options: Options,
    db: GameTDB,
    sgdb_matches: dict[str, int] | None = None,
    sgdb_names: dict[str, str] | None = None,
    eshop: EshopCatalog | None = None,
) -> tuple[list[Target], dict[str, str], dict[str, str]]:
    """Group games by title id, assign GameTDB codes. Returns targets and id-map updates."""
    id_assign: dict[str, str] = {}
    title_assign: list[tuple[set[str], str]] = []
    for raw_key, raw_code in options.assign.items():
        key = raw_key.strip()
        code = raw_code.strip().upper()
        if not _SAFE_CODE_RE.match(code):
            continue
        if _ID_RE.match(key.lower()):
            id_assign[key.lower()] = code
        else:
            title_assign.append((set(match_keys(key)), code))

    groups: dict[str, list[Game]] = {}
    for index, game in enumerate(games):
        key = game.title_id if game.has_id else f"noid:{index}"
        groups.setdefault(key, []).append(game)

    used_art_ids: set[str] = set()
    targets: list[Target] = []
    id_updates: dict[str, str] = {}
    key_for_id: dict[str, str] = {}

    for order, (key, members) in enumerate(groups.items()):
        ordered = sorted(members, key=_target_priority)
        primary = ordered[0]
        title_id = primary.title_id if primary.has_id else ""
        known = [g.title for g in ordered if g.id_title or not title_is_placeholder(g.title, title_id)]
        title = known[0] if known else title_id or primary.title or primary.file_title or "Unknown game"
        titles: list[str] = []
        for candidate in [title, primary.own_title, *(g.title for g in ordered), *(g.own_title for g in ordered), *(g.file_title for g in ordered)]:
            candidate = (candidate or "").strip()
            if candidate and candidate not in titles:
                titles.append(candidate)

        # What to look for in GameTDB: every name there is, the game's own word first.
        store_game = eshop.get(title_id) if eshop is not None and title_id else None
        store_names = [store_game.name] if store_game is not None else []
        lookups = titles + store_names + [name for g in ordered for name in (g.menu_title, *g.other_titles)]
        listed = {g.id_title for g in ordered if g.id_title}  # (there are games called "140" and "103")
        lookups = [name for name in lookups if name and (name in listed or not title_is_placeholder(name, title_id))]
        # (a folder may be a shelf, "Sports", and not a game: asked about last)
        folder_titles = [g.folder_title for g in ordered if g.folder_title]
        titles = list(dict.fromkeys(
            titles + store_names + [name for g in ordered for name in g.other_titles] + folder_titles))
        # (nor is "65536" or "base" a name to look for anywhere else)
        titles = [name for name in titles if name in listed or not title_is_placeholder(name, title_id)] or titles[:1]
        if store_game is None and eshop is not None:
            store_game = eshop.match_title(titles)

        if title_id:
            art_id = title_id
        else:
            base = window_safe_filename(primary.menu_title or title)[:80].rstrip(" .") or "game"
            art_id = base
            suffix = 2
            while art_id.lower() in used_art_ids:
                art_id = f"{base}-{suffix}"
                suffix += 1
        used_art_ids.add(art_id.lower())

        known_sgdb = None
        if sgdb_matches:
            known_sgdb = sgdb_matches.get(art_id) or sgdb_matches.get(art_id.lower())

        # Code resolution.
        code = ""
        method = ""
        persist = False
        existing = existing_ids.get(title_id.lower(), "") if title_id else ""
        assigned = id_assign.get(title_id.lower(), "") if title_id else ""
        by_title = ""
        for keys, assigned_code in title_assign:
            if any(keys & set(match_keys(candidate)) for candidate in lookups + folder_titles):
                by_title = assigned_code
                break
        found_match = None if assigned or by_title else db.match(lookups) or db.match(folder_titles)
        if (
            store_game is not None and eshop is not None and store_game.language not in ("", "EN") and len(db)
            and not assigned and not by_title and not (existing and not options.rematch_ids)
            and not (found_match and found_match.exact)
        ):
            # GameTDB, Steam and SteamGridDB list it by its English name.
            english = eshop.english_name(title_id)
            if english and english not in titles:
                titles.append(english)
                in_english = db.match([english])
                if in_english is not None and (in_english.exact or found_match is None):
                    found_match = in_english
        else:
            english = ""
        matched = found_match.code if found_match else ""
        exact = bool(found_match and found_match.exact)

        if assigned or by_title:
            code, method, persist = assigned or by_title, "assigned", bool(title_id)
        elif existing and not options.rematch_ids:
            code, method = existing.upper(), "ids.txt"
        elif matched and exact:
            code, method, persist = matched, "gametdb-name", bool(title_id)
            # In --rematch-ids mode an existing manual mapping that still
            # matches nothing is kept; a fresh exact match replaces it.
        elif existing:
            code, method = existing.upper(), "ids.txt"
        elif matched and not known_sgdb and not title_id.startswith("04"):
            # (the user's own pick is surer; and a Switch 2 game is not on GameTDB's Switch list, but others are near)
            # Not kept in ids.txt: it is looked up, and reported, again on every run.
            code, method = matched, "gametdb-close"

        if title_id and persist and code:
            id_updates[title_id.lower()] = code
        if title_id and code:
            key_for_id[title_id.lower()] = key

        # The other sources take exact names only: give them GameTDB's too ("Octopath Traveler II" for "2").
        tdb_game = db.get(code) if code else None
        if tdb_game is not None and tdb_game.title not in titles:
            titles.append(tdb_game.title)
            if store_game is None and eshop is not None:
                store_game = eshop.match_title([tdb_game.title])

        known_sgdb_name = ""
        if known_sgdb and sgdb_names:
            known_sgdb_name = (sgdb_names.get(art_id) or sgdb_names.get(art_id.lower()) or "").strip()
            if known_sgdb_name and known_sgdb_name not in titles:
                titles.append(known_sgdb_name)
        listed_title = tdb_game.title_in(options.language) if tdb_game is not None else ""
        if options.language != "EN" and store_game is not None and store_game.language == options.language and method != "assigned":
            listed_title = store_game.name  # (by title id: surer, and most GameTDB games have no French title)
        targets.append(Target(
            index=order,
            key=key,
            title_id=title_id,
            art_id=art_id,
            title=title,
            titles=titles,
            games=ordered,
            primary=primary,
            code=code,
            match_method=method,
            persist_code=persist,
            sgdb_game_id=known_sgdb,
            display_title=known_sgdb_name if known_sgdb else "",
            english_title=english,
            local_title=listed_title if options.language != "EN" and not known_sgdb_name else "",
            eshop=store_game,
        ))

    # Existing id lines as given (so working files with uppercase keys stay).
    return targets, id_updates, key_for_id


_REGION_IN_NAME_RE = re.compile(r"\((?:[^()]*,\s*)?(USA|US|Europe|EUR?|PAL|Japan|JPN?|Korea|France|Germany|Spain|Italy)\b[^()]*\)", re.IGNORECASE)
_REGION_LETTERS = {"u": "E", "e": "P", "p": "P", "j": "J", "k": "K", "f": "F", "g": "D", "s": "S", "i": "I"}


def _disc_region(game: Game) -> str:
    """The letter a disc's code has for the region its file's name tells, or ''."""
    match = _REGION_IN_NAME_RE.search(game.host_path.name)
    return _REGION_LETTERS[match.group(1)[0].lower()] if match else ""


def _build_disc_targets(games: list[Game], existing_ids: dict[str, str], options: Options, db: GameTDB, first: int) -> list[Target]:
    """GameCube and Wii games by the code of their disc. Two discs of one game have the same."""
    assigned = [
        (set(match_keys(key)), code.strip().upper())
        for key, code in options.assign.items() if _SAFE_CODE_RE.match(code.strip())
    ]
    targets: dict[str, Target] = {}
    for number, game in enumerate(games):
        names = [name for name in (game.own_title, game.file_title) if name]
        keys = {key for name in (*names, game.disc_code) for key in match_keys(name)}
        kept = next((existing_ids[key.lower()] for key in game.ids_keys if key.lower() in existing_ids), "")
        code = next((code for wanted, code in assigned if wanted & keys), "")
        method = "assigned" if code else ""
        if not code and kept:
            code, method = kept, "ids.txt"
        if not code and game.disc_code:
            code, method = game.disc_code, "disc"
        if not code:
            code = next((code for code in codes_in_names(game.host_path) if db.get(code)), "")
            method = "file-name" if code else ""
        if not code:
            found = db.match_disc(names, game.console, _disc_region(game))
            if found is not None:
                code, method = found.code, "gametdb-name" if found.exact else "gametdb-close"

        key = code or f"nocode:{number}"
        if key in targets:
            targets[key].games.append(game)
            continue
        listed = db.get(code) if code else None
        target = Target(
            index=first + len(targets),
            key=f"disc:{key}",
            title_id="",
            art_id=code or window_safe_filename(game.title),
            title=game.title,
            titles=list(dict.fromkeys(([listed.title] if listed else []) + names)),
            games=[game],
            primary=game,
            display_title=listed.title if listed else "",
            local_title=listed.title_in(options.language) if listed else "",
            console=game.console,
            background_name=safe_name(game.menu_title),
        )
        if code:
            target.set_code(code, method)
        targets[key] = target
    return list(targets.values())


def _disc_id_lines(targets: list[Target], ids: dict[str, str]) -> dict[str, str]:
    """Lines covers/ids.txt needs: for discs whose code the menu can't read itself, or reads another."""
    lines: dict[str, str] = {}
    for target in targets:
        for game in target.games if target.console and target.code else ():
            for key in game.ids_keys:
                menu_has = ids.get(key.lower()) or (game.disc_code if game.menu_reads_code else "")
                if menu_has != target.code:
                    lines[key] = target.code
    return lines


# ---------------------------------------------------------------------------
# SteamGridDB runtime (shared fatal-error state)


class SgdbRuntime:
    def __init__(self, client: SteamGridDB | None, reporter: Reporter) -> None:
        self.client = client
        self.reporter = reporter
        self._lock = threading.Lock()
        self.fatal: str = ""

    def mark_fatal(self, message: str) -> None:
        with self._lock:
            if not self.fatal:
                self.fatal = message
                self.reporter.warn(message + " (continuing without SteamGridDB)")

    def check(self) -> SteamGridDB | None:
        with self._lock:
            if self.fatal:
                return None
        return self.client


@dataclass
class SgdbBundle:
    game_id: int | None = None
    cover: SgdbImage | None = None
    square: SgdbImage | None = None
    icon: SgdbImage | None = None
    logo: SgdbImage | None = None
    heroes: list[SgdbImage] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Per-target work


@dataclass
class _Context:
    options: Options
    layout: Layout
    db: GameTDB
    http: HttpClient
    reporter: Reporter
    sgdb: SgdbRuntime
    steam: Steam | None = None
    sgdb_matches: dict[str, int] = field(default_factory=dict)
    disc_db: GameTDB = field(default_factory=lambda: GameTDB([]))  # GameTDB's list of Wii and GameCube games

    def tdb(self, target: Target) -> GameTDB:
        return self.disc_db if target.console else self.db

    @property
    def data_dir(self) -> Path:
        return self.layout.data_dir


_TDB_KINDS: dict[str, dict[str, list[str]]] = {
    "wrap": {
        "high": ["coverfullHQ", "coverfullM", "coverfull"],
        "medium": ["coverfullM", "coverfull"],
        "low": ["coverfull"],
    },
    "front": {
        "high": ["coverHQ", "coverM", "cover"],
        "medium": ["coverM", "cover"],
        "low": ["cover"],
    },
}


# (the Wii's site has the GameCube's too, and two sizes of wraps, one of fronts)
_TDB_DISC_KINDS: dict[str, dict[str, list[str]]] = {
    "wrap": {"high": ["coverfullHQ", "coverfull"], "medium": ["coverfull"], "low": ["coverfull"]},
    "front": {"high": ["cover"], "medium": ["cover"], "low": ["cover"]},
}


def fetch_disc_art(ctx: _Context, target: Target, kind: str) -> tuple[bytes | None, str]:
    """GameTDB's picture for a disc's code, else for the same game's in another region."""
    last_error = ""
    codes = [target.code, *ctx.disc_db.other_regions(target.code)[:4]]
    first = ctx.options.art_region
    # The language asked for before all else: an American disc gets the French cover of the European one.
    passes = [(code, [first]) for code in codes] if first != "auto" else []
    passes += [(code, [region for region in regions_for(code) if region != first]) for code in codes]
    for code, regions in passes:
        data, error = fetch_gametdb_art(ctx, code, kind, site="wii", regions=regions)
        if data is not None:
            return data, ""
        last_error = last_error or error
    return None, last_error


def fetch_gametdb_art(ctx: _Context, code: str, kind: str, *, site: str = "switch", regions: list[str] | None = None) -> tuple[bytes | None, str]:
    """Try GameTDB's art folders for a code. Returns (image bytes, error text)."""
    if not code or ctx.options.offline:
        return None, ""
    folders = _TDB_DISC_KINDS if site == "wii" else _TDB_KINDS
    quality = ctx.options.quality if ctx.options.quality in folders[kind] else "high"
    kinds = folders[kind][quality]
    if regions is None:
        first = ctx.options.art_region
        regions = regions_for(code, first)
        if first != "auto":
            # (in this language at any size, before a larger one in another)
            data, error = fetch_gametdb_art(ctx, code, kind, site=site, regions=regions[:1])
            if data is not None or error:
                return data, error
            # (then the European box, sold in France too, before the American one)
            regions = sorted(regions[1:], key=lambda region: first == "FR" and region != "EN")
    extensions = ("png",) if site == "wii" else ("jpg", "png")  # Switch and 3DS art is JPEG; try PNG too.
    last_error = ""
    for folder in kinds:
        for region in regions:
            for ext in extensions:
                url = f"https://art.gametdb.com/{site}/{folder}/{region}/{code}.{ext}"
                try:
                    response = ctx.http.get(url, max_bytes=24 * 1024 * 1024)
                except NetworkError as exc:
                    return None, str(exc)
                if response.status == 200 and len(response.body) > 1000 and looks_like_image(response.body):
                    return response.body, ""
                if response.status not in (403, 404, 410) and response.status >= 500:
                    last_error = f"GameTDB answered HTTP {response.status}"
    return None, last_error


def fetch_picture(ctx: _Context, urls: Iterable[str]) -> tuple[bytes | None, str]:
    """The first of these addresses that answers with a picture. Returns (bytes, address)."""
    if ctx.options.offline:
        return None, ""
    for url in urls:
        try:
            response = ctx.http.get(url, max_bytes=32 * 1024 * 1024)
        except NetworkError as exc:
            ctx.reporter.detail(str(exc))
            continue
        if response.status == 200 and looks_like_image(response.body):
            return response.body, url
    return None, ""


def _sgdb_bundle(ctx: _Context, target: Target, needed: set[str]) -> SgdbBundle:
    """Pick one SteamGridDB game for this target and fetch the needed image lists."""
    if not needed:
        return SgdbBundle()
    client = ctx.sgdb.check()
    if client is None:
        return SgdbBundle()
    if target.sgdb_game_id:
        # A game picked by the user in the interactive search: use it alone.
        candidates = [target.sgdb_game_id]
    else:
        try:
            candidates = client.candidate_ids(target.titles)
        except SgdbError as exc:
            _note_sgdb_error(ctx, exc)
            return SgdbBundle()
    for game_id in candidates:
        if ctx.sgdb.check() is None:
            return SgdbBundle()
        bundle = SgdbBundle(game_id=game_id)
        try:
            if "cover" in needed or "hero" in needed or "logo" in needed:
                if "cover" in needed:
                    covers = client.images(game_id, "cover")
                    bundle.cover = covers[0] if covers else client.any_grid(game_id)
                if "logo" in needed:
                    logos = client.images(game_id, "logo")
                    bundle.logo = logos[0] if logos else None
                if "hero" in needed:
                    bundle.heroes = client.images(game_id, "hero")
            if "square" in needed or "icon" in needed:
                squares = client.images(game_id, "square")
                bundle.square = squares[0] if squares else None
                if bundle.square is None:
                    icons = client.images(game_id, "icon")
                    bundle.icon = icons[0] if icons else None
        except SgdbError as exc:
            _note_sgdb_error(ctx, exc)
            continue
        useful = (
            bundle.cover is not None
            or bundle.square is not None
            or bundle.icon is not None
            or bool(bundle.heroes)
        )
        if useful:
            return bundle
    return SgdbBundle()


def _note_sgdb_error(ctx: _Context, exc: SgdbError) -> None:
    text = str(exc)
    if "refused the API key" in text or "No SteamGridDB API key" in text:
        ctx.sgdb.mark_fatal(text)
    else:
        ctx.reporter.detail(f"SteamGridDB: {text}")


def _local_icon_bytes(games: Iterable[Game]) -> bytes | None:
    # Prefer a folder's icon file over an icon embedded in a NUP.
    for game in games:
        if game.icon_path is not None:
            data = _read_bytes(game.icon_path)
            if data:
                return data
    for game in games:
        if game.icon:
            return game.icon
    return None


def _save_wrap_or_front(
    ctx: _Context,
    target: Target,
    kind: str,
    data: bytes,
    bases: list[Path],
    dest: Path,
    art: dict[str, Any],
    *,
    imported: bool = False,
) -> None:
    try:
        payload = ensure_compatible_image(data)
        atomic_write_bytes(dest, payload)
    except (ImageProblem, OSError) as exc:
        art[kind] = {"status": "failed", "file": None, "error": str(exc)}
        return
    if ctx.options.force or imported:
        # (the menu would go on showing one filed under the game's code, or with another ending)
        _remove_other_pictures(bases, dest)
    art[kind] = {"status": "imported" if imported else "downloaded", "file": _rel(ctx.layout, dest), "error": None}


def _import_picture(target: Target, kind: str, convert: Callable[[str], bytes], result: TargetResult) -> bytes | None:
    path = target.imported.get(kind)
    if path is None:
        return None
    try:
        return convert(str(path))
    except ImageProblem as exc:
        result.errors.append(f"{path.name}: {exc}")
        return None


def _cover_source(ctx: _Context, target: Target, kind: str) -> str:
    """Where the cover on the card came from, as an earlier run noted: imported, gametdb, made, or '' (not known)."""
    path = ctx.data_dir / "metadata" / f"{window_safe_filename(target.art_id)}.json"
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))["art"][kind]
        if entry.get("source"):
            return str(entry["source"])
        return "imported" if entry.get("status") == "imported" else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _library_games(ctx: _Context, targets: list[Target]) -> list[LibraryGame]:
    """``targets`` as pictures are matched to them."""
    library: list[LibraryGame] = []
    for target in targets:
        tdb = ctx.tdb(target).get(target.code) if target.code else None
        names = [target.local_title, target.display_title, *target.titles]
        if tdb is not None:
            names += [tdb.title, *(locale.get("title", "") for locale in tdb.locales.values())]
        names = [name for name in dict.fromkeys(names) if name and not title_is_placeholder(name, target.title_id)]
        library.append(LibraryGame(key=target.key, title_id=target.title_id, code=target.code, names=names, console=target.console))
    return library


def _plan_covers(ctx: _Context, targets: list[Target], folder: Path) -> ImportPlan:
    """Match the pictures of ``folder`` to ``targets``, and say what goes where."""
    own_folders = [ctx.data_dir / name for name in ("covers", "cache", "backgrounds", "folders")]
    plan = plan_import(find_pictures(folder, leave_out=own_folders), _library_games(ctx, targets))
    ctx.reporter.info(f"Importing covers from {folder}: {plan.pictures} picture{'' if plan.pictures == 1 else 's'} found.")
    for target in targets:
        for kind, cover in plan.covers.get(target.key, {}).items():
            target.imported[kind] = cover.path
            label = ("case wrap" if kind == "wrap" else "front") + (f", {target.console}" if target.console else "")
            check = "" if cover.exact else " (names differ, please check)"
            ctx.reporter.info(f"  {cover.path.name} -> {_display_title(target)}, {label}{check}")
    return plan


def _lacks_real_cover(result: TargetResult) -> bool:
    wrap = result.art.get("wrap") or {}
    if wrap.get("status") == "skipped":
        return False
    # (a cover from before sources were noted can't be GameTDB's when the game has no code there)
    return not wrap.get("file") or wrap.get("source") == "made" or (not wrap.get("source") and not result.target.code)


def _ask_for_covers(ctx: _Context, results: list[TargetResult], input_fn: Any, say: Any) -> None:
    """Have the user download the covers no source has, and import them from where they were saved."""
    by_key = {result.target.key: result for result in results}
    # (what else is missing was looked for already)
    importing = replace(ctx, options=replace(ctx.options, force=False, skip=ctx.options.skip | {"icon", "background"}))

    def ask(prompt: str) -> str | None:
        try:
            return input_fn(prompt)
        except (EOFError, KeyboardInterrupt):
            return None

    def lacking() -> list[TargetResult]:
        return [result for result in results if _lacks_real_cover(result)]

    def use(result: TargetResult, pictures: dict[str, Path]) -> None:
        result.target.imported = pictures
        before = len(result.errors)
        art = _process_target(importing, result.target)
        result.errors.extend(art.errors)
        result.art.update({kind: art.art[kind] for kind in ("wrap", "front") if kind in art.art})
        name = _display_title(result.target)
        if any((result.art.get(kind) or {}).get("status") == "imported" for kind in pictures):
            say(f"  {name}: {', '.join(path.name for path in pictures.values())} imported.")
        for error in result.errors[before:]:
            say(f"  {name}: {error}")

    def take(path: Path) -> None:
        waiting = lacking()
        if path.is_file():
            pictures = [path]
        else:
            own_folders = [ctx.data_dir / name for name in ("covers", "cache", "backgrounds", "folders")]
            pictures = find_pictures(path, leave_out=own_folders)
        # Matched against every game, so that another game's cover isn't taken for the nearest one here.
        plan = plan_import(pictures, _library_games(ctx, [result.target for result in results]))
        wanted = {result.target.key for result in waiting}
        found = {key: kinds for key, kinds in plan.covers.items() if key in wanted}
        for key, kinds in found.items():
            unsure = [cover for cover in kinds.values() if not cover.exact]
            if unsure:
                names = ", ".join(cover.path.name for cover in unsure)
                answer = ask(f"  Is {names} the cover of {_display_title(by_key[key].target)}? [Y/n]: ")
                if answer is None or answer.strip().lower() not in ("", "y", "yes"):
                    kinds = {kind: cover for kind, cover in kinds.items() if cover.exact}
            if kinds:
                use(by_key[key], {kind: cover.path for kind, cover in kinds.items()})
        if found:
            return
        if len(pictures) != 1 or not path.is_file():
            say(f"  {len(pictures)} picture{'' if len(pictures) == 1 else 's'} there, none named like one of these games.")
            say("  Give one picture's own path to choose its game yourself.")
            return
        # One picture, and its name doesn't tell: the user does.
        try:
            width, height = picture_size(path)
        except ImageProblem as exc:
            say(f"  {path.name}: {exc}")
            return
        kind = picture_kind(width, height)
        if not kind:
            say(f"  {path.name}: {width}x{height} is neither the shape of a case wrap nor of a front cover.")
            return
        answer = (ask(f"  Which game is {path.name} for? Its number above [Enter = none]: ") or "").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(waiting):
            use(waiting[int(answer) - 1], {kind: path})

    if lacking():
        english = {
            _display_title(result.target): result.gametdb.title if result.gametdb else result.target.english_title
            for result in results
        }
        ask_for_covers(lambda: [_display_title(result.target) for result in lacking()], take, ask, say,
                       searched_as=lambda title: english.get(title) or title)


def _process_art(ctx: _Context, target: Target, result: TargetResult) -> None:
    opts = ctx.options
    art: dict[str, Any] = {}
    if target.console and not target.code:
        # (the menu looks for a disc's cover under its code alone)
        for kind in ("wrap", "front", "icon", "backgrounds"):
            art[kind] = {"status": "skipped", "error": "no GameTDB code", **({"files": []} if kind == "backgrounds" else {"file": None})}
        result.art = art
        return
    case = target.case
    skip = opts.skip
    want_wrap = "wrap" not in skip
    want_front = "front" not in skip
    want_icon = "icon" not in skip and target.has_id
    want_background = "background" not in skip and opts.backgrounds > 0 and not opts.offline

    force = opts.force
    wrap_bases = _cover_bases(ctx.layout, target, full=True)
    front_bases = _cover_bases(ctx.layout, target, full=False)
    wrap_dest = ctx.data_dir / "covers" / "full" / f"{target.art_id}.jpg"
    front_dest = ctx.data_dir / "covers" / f"{target.art_id}.jpg"
    icon_dest = ctx.data_dir / "cache" / f"{target.title_id}.jpg"
    bg_dir = ctx.data_dir / "backgrounds" / (target.background_name or target.art_id)

    # The user's own pictures come before all others, and replace what is there.
    own_wrap = _import_picture(target, "wrap", lambda path: make_wrap(path, case), result) if want_wrap or want_front else None
    own_front = _import_picture(target, "front", lambda path: make_front(path, case), result) if want_wrap or want_front else None
    if own_wrap is not None and own_front is None:
        own_front = front_from_wrap(own_wrap, case)

    # What the user downloaded by hand is kept even with --force: no source has it. A made-up wrap
    # gives way to one made around the user's own front.
    wrap_source, front_source = _cover_source(ctx, target, "wrap"), _cover_source(ctx, target, "front")
    replace_wrap = own_wrap or (force and wrap_source != "imported") or (own_front and wrap_source == "made")
    replace_front = own_front or (force and front_source != "imported")
    existing_wrap = None if replace_wrap else _first_existing_bases(wrap_bases)
    existing_front = None if replace_front else _first_existing_bases(front_bases)
    existing_icon = None
    if want_icon:
        candidate = icon_dest
        try:
            existing_icon = candidate if (not force and candidate.is_file() and candidate.stat().st_size > 0) else None
        except OSError:
            existing_icon = None
    bg_on_disk = _picture_files(bg_dir, MENU_PICTURE_EXTS)
    existing_bg = [] if force else bg_on_disk

    need_tdb_wrap = want_wrap and existing_wrap is None and own_wrap is None
    need_tdb_front = want_front and existing_front is None and own_front is None
    if not want_wrap:
        art["wrap"] = {"status": "skipped", "file": None, "error": None}
    if not want_front:
        art["front"] = {"status": "skipped", "file": None, "error": None}
    if "icon" in skip:
        art["icon"] = {"status": "skipped", "file": None, "error": None}
    elif not target.has_id:
        art["icon"] = {"status": "skipped", "file": None, "error": "the menu shows its disc's own banner" if target.console else "no title id (icons live in cache/<title id>.jpg)"}
    if "background" in skip:
        art["backgrounds"] = {"status": "skipped", "files": [], "error": None}

    tdb_wrap: bytes | None = None
    tdb_front: bytes | None = None
    if need_tdb_wrap and target.code:
        tdb_wrap, error = fetch_disc_art(ctx, target, "wrap") if target.console else fetch_gametdb_art(ctx, target.code, "wrap")
        if not tdb_wrap and error:
            result.errors.append(f"GameTDB wrap: {error}")
    # (a disc's own fronts are 160x224 there: one cut from its wrap is three times as large)
    wrap_has_front = bool(target.console) and (tdb_wrap is not None or (existing_wrap is not None and wrap_source != "made"))
    if need_tdb_front and target.code and not wrap_has_front:
        tdb_front, error = fetch_disc_art(ctx, target, "front") if target.console else fetch_gametdb_art(ctx, target.code, "front")
        if not tdb_front and error:
            result.errors.append(f"GameTDB cover: {error}")

    # What, if anything, do we need SteamGridDB for?
    local_icon = _local_icon_bytes(target.games) if (want_icon and existing_icon is None) else None
    need_wrap_sgdb = need_tdb_wrap and tdb_wrap is None
    need_front_sgdb = need_tdb_front and tdb_front is None and not wrap_has_front
    need_sgdb_icon = want_icon and existing_icon is None and local_icon is None
    need_sgdb_bg = want_background and not existing_bg
    needed: set[str] = set()
    if (need_wrap_sgdb or need_front_sgdb) and own_front is None:
        needed.add("cover")
    if need_wrap_sgdb:
        needed.update(("logo", "hero"))  # pieces of a composed case wrap
    if need_sgdb_icon:
        needed.update(("square", "icon"))
    if need_sgdb_bg:
        needed.add("hero")
    bundle = _sgdb_bundle(ctx, target, needed) if needed and ctx.sgdb.check() is not None else SgdbBundle()
    if bundle.game_id:
        result.sgdb_game_id = bundle.game_id

    cover_bytes: bytes | None = own_front  # (a case wrap that is found nowhere is made around it)
    hero_bytes: bytes | None = None
    logo_bytes: bytes | None = None

    def load_sgdb() -> None:
        nonlocal cover_bytes, hero_bytes, logo_bytes
        if bundle.cover is not None and cover_bytes is None:
            try:
                cover_bytes = ctx.sgdb.client.download(bundle.cover.url)  # type: ignore[union-attr]
            except SgdbError as exc:
                _note_sgdb_error(ctx, exc)
        if bundle.heroes and hero_bytes is None:
            for hero in bundle.heroes[:3]:
                try:
                    hero_bytes = ctx.sgdb.client.download(hero.url)  # type: ignore[union-attr]
                    break
                except SgdbError as exc:
                    _note_sgdb_error(ctx, exc)
        if bundle.logo is not None and logo_bytes is None:
            try:
                logo_bytes = ctx.sgdb.client.download(bundle.logo.url)  # type: ignore[union-attr]
            except SgdbError as exc:
                _note_sgdb_error(ctx, exc)

    eshop_icon: bytes | None = None
    eshop_icon_tried = False

    def load_eshop_icon() -> bytes | None:
        nonlocal eshop_icon, eshop_icon_tried
        if not eshop_icon_tried and target.eshop is not None:
            eshop_icon_tried = True
            eshop_icon, _ = fetch_picture(ctx, target.eshop.icon_urls())
        return eshop_icon

    steam_art: SteamArt | None = None
    steam_tried = False

    def load_steam() -> SteamArt | None:
        nonlocal steam_art, steam_tried
        # (not for a disc: under its name Steam has a remake or a port, "Resident Evil 4" of 2023 for the GameCube's)
        if not steam_tried and ctx.steam is not None and not opts.offline and not target.console:
            steam_tried = True
            steam_art = ctx.steam.find(target.titles)
        return steam_art

    if need_wrap_sgdb or need_front_sgdb:
        load_sgdb()
        if cover_bytes is None and target.console:
            cover_bytes = tdb_front  # (small, but this very game's)
        # No key, or nothing there: Steam's portrait cover, then a poster made of the eShop's square one.
        if cover_bytes is None and load_steam() is not None:
            cover_bytes, _ = fetch_picture(ctx, steam_art.covers)  # type: ignore[union-attr]
            if cover_bytes is not None:
                try:
                    cover_bytes = make_poster(cover_bytes, case)  # wider than a case: cropping it cuts logos
                except ImageProblem as exc:
                    result.errors.append(f"Steam cover: {exc}")
                    cover_bytes = None
            if cover_bytes is not None and need_wrap_sgdb:
                if logo_bytes is None:
                    logo_bytes, _ = fetch_picture(ctx, steam_art.logos)  # type: ignore[union-attr]
                if hero_bytes is None:
                    hero_bytes, _ = fetch_picture(ctx, steam_art.heroes)  # type: ignore[union-attr]
        if cover_bytes is None and load_eshop_icon() is not None:
            try:
                cover_bytes = make_poster(eshop_icon)  # type: ignore[arg-type]
            except ImageProblem as exc:
                result.errors.append(f"make poster: {exc}")
        if cover_bytes is not None and need_wrap_sgdb and hero_bytes is None and target.eshop is not None:
            # A screenshot, as on a real case: store banners can carry ribbons such as "Demo Available".
            banner, *shots = [url for _, urls in target.eshop.backgrounds() for url in urls] or [""]
            hero_bytes, _ = fetch_picture(ctx, [url for url in (*shots, banner) if url])

    # ---- Wrap -------------------------------------------------------------
    wrap_bytes: bytes | None = None
    if want_wrap:
        if existing_wrap is not None:
            art["wrap"] = {"status": "existing", "file": _rel(ctx.layout, existing_wrap), "error": None}
        else:
            if own_wrap is not None:
                wrap_bytes = own_wrap
            elif tdb_wrap is not None:
                wrap_bytes = tdb_wrap
            elif cover_bytes is not None:
                try:
                    wrap_bytes = compose_wrap(cover_bytes, hero=hero_bytes, logo=logo_bytes, title=_display_title(target), case=case)
                except ImageProblem as exc:
                    result.errors.append(f"compose wrap: {exc}")
            if wrap_bytes is not None:
                _save_wrap_or_front(ctx, target, "wrap", wrap_bytes, wrap_bases, wrap_dest, art, imported=own_wrap is not None)
                wrap_source = "imported" if own_front is not None else "gametdb" if tdb_wrap is not None else "made"
            else:
                art["wrap"] = {"status": "missing", "file": None, "error": None}
        art["wrap"]["source"] = wrap_source if art["wrap"]["file"] else None

    # ---- Front ------------------------------------------------------------
    front_bytes: bytes | None = None
    front_file: Path | None = None
    if want_front:
        if existing_front is not None:
            front_file = existing_front
            art["front"] = {"status": "existing", "file": _rel(ctx.layout, existing_front), "error": None}
        else:
            if own_front is not None:
                front_bytes = own_front
            elif tdb_front is not None:
                front_bytes = tdb_front
            elif cover_bytes is not None:
                try:
                    front_bytes = make_front(cover_bytes, case)
                except ImageProblem as exc:
                    result.errors.append(f"make front: {exc}")
            if front_bytes is None and wrap_bytes is not None:
                try:
                    front_bytes = front_from_wrap(wrap_bytes, case)
                except ImageProblem:
                    front_bytes = None
            if front_bytes is None and existing_wrap is not None:
                try:
                    front_bytes = front_from_wrap(existing_wrap, case)
                except ImageProblem:
                    front_bytes = None
            if front_bytes is not None:
                _save_wrap_or_front(ctx, target, "front", front_bytes, front_bases, front_dest, art, imported=own_front is not None)
                if art.get("front", {}).get("status") in ("downloaded", "imported"):
                    front_file = front_dest
            else:
                art["front"] = {"status": "missing", "file": None, "error": None}
        if existing_front is None:
            front_source = "imported" if own_front is not None else "gametdb" if tdb_front is not None or tdb_wrap is not None else "made"
        art["front"]["source"] = front_source if art["front"]["file"] else None

    # If wrap is being composed and we had not loaded cover yet (cover only
    # needed for wrap): the block above already loaded it. If front needed it
    # too, both were included in `needed`.

    # ---- Icon -------------------------------------------------------------
    if want_icon and existing_icon is None and art.get("icon", {}).get("status") != "skipped":
        # The game's own icon, else the eShop's (the same picture), else SteamGridDB's.
        icon_source: bytes | str | None = local_icon or load_eshop_icon()
        if icon_source is None:
            src = bundle.square or bundle.icon
            if src is not None:
                try:
                    icon_source = ctx.sgdb.client.download(src.url)  # type: ignore[union-attr]
                except SgdbError as exc:
                    _note_sgdb_error(ctx, exc)
        if icon_source is None:
            # Fall back to the front cover (new download, SGDB cover, or file on disk).
            if front_bytes is not None:
                icon_source = front_bytes
            elif cover_bytes is not None:
                icon_source = cover_bytes
            elif front_file is not None:
                icon_source = str(front_file)
            elif existing_front is not None:
                icon_source = str(existing_front)
            elif wrap_bytes is not None:
                try:
                    icon_source = front_from_wrap(wrap_bytes, case)
                except ImageProblem:
                    icon_source = None
            elif existing_wrap is not None:
                try:
                    icon_source = front_from_wrap(existing_wrap, case)
                except ImageProblem:
                    icon_source = None
        if icon_source is not None:
            try:
                icon_bytes = make_icon(icon_source)
                atomic_write_bytes(icon_dest, icon_bytes)
                art["icon"] = {"status": "downloaded", "file": _rel(ctx.layout, icon_dest), "error": None}
            except (ImageProblem, OSError) as exc:
                art["icon"] = {"status": "failed", "file": None, "error": str(exc)}
        else:
            art["icon"] = {"status": "missing", "file": None, "error": None}
    elif want_icon and existing_icon is not None:
        art["icon"] = {"status": "existing", "file": _rel(ctx.layout, existing_icon), "error": None}

    # ---- Backgrounds ------------------------------------------------------
    if want_background:
        if existing_bg:
            art["backgrounds"] = {
                "status": "existing",
                "files": [_rel(ctx.layout, path) for path in existing_bg],
                "error": None,
            }
        else:
            heroes = bundle.heroes
            saved: list[Path] = []
            last_error = ""
            if heroes and ctx.sgdb.check() is not None:
                for hero in heroes[: opts.backgrounds + 2]:
                    if len(saved) >= opts.backgrounds:
                        break
                    try:
                        raw = ctx.sgdb.client.download(hero.url)  # type: ignore[union-attr]
                        payload = make_background(raw)
                        dest = bg_dir / f"sgdb-{hero.id}.jpg"
                        atomic_write_bytes(dest, payload)
                        saved.append(dest)
                    except (SgdbError, ImageProblem, OSError) as exc:
                        last_error = str(exc)
                        if isinstance(exc, SgdbError):
                            _note_sgdb_error(ctx, exc)
                        continue

            def keyless_pictures() -> Iterator[tuple[str, list[str]]]:
                """(file name, addresses of that picture) from the sources that need no key."""
                if target.eshop is not None:
                    yield from target.eshop.backgrounds()
                found = load_steam()
                if found is not None:
                    yield f"steam-{found.app_id}", found.heroes

            if len(saved) < opts.backgrounds:
                for stem, urls in keyless_pictures():
                    raw_picture, _ = fetch_picture(ctx, urls)
                    if raw_picture is None:
                        continue
                    dest = bg_dir / f"{stem}.jpg"
                    try:
                        atomic_write_bytes(dest, make_background(raw_picture))
                        saved.append(dest)
                    except (ImageProblem, OSError) as exc:
                        last_error = str(exc)
                    if len(saved) >= opts.backgrounds:
                        break
            if saved:
                if force and bg_dir.is_dir():
                    keep = {path.name for path in saved}
                    for old in [p for kind in ("sgdb", "eshop", "steam") for p in bg_dir.glob(f"{kind}-*")]:
                        if old.is_file() and old.name not in keep:
                            try:
                                old.unlink()
                            except OSError:
                                pass
                art["backgrounds"] = {
                    "status": "downloaded",
                    "files": [_rel(ctx.layout, path) for path in saved],
                    "error": None,
                }
            else:
                art["backgrounds"] = {
                    "status": "missing" if not last_error else "failed",
                    "files": [],
                    "error": last_error or None,
                }
    elif "backgrounds" not in art:
        if bg_on_disk and "background" not in skip:
            # Offline run, no key or backgrounds disabled: existing artwork is left untouched and reported.
            art["backgrounds"] = {
                "status": "existing",
                "files": [_rel(ctx.layout, path) for path in bg_on_disk],
                "error": None,
            }
        elif opts.offline and "background" not in skip:
            art["backgrounds"] = {"status": "skipped", "files": [], "error": "offline mode"}
        else:
            art["backgrounds"] = {"status": "skipped", "files": [], "error": None}

    result.art = art


def _process_target(ctx: _Context, target: Target) -> TargetResult:
    result = TargetResult(
        target=target,
        art={},
        gametdb=ctx.tdb(target).get(target.code) if target.code else None,
        sgdb_game_id=target.sgdb_game_id,
    )
    try:
        _process_art(ctx, target, result)
    except Exception as exc:  # Keep one bad game from stopping the batch.
        result.errors.append(f"unexpected error: {exc}")
    return result


# ---------------------------------------------------------------------------
# Metadata and info.txt


def _local_record(target: Target) -> dict[str, Any]:
    primary = target.primary
    publisher = primary.publisher or next((g.publisher for g in target.games if g.publisher), "")
    version = primary.version or next((g.version for g in target.games if g.version), "")
    return {
        "title": target.title,
        "publisher": publisher,
        "version": version,
        "sources": [
            {
                "path": game.card_path,
                "form": game.form,
                "title": game.title,
                "publisher": game.publisher,
                "version": game.version,
                "size": game.size,
                "parts": len(game.parts) if game.parts else None,
                "error": game.error or None,
                "note": game.note or None,
            }
            for game in target.games
        ],
    }


def _full_record(result: TargetResult, generated_at: str, language: str = "EN") -> dict[str, Any]:
    target = result.target
    local = _local_record(target)
    tdb = result.gametdb
    listed = target.eshop
    return {
        "schema": 1,
        "generated_by": f"{APP_NAME} {__version__}",
        "generated_at": generated_at,
        "key": target.art_id,
        "title_id": target.title_id or None,
        "console": target.console or "Switch",
        "title": target.local_title or (tdb.title if tdb is not None else (target.display_title or local["title"])),
        "local_title": local["title"],
        "publisher": local["publisher"] or (tdb.publisher if tdb else "") or (listed.publisher if listed else ""),
        "developer": tdb.developer if tdb else "",
        "version": local["version"],
        "genres": tdb.genres if tdb else (listed.genres if listed else []),
        "release_date": tdb.release_date if tdb else (listed.release_date if listed else ""),
        "gametdb_code": target.code or None,
        "gametdb_match": target.match_method or None,
        "sgdb_game_id": result.sgdb_game_id,
        "gametdb": tdb.metadata(language) if tdb is not None else None,
        "eshop": listed.metadata() if listed is not None else None,
        "art": result.art,
        "sources": local["sources"],
        "errors": result.errors,
    }


def _write_metadata(ctx: _Context, results: list[TargetResult]) -> int:
    opts = ctx.options
    if "metadata" in opts.skip:
        return 0
    meta_dir = ctx.data_dir / "metadata"
    generated_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    used_files: set[str] = set()
    summaries: list[dict[str, Any]] = []

    for result in sorted(results, key=lambda r: (_display_title(r.target).lower(), r.target.art_id)):
        target = result.target
        stem = window_safe_filename(target.art_id)
        filename = f"{stem}.json"
        counter = 2
        while filename.lower() in used_files:
            filename = f"{stem}-{counter}.json"
            counter += 1
        used_files.add(filename.lower())

        record = _full_record(result, generated_at, opts.language)
        record["metadata_file"] = f"metadata/{filename}"
        try:
            atomic_write_text(meta_dir / filename, _json_text(record))
        except OSError as exc:
            ctx.reporter.warn(f"could not write metadata for {target.title}: {exc}")
            continue

        art = result.art
        summaries.append({
            "key": target.art_id,
            "title_id": target.title_id or None,
            "console": record["console"],
            "title": record["title"],
            "publisher": record["publisher"],
            "developer": record["developer"],
            "release_date": record["release_date"],
            "genres": record["genres"],
            "gametdb_code": target.code or None,
            "gametdb_match": target.match_method or None,
            "sgdb_game_id": result.sgdb_game_id,
            "art": {
                "wrap": bool((art.get("wrap") or {}).get("file")),
                "front": bool((art.get("front") or {}).get("file")),
                "icon": bool((art.get("icon") or {}).get("file")),
                "backgrounds": len((art.get("backgrounds") or {}).get("files") or []),
            },
            "file": f"metadata/{filename}",
        })

    index = {
        "schema": 1,
        "generated_by": f"{APP_NAME} {__version__}",
        "generated_at": generated_at,
        "gametdb_version": ctx.db.version,
        "game_count": len(summaries),
        "games": summaries,
    }
    try:
        atomic_write_text(meta_dir / "index.json", _json_text(index))
    except OSError as exc:
        ctx.reporter.warn(f"could not write metadata/index.json: {exc}")
        return 0
    return len(summaries)


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def _update_info_txt(
    game: Game,
    title_id: str,
    code: str,
    db: GameTDB,
    *,
    fallback_title: str = "",
    fallback_publisher: str = "",
    overwrite_unhelpful: bool = False,
) -> bool:
    """Fill missing title/publisher (and title_id) in a game folder's info.txt."""
    if game.form != "folder":
        return False
    tdb = db.get(code) if code else None
    title = fallback_title or (tdb.title if tdb is not None else "")
    publisher = (tdb.publisher if tdb is not None else "") or fallback_publisher
    if tdb is None and not title and not publisher:
        return False
    info_path = game.host_path / "info.txt"
    try:
        original = info_path.read_text(encoding="utf-8", errors="replace") if info_path.is_file() else ""
    except OSError:
        return False
    values = parse_settings(original)
    wanted: dict[str, str] = {}
    if title_id and not values.get("title_id"):
        wanted["title_id"] = title_id
    current_title = values.get("title", "")
    if title and (
        not current_title
        or (overwrite_unhelpful and title_is_placeholder(current_title, title_id))
    ):
        wanted["title"] = title
    if publisher and not values.get("publisher"):
        wanted["publisher"] = publisher
    if not wanted:
        return False
    try:
        return update_cfg_lines(info_path, wanted)
    except OSError:
        return False


def _write_nsp_facts(ctx: _Context, results: list[TargetResult]) -> int:
    """Give the menu clean titles/publishers for NSPs without needing console keys.

    nx2-flow shows the title and publisher in ``cache/<title id>.nspfacts``
    (lines of key=value) whatever else the file says. ``size`` is its sign that
    it has read the NSP itself, with its keys: with the NSP's size there it never
    looks again, and never learns that a game is 32-bit (``bits``), which its
    loader must not start. So ``size`` is the console's to write. It is taken
    out of files that earlier versions of this tool wrote with one. What the
    console did read is kept; only an empty title or publisher is filled in.
    """
    opts = ctx.options
    if not opts.nsp_facts or "metadata" in opts.skip:
        return 0
    written = 0
    cache_dir = ctx.data_dir / "cache"
    for result in results:
        target = result.target
        tdb = result.gametdb or (ctx.db.get(target.code) if target.code else None)
        store_game = target.eshop
        for game in target.games:
            if game.form != "nsp" or not game.has_id:
                continue
            facts_path = cache_dir / f"{game.title_id}.nspfacts"
            current = read_settings(facts_path) if facts_path.is_file() else {}
            console_read_it = "bits" in current or "error" in current
            wanted: dict[str, str | None] = {}
            if not console_read_it and "size" in current:
                wanted["size"] = None
            title = target.local_title or (tdb.title if tdb else store_game.name if store_game else "")
            publisher = tdb.publisher if tdb else store_game.publisher if store_game else ""
            for key, value in (("title", title), ("publisher", publisher)):
                # (over this tool's own earlier word: the match may have been corrected since)
                if value and value != current.get(key) and not (console_read_it and current.get(key)):
                    wanted[key] = value
            if not wanted:
                continue
            try:
                if update_cfg_lines(facts_path, wanted):
                    written += 1
            except OSError as exc:
                ctx.reporter.warn(f"could not write {facts_path.name}: {exc}")
    return written


# ---------------------------------------------------------------------------
# Folder pictures (views.txt)


def parse_view_folders(text: str) -> list[tuple[str, list[str]]]:
    """Folder names and their member card paths from nx2-flow's views.txt."""
    folders: list[tuple[str, list[str]]] = []
    current: list[str] | None = None
    for raw in text.splitlines():
        line = raw[:-1] if raw.endswith("\r") else raw
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if parts[0] == "view":
            current = None
        elif parts[0] == "folder" and len(parts) >= 2:
            folders.append((parts[1], []))
            current = folders[-1][1]
        elif parts[0] == "in" and len(parts) >= 2 and current is not None:
            current.append(parts[1])
    return folders


def _write_folder_pictures(ctx: _Context, targets: list[Target]) -> int:
    opts = ctx.options
    if "folder-pictures" in opts.skip or not opts.folder_pictures:
        return 0
    views = ctx.data_dir / "views.txt"
    if not views.is_file():
        return 0
    try:
        text = views.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    folders = parse_view_folders(text)
    if not folders:
        return 0
    card_map: dict[str, Target] = {}
    for target in targets:
        for game in target.games:
            card_map[game.card_path] = target
            if "#" in game.card_path:
                card_map.setdefault(game.card_path.split("#", 1)[0], target)

    pictures_dir = ctx.data_dir / "folders"
    written = 0
    for name, members in folders:
        base = pictures_dir / folder_icon_name(name)
        png_path = Path(str(base) + ".png")
        jpg_path = Path(str(base) + ".jpg")
        if not opts.force and (png_path.is_file() or jpg_path.is_file()):
            continue
        source: bytes | None = None
        for member in members:
            target = card_map.get(member) or card_map.get(member.split("#", 1)[0])
            if target is None:
                continue
            candidates: list[Path] = []
            if target.has_id:
                candidates.append(ctx.data_dir / "cache" / f"{target.title_id}.jpg")
            existing_front = _first_existing_bases(_cover_bases(ctx.layout, target, full=False))
            if existing_front is not None:
                candidates.append(existing_front)
            existing_wrap = _first_existing_bases(_cover_bases(ctx.layout, target, full=True))
            if existing_wrap is not None:
                candidates.append(existing_wrap)
            for candidate in candidates:
                try:
                    if candidate.is_file() and candidate.stat().st_size > 0:
                        source = candidate.read_bytes()
                        break
                except OSError:
                    continue
            if source is not None:
                break
        if source is None:
            ctx.reporter.detail(f"folder picture for '{name}': no member has artwork yet")
            continue
        try:
            png = make_square_png(source)
            atomic_write_bytes(png_path, png)
            if opts.force:
                try:
                    jpg_path.unlink(missing_ok=True)
                except OSError:
                    pass
            written += 1
            ctx.reporter.detail(f"folder picture: {name} -> folders/{png_path.name}")
        except (ImageProblem, OSError) as exc:
            ctx.reporter.warn(f"could not make folder picture for '{name}': {exc}")
    return written


# ---------------------------------------------------------------------------
# Reporting helpers


def _status_summary(result: TargetResult) -> str:
    parts: list[str] = []
    for kind, label in (("wrap", "wrap"), ("front", "cover"), ("icon", "icon")):
        entry = result.art.get(kind)
        if not entry:
            continue
        status = entry.get("status")
        if status == "downloaded":
            parts.append(label)
        elif status == "existing":
            parts.append(f"{label} (kept)")
        elif status == "imported":
            parts.append(f"{label} (imported)")
        elif status in ("failed", "missing") and entry.get("error"):
            parts.append(f"{label} FAILED")
    bg = result.art.get("backgrounds")
    if bg:
        files = bg.get("files") or []
        if bg.get("status") == "downloaded":
            parts.append(f"{len(files)} background" + ("" if len(files) == 1 else "s"))
        elif bg.get("status") == "existing":
            parts.append(f"backgrounds (kept {len(files)})")
        elif bg.get("status") == "failed":
            parts.append("background FAILED")
    if not parts:
        if not result.target.code:
            if result.sgdb_game_id:
                return "matched on SteamGridDB, no changes"
            return "matched on the eShop list, no changes" if result.target.eshop else "no match"
        return "no changes"
    return ", ".join(parts)


# ---------------------------------------------------------------------------
# Interactive search for games GameTDB did not match automatically

SGDB_MATCHES_FILE = "sgdb-matches.json"


def _sgdb_matches_path(data_dir: Path) -> Path:
    return data_dir / "metadata" / SGDB_MATCHES_FILE


def _load_sgdb_matches(data_dir: Path) -> dict[str, int]:
    """Saved SteamGridDB picks: ``{art key: game id}`` (tolerates older wrapper objects)."""
    try:
        raw = json.loads(_sgdb_matches_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            value = value.get("id")
        try:
            game_id = int(value)
        except (TypeError, ValueError):
            continue
        if game_id > 0:
            out[str(key)] = game_id
    return out


def _load_sgdb_names(data_dir: Path) -> dict[str, str]:
    """Saved SteamGridDB game names: ``{art key: game name}``."""
    try:
        raw = json.loads(_sgdb_matches_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(value, dict) and isinstance(value.get("name"), str) and value["name"].strip():
            out[str(key)] = value["name"].strip()
    return out


def _save_sgdb_match(data_dir: Path, key: str, game_id: int, name: str = "") -> None:
    try:
        raw = json.loads(_sgdb_matches_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    raw[str(key)] = {"id": int(game_id), "name": name.strip()} if name.strip() else {"id": int(game_id)}
    atomic_write_text(_sgdb_matches_path(data_dir), _json_text(raw))


def _sgdb_unavailable_reason(ctx: _Context) -> str:
    if ctx.options.offline:
        return "offline mode"
    if not ctx.options.sgdb_key:
        return "no SteamGridDB API key (pass --sgdb-key, or set STEAMGRIDDB_API_KEY / SGDB_KEY)"
    return ctx.sgdb.fatal or "SteamGridDB is unavailable"


def _interactive_sgdb(ctx: _Context, target: Target, ask: Any, say: Any, *, default_name: str = "") -> bool:
    """Prompt for a SteamGridDB name, list matches and remember the pick. True if one was chosen."""
    client = ctx.sgdb.check()
    if client is None:
        say(f"  SteamGridDB search is unavailable ({_sgdb_unavailable_reason(ctx)}).")
        return False
    default = (default_name or target.title).strip()
    pending_name: str | None = None
    while True:
        if pending_name is not None:
            name = pending_name
            pending_name = None
        else:
            answer = ask(f"  SteamGridDB game name [{default}]: ")
            if answer is None:
                return False
            name = answer.strip() or default
        if not name:
            say("  Skipped.")
            return False
        try:
            results = client.search(name)[:10]
        except SgdbError as exc:
            _note_sgdb_error(ctx, exc)
            say(f"  SteamGridDB search failed: {exc}")
            return False
        if not results:
            say(f'  SteamGridDB has no game called "{name}". Try another name, or press Enter to skip.')
            continue
        say(f'  SteamGridDB matches for "{name}":')
        for number, game in enumerate(results, 1):
            year = f" ({game.release_year})" if game.release_year else ""
            verified = " [verified]" if game.verified else ""
            say(f"  {number:>2}. {game.name}{year} — id {game.id}{verified}")
        choice = ask("  Choose 1-10, enter another name, or press Enter to skip: ")
        if choice is None:
            return False
        choice = choice.strip()
        if not choice:
            say("  Skipped.")
            return False
        if choice.isdigit():
            number = int(choice)
            if 1 <= number <= len(results):
                picked = results[number - 1]
                target.sgdb_game_id = picked.id
                target.display_title = picked.name
                if picked.name and picked.name not in target.titles:
                    target.titles.append(picked.name)
                ctx.sgdb_matches[target.art_id] = picked.id
                try:
                    _save_sgdb_match(ctx.data_dir, target.art_id, picked.id, picked.name)
                    say(f"  Using SteamGridDB: {picked.name} (id {picked.id}). Saved for this game.")
                except OSError as exc:
                    say(f"  Using SteamGridDB: {picked.name} (id {picked.id}). (Could not save the choice: {exc})")
                return True
            say(f"  Choose a number from 1 to {len(results)}.")
            continue
        pending_name = choice


def _name_by_id(games: list[Game], eshop: EshopCatalog, reporter: Reporter) -> None:
    """Name the games whose files don't, by their title ids: surer than a file's or a folder's name."""
    for game in games:
        if not game.has_id or not title_is_placeholder(game.own_title, game.title_id):
            continue
        found = eshop.get(game.title_id)
        if found is not None:
            reporter.detail(f"{game.host_path.name}: title id {game.title_id} is {found.name}")
            game.title = game.id_title = found.name
            game.publisher = game.publisher or found.publisher


def _suggestions(db: GameTDB, target: Target, *, limit: int = 10) -> list[TdbGame]:
    """GameTDB entries an unmatched game may be."""
    return db.suggest((title for title in target.titles if not title_is_placeholder(title, target.title_id)), limit=limit)


def _interactive_resolve(ctx: _Context, target: Target, input_fn: Any, output_fn: Any) -> None:
    """Ask for a game name, search GameTDB (then SteamGridDB), and apply the user's pick."""

    def say(text: str = "") -> None:
        output_fn(text)

    def ask(prompt: str) -> str | None:
        try:
            return input_fn(prompt)
        except (EOFError, KeyboardInterrupt):
            return None

    title_id = f" ({target.title_id})" if target.title_id else ""
    shown = _display_title(target)
    say("")
    if title_is_placeholder(shown, target.title_id):
        suffix = "" if shown.lower() == target.title_id.lower() else title_id
        say(f'No usable game title was found for "{shown}"{suffix}.')
        say("  Enter the game's name so it can be worked out which game it is.")
    else:
        say(f'No GameTDB match for "{shown}"{title_id}.')
    for line in _source_lines(target):
        say(f"  {line}")
    pending: str | None = None
    db = ctx.tdb(target)
    suggested = _suggestions(db, target)
    while True:
        if suggested:
            query = shown
        elif pending is not None:
            query = pending
            pending = None
        else:
            answer = ask("  Game name to search GameTDB [Enter = skip, 's' = SteamGridDB, code:XXXXX = set code]: ")
            if answer is None:
                return
            query = answer.strip()
        if not query:
            say("  Skipped.")
            return
        lowered = "" if suggested else query.lower()
        if target.console and lowered in ("s", "sgdb", "steamgriddb", "!"):
            say("  A GameCube or Wii game needs a GameTDB code: the menu finds its cover by it.")
            continue
        if lowered in ("s", "sgdb", "steamgriddb", "!"):
            if _interactive_sgdb(ctx, target, ask, say, default_name=target.title):
                return
            continue
        if lowered.startswith("code:"):
            code = query.split(":", 1)[1].strip().upper()
            if not _SAFE_CODE_RE.match(code):
                say("  That is not a GameTDB code (1-16 letters or digits).")
                continue
            target.set_code(code, "manual")
            found = db.get(code)
            if found is not None:
                target.display_title, target.local_title = found.title, found.title_in(ctx.options.language)
                if found.title and found.title not in target.titles:
                    target.titles.append(found.title)
                say(f"  Using [{found.code}] {_display_title(target)}.")
            else:
                say(f"  Note: [{code}] is not in the cached GameTDB list; artwork will still be requested under that code.")
            return

        results = suggested or db.search(query, limit=10)
        suggested = []
        if not results:
            say(f'  No GameTDB entries match "{query}".')
            if target.console:
                say("  Try another name, code:XXXXXX, or press Enter to skip.")
            elif ctx.sgdb.check() is not None:
                answer = ask(f'  Search SteamGridDB for "{query}" instead? [Y/n]: ')
                if answer is None:
                    return
                if answer.strip().lower() in ("", "y", "yes"):
                    if _interactive_sgdb(ctx, target, ask, say, default_name=query):
                        return
            else:
                say(f"  SteamGridDB search is unavailable ({_sgdb_unavailable_reason(ctx)}).")
                say("  Try another name, code:XXXXX, or press Enter to skip.")
            continue

        say(f'  GameTDB matches for "{query}":')
        for number, game in enumerate(results, 1):
            extras: list[str] = []
            if game.region:
                extras.append(game.region)
            if game.publisher:
                extras.append(game.publisher)
            if game.release_date:
                extras.append(game.release_date[:4])
            suffix = " — " + ", ".join(extras) if extras else ""
            say(f"  {number:>2}. [{game.code}] {game.title_in(ctx.options.language) or game.title}{suffix}")
        choice = ask("  Choose 1-10, enter another name, 's' SteamGridDB, code:XXXXX, or press Enter to skip: ")
        if choice is None:
            return
        choice = choice.strip()
        if not choice:
            say("  Skipped.")
            return
        if choice.isdigit():
            number = int(choice)
            if 1 <= number <= len(results):
                picked = results[number - 1]
                target.set_code(picked.code, "manual-search")
                target.display_title, target.local_title = picked.title, picked.title_in(ctx.options.language)
                if picked.title and picked.title not in target.titles:
                    target.titles.append(picked.title)
                say(f"  Using [{picked.code}] {_display_title(target)}.")
                return
            say(f"  Choose a number from 1 to {len(results)}.")
            continue
        pending = choice


# ---------------------------------------------------------------------------
# Main entry point


def run(
    options: Options,
    *,
    http: HttpClient | None = None,
    reporter: Reporter | None = None,
    input_fn: Any = None,
    output_fn: Any = None,
) -> RunReport:
    """Run scan + download + metadata. Network, prompts and reporting are injectable for tests."""
    layout = options.layout
    report = RunReport()
    reporter = reporter or Reporter(quiet=options.quiet, verbose=options.verbose)
    if input_fn is None:
        input_fn = input
    if output_fn is None:
        output_fn = reporter.always
    if options.jobs < 1:
        options.jobs = 1
    if options.backgrounds < 1:
        options.backgrounds = 0
    if options.offline and options.sgdb_key:
        reporter.detail("Offline mode: SteamGridDB backgrounds are skipped.")
    if http is None:
        http = HttpClient()

    data_dir = layout.data_dir
    covers_dir = data_dir / "covers"
    full_dir = covers_dir / "full"
    for folder in (data_dir, covers_dir, full_dir):
        folder.mkdir(parents=True, exist_ok=True)
    if "icon" not in options.skip:
        (data_dir / "cache").mkdir(parents=True, exist_ok=True)
    if "metadata" not in options.skip:
        (data_dir / "metadata").mkdir(parents=True, exist_ok=True)

    reporter.info(f"nx2-flow data: {data_dir}")
    reporter.info(f"Games folder:  {layout.games_dir}")

    # Existing GameTDB codes (manual corrections are kept unless --rematch-ids).
    ids_path = covers_dir / "ids.txt"
    existing_ids = {key.lower(): value.strip().upper() for key, value in read_settings(ids_path).items() if value.strip()}

    eshop = EshopCatalog(
        options.cache_dir,
        http,
        refresh=options.refresh_gametdb,
        offline=options.offline,
        log=reporter.info,
        language=options.language,
    )
    try:
        db = load_gametdb(
            options.cache_dir,
            http if not options.offline else None,
            refresh=options.refresh_gametdb and not options.offline,
            offline=options.offline,
            log=reporter.info,
        )
    except GameTDBError as exc:
        if not len(eshop):
            raise
        reporter.warn(f"{exc} Continuing with the eShop list alone.")
        db = GameTDB([])

    names_changed = len(db) > 0 and write_names_file(db, covers_dir / "gametdb-names.txt")
    if names_changed:
        reporter.detail(f"wrote {covers_dir / 'gametdb-names.txt'}")

    games, scan_warnings = scan_games(layout)
    discs, disc_warnings = scan_discs(layout)
    scan_warnings += disc_warnings
    report.games_found = len(games) + len(discs)
    disc_db = GameTDB([])
    if discs:
        reporter.info(f"GameCube and Wii: {', '.join(map(str, disc_folders(layout.card_root, data_dir))) or layout.games_dir}")
        try:
            disc_db = load_gametdb(
                options.cache_dir,
                http if not options.offline else None,
                refresh=options.refresh_gametdb and not options.offline,
                offline=options.offline,
                log=reporter.info,
                site="wii",
            )
        except GameTDBError as exc:
            reporter.warn(f"{exc} Continuing with the codes of the discs alone.")
        if layout.card_root is not None and not installed_plugins(layout.card_root, data_dir):
            reporter.info(
                "  The menu lists these games through its Dolphin plugin, which isn't on this card: "
                f"put nx2-flow's docs/plugins/dolphin.ini in {data_dir / 'plugins'}."
            )
    for warning in scan_warnings:
        reporter.warn(warning)
        report.warnings.append(warning)
    if not games and not discs:
        reporter.warn(f"no games found in {layout.games_dir}")
        # Still produce an empty metadata index so the output is consistent.
        _write_metadata(_Context(options, layout, db, http, reporter, SgdbRuntime(None, reporter)), [])
        report.targets = 0
        return report

    _name_by_id(games, eshop, reporter)

    sgdb_matches = _load_sgdb_matches(data_dir)
    sgdb_names = _load_sgdb_names(data_dir)
    targets, id_updates, _ = _build_targets(games, existing_ids, options, db, sgdb_matches, sgdb_names, eshop)
    targets += _build_disc_targets(discs, existing_ids, options, disc_db, len(targets))
    report.targets = len(targets)
    matched = sum(1 for t in targets if t.code)
    report.matched = matched
    for target in targets:
        found = (disc_db if target.console else db).get(target.code) if target.match_method == "gametdb-close" else None
        if found is not None:
            report.close.append(f'"{target.title}" = [{found.code}] {found.title}')
    reporter.info(f"Found {report.games_found} game entr{'y' if report.games_found == 1 else 'ies'} in {len(targets)} title group{'s' if len(targets) != 1 else ''}; {matched} matched on GameTDB.")

    sgdb_client: SteamGridDB | None = None
    if options.sgdb_key and not options.offline:
        sgdb_client = SteamGridDB(options.sgdb_key, http)
    elif options.sgdb_key and options.offline:
        reporter.detail("Offline run: SteamGridDB is not contacted.")
    elif not options.sgdb_key and any(k not in options.skip for k in ("wrap", "front", "icon", "background")) and not options.offline:
        reporter.detail("No SteamGridDB key: using GameTDB, the Nintendo eShop and Steam, which need none.")

    ctx = _Context(options, layout, db, http, reporter, SgdbRuntime(sgdb_client, reporter), Steam(http, options.language), sgdb_matches, disc_db)

    for line in report.close:
        reporter.info(f"  Matched under another name: {line}")

    # ---- Interactive search, only for games that no list could name. ----
    pending_search = [t for t in targets if not t.code and t.sgdb_game_id is None and t.eshop is None]
    if pending_search and options.interactive:
        reporter.info(
            f"{len(pending_search)} game{' has' if len(pending_search) == 1 else 's have'} no match in any list; "
            "asking for a search name..."
        )
        for target in pending_search:
            _interactive_resolve(ctx, target, input_fn, output_fn)
            if target.code and target.has_id:
                id_updates[target.title_id.lower()] = target.code
            if target.code:
                reporter.info(f"  {_display_title(target)}: matched GameTDB [{target.code}]")
            elif target.sgdb_game_id:
                reporter.info(f"  {_display_title(target)}: matched SteamGridDB id {target.sgdb_game_id}")
            else:
                reporter.info(f"  {_display_title(target)}: left unmatched")
    elif pending_search and not options.interactive:
        reporter.detail("No interactive search for unmatched games (run in a terminal or pass --interactive).")
    report.matched = sum(1 for t in targets if t.code)

    id_updates.update(_disc_id_lines(targets, existing_ids))

    if options.import_covers is not None:
        # (after the search above: by then a game may have its real name)
        report.import_problems = _plan_covers(ctx, targets, options.import_covers).problems
        for problem in report.import_problems:
            reporter.warn(f"cover not imported: {problem}")

    total = len(targets)
    done = 0
    results: list[TargetResult] = []

    def log_result(result: TargetResult) -> None:
        nonlocal done
        done += 1
        summary = _status_summary(result)
        shown_title = _display_title(result.target)
        reporter.info(f"[{done}/{total}] {shown_title}: {summary}")
        for error in result.errors:
            reporter.warn(f"{shown_title}: {error}")
        if options.verbose:
            for line in _source_lines(result.target, full_path=True):
                reporter.detail(f"    {line}")
            if result.target.code:
                reporter.detail(f"    id={result.target.title_id or '-'} code={result.target.code} ({result.target.match_method})")

    if options.jobs <= 1 or total <= 1:
        for target in targets:
            result = _process_target(ctx, target)
            results.append(result)
            log_result(result)
    else:
        with ThreadPoolExecutor(max_workers=min(options.jobs, total)) as pool:
            futures = {pool.submit(_process_target, ctx, target): target for target in targets}
            for future in as_completed(futures):
                target = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # pragma: no cover - _process_target catches
                    result = TargetResult(target=target, art={}, errors=[f"unexpected error: {exc}"])
                # Re-fetch the metadata object in case the worker skipped it.
                if result.gametdb is None and target.code:
                    result.gametdb = ctx.tdb(target).get(target.code)
                results.append(result)
                log_result(result)

    results.sort(key=lambda r: r.target.index)
    if options.interactive and options.ask_covers:
        _ask_for_covers(ctx, results, input_fn, output_fn)
    report.results = results
    for result in results:
        report.errors.extend(f"{_display_title(result.target)}: {e}" for e in result.errors)
        for kind in ("wrap", "front", "icon"):
            status = (result.art.get(kind) or {}).get("status")
            if status == "downloaded":
                report.art_downloaded += 1
            elif status == "imported":
                report.art_imported += 1
            elif status == "existing":
                report.art_kept += 1
            elif status == "failed":
                report.art_failed += 1
        bg = result.art.get("backgrounds") or {}
        if bg.get("status") == "downloaded":
            report.art_downloaded += len(bg.get("files") or [])
        elif bg.get("status") == "existing":
            report.art_kept += len(bg.get("files") or [])
        elif bg.get("status") == "failed":
            report.art_failed += 1

    report.matched = sum(1 for r in results if r.target.code)
    report.sgdb_matched = sum(1 for r in results if not r.target.code and r.sgdb_game_id)
    report.eshop_matched = sum(1 for r in results if not r.target.code and not r.sgdb_game_id and r.target.eshop)
    report.unmatched = [
        _display_title(r.target) for r in results
        if not r.target.code and not r.sgdb_game_id and not r.target.eshop
    ]

    for result in results:
        if not result.target.code and not result.sgdb_game_id and not result.target.eshop:
            suggested = _suggestions(ctx.tdb(result.target), result.target, limit=3)
            if suggested:
                report.suggestions[_display_title(result.target)] = suggested

    # ---- Write covers/ids.txt (manual keys preserved; new matches added). ----
    if id_updates:
        combined = dict(read_settings(ids_path))
        # Drop case-variant duplicates of keys we are about to update.
        for lower_id, code in id_updates.items():
            for existing_key in list(combined):
                if existing_key.lower() == lower_id and existing_key != lower_id:
                    del combined[existing_key]
            combined[lower_id] = code
        new_text = settings_text(combined)
        try:
            current = ids_path.read_text(encoding="utf-8", errors="replace") if ids_path.is_file() else ""
        except OSError:
            current = ""
        if new_text != current:
            atomic_write_text(ids_path, new_text)
            reporter.detail(f"wrote {ids_path}")

    # ---- Folder metadata in info.txt: --update-info-txt, plus automatic
    # repair for unnamed folders whose title was only a number/id. ----
    updated = 0
    for result in results:
        target = result.target
        tdb = result.gametdb
        listed = target.eshop
        fallback_title = target.local_title or (tdb.title if tdb is not None else "") or target.display_title or (listed.name if listed else "")
        fallback_publisher = (tdb.publisher if tdb is not None else "") or (listed.publisher if listed else "")
        for game in target.games:
            # An update's or DLC's own folder is not a game in the menu: its base is the one to name.
            if game.form != "folder" or is_update_or_dlc_folder(game.host_path):
                continue
            auto_fix = (
                game.title_unknown
                and bool(fallback_title)
                and "metadata" not in options.skip
            )
            if not (options.update_info_txt or auto_fix):
                continue
            if not target.code and not fallback_title:
                continue
            code = target.code if tdb is not None else ""
            if _update_info_txt(
                game,
                target.title_id,
                code,
                db,
                fallback_title=fallback_title,
                fallback_publisher=fallback_publisher,
                overwrite_unhelpful=True,
            ):
                updated += 1
                reporter.detail(f"updated info.txt: {game.host_path}")
    report.info_updated = updated

    # ---- Metadata JSON. ----
    report.metadata_written = _write_metadata(ctx, results)

    # ---- NSP facts the menu reads for title/publisher (no console keys needed). ----
    report.nsp_facts_written = _write_nsp_facts(ctx, results)

    # ---- Folder pictures for views.txt folders. ----
    report.folder_pictures_written = _write_folder_pictures(ctx, targets)

    # ---- Optional: make menu.cfg offline-only. ----
    if options.offline_menu_cfg:
        cfg_path = data_dir / "menu.cfg"
        changed = update_cfg_lines(cfg_path, {
            "cover_match": "off",
            "backgrounds": "off",
            "sgdb_key": None,
        })
        if changed:
            reporter.info(f"Updated {cfg_path} for offline-only use (cover_match=off, backgrounds=off, sgdb_key removed).")

    return report
