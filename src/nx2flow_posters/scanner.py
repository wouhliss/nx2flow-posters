"""Find games in an nx2-flow games folder and read their identities.

The rules follow nx2-flow itself (menu/source/library.cpp, menu/source/nup.cpp
and the companion app's scan):

* NUP containers, whole or in parts (``.nup.001``, ``.nup.part1``, ``.nup.aa``,
  ``.nu0``, ``Game.001.nup``, or bare ``00``/``01`` files in their own folder);
* NSP packages, whole or in parts;
* XCI game-card dumps (title id from ``[0100...]`` in the name or from the
  menu's ``cache/<hash>.xcigames`` file);
* unpacked game folders (``exefs/`` + ``romfs.bin``/``romfs/``/``rom32.map``/
  ``romfs.map``), with metadata from ``info.txt``, ``direct.txt``,
  ``exefs/main.npdm`` and ``control.nacp``.

Only headers and small metadata blocks are read, never whole game files.
"""

from __future__ import annotations

import os
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .names import clean_title, words
from .nx2flow import Layout, parse_settings, read_settings, to_card_path

MAX_PARTS = 64
PART_INDEX_LIMIT = 1024
MAX_TOC_PACKAGES = 256
MAX_FACT_BLOCK = 8 * 1024 * 1024
SEARCH_DEPTH = 3
_NUP_MAGIC = b"NUP\x01"
_TOC_MAGIC = b"TOC\x01"

_SKIP_DIRS = {
    "covers", "cache", "styles", "backgrounds", "folders", "metadata",
    "plugins", "movies", "compat", ".git",
}

_GAME_ID_RE = re.compile(r"^[0-9a-f]{16}$")
_ID_IN_NAME_RE = re.compile(r"\[([0-9a-fA-F]{16})\]")
_PLAIN_BRACKETS_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")


class ScanError(Exception):
    """The games folder itself could not be read."""


@dataclass
class Game:
    host_path: Path
    card_path: str
    form: str  # "nup", "nsp", "xci", "folder" or "disc" (discs.py)
    title: str
    title_id: str = ""
    publisher: str = ""
    version: str = ""
    size: int = 0
    parts: list[Path] = field(default_factory=list)
    icon: bytes | None = None
    icon_path: Path | None = None
    error: str = ""
    note: str = ""
    own_title: str = ""  # Title read from the game itself (not the file name)
    file_title: str = ""  # Title derived from the file/folder name
    title_unknown: bool = False  # No real title found; title is a placeholder folder/id
    menu_title: str = ""  # The file name as the menu shows it, release tags and all
    other_titles: list[str] = field(default_factory=list)  # Other languages', the user's own name for it
    folder_title: str = ""  # Name of the folder that holds this game alone
    id_title: str = ""  # Name its title id is listed under, when its files have none
    console: str = ""  # "GameCube" or "Wii", for a disc
    disc_code: str = ""  # Its code there, "RMCP01"
    menu_reads_code: bool = True  # False: the menu can't read that code from the file
    ids_keys: list[str] = field(default_factory=list)  # What covers/ids.txt calls it

    @property
    def has_id(self) -> bool:
        return bool(_GAME_ID_RE.match(self.title_id))

    @property
    def is_nameless(self) -> bool:
        """Neither the game nor its file's name says what it is called."""
        return title_is_placeholder(self.own_title, self.title_id) and title_is_placeholder(self.file_title, self.title_id)

    @property
    def is_update(self) -> bool:
        return self.has_id and self.title_id.endswith("800")


@dataclass(frozen=True)
class _PartName:
    kind: str  # number, word, letters, nux, mid, midword, bare
    index: int
    stem: str


def _digits(text: str) -> int | None:
    if 1 <= len(text) <= 4 and text.isascii() and text.isdigit():
        return int(text)
    return None


def _part_word(text: str) -> int | None:
    if len(text) > 4 and text[:4].lower() == "part":
        return _digits(text[4:])
    return None


def part_name(name: str) -> _PartName | None:
    """Port of nup_part_name from loader/runtime/nupparts.h (common cases)."""
    if not name or name.startswith("."):
        return None
    dot = name.rfind(".")
    if dot < 0:
        value = _digits(name)
        return _PartName("bare", value, "") if value is not None else None
    stem, ext = name[:dot], name[dot + 1 :]
    if not stem:
        return None
    value = _digits(ext)
    if value is not None:
        return _PartName("number", value, stem)
    value = _part_word(ext)
    if value is not None:
        return _PartName("word", value, stem)
    if 2 <= len(ext) <= 3 and stem.lower().endswith(".nup") and re.fullmatch("[a-z]+", ext):
        # split's own way: Game.nup.aa, .ab ... (base-26)
        value = 0
        for ch in ext:
            value = value * 26 + (ord(ch) - ord("a"))
        return _PartName("letters", value, stem)
    if len(ext) == 3 and ext[:2].lower() == "nu" and ext[2] in "0123456789":
        return _PartName("nux", int(ext[2]), stem)
    if ext.lower() == "nup" and stem:
        prev = stem.rfind(".")
        if prev <= 0:
            return None
        mid = stem[prev + 1 :]
        value = _digits(mid)
        kind = "mid"
        if value is None:
            value = _part_word(mid)
            kind = "midword"
        if value is None:
            return None
        return _PartName(kind, value, stem[:prev])
    return None


