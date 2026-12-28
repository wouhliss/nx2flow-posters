from __future__ import annotations

from pathlib import Path

import pytest

from nx2flow_posters.gametdb import (
    GameTDB,
    GameTDBError,
    _parse_xml,
    cache_path_for,
    clean_display_name,
    load_gametdb,
    match_key,
    match_keys,
    menu_name_key,
    regions_for,
    write_names_file,
)
from nx2flow_posters.http import NetworkError, Response
from tests.builders import make_tdb_xml, make_tdb_zip
from tests.fakes import FakeHttp

ENTRIES = [
    {
        "code": "AAAAA",
        "name": "The Legend of Zelda: Breath of the Wild (EN,FR,DE,JA)",
        "title": "The Legend of Zelda: Breath of the Wild",
        "publisher": "Nintendo",
        "developer": "Nintendo EPD",
        "region": "ALL",
        "languages": "EN,FR,DE,JA",
        "genres": ["action", "adventure", "role-playing"],
        "players": "1",
        "wifi": "0",
        "synopsis": "Open-air adventure.",
        "ratings": {"ESRB": "E10+", "PEGI": "12"},
        "descriptors": {"ESRB": "Mild Fantasy Violence"},
        "date": {"year": "2017", "month": "3", "day": "3"},
        "locales": {
            "EN": {"title": "The Legend of Zelda: Breath of the Wild", "synopsis": "Open-air adventure."},
            "JA": {"title": "ゼルダの伝説 ブレス オブ ザ ワイルド", "synopsis": "日本語の説明"},
        },
    },
    {
        "code": "POKMA",
        "name": "Pokémon Violet (EN,FR,DE)",
        "title": "Pokémon Violet",
        "publisher": "Nintendo",
        "developer": "Game Freak",
        "region": "USA,EUR",
        "genres": ["role-playing"],
        "date": {"year": "2022", "month": "11", "day": "18"},
    },
    {
        "code": "POKPA",  # lower rank (P) than the A code above
        "name": "Pokemon Violet",
        "title": "Pokemon Violet",
        "publisher": "Nintendo",
    },
    {
        "code": "DUPAA",
        "name": "Shared Name",
        "title": "Shared Name",
        "region": "USA",
    },
    {
        "code": "DUPAB",
        "name": "Shared Name",
        "title": "Shared Name",
        "region": "JPN",
    },
    {
        "code": "ANDAA",
        "name": "Cats & Dogs",
        "title": "Cats & Dogs",
    },
    {
        "code": "JPGAA",
        "name": "ゼルダの伝説",
        "title": "ゼルダの伝説",
    },
    {
        "code": "THEAA",
        "name": "The Long Quest",
        "title": "The Long Quest",
        "publisher": "",
    },
]
TDB = GameTDB(_parse_xml(make_tdb_xml(ENTRIES)), version="20260101000000")


def test_name_keys_and_trademarks():
    assert menu_name_key("Pokémon™ Violet!") == "pokmonviolet"
    assert match_key("Pokémon™ Violet!") == "pokemonviolet"
    keys = match_keys("Cats & Dogs")
    assert "catsdogs" in keys and "catsanddogs" in keys
    assert "longquest" in match_keys("The Long Quest")
    assert clean_display_name("Game (EN,FR,DE)") == "Game"
    assert clean_display_name("Game (Deluxe)") == "Game (Deluxe)"


def test_metadata_fields():
    game = TDB.get("AAAAA")
    assert game is not None
    meta = game.metadata()
    assert meta["title"] == "The Legend of Zelda: Breath of the Wild"
    assert meta["publisher"] == "Nintendo"
    assert meta["developer"] == "Nintendo EPD"
    assert meta["release_date"] == "2017-03-03"
    assert meta["genres"] == ["action", "adventure", "role-playing"]
    assert meta["players"] == {"input": "1", "wifi": "0"}
    assert meta["modes"] == ["tv", "handheld"]
    assert meta["ratings"] == {"ESRB": "E10+", "PEGI": "12"}
    assert meta["descriptors"] == {"ESRB": "Mild Fantasy Violence"}
    assert meta["synopsis"] == "Open-air adventure."
    assert meta["locales"]["JA"]["title"] == "ゼルダの伝説 ブレス オブ ザ ワイルド"
    assert meta["code"] == "AAAAA" and meta["source"] == "GameTDB"
    assert TDB.get("THEAA").publisher == ""


def test_matching_accents_trademarks_unicode_and_ranking():
    assert TDB.match_title("Pokemon Violet") == "POKMA"  # accent folded; A code beats P code
    assert TDB.match_title("Pokémon Violet") == "POKMA"
    assert TDB.match_title("Pokémon Violet (EN,FR,DE)") == "POKMA"
    assert TDB.match_title("The Legend of Zelda - Breath of the Wild") == "AAAAA"
    assert TDB.match_title("Cats and Dogs") == "ANDAA"
    assert TDB.match_title("ゼルダの伝説") == "JPGAA"
    assert TDB.match_title("Long Quest") == "THEAA"  # leading "the" fallback
    assert TDB.match_title("Shared Name") in {"DUPAA", "DUPAB"}
    assert TDB.match_title("Nothing Like This") == ""
    assert TDB.match_title("") == ""


