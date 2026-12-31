"""GameCube and Wii games: the folders nx2-flow's Dolphin plugin lists, and what each disc file says it is.

The rules are the menu's own (menu/source/plugins.cpp): a plugin is a file
``/nx2-flow/plugins/<id>.ini`` that names folders of the card and the endings
of its games' files, and with ``read = disc`` each file's header gives its
code (``RMCP01``), which its cover is filed under.

A few forms the menu can't read are read here too (GCZ, TGC, WAD). Their code
is written in ``covers/ids.txt``, where the menu looks first.
"""

from __future__ import annotations

import os
import re
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from .nx2flow import Layout, card_path_to_host, read_settings, to_card_path
from .scanner import SEARCH_DEPTH, Game, file_title_of

GAMECUBE, WII = "GameCube", "Wii"
DEFAULT_PLUGIN = "dolphin"
# What docs/plugins/dolphin.ini says, for a card that hasn't got that file yet.
_DEFAULT_FOLDERS = "/games/wii|/games/gamecube|/wbfs"
_DEFAULT_FOLDERS_FROM = "/switch/dolphin/launcher.ini|Library/Source"
_DISC_ENDINGS = ("iso", "gcm", "tgc", "wbfs", "ciso", "gcz", "rvz", "wia")
_DEFAULT_ENDINGS = (*_DISC_ENDINGS, "nfs", "wad", "dol", "elf")
_DEFAULT_DEPTH = 2
_MAX_GCZ_BLOCK = 4 * 1024 * 1024

_CODE_RE = re.compile(rb"[A-Za-z0-9]{6}")
_CODE_IN_NAME_RE = re.compile(r"\[([A-Za-z0-9]{6}|[A-Za-z0-9]{4})\]")
_PLAIN_CODE_RE = re.compile(r"[A-Z0-9]{6}")


@dataclass
class DiscPlugin:
    """A plugin of the menu's that lists GameCube and Wii games."""

    id: str = DEFAULT_PLUGIN
    folders: list[Path] = field(default_factory=list)
    endings: tuple[str, ...] = _DEFAULT_ENDINGS
    depth: int = _DEFAULT_DEPTH


@dataclass
class DiscFacts:
    code: str = ""
    title: str = ""
    console: str = ""
    menu_reads: bool = True  # False: a form whose code the menu can't read itself


def _split(value: str) -> list[str]:
    return [part.strip() for part in value.split("|") if part.strip()]


def _program_folders(card_root: Path, folders_from: str) -> list[str]:
    """The folders of the program's own settings: "Library/Source" is Source0, Source1... under [Library]."""
    where = _split(folders_from)
    path = card_path_to_host(card_root, where[0].removeprefix("sdmc:")) if len(where) == 2 else None
    if path is None:
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    wanted = re.compile(re.escape(where[1]) + r"_?\d*")
    section, found = "", []
    for line in map(str.strip, lines):
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip() + "/"
        elif "=" in line and line[0] not in "#;":
            key, value = (part.strip() for part in line.split("=", 1))
            if (wanted.fullmatch(key) or wanted.fullmatch(section + key)) and value.startswith(("/", "sdmc:")):
                found.append(value)
    return found


def installed_plugins(card_root: Path, data_dir: Path) -> list[DiscPlugin]:
    """The plugins on the card that list discs."""
    try:
        files = sorted((data_dir / "plugins").glob("*.ini"))
    except OSError:
        return []
    found = []
    for path in files:
        said = read_settings(path)
        if path.name.startswith(".") or said.get("read", "").lower() != "disc":
            continue
        plugin = _plugin(card_root, path.stem, said.get("folders", ""), said.get("folders_from", ""))
        plugin.endings = tuple(ending.lower().lstrip(".") for ending in _split(said.get("extensions", "")))
        if said.get("depth", "").isdigit():
            plugin.depth = min(int(said["depth"]), 6)
        found.append(plugin)
    return found


def _plugin(card_root: Path, plugin_id: str, folders: str, folders_from: str) -> DiscPlugin:
    plugin = DiscPlugin(id=plugin_id)
    for folder in _split(folders) + _program_folders(card_root, folders_from):
        # (a USB drive's or a PC's, "usb:/x", isn't on this card: refused for its colon)
        path = card_path_to_host(card_root, folder.removeprefix("sdmc:"))
        if path is not None and path not in plugin.folders:
            plugin.folders.append(path)
    return plugin