def menu_name(name: str) -> str:
    """The menu's PlainName to the letter: what it files a game with no title id under."""
    stem = name[: name.rfind(".")] if "." in name else name
    return _PLAIN_BRACKETS_RE.sub("", stem).strip() or name


def file_title_of(name: str) -> str:
    """The game's title as a file's name tells it, without its ending and release tags."""
    dot = name.rfind(".")
    return clean_title(name[:dot] if dot > 0 else name) or name


def id_in_name(name: str) -> str:
    match = _ID_IN_NAME_RE.search(name)
    return match.group(1).lower() if match else ""


def _hex16(value: int) -> str:
    return f"{value & 0xFFFFFFFFFFFFFFFF:016x}"


def _le16(data: bytes, at: int) -> int:
    return struct.unpack_from("<H", data, at)[0]


def _le32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0]


def _le64(data: bytes, at: int) -> int:
    return struct.unpack_from("<Q", data, at)[0]


def _magic(data: bytes, at: int, magic: bytes) -> bool:
    return len(data) >= at + len(magic) and data[at : at + len(magic)] == magic


def _decode_text(raw: bytes) -> str:
    raw = raw.split(b"\x00", 1)[0]
    return raw.decode("utf-8", errors="replace").strip()


def _cstring(data: bytes, at: int, limit: int) -> str:
    end = data.find(b"\x00", at, at + limit)
    if end < 0:
        end = min(len(data), at + limit)
    return data[at:end].decode("utf-8", errors="replace").strip()


def _read_at(path: Path, offset: int, size: int) -> bytes:
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            return handle.read(size)
    except OSError:
        return b""


def read_at(parts: list[Path], offset: int, size: int) -> bytes:
    """Read across a container's parts, as if they were one file."""
    if size <= 0 or not parts:
        return b""
    out = bytearray()
    remaining = size
    for part in parts:
        try:
            part_size = part.stat().st_size
        except OSError:
            break
        if offset >= part_size:
            offset -= part_size
            continue
        try:
            with part.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read(remaining)
        except OSError:
            break
        out += chunk
        remaining -= len(chunk)
        offset = 0
        if remaining <= 0:
            break
    return bytes(out)


# ---------------------------------------------------------------------------
# NACP / NPDM helpers


def _nacp_entries(nacp: bytes) -> list[tuple[str, str]]:
    """(title, publisher) of each language a control.nacp has.

    Supports uncompressed format 0 (16 language entries) and Horizon OS 21+
    raw-DEFLATE compressed format 1 (32 entries), like nx2-flow's FromNacp.
    """
    if len(nacp) < 0x3070:
        return []
    entries = nacp
    count = 16
    fmt = nacp[0x3215] if len(nacp) > 0x3215 else 0
    if fmt == 1:
        compressed_size = _le16(nacp, 0)
        if compressed_size <= 0 or compressed_size > 0x2FFE or 2 + compressed_size > len(nacp):
            return []
        try:
            inflater = zlib.decompressobj(-15)
            entries = inflater.decompress(nacp[2 : 2 + compressed_size], 32 * 0x300)
        except zlib.error:
            return []
        count = 32
    found: list[tuple[str, str]] = []
    for index in range(count):
        base = index * 0x300
        if base + 0x300 > len(entries):
            break
        title = _cstring(entries, base, 0x200)
        if title:
            found.append((title, _cstring(entries, base + 0x200, 0x100)))
    return found


def nacp_info(nacp: bytes) -> tuple[str, str, str]:
    """Title, publisher (the first language that has one) and display version."""
    if len(nacp) < 0x3070:
        return "", "", ""
    entries = _nacp_entries(nacp)
    title, publisher = entries[0] if entries else ("", "")
    return title, publisher, _cstring(nacp, 0x3060, 0x10)


def nacp_titles(nacp: bytes) -> list[str]:
    """The game's title in every language its control data has, each once."""
    return list(dict.fromkeys(title for title, _ in _nacp_entries(nacp)))