def test_regions_for_switch_and_disc_codes():
    assert regions_for("AAAAA") == ["US", "EN", "JA"]
    assert regions_for("AAAAJ") == ["JA", "US", "EN"]
    assert regions_for("AAAAK") == ["KO", "US", "EN"]
    assert regions_for("AAAAF") == ["EN", "US", "JA"]
    assert regions_for("AAAAE") == ["US", "EN", "JA"]
    assert regions_for("AAAAA", "FR") == ["FR", "US", "EN", "JA"]
    assert regions_for("RMCP01") == ["EN", "US", "JA"]  # European Wii disc
    assert regions_for("RMCE01") == ["US", "EN", "JA"]  # USA Wii disc
    assert regions_for("RMCJ01") == ["JA", "US", "EN"]
    assert regions_for("RMCA01") == ["US", "EN", "JA"]


def test_names_file_is_the_menu_format(tmp_path: Path):
    path = tmp_path / "gametdb-names.txt"
    assert write_names_file(TDB, path) is True
    assert write_names_file(TDB, path) is False  # unchanged
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert "AAAAA\tthelegendofzeldabreathofthewild" in lines
    # Every game contributes menu name keys, sorted within the game.
    assert "ANDAA\tcatsdogs" in lines
    assert "POKMA\tpokmonviolet" in lines and "POKMA\tpokemonviolet" not in lines  # menu NameKey drops é
    assert "JPGAA\t" not in text  # menu NameKey is ASCII-only, so this title has no key
    assert "DUPAA\tsharedname" in lines and "DUPAB\tsharedname" in lines
    # Lines for one game are sorted.
    a_lines = [line.split("\t")[1] for line in lines if line.startswith("AAAAA\t")]
    assert a_lines == sorted(a_lines)


def _write_zip(path: Path, entries: list[dict] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_tdb_zip(entries or ENTRIES))


def test_load_gametdb_offline_cache_and_download(tmp_path: Path):
    cache = tmp_path / "cache"
    with pytest.raises(GameTDBError):
        load_gametdb(cache, None, offline=True)
    with pytest.raises(GameTDBError):
        load_gametdb(cache, FakeHttp(default=NetworkError("offline")))

    zip_bytes = make_tdb_zip(ENTRIES)
    http = FakeHttp({"https://www.gametdb.com/switchtdb.zip?LANG=EN": zip_bytes})
    db = load_gametdb(cache, http)
    assert len(db) == len(ENTRIES)
    assert cache_path_for(cache).is_file()
    assert any("switchtdb.zip" in url for url, _ in http.calls)

    # A fresh cache is not downloaded again.
    http2 = FakeHttp(default=AssertionError("should not hit the network"))
    db2 = load_gametdb(cache, http2)
    assert len(db2) == len(ENTRIES)

    # --refresh-gametdb re-downloads.
    http3 = FakeHttp({"https://www.gametdb.com/switchtdb.zip?LANG=EN": zip_bytes})
    load_gametdb(cache, http3, refresh=True)
    assert len(http3.calls) == 1

    # Refresh failure falls back to the cached copy with a warning.
    warnings: list[str] = []
    http4 = FakeHttp(default=Response(status=503, body=b"busy"))
    db4 = load_gametdb(cache, http4, refresh=True, log=warnings.append)
    assert len(db4) == len(ENTRIES)
    assert any("using the cached copy" in line for line in warnings)

    # Offline never touches HTTP, even when stale.
    http5 = FakeHttp(default=AssertionError("offline must not use HTTP"))
    db5 = load_gametdb(cache, http5, offline=True)
    assert len(db5) == len(ENTRIES)


def test_load_gametdb_rejects_non_zip(tmp_path: Path):
    cache = tmp_path / "cache"
    http = FakeHttp({"https://www.gametdb.com/switchtdb.zip?LANG=EN": b"<html>nope</html>"})
    with pytest.raises(GameTDBError):
        load_gametdb(cache, http)


def test_search_ranks_titles_codes_and_typos():
    assert [g.code for g in TDB.search("zelda breath")] == ["AAAAA"]
    assert [g.code for g in TDB.search("breath of the wild")][0] == "AAAAA"
    assert {g.code for g in TDB.search("violet")[:2]} == {"POKMA", "POKPA"}
    assert [g.code for g in TDB.search("ゼルダ")][0] == "JPGAA"
    assert [g.code for g in TDB.search("aaaaa")][0] == "AAAAA"  # exact code
    assert [g.code for g in TDB.search("aaaa")][0] == "AAAAA"  # code prefix
    shared = [g.code for g in TDB.search("shared")]
    assert set(shared[:2]) == {"DUPAA", "DUPAB"}
    # A small typo still finds the game.
    assert [g.code for g in TDB.search("The Legend of Zelda: Breath of the Wld")][0] == "AAAAA"
    assert TDB.search("") == []
    assert TDB.search("   ") == []
    assert TDB.search("zzzzqqqqxxxx") == []
    assert len(TDB.search("a", limit=2)) <= 2
