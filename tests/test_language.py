"""French first, by default: covers, titles, descriptions; English where there is none."""

from __future__ import annotations

import json
from pathlib import Path

from nx2flow_posters.cli import build_parser
from nx2flow_posters.eshop import TITLEDB_URL
from nx2flow_posters.pipeline import Options
from tests.builders import disc_header, image_bytes, make_nsp
from tests.test_discs import ART, _put, _run, _setup
from tests.test_eshop import _entry, _list

GAME, NEW = "0100aaaa00000000", "0400bbbb00000000"
LISTS = {
    TITLEDB_URL.format(region="FR.fr"): _list(
        _entry(GAME, "Jeu tout frais", description="Un jeu."), _entry(NEW, "Les échos", description="Des échos.")),
    TITLEDB_URL.format(region="US.en"): _list(_entry(GAME, "Fresh Game"), _entry(NEW, "Echoes")),
}
SWITCH = "https://art.gametdb.com/switch"


def _record(data: Path, key: str) -> dict:
    return json.loads((data / "metadata" / f"{key}.json").read_text(encoding="utf-8"))


def test_french_is_the_default():
    assert build_parser().parse_args([]).language == "FR"
    fields = Options.__dataclass_fields__
    assert (fields["language"].default, fields["region"].default) == ("FR", "")


def test_a_game_with_a_french_name_is_still_found_on_gametdb(tmp_path: Path):
    root, data = _setup(tmp_path)
    for title_id in (GAME, NEW):
        _put(data / "games" / f"[{title_id}].nsp", make_nsp(title_id))
    report, http, _ = _run(root, tmp_path, {
        **LISTS,
        f"{SWITCH}/coverfullHQ/US/FRESH.jpg": image_bytes(1294, 1000, fmt="JPEG"),
        f"{SWITCH}/coverfull/FR/FRESH.jpg": image_bytes(512, 396, fmt="JPEG"),
    }, language="FR", region="")
    assert {r.target.local_title: r.target.code for r in report.results} == {"Jeu tout frais": "FRESH", "Les échos": ""}
    assert {r.target.english_title for r in report.results} == {"Fresh Game", "Echoes"}
    # A smaller French cover before a larger English one.
    urls = [url for url, _ in http.calls]
    assert f"{SWITCH}/coverfull/FR/FRESH.jpg" in urls and f"{SWITCH}/coverfullHQ/US/FRESH.jpg" not in urls
    assert _record(data, GAME)["title"] == "Jeu tout frais"
    assert _record(data, NEW)["eshop"]["description"] == "Des échos."
    assert "title=Jeu tout frais" in (data / "cache" / f"{GAME}.nspfacts").read_text(encoding="utf-8")


def test_an_american_disc_gets_the_european_games_french_cover(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/kart.iso", disc_header("RMCE01", b"Mario Kart Wii", wii=True))
    routes = {
        f"{ART}/coverfullHQ/US/RMCE01.png": image_bytes(1024, 680),
        f"{ART}/coverfull/FR/RMCP01.png": image_bytes(512, 340),
    }
    _, http, _ = _run(root, tmp_path, routes, language="FR")
    urls = [url for url, _ in http.calls]
    assert f"{ART}/coverfull/FR/RMCP01.png" in urls and f"{ART}/coverfullHQ/US/RMCE01.png" not in urls
    assert (data / "covers/full/RMCE01.jpg").is_file()

    del routes[f"{ART}/coverfull/FR/RMCP01.png"]
    _, http, _ = _run(root, tmp_path, routes, language="FR", force=True)
    assert f"{ART}/coverfullHQ/US/RMCE01.png" in [url for url, _ in http.calls]


def test_without_a_french_cover_the_european_one_comes_before_the_american(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(data / "games" / f"[{GAME}].nsp", make_nsp(GAME))
    box = image_bytes(1294, 1000, fmt="JPEG")
    _, http, _ = _run(root, tmp_path, {
        **LISTS, f"{SWITCH}/coverfullHQ/US/FRESH.jpg": box, f"{SWITCH}/coverfullHQ/EN/FRESH.jpg": box,
    }, language="FR")
    urls = [url for url, _ in http.calls]
    assert f"{SWITCH}/coverfullHQ/EN/FRESH.jpg" in urls and f"{SWITCH}/coverfullHQ/US/FRESH.jpg" not in urls