def npdm_program_id(npdm: bytes) -> int:
    """Program id from a main.npdm (META -> ACI0+0x10), or 0."""
    if len(npdm) < 0x80 or not _magic(npdm, 0, b"META"):
        return 0
    aci_at = _le32(npdm, 0x70)
    aci_size = _le32(npdm, 0x74)
    if aci_size < 0x18 or aci_at + aci_size > len(npdm) or not _magic(npdm, aci_at, b"ACI0"):
        return 0
    return _le64(npdm, aci_at + 0x10)


# ---------------------------------------------------------------------------
# NUP containers


@dataclass
class _NupPackage:
    title: int
    version: int
    kind: int
    facts: dict[int, bytes]


@dataclass
class NupFacts:
    title_id: str = ""
    title: str = ""
    publisher: str = ""
    version: str = ""
    icon: bytes | None = None
    titles: list[str] = field(default_factory=list)  # Every language's
    packages: int = 0
    updates: int = 0
    addons: int = 0
    container: bool = False


def read_nup(parts: list[Path]) -> tuple[NupFacts, str]:
    """Read a NUP container's superblock, TOC and package fact blocks."""
    facts_out = NupFacts()
    head = read_at(parts, 0, 0x80)
    if len(head) < 0x80 or not _magic(head, 0, _NUP_MAGIC):
        return facts_out, "invalid NUP archive (missing NUP\\x01 header)"
    facts_out.container = True
    toc_at = _le64(head, 8)
    toc_size = _le64(head, 16)
    count = _le32(head, 0x48)
    if count == 0 or count > MAX_TOC_PACKAGES or toc_size < 0x30 + count * 0x40:
        return facts_out, "invalid or unsupported NUP table of contents"
    toc = read_at(parts, toc_at, 0x30 + count * 0x40)
    if len(toc) < 0x30 + count * 0x40 or not _magic(toc, 0, _TOC_MAGIC):
        return facts_out, "invalid or unsupported NUP table of contents"

    packages: list[_NupPackage] = []
    first_fact: int | None = None
    for index in range(count):
        pos = 0x30 + index * 0x40
        pkg = _NupPackage(
            title=_le64(toc, pos),
            version=_le32(toc, pos + 0x14),
            kind=toc[pos + 0x18],
            facts={},
        )
        meta_at = _le64(toc, pos + 0x20)
        meta_size = _le32(toc, pos + 0x28)
        if 0 < meta_size <= MAX_FACT_BLOCK:
            block = read_at(parts, meta_at, meta_size)
            at = 0
            while at + 8 <= len(block):
                fact_kind = _le16(block, at)
                fact_size = _le32(block, at + 4)
                if at + 8 + fact_size > len(block):
                    break
                payload = block[at + 8 : at + 8 + fact_size]
                pkg.facts[fact_kind] = payload
                if first_fact is None and _magic(payload, 0, b"META"):
                    first_fact = fact_kind
                at += 8 + fact_size
        packages.append(pkg)

    if first_fact is None:
        first_fact = 0

    def fact(pkg: _NupPackage, which: int) -> bytes | None:
        return pkg.facts.get(first_fact + which) or None  # type: ignore[operator]

    def npdm_id(pkg: _NupPackage) -> int:
        raw = fact(pkg, 0)
        return npdm_program_id(raw) if raw else 0

    def apply_nacp(pkg: _NupPackage, target: NupFacts) -> None:
        raw = fact(pkg, 1)
        if not raw:
            return
        title, publisher, version = nacp_info(raw)
        target.titles.extend(name for name in nacp_titles(raw) if name not in target.titles)
        if not target.title and title:
            target.title = title
        if not target.publisher and publisher:
            target.publisher = publisher
        if not target.version and version:
            target.version = version

    game: _NupPackage | None = None
    update: _NupPackage | None = None
    base_title = 0
    update_title = 0
    update_title_version = 0
    facts_out.packages = count
    for pkg in packages:
        if pkg.kind == 0:
            if game is None:
                game = pkg
            if not base_title and pkg.title:
                base_title = pkg.title
        elif pkg.kind == 1:
            facts_out.updates += 1
            if update is None or pkg.version > update.version:
                update = pkg
            if pkg.title and (not update_title or pkg.version >= update_title_version):
                update_title = pkg.title
                update_title_version = pkg.version
        elif pkg.kind == 2:
            facts_out.addons += 1

    if game is None and update is None:
        return facts_out, "DLC-only NUP (base game package missing)"
    newest = update or game
    base = game or update
    assert newest is not None and base is not None

    # Canonical title id (loader/runtime/nup_title.h): base package, else the
    # update's id without its patch bits, else main.npdm's ACI0 ProgramId.
    resolved = base_title
    if not resolved and update_title:
        resolved = update_title & ~0xFFF
    if not resolved:
        for pkg in (newest, base):
            resolved = npdm_id(pkg)
            if resolved:
                break
    facts_out.title_id = _hex16(resolved) if resolved else ""

    # Newest package first, then base, as the menu fills the fields.
    seen: set[int] = set()
    for pkg in (newest, base):
        if id(pkg) in seen:
            continue
        seen.add(id(pkg))
        if not facts_out.version:
            raw = fact(pkg, 3)
            if raw:
                facts_out.version = _decode_text(raw)
        if not facts_out.title:
            raw = fact(pkg, 4)
            title = _decode_text(raw) if raw else ""
            # (a version number, "327680", where the title belongs: the control data has the real one)
            if title and not (title_is_placeholder(title) and nacp_info(fact(pkg, 1) or b"")[0]):
                facts_out.title = title
        if not facts_out.publisher:
            raw = fact(pkg, 5)
            if raw:
                facts_out.publisher = _decode_text(raw)
        if facts_out.icon is None:
            raw = fact(pkg, 2)
            if raw and len(raw) > 4 and raw[:2] == b"\xff\xd8":
                facts_out.icon = raw
        apply_nacp(pkg, facts_out)
    return facts_out, ""


