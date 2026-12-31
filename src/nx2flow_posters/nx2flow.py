"""nx2-flow card layout, settings helpers and safe names.

The card-side paths mirror the menu's own constants (menu/source/library.h):
``/nx2-flow/games``, ``/nx2-flow/covers``, ``/nx2-flow/cache``,
``/nx2-flow/backgrounds``, ``/nx2-flow/folders`` and ``/nx2-flow/menu.cfg``.
"""

from __future__ import annotations

import os
import posixpath
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

DATA_DIR_NAME = "nx2-flow"
DEFAULT_GAMES_CARD_PATH = "/nx2-flow/games"
MENU_CFG = "menu.cfg"
VIEWS_FILE = "views.txt"
IDS_FILE = "covers/ids.txt"
NAMES_FILE = "covers/gametdb-names.txt"

# Characters FAT/exFAT cards and Windows refuse in a file name.
_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class LayoutError(Exception):
    """The supplied folders cannot be resolved to a usable nx2-flow layout."""


@dataclass(frozen=True)
class Layout:
    """Resolved locations for one run.

    ``data_dir`` is the host folder that corresponds to ``/nx2-flow`` on the
    card. ``card_root`` is the folder holding it (used to translate card paths
    in ``menu.cfg``, ``views.txt`` and the XCI scan cache).
    """

    data_dir: Path
    games_dir: Path
    card_root: Path | None = None
    games_card_path: str = DEFAULT_GAMES_CARD_PATH


def _clean_card_path(value: str) -> str:
    value = value.strip().replace("\\", "/")
    if not value:
        return ""
    value = posixpath.normpath("/" + value.lstrip("/"))
    return value


def card_path_to_host(card_root: Path, card_path: str) -> Path | None:
    """Map a card path like ``/nx2-flow/games`` below ``card_root``.

    Refuses paths that contain ``..`` or drive/UNC components. Returns None
    instead of raising so callers can ignore unusable configuration values.
    """
    if not card_path or card_path.startswith("\\") or card_path.startswith("//"):
        return None
    parts: list[str] = []
    for segment in card_path.replace("\\", "/").split("/"):
        if not segment:
            continue
        if segment in (".", "..") or segment.strip(". ") == "" or ":" in segment or "\x00" in segment:
            return None
        parts.append(segment)
    base = card_root.resolve()
    target = base.joinpath(*parts).resolve()
    if target != base and base not in target.parents:
        return None
    return base.joinpath(*parts)