def disc_plugins(card_root: Path | None, data_dir: Path) -> list[DiscPlugin]:
    """The card's plugins for discs, or the Dolphin plugin as nx2-flow gives it when there is none yet."""
    if card_root is None:
        return []
    return installed_plugins(card_root, data_dir) or [
        _plugin(card_root, DEFAULT_PLUGIN, _DEFAULT_FOLDERS, _DEFAULT_FOLDERS_FROM)
    ]


def disc_folders(card_root: Path | None, data_dir: Path) -> list[Path]:
    """The folders of GameCube and Wii games that are on the card."""
    folders = [folder for plugin in disc_plugins(card_root, data_dir) for folder in plugin.folders if folder.is_dir()]
    return list(dict.fromkeys(folders))


# ---------------------------------------------------------------------------
# Disc headers


def _from_header(head: bytes, console: str = "") -> DiscFacts | None:
    """A disc's first 0x60 bytes. ``console``: what the file around it says it is, if it does."""
    if len(head) < 0x60:
        return None
    if head[0x18:0x1C] == b"\x5d\x1c\x9e\xa3":
        console = WII
    elif head[0x1C:0x20] == b"\xc2\x33\x9f\x3d":
        console = GAMECUBE
    if not console or not _CODE_RE.fullmatch(head[:6]):
        return None
    title = head[0x20:0x60].split(b"\0", 1)[0]
    plain = all(0x20 <= byte < 0x7F for byte in title)  # (a Japanese disc's is Shift JIS: its file's name then)
    return DiscFacts(head[:6].decode("ascii").upper(), title.decode("ascii").strip() if plain else "", console)


def _gcz_start(handle, head: bytes) -> bytes:
    """The first block of a GCZ's disc, unpacked."""
    block_size, blocks = struct.unpack_from("<II", head, 24)
    if not 0 < block_size <= _MAX_GCZ_BLOCK or not blocks:
        return b""
    (pointer,) = struct.unpack_from("<Q", head, 32)
    handle.seek(32 + 12 * blocks + (pointer & ~(1 << 63)))
    data = handle.read(block_size)
    if pointer >> 63:  # (kept as it is)
        return data
    try:
        return zlib.decompressobj().decompress(data, 0x80)
    except zlib.error:
        return b""


def _wad_code(handle, head: bytes) -> str:
    """A WAD's four letters: the end of the title id in its TMD."""
    header, _, certificates, _, ticket, tmd = struct.unpack_from(">I4sIIII", head, 0)
    if header != 0x20 or tmd < 0x194:
        return ""

    def padded(size: int) -> int:
        return (size + 63) & ~63

    handle.seek(padded(header) + padded(certificates) + padded(ticket) + 0x190)
    code = handle.read(4)
    return code.decode("ascii").upper() if re.fullmatch(rb"[A-Za-z0-9]{4}", code) else ""