# ---------------------------------------------------------------------------
# NSP header


def nsp_title_id(parts: list[Path]) -> str:
    """The base title id from the ticket name in an NSP's PFS0 table."""
    head = read_at(parts, 0, 0x10000)
    if len(head) < 16 or not _magic(head, 0, b"PFS0"):
        return ""
    count = _le32(head, 4)
    string_size = _le32(head, 8)
    names_at = 16 + 24 * count
    if count >= 1024 or names_at + string_size > len(head):
        return ""
    best = 0
    at = names_at
    end_all = names_at + string_size
    while at < end_all:
        zero = head.find(b"\x00", at, end_all)
        if zero < 0:
            break
        raw = head[at:zero]
        at = zero + 1
        name = raw.decode("ascii", errors="ignore")
        if len(name) == 36 and name.lower().endswith(".tik"):
            try:
                value = int(name[:16], 16)
            except ValueError:
                continue
            if not best or (value & 0xFFF) == 0:
                best = value
    return _hex16(best) if best else ""


# ---------------------------------------------------------------------------
# XCI multi-game cache


def fnv1a64(data: bytes) -> str:
    value = 0xCBF29CE484222325
    for byte in data:
        value ^= byte
        value = (value * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def xci_games(cache_dir: Path, card_path: str, size: int) -> list[tuple[str, str]]:
    """(title id, name) pairs the menu cached for a game-card dump, if any."""
    cache_file = cache_dir / f"{fnv1a64(card_path.encode('utf-8'))}.xcigames"
    if not cache_file.is_file():
        return []
    settings = parse_settings(cache_file.read_text(encoding="utf-8", errors="replace"))
    if settings.get("size", "") != str(size):
        return []
    found: list[tuple[str, str]] = []
    for key, value in settings.items():
        if _GAME_ID_RE.match(key.lower()) and key.startswith("0"):
            found.append((key.lower(), value.strip()))
    return found


# ---------------------------------------------------------------------------
# Scanning


@dataclass
class _FileEntry:
    name: str
    path: Path
    size: int


@dataclass
class _Container:
    host_path: Path
    parts: list[_FileEntry]
    name: str
    called_nup: bool
    nameless: bool = False


# Folders that say what is in them, not which game it is: Game/base, Game/updates/65536, Game/dlc.
_STRUCTURE_NAMES = {"base", "update", "updates", "dlc", "dlcs"}
_NUMBER_WORD_RE = re.compile(r"v?\d+|[0-9a-f]{16}")


def title_is_placeholder(title: str, title_id: str = "") -> bool:
    """True for empty titles, "base" or "updates", and only numbers, versions and title ids ("327680", "[0100...][v65536]")."""
    text = (title or "").strip()
    if not text:
        return True
    if title_id and text.lower() == title_id.lower():
        return True
    if text.lower() in _STRUCTURE_NAMES:
        return True
    found = words(text)
    return bool(found) and all(_NUMBER_WORD_RE.fullmatch(word) for word in found)


def is_update_or_dlc_folder(path: Path) -> bool:
    """True for ``Game/updates/<number>`` and ``Game/dlc/<id>`` folders (and what is in them)."""
    names = [path.name.lower(), path.parent.name.lower()]
    return any(name in _STRUCTURE_NAMES and name != "base" for name in names)


def _cached_game_metadata(layout: Layout, title_id: str) -> tuple[str, str, str]:
    """Title/publisher/version nx2-flow (or an earlier run) cached for a title id.

    Checks ``cache/<id>.nspfacts`` and ``cache/library.txt``. Used for unnamed
    game folders whose own files do not carry a title.
    """
    if not title_id:
        return "", "", ""
    cache_dir = layout.data_dir / "cache"
    title = publisher = version = ""
    facts_path = cache_dir / f"{title_id}.nspfacts"
    if facts_path.is_file():
        facts = read_settings(facts_path)
        title = facts.get("title", "").strip()
        publisher = facts.get("publisher", "").strip()
        version = facts.get("version", "").strip()
    library = cache_dir / "library.txt"
    if (not title or not publisher or not version) and library.is_file():
        try:
            lines = library.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            fields = line.split("\t")
            if len(fields) < 9 or fields[3].strip().lower() != title_id.lower():
                continue
            if not title and fields[4].strip():
                title = fields[4].strip()
            if not publisher and fields[5].strip():
                publisher = fields[5].strip()
            if not version and fields[6].strip():
                version = fields[6].strip()
            if title and publisher and version:
                break
    return title, publisher, version


def _console_facts(layout: Layout, title_id: str, size: int) -> tuple[str, str, str]:
    """What the console read of an NSP's own control data, with its keys: title, publisher, version.

    Only the console writes ``bits``; a title without it is this tool's own
    earlier match, which must not confirm itself.
    """
    if not title_id:
        return "", "", ""
    facts = read_settings(layout.data_dir / "cache" / f"{title_id}.nspfacts")
    if not facts.get("bits") or facts.get("size") != str(size):
        return "", "", ""
    return facts.get("title", ""), facts.get("publisher", ""), facts.get("version", "")


def is_game_folder(path: Path) -> bool:
    try:
        names = {entry.name for entry in path.iterdir()}
    except OSError:
        return False
    has_exe = "exefs.nsp" in names or (
        "exefs" in names and (path / "exefs" / "main").is_file()
    )
    has_data = (
        "romfs.bin" in names
        or ("romfs" in names and (path / "romfs").is_dir())
        or "rom32.map" in names
        or "romfs.map" in names
    )
    return has_exe and has_data


def _read_folder_game(path: Path, layout: Layout, card_path: str) -> Game:
    title_id = ""
    title = ""
    publisher = ""
    version = ""
    info_title_placeholder = False
    other_titles: list[str] = []
    info_path = path / "info.txt"
    if info_path.is_file():
        info = parse_settings(info_path.read_text(encoding="utf-8", errors="replace"))
        raw_id = info.get("title_id", "").strip().lower().removeprefix("0x")
        if re.fullmatch(r"[0-9a-fA-F]{1,16}", raw_id or ""):
            value = int(raw_id, 16)
            if value:
                title_id = _hex16(value)
        title = info.get("title", "").strip()
        if title_is_placeholder(title, title_id):
            if title:
                info_title_placeholder = True
            title = ""
        publisher = info.get("publisher", "").strip()
        version = info.get("version", "").strip()
    if not title_id:
        direct = path / "direct.txt"
        if direct.is_file():
            first = direct.read_text(encoding="utf-8", errors="replace").splitlines()
            if first:
                match = re.match(r"^([0-9a-fA-F]+)\s+(\d+)\s*(.*)$", first[0].strip())
                if match:
                    value = int(match.group(1), 16)
                    if value:
                        title_id = _hex16(value)
                    candidate_title = match.group(3).strip()
                    if not title and candidate_title and not title_is_placeholder(candidate_title, title_id):
                        title = candidate_title
    npdm = _read_at(path / "exefs" / "main.npdm", 0, 1 << 16)
    if not title_id and npdm:
        value = npdm_program_id(npdm)
        if value:
            title_id = _hex16(value)
    for nacp_at in (path / "control.nacp", path / "control" / "control.nacp"):
        if nacp_at.is_file():
            nacp = _read_at(nacp_at, 0, 1 << 20)
            t, p, v = nacp_info(nacp)
            other_titles = nacp_titles(nacp)
            if not title and t and not title_is_placeholder(t, title_id):
                title = t
            if not publisher and p:
                publisher = p
            if not version and v:
                version = v
            break
    # Console/earlier-run caches can name a folder whose own files cannot.
    if title_id and (not title or not publisher or not version):
        cached_title, cached_publisher, cached_version = _cached_game_metadata(layout, title_id)
        if not title and cached_title and not title_is_placeholder(cached_title, title_id):
            title = cached_title
        if not publisher:
            publisher = cached_publisher
        if not version:
            version = cached_version
    file_title = clean_title(path.name)
    if title_is_placeholder(file_title, title_id):
        file_title = path.name
    if not title_id:
        title_id = id_in_name(path.name)
    own_title = title
    title_unknown = (not title) and (info_title_placeholder or title_is_placeholder(file_title, title_id))
    if not title:
        title = file_title

    icon_path: Path | None = None
    for folder in (path, path / "control"):
        for icon_name in ("icon.jpg", "icon.png", "icon.dat", "icon_BritishEnglish.dat", "icon_AmericanEnglish.dat"):
            candidate = folder / icon_name
            if candidate.is_file():
                icon_path = candidate
                break
        if icon_path is None and folder.is_dir():
            try:
                others = sorted(
                    (e for e in folder.iterdir() if e.is_file() and e.name.startswith("icon_") and e.name.endswith(".dat")),
                    key=lambda p: p.name.lower(),
                )
            except OSError:
                others = []
            if others:
                icon_path = others[0]

    return Game(
        host_path=path,
        card_path=card_path,
        form="folder",
        title=title,
        title_id=title_id,
        publisher=publisher,
        version=version,
        icon_path=icon_path,
        own_title=own_title,
        file_title=file_title,
        title_unknown=title_unknown,
        menu_title=menu_name(path.name + ".x"),
        other_titles=other_titles,
        note="Unpacked",
    )


def _read_nsp_game(host_path: Path, parts: list[_FileEntry], layout: Layout, card_path: str, *, xci: bool, name: str | None = None) -> Game:
    whole_name = name or host_path.name
    size = sum(part.size for part in parts)
    file_title = file_title_of(whole_name)
    title_id = ""
    paths = [part.path for part in parts]
    head = read_at(paths, 0, 0x104)
    # (which of the two it is, its first bytes say: an ending may be wrong)
    if _magic(head, 0x100, b"HEAD"):
        xci = True
    elif _magic(head, 0, b"PFS0"):
        xci = False
    if not xci:
        title_id = nsp_title_id(paths)
    if not title_id:
        title_id = id_in_name(whole_name)
    own_title, publisher, version = ("", "", "") if xci else _console_facts(layout, title_id, size)
    note = "Game card dump (.xci)" if xci else "NSP archive"
    if len(parts) > 1:
        note += f" ({len(parts)} parts)"
    return Game(
        host_path=host_path,
        card_path=card_path,
        form="xci" if xci else "nsp",
        title=own_title or file_title,
        title_id=title_id,
        publisher=publisher,
        version=version,
        size=size,
        parts=paths,
        own_title=own_title,
        file_title=file_title,
        title_unknown=not own_title and title_is_placeholder(file_title, title_id),
        menu_title=menu_name(whole_name),
        note=note,
    )


def _entry_games(
    folder: Path,
    entries: list[os.DirEntry[str]],
    layout: Layout,
    emit: Callable[[Game], None],
    warnings: list[str],
    depth: int = SEARCH_DEPTH,
) -> None:
    """Turn one folder's files into games and NUP containers; look ``depth`` folders further down."""
    files: list[_FileEntry] = []
    dirs: list[Path] = []
    for dirent in entries:
        try:
            if dirent.is_dir(follow_symlinks=True):
                if not dirent.name.startswith("."):
                    dirs.append(Path(dirent.path))
                continue
            if not dirent.is_file(follow_symlinks=True):
                continue
            stat = dirent.stat(follow_symlinks=True)
        except OSError:
            continue
        files.append(_FileEntry(dirent.name, Path(dirent.path), stat.st_size))

    files.sort(key=lambda f: f.name.lower())
    dirs.sort(key=lambda d: d.name.lower())

    # Whole .nsp / .xci files.
    part_candidates: dict[tuple[str, str, str], list[tuple[_PartName, _FileEntry]]] = {}
    bare_files: list[tuple[_PartName, _FileEntry]] = []
    whole_nup: list[_FileEntry] = []
    whole_nsp: list[_FileEntry] = []

    for entry in files:
        lower = entry.name.lower()
        if lower.endswith(".nsp") or lower.endswith(".xci"):
            whole_nsp.append(entry)
            continue
        info = part_name(entry.name)
        if info is None:
            if lower.endswith(".nup"):
                whole_nup.append(entry)
            continue
        if info.kind == "bare":
            bare_files.append((info, entry))
            continue
        key = (info.kind, info.stem.lower())
        part_candidates.setdefault(key, []).append((info, entry))

    def valid_run(items: list[tuple[_PartName, _FileEntry]]) -> list[tuple[_PartName, _FileEntry]] | None:
        """The parts of one game: numbered one after the other from 0 or 1, two at least."""
        items = sorted((pair for pair in items if pair[0].index < PART_INDEX_LIMIT), key=lambda pair: pair[0].index)
        indexes = [pair[0].index for pair in items]
        if len(set(indexes)) != len(indexes):
            return None  # e.g. Game.nup.1 and Game.nup.001 together
        if not indexes or indexes[0] > 1:
            return None
        run = 1
        while run < len(indexes) and indexes[run] == indexes[0] + run:
            run += 1
        return items[:run] if 2 <= run <= MAX_PARTS else None

    # Files are emitted for whole NSP/XCI, then grouped parts and NUP containers.
    for entry in whole_nsp:
        lower = entry.name.lower()
        game = _read_nsp_game(entry.path, [_FileEntry(entry.name, entry.path, entry.size)], layout,
                              to_card_path(layout, entry.path), xci=lower.endswith(".xci"))
        emit(game)

    containers: list[_Container] = []
    for (kind, _stem_lower), raw_items in sorted(part_candidates.items()):
        items = valid_run(raw_items)
        # Whole .nup files whose names merely look like parts' ("Some.Name.7.nup", "Some.Name.8.nup").
        in_run = {entry.path for _, entry in items or ()}
        whole_nup.extend(e for _, e in raw_items if e.path not in in_run and e.name.lower().endswith(".nup"))
        if items is None:
            continue
        first_info, first_entry = items[0]
        stem = first_info.stem
        if stem.lower().endswith(".nsp") or stem.lower().endswith(".xci"):
            if kind not in ("number", "word"):
                continue
            is_xci = stem.lower().endswith(".xci")
            game = _read_nsp_game(
                first_entry.path,
                [_FileEntry(e.name, e.path, e.size) for _, e in items],
                layout,
                to_card_path(layout, first_entry.path),
                xci=is_xci,
                name=stem,
            )
            emit(game)
        else:
            part_files = [_FileEntry(e.name, e.path, e.size) for _, e in items]
            label = stem if stem.lower().endswith(".nup") else stem + ".nup"
            called = stem.lower().endswith(".nup") or first_entry.name.lower().endswith(".nup")
            containers.append(_Container(
                host_path=first_entry.path,
                parts=part_files,
                name=label,
                called_nup=called,
            ))

    for entry in whole_nup:
        containers.append(_Container(
            host_path=entry.path,
            parts=[entry],
            name=entry.name,
            called_nup=True,
        ))

    # A folder of nameless parts ("00", "01") is one container, unless this is
    # already a game folder (handled by the caller).
    if bare_files:
        bare_items = sorted(bare_files, key=lambda pair: pair[0].index)
        indexes = [pair[0].index for pair in bare_items]
        if (
            len(bare_items) <= MAX_PARTS
            and len(set(indexes)) == len(indexes)
            and indexes[0] <= 1
            and indexes[-1] < PART_INDEX_LIMIT
            and indexes == list(range(indexes[0], indexes[0] + len(indexes)))
        ):
            part_files = [_FileEntry(e.name, e.path, e.size) for _, e in bare_items]
            combined = read_at([p.path for p in part_files], 0, 4)
            if combined == _NUP_MAGIC or folder.name.lower().endswith(".nup"):
                containers.append(_Container(
                    host_path=folder,
                    parts=part_files,
                    name=folder.name if folder.name.lower().endswith(".nup") else folder.name + ".nup",
                    called_nup=folder.name.lower().endswith(".nup"),
                    nameless=True,
                ))

    for container in containers:
        parts = [part.path for part in container.parts]
        facts, error = read_nup(parts)
        if not facts.container and not container.called_nup:
            continue  # Data files that merely look like parts.
        size = sum(part.size for part in container.parts)
        file_title = file_title_of(container.name)
        title_id = facts.title_id or id_in_name(container.host_path.name)
        own_title = "" if title_is_placeholder(facts.title, title_id) else facts.title
        title = own_title or (facts.title if title_is_placeholder(file_title, title_id) else "") or file_title
        emit(Game(
            host_path=container.host_path,
            card_path=to_card_path(layout, container.host_path),
            form="nup",
            title=title,
            title_id=title_id,
            publisher=facts.publisher,
            version=facts.version,
            size=size,
            parts=parts,
            icon=facts.icon,
            error="" if facts.container and not error else error,
            note="NUP archive" + (f" ({len(parts)} parts)" if len(parts) > 1 else ""),
            own_title=own_title,
            file_title=file_title,
            title_unknown=title_is_placeholder(title, title_id),
            menu_title=facts.title or menu_name(container.name),
            other_titles=facts.titles,
        ))
        if error and facts.container:
            warnings.append(f"{container.host_path.name}: {error}")

    # Look into ordinary folders (never into the asset/engine folders).
    if dirs:
        _walk_dirs(dirs, layout, emit, warnings, depth)


def _walk_dirs(
    dirs: list[Path],
    layout: Layout,
    emit: Callable[[Game], None],
    warnings: list[str],
    depth: int,
) -> None:
    for folder in dirs:
        if folder.name.startswith("."):
            continue
        # (nx2-flow's own folders, where it keeps them; a user's "Movies" folder of games is one of games)
        if folder.name.lower() in _SKIP_DIRS and folder.parent == layout.data_dir:
            continue
        # Do not descend into the data folder when scanning a card root or a
        # plain folder that contains an nx2-flow directory.
        try:
            if folder.resolve() == layout.data_dir:
                continue
        except OSError:
            pass
        if is_game_folder(folder):
            emit(_read_folder_game(folder, layout, to_card_path(layout, folder)))
            continue
        if depth <= 0:
            continue
        try:
            with os.scandir(folder) as scan:
                entries = list(scan)
        except OSError as exc:
            warnings.append(f"cannot read folder {folder}: {exc}")
            continue
        _entry_games(folder, entries, layout, emit, warnings, depth - 1)


def _split_xci_cards(games: list[Game], layout: Layout) -> list[Game]:
    out: list[Game] = []
    for game in games:
        if game.form != "xci":
            out.append(game)
            continue
        found = xci_games(layout.data_dir / "cache", game.card_path, game.size)
        if len(found) == 1:
            # The menu's cached entry wins, as it does in the companion: it
            # was read with the console's keys, unlike a name in brackets.
            title_id, name = found[0]
            if title_id:
                game.title_id = title_id
            if name:
                game.title = name
                game.own_title = game.own_title or name
        if len(found) < 2:
            out.append(game)
            continue
        for title_id, name in found:
            copy = Game(
                host_path=game.host_path,
                card_path=f"{game.card_path}#{title_id}",
                form="xci",
                title=name or game.title,
                title_id=title_id,
                publisher=game.publisher,
                version=game.version,
                size=game.size,
                parts=list(game.parts),
                note=game.note,
                own_title=name or game.own_title,
                file_title=game.file_title,
                menu_title=name or game.menu_title,
            )
            out.append(copy)
    return out


def _dedupe_updates_and_dlc(games: list[Game]) -> list[Game]:
    base_ids = {
        game.title_id
        for game in games
        if game.form in ("nsp", "xci") and game.has_id and not game.is_update
    }
    # DLC NSPs share the base title's upper bits one 0x1000 block up:
    # base 0100abc000000000 -> DLC 0100abc000001001, ...002, ...
    kept: list[Game] = []
    for game in games:
        if game.form == "nsp" and game.has_id:
            numeric = int(game.title_id, 16)
            low = numeric & 0xFFF
            if low not in (0, 0x800):
                candidate = _hex16((numeric & ~0xFFF) - 0x1000)
                if candidate in base_ids:
                    continue
            if low == 0x800:
                base = game.title_id[:13] + "000"
                if base in base_ids:
                    continue
        kept.append(game)
    return kept


def _add_titles_around(games: list[Game], layout: Layout) -> None:
    """Titles from beside a game: its own folder's name, and the name the user gave it in the menu."""
    held: dict[Path, set[str]] = {}  # folder -> the games anywhere in it
    for game in games:
        # (a game, its update and its DLC differ in their last four digits)
        ident = game.title_id[:12] if game.has_id else game.card_path
        for folder in game.host_path.parents:
            if folder == layout.games_dir:
                break
            held.setdefault(folder, set()).add(ident)
    for game in games:
        if game.form == "folder" and not game.title_unknown:
            continue
        for folder in game.host_path.parents:
            if len(held.get(folder, ())) != 1:
                break  # (the games folder itself, or a shelf of several games)
            title = clean_title(folder.name)
            if title_is_placeholder(title, game.title_id):
                continue  # "Game/0100.../327680/00": on to the next one up
            game.folder_title = title
            if game.title_unknown:
                game.title = title
                # (an unpacked game's info.txt is still to be given its title)
                game.title_unknown = game.form == "folder"
            break

    given = read_settings(layout.data_dir / "names.txt")
    for game in games:
        name = given.get(game.title_id, "") if game.has_id else given.get(game.card_path, "")
        if name and name not in game.other_titles:
            game.other_titles.append(name)


def scan_games(layout: Layout) -> tuple[list[Game], list[str]]:
    """Scan ``layout.games_dir`` and return games plus non-fatal warnings."""
    games: list[Game] = []
    warnings: list[str] = []

    def emit(game: Game) -> None:
        games.append(game)

    games_dir = layout.games_dir
    if not games_dir.exists():
        return [], []  # (a card with GameCube and Wii games alone: see resolve_layout)
    if is_game_folder(games_dir):
        emit(_read_folder_game(games_dir, layout, to_card_path(layout, games_dir)))
    else:
        try:
            with os.scandir(games_dir) as scan:
                entries = list(scan)
        except OSError as exc:
            raise ScanError(f"cannot read games folder {games_dir}: {exc}") from exc
        _entry_games(games_dir, entries, layout, emit, warnings)

    games = _split_xci_cards(games, layout)
    games = _dedupe_updates_and_dlc(games)
    _add_titles_around(games, layout)
    games.sort(key=lambda g: (g.title.lower(), g.host_path.name.lower(), g.card_path))
    return games, warnings