def read_settings(path: Path) -> dict[str, str]:
    """Read nx2-flow's ``key=value`` files (menu.cfg, ids.txt, info.txt...)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    return parse_settings(text)


def parse_settings(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.removeprefix("\ufeff").splitlines():  # (Notepad's byte order mark)
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            out[key] = value.strip()
    return out


def settings_text(values: Mapping[str, str]) -> str:
    """Serialize like the menu's WriteSettings: sorted keys, empty values omitted."""
    return "".join(f"{key}={values[key]}\n" for key in sorted(values) if values[key])


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` next to ``path`` and atomically replace it.

    ``os.replace`` replaces an existing file on both POSIX and Windows.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".part", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def update_cfg_lines(path: Path, updates: Mapping[str, str | None]) -> bool:
    """Update key=value lines in place, preserving comments, order and unknown keys.

    A value of None removes the key. Returns True when the file changed.
    """
    try:
        original = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        original = ""
    lines = original.splitlines()
    remaining = dict(updates)
    result: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                value = remaining.pop(key)
                if value is None:
                    continue
                result.append(f"{key}={value}")
                continue
        result.append(raw)
    for key, value in remaining.items():
        if value is not None:
            result.append(f"{key}={value}")
    text = "\n".join(result) + ("\n" if result else "")
    if text == original:
        return False
    atomic_write_text(path, text)
    return True


def safe_name(value: str, *, fallback: str = "_") -> str:
    """A name FAT/exFAT and Windows accept (the menu's SafeName idea)."""
    cleaned = _UNSAFE_CHARS.sub("", value).rstrip(" .")
    return cleaned or fallback


def folder_icon_name(folder_name: str) -> str:
    """The menu's FolderIconName: ``/\\:*?\"<>|`` become underscores."""
    return re.sub(r'[/\\:*?"<>|]', "_", folder_name)


def window_safe_filename(name: str) -> str:
    """A safe single filename stem, including Windows reserved device names."""
    cleaned = safe_name(name, fallback="_")
    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED:
        cleaned = "_" + cleaned
    return cleaned


def _looks_like_data_dir(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any((path / marker).exists() for marker in ("covers", "cache", "menu.cfg", "views.txt"))


def _games_from_menu_cfg(data_dir: Path, card_root: Path | None) -> Path | None:
    cfg = read_settings(data_dir / MENU_CFG)
    configured = cfg.get("games", "").strip()
    if not configured:
        return None
    if card_root is not None:
        return card_path_to_host(card_root, configured)
    if configured.startswith("/") or configured.startswith("\\"):
        # A card path only means something with a card root to map it below.
        return None
    return data_dir / configured


def _disc_folders(card_root: Path | None, data_dir: Path) -> list[Path]:
    from .discs import disc_folders  # (it needs this module itself)

    return disc_folders(card_root, data_dir)


def _card_of_disc_folder(given: Path) -> Path | None:
    """The card ``given`` is on, when it is, holds or is in one of its folders of GameCube and Wii games."""
    for root in given.parents:
        if _looks_like_data_dir(root / DATA_DIR_NAME):
            for folder in _disc_folders(root, root / DATA_DIR_NAME):
                if folder == given or folder in given.parents or given in folder.parents:
                    return root
    return None


def resolve_layout(
    path: str | os.PathLike[str] | None = None,
    *,
    card: str | os.PathLike[str] | None = None,
    games: str | os.PathLike[str] | None = None,
    out: str | os.PathLike[str] | None = None,
) -> Layout:
    """Work out the nx2-flow data folder and the games folder to scan.

    Accepted inputs:

    * an SD-card root that contains ``nx2-flow/``;
    * the ``nx2-flow`` data folder itself (``covers/``, ``cache/``, ``games/``);
    * a ``games`` folder inside ``nx2-flow/`` (or any other games folder);
    * a card's folder of GameCube and Wii games (``/games/wii``);
    * ``--card`` / ``--out`` / ``--games`` for explicit control.
    """
    if card is not None and path is not None:
        raise LayoutError("give either a positional folder or --card, not both")
    if card is not None and out is not None:
        raise LayoutError("give either --card or --out, not both")

    card_root: Path | None = None
    data_dir: Path | None = None
    games_dir: Path | None = None

    if card is not None:
        card_root = Path(card).expanduser()
        if not card_root.is_dir():
            raise LayoutError(f"card folder does not exist: {card_root}")
        data_dir = card_root / DATA_DIR_NAME
        if card_root.name.lower() == DATA_DIR_NAME and (_looks_like_data_dir(card_root) or (card_root / "games").is_dir()):
            data_dir = card_root
            card_root = card_root.parent
    elif out is not None:
        data_dir = Path(out).expanduser()

    if path is not None and data_dir is None:
        given = Path(path).expanduser()
        if not given.exists():
            raise LayoutError(f"folder does not exist: {given}")
        given = given.resolve()
        if not given.is_dir():
            raise LayoutError(f"not a folder: {given}")
        if (given / DATA_DIR_NAME).is_dir():
            card_root = given
            data_dir = given / DATA_DIR_NAME
        elif given.name.lower() == DATA_DIR_NAME and (_looks_like_data_dir(given) or (given / "games").is_dir()):
            data_dir = given
            card_root = given.parent
        elif given.name.lower() == "games" and given.parent.name.lower() == DATA_DIR_NAME:
            data_dir = given.parent
            card_root = given.parent.parent
            games_dir = given
        elif _looks_like_data_dir(given):
            data_dir = given
            card_root = given.parent if (given.parent / DATA_DIR_NAME).resolve() == given else None
        else:
            # A plain games folder. Stage assets in <folder>/nx2-flow unless
            # --out/--card says where they really belong, or it is a card's
            # folder of GameCube and Wii games (E:\games\wii).
            card_root = _card_of_disc_folder(given) or given
            data_dir = card_root / DATA_DIR_NAME
            games_dir = given

    if data_dir is None:
        raise LayoutError("no folder given: pass a games folder, an nx2-flow folder, an SD card root, or --card/--out")

    data_dir = data_dir.resolve()
    if card_root is None and data_dir.name.lower() == DATA_DIR_NAME:
        card_root = data_dir.parent
    card_root = card_root.resolve() if card_root is not None else None

    if games is not None:
        games_dir = Path(games).expanduser().resolve()
    elif games_dir is None:
        configured = _games_from_menu_cfg(data_dir, card_root) if (data_dir / MENU_CFG).exists() else None
        games_dir = configured if configured is not None else data_dir / "games"

    if not games_dir.exists() and (games is not None or not _disc_folders(card_root, data_dir)):
        raise LayoutError(f"games folder does not exist: {games_dir}")
    if games_dir.exists() and not games_dir.is_dir():
        raise LayoutError(f"games path is not a folder: {games_dir}")
    games_dir = games_dir.resolve()

    # Data dir must not be inside the scanned folder unless it *is* the card's
    # nx2-flow folder with a games subfolder: scanning skips asset folders anyway.
    if card_root is not None:
        try:
            rel = games_dir.relative_to(card_root)
            games_card = "/" if rel == Path(".") else "/" + rel.as_posix()
        except ValueError:
            games_card = "/" + games_dir.name
    else:
        games_card = "/" + games_dir.name

    return Layout(data_dir=data_dir, games_dir=games_dir, card_root=card_root, games_card_path=games_card)


def to_card_path(layout: Layout, host_path: Path) -> str:
    """Best card-side path for a scanned file, used for xcigames hashing and metadata."""
    if layout.card_root is not None:
        try:
            rel = host_path.resolve().relative_to(layout.card_root)
            return "/" + rel.as_posix()
        except (ValueError, OSError):
            pass
    try:
        rel = host_path.resolve().relative_to(layout.games_dir)
        base = layout.games_card_path.rstrip("/")
        return f"{base}/{rel.as_posix()}" if rel != Path(".") else (base or "/")
    except (ValueError, OSError):
        return "/" + host_path.name


def default_cache_dir() -> Path:
    """Per-user cache folder on Linux, macOS and Windows."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "nx2flow-posters" / "cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "nx2flow-posters"
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "nx2flow-posters"


def unique_in_order(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out
