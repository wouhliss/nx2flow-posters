"""Sources that need no key: the eShop list (by title id) and Steam."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from nx2flow_posters.eshop import EUROPE_URL, REGIONS, TITLEDB_URL, EshopCatalog, base_title_id, listed_ids, parse_titledb
from nx2flow_posters.http import NetworkError, Response
from nx2flow_posters.pipeline import Reporter, run
from nx2flow_posters.scanner import scan_games
from nx2flow_posters.nx2flow import resolve_layout
from nx2flow_posters.steam import Steam
from tests.builders import image_bytes, make_game_folder, make_nsp, write_tdb_cache
from tests.fakes import FakeHttp
from tests.test_pipeline import TDB_ENTRIES, _card, _image, _options

RESORT = "04008e001f098000"
CDN = "https://img-eshop.cdn.nintendo.net/i/"


def _entry(title_id: str, name: str, **more) -> dict:
    return {"id": title_id.upper(), "name": name, "publisher": "Nintendo", "isDemo": False,
            "iconUrl": f"{CDN}icon.jpg", "bannerUrl": f"{CDN}banner.jpg", "screenshots": [f"{CDN}shot.jpg"],
            "releaseDate": 20261022, "category": ["Sports"], "description": "Sports.", **more}


def _list(*entries: dict) -> bytes:
    return gzip.compress(json.dumps({str(n): e for n, e in enumerate(entries)}).encode())


def _routes(*entries: dict) -> dict:
    return {
        TITLEDB_URL.format(region=REGIONS[0]): _list(*entries),
        f"{CDN}icon.jpg": image_bytes(1024, 1024, (200, 30, 30), fmt="JPEG"),
        f"{CDN}banner.jpg": image_bytes(1920, 1080, (30, 30, 200), fmt="JPEG"),
        f"{CDN}shot.jpg": image_bytes(1280, 720, (30, 200, 30), fmt="JPEG"),
    }


def _never_ask(prompt: str) -> str:
    raise AssertionError(f"asked: {prompt}")


def _sports_resort(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """The reported layout: unpacked base and updates/65536, nothing in them saying the name."""
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    top = games_dir / "SportsResort_v1.1.0"
    make_game_folder(top / "base", RESORT, "", "", info=False)
    make_game_folder(top / "updates" / "65536", RESORT, "", "", info=False)
    return root, data, top, cache


def test_numbered_update_folder_is_named_by_title_id_without_asking(tmp_path: Path):
    root, data, top, cache = _sports_resort(tmp_path)
    report = run(
        _options(root, cache, interactive=True, ask_covers=False, backgrounds=2),
        http=FakeHttp(_routes(_entry(RESORT, "Nintendo Switch Sports Resort\u2122"))),
        reporter=Reporter(quiet=True),
        input_fn=_never_ask,
        output_fn=lambda line: None,
    )
    assert report.targets == 1 and report.eshop_matched == 1 and report.unmatched == []
    record = json.loads((data / "metadata" / f"{RESORT}.json").read_text(encoding="utf-8"))
    assert record["title"] == "Nintendo Switch Sports Resort" and record["publisher"] == "Nintendo"
    assert record["release_date"] == "2026-10-22" and record["eshop"]["platform"] == "Switch 2"
    # Every picture, with no key.
    assert _image(data / "covers" / "full" / f"{RESORT}.jpg").size == (1294, 1000)
    assert _image(data / "covers" / f"{RESORT}.jpg").size == (615, 1000)
    assert _image(data / "cache" / f"{RESORT}.jpg").size == (256, 256)
    names = sorted(p.name for p in (data / "backgrounds" / RESORT).iterdir())
    assert names == ["eshop-1.jpg", "eshop-banner.jpg"]
    # The base is named for the menu; the update's folder is left alone.
    assert "title=Nintendo Switch Sports Resort" in (top / "base" / "info.txt").read_text(encoding="utf-8")
    assert not (top / "updates" / "65536" / "info.txt").exists()


def test_folder_around_base_names_a_game_no_list_has(tmp_path: Path):
    root, data, top, cache = _sports_resort(tmp_path)
    games, _ = scan_games(resolve_layout(root))
    assert {g.title for g in games} == {"SportsResort"}
    run(_options(root, cache), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert not (top / "base" / "info.txt").exists()  # a guess is shown, not written


def test_a_games_own_title_is_kept(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    make_game_folder(games_dir / "x", RESORT, "My Own Title", "Me")
    report = run(_options(root, cache), http=FakeHttp(_routes(_entry(RESORT, "Store Name"))), reporter=Reporter(quiet=True))
    assert report.results[0].target.title == "My Own Title"


def test_nsp_facts_and_offline_rerun_use_the_eshop_list(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    (games_dir / f"x [{RESORT}].nsp").write_bytes(make_nsp(RESORT))
    run(_options(root, cache), http=FakeHttp(_routes(_entry(RESORT, "Resort"))), reporter=Reporter(quiet=True))
    assert "title=Resort" in (data / "cache" / f"{RESORT}.nspfacts").read_text(encoding="utf-8")
    http = FakeHttp(default=AssertionError("offline"))
    report = run(_options(root, cache, offline=True), http=http, reporter=Reporter(quiet=True))
    assert http.calls == [] and report.results[0].target.title == "Resort"


def test_gametdb_down_still_works_with_the_eshop_list(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    make_game_folder(games_dir / "x", RESORT, "", "", info=False)
    reporter = Reporter(quiet=True)
    report = run(_options(root, tmp_path / "cache"), http=FakeHttp(_routes(_entry(RESORT, "Resort"))), reporter=reporter)
    assert report.eshop_matched == 1 and any("eShop list alone" in w for w in reporter.warnings)
    assert not (data / "covers" / "gametdb-names.txt").exists()


def test_title_ids_of_updates_and_dlc():
    assert base_title_id(RESORT) == RESORT
    assert base_title_id("04008e001f098800") == RESORT
    assert base_title_id("04008e001f099001") == RESORT
    assert base_title_id("nonsense") == ""


def test_parse_prefers_the_game_over_its_demo_and_edition():
    games = parse_titledb({
        "1": _entry("0100965017338000", "Jamboree \u2013 Nintendo Switch\u2122 2 Edition + TV"),
        "2": _entry("0100965017338000", "Jamboree"),
        "3": _entry("0100965017338000", "Jamboree Demo", isDemo=True),
        "4": _entry("0100965017339001", "Some DLC"),
        "5": _entry(RESORT, "Resort", iconUrl="http://elsewhere.example/x.jpg"),
        "6": {"id": None, "name": "Bundle"},
    })
    assert [(g.name, bool(g.icon)) for g in games] == [("Jamboree", True), ("Resort", False)]


def test_other_regions_are_read_only_for_a_missing_title(tmp_path: Path):
    http = FakeHttp({
        TITLEDB_URL.format(region=REGIONS[0]): _list(_entry("0100000000010000", "Known")),
        TITLEDB_URL.format(region=REGIONS[1]): Response(status=404),
        TITLEDB_URL.format(region=REGIONS[2]): _list(_entry(RESORT, "Only in Japan")),
    })
    catalog = EshopCatalog(tmp_path, http)
    assert catalog.get("0100000000010000").name == "Known" and len(http.calls) == 1
    assert catalog.get(RESORT).name == "Only in Japan" and len(http.calls) == 3


def test_a_failed_refresh_keeps_the_cached_list(tmp_path: Path):
    EshopCatalog(tmp_path, FakeHttp(_routes(_entry(RESORT, "Resort")))).get(RESORT)
    said: list[str] = []
    down = FakeHttp(default=NetworkError("down"))
    assert EshopCatalog(tmp_path, down, refresh=True, log=said.append).get(RESORT).name == "Resort"
    assert any("cached copy" in line for line in said)


def _steam_http(items: list[dict], assets: dict | None = None) -> FakeHttp:
    class Http(FakeHttp):
        def get(self, url, *, headers=None, max_bytes=None):
            self.calls.append((url, {}))
            if "storesearch" in url:
                return Response(status=200, body=json.dumps({"items": items}).encode())
            if "GetItems" in url and assets:
                return Response(status=200, body=json.dumps({"response": {"store_items": [{"assets": assets}]}}).encode())
            return Response(status=404)
    return Http()


def test_steam_takes_exact_names_only():
    assert Steam(_steam_http([{"id": 1, "name": "Hades II"}])).find(["Hades"]) is None
    art = Steam(_steam_http([{"id": 1, "name": "Hades II"}, {"id": 2, "name": "HADES\u2122"}])).find(
        ["Hades \u2013 Nintendo Switch 2 Edition"])
    assert art.app_id == 2 and art.covers[0].endswith("/steam/apps/2/library_600x900_2x.jpg")


def test_steam_hashed_pictures_come_first():
    art = Steam(_steam_http([{"id": 7, "name": "New"}], {
        "asset_url_format": "steam/apps/7/${FILENAME}?t=1", "library_capsule_2x": "abc/library_capsule_2x.jpg",
    })).find(["New"])
    assert art.covers[0].endswith("/steam/apps/7/abc/library_capsule_2x.jpg?t=1")
    assert art.covers[1].endswith("/steam/apps/7/library_600x900_2x.jpg")


@pytest.mark.parametrize("titles", [["A", "B"]])
def test_steam_stops_after_a_failed_connection(titles):
    http = FakeHttp(default=NetworkError("blocked"))
    steam = Steam(http)
    assert steam.find(titles) is None and steam.find(["C"]) is None and len(http.calls) == 1


def test_nintendo_of_europe_answers_when_the_list_is_down(tmp_path: Path):
    doc = {"title": "Resort", "application_id_s": RESORT, "publisher": "Nintendo", "date_from": "2026-10-22T00:00:00Z",
           "image_url_sq_s": "https://www.nintendo.com/eu/media/images/1x1_image500w.jpg"}
    url = EUROPE_URL.format(title_id=RESORT)
    http = FakeHttp({url: json.dumps({"response": {"docs": [doc]}})}, default=NetworkError("down"))
    game = EshopCatalog(tmp_path, http).get(RESORT)
    assert (game.name, game.release_date, bool(game.icon)) == ("Resort", "2026-10-22", True)
    assert EshopCatalog(tmp_path, None, offline=True).get(RESORT) == game  # kept for offline runs


def test_nintendo_of_europe_is_asked_once_when_down(tmp_path: Path):
    http = FakeHttp(default=NetworkError("down"))
    catalog = EshopCatalog(tmp_path, http)
    assert catalog.get(RESORT) is None and catalog.get("0100000000010000") is None
    assert sum("nintendo-europe" in url for url, _ in http.calls) == 1


def test_a_switch_2_edition_is_listed_as_its_switch_game(tmp_path: Path):
    kirby, edition = "01004d300c5ae000", "04004D300C5AE001"
    assert listed_ids(edition) == ["04004d300c5ae000", kirby]
    assert listed_ids(RESORT) == [RESORT]
    http = FakeHttp({TITLEDB_URL.format(region="FR.fr"): _list(_entry(kirby, "Kirby et le monde oublié")),
                     TITLEDB_URL.format(region="US.en"): _list(_entry(kirby, "Kirby and the Forgotten Land"))})
    catalog = EshopCatalog(tmp_path, http, language="FR")
    assert catalog.get(edition).name == "Kirby et le monde oublié"
    assert catalog.english_name(edition) == "Kirby and the Forgotten Land"
    assert not [url for url, _ in http.calls if "nintendo-europe" in url]
