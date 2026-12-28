"""SteamGridDB lookups (optional): covers, square covers, heroes, logos, icons."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable

from .http import HttpClient, NetworkError, quote
from .images import looks_like_image

SGDB_BASE = "https://www.steamgriddb.com/api/v2"
_TRADEMARKS_RE = re.compile(r"[™®©℠]")
VALID_KINDS = ("cover", "square", "hero", "logo", "icon")


class SgdbError(Exception):
    """SteamGridDB was unreachable, refused the key, or returned bad data."""


@dataclass
class SgdbGame:
    id: int
    name: str
    release_year: int | None = None
    verified: bool = False


@dataclass
class SgdbImage:
    id: int
    url: str
    thumb: str
    width: int
    height: int
    style: str
    score: int
    mime: str

    @classmethod
    def from_json(cls, value: dict[str, Any]) -> "SgdbImage":
        return cls(
            id=int(value.get("id") or 0),
            url=str(value.get("url") or ""),
            thumb=str(value.get("thumb") or value.get("url") or ""),
            width=int(value.get("width") or 0),
            height=int(value.get("height") or 0),
            style=str(value.get("style") or ""),
            score=int(value.get("score") or 0),
            mime=str(value.get("mime") or ""),
        )


def _norm_name(text: str) -> str:
    text = _TRADEMARKS_RE.sub("", text)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def clean_search_term(term: str) -> str:
    """Strip trademarks and replace '/' (SteamGridDB's autocomplete dislikes it)."""
    return _TRADEMARKS_RE.sub("", term).replace("/", " ").strip()


class SteamGridDB:
    def __init__(self, api_key: str, http: HttpClient, *, base: str = SGDB_BASE) -> None:
        self.api_key = api_key.strip()
        self.http = http
        self.base = base.rstrip("/")

    def _get(self, path: str) -> Any:
        if not self.api_key:
            raise SgdbError("No SteamGridDB API key was given")
        try:
            response = self.http.get(
                f"{self.base}{path}",
                headers={"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"},
            )
        except NetworkError as exc:
            raise SgdbError(f"SteamGridDB can't be reached: {exc}") from exc
        if response.status in (401, 403):
            raise SgdbError("SteamGridDB refused the API key")
        if response.status == 404:
            return []
        if not response.ok:
            raise SgdbError(f"SteamGridDB answered HTTP {response.status}")
        try:
            payload = json.loads(response.body.decode("utf-8", errors="replace"))
        except ValueError as exc:
            raise SgdbError("SteamGridDB returned invalid JSON") from exc
        if not isinstance(payload, dict) or payload.get("success") is not True:
            errors = payload.get("errors") if isinstance(payload, dict) else None
            raise SgdbError(f"SteamGridDB error: {errors or 'unreadable answer'}")
        return payload.get("data")

    def search(self, term: str) -> list[SgdbGame]:
        clean = clean_search_term(term)
        if not clean:
            return []
        data = self._get(f"/search/autocomplete/{quote(clean)}")
        if not isinstance(data, list):
            return []
        out: list[SgdbGame] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            release = item.get("release_date")
            year: int | None = None
            if isinstance(release, (int, float)) and release > 0:
                # Unix seconds; the API normally sends this.
                try:
                    import datetime as _dt

                    year = _dt.datetime.fromtimestamp(release, tz=_dt.timezone.utc).year
                except (OverflowError, OSError, ValueError):
                    year = None
            out.append(SgdbGame(
                id=int(item.get("id") or 0),
                name=str(item.get("name") or ""),
                release_year=year,
                verified=item.get("verified") is True,
            ))
        return [g for g in out if g.id]

    def images(self, game_id: int, kind: str) -> list[SgdbImage]:
        """Static images of one kind, best score first (as the companion sorts them)."""
        if kind == "cover":
            path = f"/grids/game/{game_id}?dimensions=600x900,660x930&types=static&nsfw=false"
        elif kind == "square":
            path = f"/grids/game/{game_id}?dimensions=512x512,1024x1024&types=static&nsfw=false"
        elif kind == "hero":
            path = f"/heroes/game/{game_id}?types=static&nsfw=false&humor=false&mimes=image/jpeg,image/png"
        elif kind == "logo":
            path = f"/logos/game/{game_id}?types=static&nsfw=false"
        elif kind == "icon":
            path = f"/icons/game/{game_id}?types=static&nsfw=false"
        else:
            raise ValueError(f"unknown SteamGridDB image kind: {kind}")
        data = self._get(path)
        if not isinstance(data, list):
            return []
        images = [SgdbImage.from_json(item) for item in data if isinstance(item, dict) and item.get("url")]
        images.sort(key=lambda image: image.score, reverse=True)
        return images

    def any_grid(self, game_id: int) -> SgdbImage | None:
        """Any static grid, tallest first (for a game without a portrait cover)."""
        data = self._get(f"/grids/game/{game_id}?types=static&nsfw=false")
        if not isinstance(data, list):
            return None
        images = [SgdbImage.from_json(item) for item in data if isinstance(item, dict) and item.get("url")]
        if not images:
            return None
        images.sort(key=lambda i: (i.height / (i.width or 1)), reverse=True)
        return images[0]

    def download(self, url: str) -> bytes:
        try:
            response = self.http.get(url, max_bytes=64 * 1024 * 1024)
        except NetworkError as exc:
            raise SgdbError(f"Downloading a picture failed: {exc}") from exc
        if response.status != 200:
            raise SgdbError(f"Downloading a picture failed (HTTP {response.status})")
        if not looks_like_image(response.body):
            raise SgdbError("Downloaded file is not a JPEG, PNG, GIF or WebP picture")
        return response.body

    def best(self, title: str) -> SgdbGame | None:
        """Exact normalized name first, else SteamGridDB's first result."""
        found = self.search(title)
        if not found:
            return None
        wanted = _norm_name(clean_search_term(title))
        for game in found:
            if _norm_name(game.name) == wanted:
                return game
        return found[0]

    def candidate_ids(self, names: Iterable[str], *, limit: int = 6) -> list[int]:
        """Game IDs to try for a game's possible names, exact-name matches first."""
        exact: list[int] = []
        other: list[int] = []
        per_name_used = 0
        tried: set[str] = set()
        for raw_name in names:
            name = clean_search_term(raw_name)
            key = _norm_name(name)
            if not name or not key or key in tried:
                continue
            tried.add(key)
            try:
                found = self.search(name)
            except SgdbError:
                raise
            if not found:
                continue
            wanted = key
            for game in found:
                if _norm_name(game.name) == wanted and game.id not in exact:
                    exact.append(game.id)
            # The first result and the next few, in case the best match has no art.
            for game in found[:4]:
                if game.id not in exact and game.id not in other:
                    other.append(game.id)
            per_name_used += 1
            if per_name_used >= 3 or (exact and len(exact) + len(other) >= limit):
                break
        ordered = exact + [gid for gid in other if gid not in exact]
        return ordered[:limit]
