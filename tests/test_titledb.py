from __future__ import annotations

import gzip
import json
import os
from pathlib import Path

from nx2flow_posters.nx2flow import resolve_layout
from nx2flow_posters.pipeline import Options, Reporter, run
from nx2flow_posters.scanner import read_nup, scan_games, title_is_placeholder
from nx2flow_posters.titledb import TITLEDB_URL, cache_path_for, names_by_id
from tests.builders import make_nsp, make_nup, write_tdb_cache
from tests.fakes import FakeHttp

TENNIS = "0400d4201c6ea000"
LISTED = {
    "1": {"id": TENNIS.upper(), "name": "Mario Tennis™ Fever", "publisher": "Nintendo"},
    "2": {"id": "01007E600EEE6000", "name": "140", "publisher": "Carlsen Games"},
    "3": {"id": None, "name": "No id"},
    "4": {"id": "0100000000010001", "name": "An add-on"},
}
ROUTES = {TITLEDB_URL: gzip.compress(json.dumps(LISTED).encode())}


def _card(tmp_path: Path, rel: str, nup: bytes) -> Path:
    file = tmp_path / "sd" / "nx2-flow" / "games" / rel
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(nup)
    return tmp_path / "sd"


def _run(root: Path, tmp_path: Path, http: FakeHttp, **more):
    write_tdb_cache(tmp_path / "cache", [{"code": "AVPZA", "name": "140", "title": "140"},
                                         {"code": "REALG", "name": "Real Game", "title": "Real Game"}])
    options = Options(layout=resolve_layout(root), cache_dir=tmp_path / "cache", interactive=False,
                      skip={"wrap", "front", "icon", "background", "folder-pictures"}, jobs=1, **more)
    return run(options, http=http, reporter=Reporter(quiet=True))


def test_numbers_versions_and_ids_are_no_titles():
    for text in ("327680", "v327680", "[0400d4201c6ea000][v327680]", "0400D4201C6EA000_v65536", "1.0.5", " "):
        assert title_is_placeholder(text), text
    for text in ("1-2-Switch", "1942 II", "Splatoon 2", "ゼルダ", "V Rising"):
        assert not title_is_placeholder(text), text


def test_the_folder_above_a_version_number_names_the_game(tmp_path: Path):
    root = _card(tmp_path, f"Real Game/{TENNIS}/327680/00", make_nup(TENNIS, "327680", ""))
    games, _ = scan_games(resolve_layout(root))
    assert [(g.title, g.title_id, g.is_nameless) for g in games] == [("Real Game", TENNIS, True)]


def test_a_shelf_of_several_games_names_none_of_them(tmp_path: Path):
    _card(tmp_path, "Sports/327680/00", make_nup(TENNIS, "", ""))
    root = _card(tmp_path, "Sports/65536/00", make_nup("0100aaaa00000000", "", ""))
    assert {g.folder_title for g in scan_games(resolve_layout(root))[0]} == {""}


def test_the_control_data_wins_over_a_number(tmp_path: Path):
    plain = make_nup(TENNIS, "Real Game", "Pub", with_nacp=True)
    assert b"Real Game" in plain
    at = plain.rfind(b"Real Game")  # the title fact, after the control data's
    file = tmp_path / "x.nup"
    file.write_bytes(plain[:at] + b"327680000" + plain[at + 9:])
    assert read_nup([file])[0].title == "Real Game"


def test_named_by_title_id(tmp_path: Path):
    root = _card(tmp_path, "327680/00", make_nup(TENNIS, "327680", ""))
    http = FakeHttp(ROUTES)
    report = _run(root, tmp_path, http)
    assert [r.target.title for r in report.results] == ["Mario Tennis™ Fever"]
    assert [url for url, _ in http.calls] == [TITLEDB_URL]
    # Kept: the next run needs no download, nor a connection.
    http = FakeHttp({})
    assert _run(root, tmp_path, http, offline=True).results[0].target.title == "Mario Tennis™ Fever"
    assert _run(root, tmp_path, http).results[0].target.title == "Mario Tennis™ Fever"
    assert http.calls == []


def test_the_menu_is_told_the_name_of_an_nsp(tmp_path: Path):
    root = _card(tmp_path, "327680.nsp", make_nsp(TENNIS))
    _run(root, tmp_path, FakeHttp(ROUTES))
    facts = (root / "nx2-flow" / "cache" / f"{TENNIS}.nspfacts").read_text(encoding="utf-8")
    assert facts.splitlines() == ["title=Mario Tennis™ Fever", "publisher=Nintendo"]


def test_a_game_that_is_called_a_number(tmp_path: Path):
    root = _card(tmp_path, "00/00", make_nup("01007e600eee6000", "", ""))
    assert _run(root, tmp_path, FakeHttp(ROUTES)).results[0].target.code == "AVPZA"


def test_not_asked_when_the_name_is_known(tmp_path: Path):
    http = FakeHttp(ROUTES)
    assert _run(_card(tmp_path, "Real Game/327680/00", make_nup(TENNIS, "", "")), tmp_path, http).results[0].target.code == "REALG"
    assert http.calls == []


def test_without_the_list_the_id_is_shown(tmp_path: Path):
    root = _card(tmp_path, "327680/00", make_nup(TENNIS, "327680", ""))
    report = _run(root, tmp_path, FakeHttp({}))
    assert report.unmatched == [TENNIS]
    assert _run(root, tmp_path, FakeHttp(ROUTES), offline=True).unmatched == [TENNIS]


def test_cache_is_renewed_only_for_ids_it_lacks(tmp_path: Path):
    said: list[str] = []
    assert names_by_id([TENNIS[:13] + "800"], tmp_path, FakeHttp(ROUTES)) == {TENNIS: ("Mario Tennis™ Fever", "Nintendo")}
    path = cache_path_for(tmp_path)
    http = FakeHttp({TITLEDB_URL: b"\x1f\x8bcut short"})
    assert names_by_id(["0100ffff00000000"], tmp_path, http) == {} and http.calls == []
    os.utime(path, (1, 1))
    assert names_by_id([TENNIS], tmp_path, http) and http.calls == []
    assert names_by_id([TENNIS, "0100ffff00000000"], tmp_path, http, log=said.append).keys() == {TENNIS}
    assert len(http.calls) == 1 and "Warning" in said[-1]
