from __future__ import annotations

import json
import urllib.parse

import pytest

from nx2flow_posters.http import Response
from nx2flow_posters.sgdb import SgdbError, SteamGridDB, clean_search_term
from tests.builders import image_bytes
from tests.fakes import FakeHttp

BASE = "https://www.steamgriddb.com/api/v2"


def _json(data) -> Response:
    return Response(status=200, body=json.dumps({"success": True, "data": data}).encode("utf-8"))


def test_clean_search_term_and_search():
    assert clean_search_term("Pokémon™ / Violet") == "Pokémon   Violet"
    url = f"{BASE}/search/autocomplete/{urllib.parse.quote('Pokémon Violet', safe='')}"
    http = FakeHttp({url: _json([
        {"id": 9, "name": "Pokemon Violet", "release_date": 1668729600, "verified": True},
        {"id": 10, "name": "Pokémon Violet Special", "release_date": None},
    ])})
    sgdb = SteamGridDB("KEY123", http)
    found = sgdb.search("Pokémon™ Violet")
    assert [g.id for g in found] == [9, 10]
    assert found[0].name == "Pokemon Violet" and found[0].release_year == 2022 and found[0].verified
    assert found[1].release_year is None
    assert http.calls[0][1]["Authorization"] == "Bearer KEY123"


def test_images_sorted_by_score_and_endpoints():
    routes = {}
    for kind, path in {
        "cover": "/grids/game/7?dimensions=600x900,660x930&types=static&nsfw=false",
        "square": "/grids/game/7?dimensions=512x512,1024x1024&types=static&nsfw=false",
        "hero": "/heroes/game/7?types=static&nsfw=false&humor=false&mimes=image/jpeg,image/png",
        "logo": "/logos/game/7?types=static&nsfw=false",
        "icon": "/icons/game/7?types=static&nsfw=false",
    }.items():
        routes[BASE + path] = _json([
            {"id": 1, "url": "https://cdn/1.png", "thumb": "t1", "width": 600, "height": 900, "score": 3, "style": "material", "mime": "image/png"},
            {"id": 2, "url": "https://cdn/2.jpg", "width": 600, "height": 900, "score": 10, "mime": "image/jpeg"},
        ])
    http = FakeHttp(routes)
    sgdb = SteamGridDB("KEY", http)
    for kind in ("cover", "square", "hero", "logo", "icon"):
        images = sgdb.images(7, kind)
        assert [i.id for i in images] == [2, 1], kind
        assert images[1].thumb == "t1"
    with pytest.raises(ValueError):
        sgdb.images(7, "poster")


def test_best_exact_and_candidate_order():
    url = f"{BASE}/search/autocomplete/{urllib.parse.quote('Fresh Game', safe='')}"
    http = FakeHttp({url: _json([
        {"id": 100, "name": "Fresh Game Deluxe"},
        {"id": 101, "name": "Fresh Game"},
        {"id": 102, "name": "Fresh Game 2"},
        {"id": 103, "name": "Fresh Game 3"},
        {"id": 104, "name": "Fresh Game 4"},
    ])})
    sgdb = SteamGridDB("KEY", http)
    assert sgdb.best("Fresh Game").id == 101
    assert sgdb.candidate_ids(["Unknown", "Fresh Game"])[0] == 101
    # Exact match first; remaining candidates are the first few results without duplicates.
    ids = sgdb.candidate_ids(["Unknown", "Fresh Game"])
    assert ids == [101, 100, 102, 103]
    assert sgdb.candidate_ids(["", "  "]) == []


def test_download_and_errors():
    good = image_bytes(64, 64, fmt="PNG")
    http = FakeHttp({
        "https://cdn/good.png": good,
        "https://cdn/bad": b"<html>not an image</html>",
        f"{BASE}/search/autocomplete/x": Response(status=401, body=b"{}"),
    })
    sgdb = SteamGridDB("bad-key", http)
    assert sgdb.download("https://cdn/good.png") == good
    with pytest.raises(SgdbError, match="not a JPEG"):
        sgdb.download("https://cdn/bad")
    with pytest.raises(SgdbError, match="HTTP 404"):
        sgdb.download("https://cdn/missing")
    with pytest.raises(SgdbError, match="refused the API key"):
        sgdb.search("x")
    # 404 on a lookup means "nothing there", not an error.
    http.routes[f"{BASE}/search/autocomplete/none"] = Response(status=404)
    assert sgdb.search("none") == []
    with pytest.raises(SgdbError, match="No SteamGridDB API key"):
        SteamGridDB("", http).search("x")


def test_any_grid_prefers_tallest():
    url = f"{BASE}/grids/game/5?types=static&nsfw=false"
    http = FakeHttp({url: _json([
        {"id": 1, "url": "u1", "width": 920, "height": 430},
        {"id": 2, "url": "u2", "width": 600, "height": 900},
        {"id": 3, "url": "u3", "width": 1000, "height": 1000},
    ])})
    assert SteamGridDB("KEY", http).any_grid(5).id == 2