def read_disc(path: Path) -> DiscFacts | None:
    """Code, title and console of a GameCube or Wii game's file; None when it doesn't tell."""
    try:
        with path.open("rb") as handle:
            head = handle.read(0x100)
            if len(head) < 0x80:
                return None

            def at(offset: int) -> bytes:
                handle.seek(offset)
                return handle.read(0x80)

            magic = head[:4]
            if magic == b"WBFS":
                return _from_header(at(1 << head[8])) if 9 <= head[8] <= 16 else None
            if magic == b"CISO":
                return _from_header(at(0x8000))
            if magic in (b"WIA\x01", b"RVZ\x01"):
                kind = struct.unpack_from(">I", head, 0x48)[0]
                return _from_header(head[0x58:0xD8], {1: GAMECUBE, 2: WII}.get(kind, ""))
            facts = None
            if magic == b"\x01\xc0\x0b\xb1":
                facts = _from_header(_gcz_start(handle, head))
            elif magic == b"\xae\x0f\x38\xa2":  # TGC: a GameCube disc behind a header of its own
                facts = _from_header(at(struct.unpack_from(">I", head, 8)[0]), GAMECUBE)
            elif path.suffix.lower() == ".wad":
                code = _wad_code(handle, head)
                facts = DiscFacts(code, "", WII) if code else None
            else:
                return _from_header(head)
            if facts is not None:
                facts.menu_reads = False
            return facts
    except (OSError, struct.error, OverflowError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Scanning


def menu_file_title(name: str) -> str:
    """What the menu calls a game whose header has no title (plugins.cpp, TitleFromFile)."""
    stem = name.rpartition(".")[0]
    for cut in (" (", " ["):
        at = stem.find(cut)
        if at > 0:
            stem = stem[:at]
    return stem.replace("_", " ").strip() or name


def ids_key(plugin: str, file: str) -> str:
    """What covers/ids.txt calls a plugin's game (covers.cpp, KeyOf)."""
    return re.sub(r"[=\r\n#]", "_", f"plugin/{plugin}/{file}")


def codes_in_names(path: Path) -> list[str]:
    """Codes a file or its folder may be named by: "Mario Kart Wii [RMCP01]", "RMCP01.nfs"."""
    found = []
    for name in (path.stem, path.parent.name):
        found += [code.upper() for code in _CODE_IN_NAME_RE.findall(name)]
        if _PLAIN_CODE_RE.fullmatch(name):
            found.append(name)
    return found


def _console_by_place(path: Path) -> str:
    if path.suffix.lower() in (".gcm", ".tgc"):
        return GAMECUBE
    if path.suffix.lower() in (".wbfs", ".wad", ".nfs"):
        return WII
    for parent in path.parents:
        name = re.sub(r"[^a-z]", "", parent.name.lower())
        if name in ("gamecube", "gc", "ngc", "nintendogamecube"):
            return GAMECUBE
        if name in ("wii", "wbfs", "nintendowii"):
            return WII
    return ""


def scan_discs(layout: Layout) -> tuple[list[Game], list[str]]:
    """GameCube and Wii games in the plugins' folders, and any in the games folder. Also non-fatal warnings."""
    plugins = disc_plugins(layout.card_root, layout.data_dir)
    # (elsewhere only what is a disc for sure: an .iso may be anything's)
    own = DiscPlugin(plugins[0].id if plugins else DEFAULT_PLUGIN, [layout.games_dir], _DISC_ENDINGS, SEARCH_DEPTH)
    given_names = read_settings(layout.data_dir / "names.txt")
    found: dict[Path, Game] = {}
    warnings: list[str] = []

    def add(path: Path, plugin: DiscPlugin) -> None:
        real = path.resolve()
        if real in found:
            key = ids_key(plugin.id, path.name)
            if key not in found[real].ids_keys:
                found[real].ids_keys.append(key)
            return
        facts = read_disc(path)
        ending = path.suffix.lower()
        if facts is None:
            # Programs aren't games GameTDB knows, and a Wii U disc image's further parts aren't games at all.
            if plugin is own or ending in (".dol", ".elf") or (ending == ".nfs" and not path.stem.endswith("000000")):
                return
            facts = DiscFacts(console=_console_by_place(path), menu_reads=False)
        file_title = file_title_of(path.name)
        if ending == ".nfs" or _PLAIN_CODE_RE.fullmatch(path.stem):
            file_title = file_title_of(path.parent.name + ".")
        card_path = to_card_path(layout, path)
        title = facts.title or menu_file_title(path.name)
        found[real] = Game(
            host_path=path,
            card_path=card_path,
            form="disc",
            title=facts.title or file_title,
            size=path.stat().st_size,
            own_title=facts.title,
            file_title=file_title,
            note=facts.console,
            menu_title=given_names.get(card_path) or title,
            console=facts.console or WII,
            disc_code=facts.code,
            menu_reads_code=facts.menu_reads,
            ids_keys=[ids_key(plugin.id, path.name)],
        )

    def look(folder: Path, plugin: DiscPlugin, depth: int) -> None:
        try:
            with os.scandir(folder) as scan:
                entries = sorted(scan, key=lambda entry: entry.name.lower())
        except OSError as exc:
            warnings.append(f"cannot read folder {folder}: {exc}")
            return
        for entry in entries:
            if entry.name.startswith("."):
                continue
            path = Path(entry.path)
            try:
                if entry.is_dir():
                    if depth > 0 and path.resolve() != layout.data_dir:
                        look(path, plugin, depth - 1)
                elif entry.name.rpartition(".")[2].lower() in plugin.endings:
                    add(path, plugin)
            except OSError as exc:
                warnings.append(f"cannot read {path}: {exc}")

    for plugin in (*plugins, own):
        for folder in plugin.folders:
            if folder.is_dir():
                look(folder, plugin, plugin.depth)
    games = sorted(found.values(), key=lambda game: (game.title.lower(), game.card_path))
    return games, warnings
