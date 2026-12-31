"""Steam store artwork, with no key: real portrait covers and wide pictures for games also on PC."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable

from .eshop import without_edition
from .gametdb import match_key
from .http import HttpClient, NetworkError, quote

SEARCH_URL = "https://store.steampowered.com/api/storesearch/?term={term}&l=english&cc=US"
ITEMS_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/?input_json={query}"
ASSET_BASE = "https://shared.steamstatic.com/store_item_assets/"
_OLD_ASSETS = ASSET_BASE + "steam/apps/{app_id}/{name}"


@dataclass
class SteamArt:
    app_id: int
    name: str
    covers: list[str] = field(default_factory=list)
    heroes: list[str] = field(default_factory=list)
    logos: list[str] = field(default_factory=list)


class Steam:
    """One failed connection turns Steam off for the rest of the run, so it can't slow every game."""

    def __init__(self, http: HttpClient, language: str = "EN") -> None:
        self.context = {"language": "french", "country_code": "FR"} if language == "FR" else {"language": "english", "country_code": "US"}
        self.http = http
        self.fatal = ""
        self._lock = threading.Lock()

    def _json(self, url: str) -> Any:
        try:
            response = self.http.get(url, max_bytes=8 * 1024 * 1024)
        except NetworkError as exc:
            with self._lock:
                self.fatal = self.fatal or str(exc)
            return None
        try:
            return response.json() if response.ok else None
        except ValueError:
            return None

    def find(self, titles: Iterable[str]) -> SteamArt | None:
        """Artwork of the game with exactly one of these names; never a near match."""
        tried: set[str] = set()
        for title in titles:
            title = without_edition(title)
            key = match_key(title)
            if not key or key in tried or self.fatal:
                continue
            tried.add(key)
            found = self._json(SEARCH_URL.format(term=quote(title)))
            items = found.get("items") if isinstance(found, dict) else None
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict) or match_key(str(item.get("name") or "")) != key:
                    continue
                if isinstance(item.get("id"), int):
                    return self._art(item["id"], str(item["name"]))
        return None

    def _art(self, app_id: int, name: str) -> SteamArt:
        art = SteamArt(app_id, name)
        query = {
            "ids": [{"appid": app_id}],
            "context": self.context,
            "data_request": {"include_assets": True},
        }
        # Newer games keep their pictures under a hashed path that only this call tells.
        raw = self._json(ITEMS_URL.format(query=quote(json.dumps(query, separators=(",", ":")))))
        try:
            assets = raw["response"]["store_items"][0]["assets"]
            template = str(assets["asset_url_format"])
        except (KeyError, IndexError, TypeError):
            assets, template = {}, ""

        def urls(*pairs: tuple[str, str]) -> list[str]:
            out = [ASSET_BASE + template.replace("${FILENAME}", str(assets[key]))
                   for key, _ in pairs if template and assets.get(key)]
            return out + [_OLD_ASSETS.format(app_id=app_id, name=file) for _, file in pairs]

        art.covers = urls(("library_capsule_2x", "library_600x900_2x.jpg"), ("library_capsule", "library_600x900.jpg"))
        art.heroes = urls(("library_hero_2x", "library_hero_2x.jpg"), ("library_hero", "library_hero.jpg"))
        art.logos = [_OLD_ASSETS.format(app_id=app_id, name="logo.png")]
        return art
