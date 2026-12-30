"""Game names by title id, for games whose files tell no name.

GameTDB knows no title ids. blawar/titledb, a public list made from Nintendo's
shop, does. It is large (some 30 MB to download), so it is only fetched when a
game needs it, and only ids, names and publishers are kept of it.
"""

from __future__ import annotations

import json
import time
import zlib
from pathlib import Path
from typing import Callable, Iterable

from .http import HttpClient, NetworkError
from .nx2flow import atomic_write_text

TITLEDB_URL = "https://raw.githubusercontent.com/blawar/titledb/master/US.en.json"
MAX_AGE_DAYS = 7
_MAX_BYTES = 400 * 1024 * 1024

Names = dict[str, tuple[str, str]]  # base title id -> name, publisher


def base_id(title_id: str) -> str:
    """The game's own id, of its update's (...800) as well."""
    return title_id.lower()[:13] + "000"


def cache_path_for(cache_dir: Path) -> Path:
    return cache_dir / "titledb" / "names.json"


def _unpacked(body: bytes) -> bytes:
    if body[:2] != b"\x1f\x8b":
        return body
    inflater = zlib.decompressobj(31)
    data = inflater.decompress(body, _MAX_BYTES)
    if not inflater.eof:
        raise ValueError("the list is cut short or too large")
    return data


def _names_of(listed: object) -> Names:
    names: Names = {}
    for entry in listed.values() if isinstance(listed, dict) else ():
        if not isinstance(entry, dict):
            continue
        title_id, name = str(entry.get("id") or "").lower(), " ".join(str(entry.get("name") or "").split())
        if len(title_id) == 16 and title_id.endswith("000") and name:
            names.setdefault(title_id, (name, str(entry.get("publisher") or "").strip()))
    return names


def _read_cache(path: Path) -> Names:
    try:
        return {key: (str(name), str(publisher)) for key, (name, publisher) in json.loads(path.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def names_by_id(
    title_ids: Iterable[str],
    cache_dir: Path,
    http: HttpClient | None,
    *,
    refresh: bool = False,
    log: Callable[[str], None] = lambda text: None,
) -> Names:
    """Name and publisher of each of ``title_ids`` that is known. ``http`` None: from the cache only."""
    wanted = {base_id(title_id) for title_id in title_ids}
    if not wanted:
        return {}
    path = cache_path_for(cache_dir)
    names = _read_cache(path)
    try:
        old = time.time() - path.stat().st_mtime > MAX_AGE_DAYS * 86400
    except OSError:
        old = True
    if http is not None and (refresh or not names or (old and not wanted <= names.keys())):
        log("Downloading a list of games by title id (about 30 MB), for games whose files have no name...")
        try:
            response = http.get(TITLEDB_URL, headers={"Accept-Encoding": "gzip"}, max_bytes=_MAX_BYTES)
            if not response.ok:
                raise NetworkError(f"HTTP {response.status}")
            fresh = _names_of(json.loads(_unpacked(response.body)))
            if not fresh:
                raise ValueError("no games in it")
            names = fresh
            atomic_write_text(path, json.dumps(names, ensure_ascii=False))
        except (NetworkError, OSError, ValueError, zlib.error) as exc:
            log(f"Warning: could not get the list of games by title id ({exc})")
    return {title_id: names[title_id] for title_id in wanted if title_id in names}
