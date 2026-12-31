"""GameCube and Wii games: found through the menu's plugins, known by their disc's code, covers filed under it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nx2flow_posters.discs import read_disc, scan_discs
from nx2flow_posters.importer import LibraryGame, plan_import
from nx2flow_posters.nx2flow import LayoutError, resolve_layout
from nx2flow_posters.pipeline import Reporter, run
from tests.builders import (
    disc_header,
    image_bytes,
    make_gcz,
    make_rvz,
    make_tdb_zip,
    make_tgc,
    make_wad,
    make_wbfs,
)
from tests.fakes import FakeHttp
from tests.test_pipeline import TDB_ENTRIES, _card, _image, _options

ART = "https://art.gametdb.com/wii"
WII_ENTRIES = [
    {"code": "RMCE01", "name": "Mario Kart Wii (USA) (EN)", "title": "Mario Kart Wii"},
    {"code": "RMCP01", "name": "Mario Kart Wii (Europe) (EN,FR)", "title": "Mario Kart Wii"},
    {"code": "GM8E01", "name": "Metroid Prime (USA) (EN)", "title": "Metroid Prime"},
    {"code": "GM8P01", "name": "Metroid Prime (Europe) (EN)", "title": "Metroid Prime"},
]
KART = disc_header("RMCP01", b"MarioKart", wii=True)
PRIME = disc_header("GM8E01", b"Metroid Prime", wii=False)


def _setup(tmp_path: Path) -> tuple[Path, Path]:
    root, data, _ = _card(tmp_path)
    for site, entries in (("switch", TDB_ENTRIES), ("wii", WII_ENTRIES)):
        path = tmp_path / "cache" / "gametdb" / f"{site}tdb.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(make_tdb_zip(entries))
    return root, data


def _put(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _run(root: Path, tmp_path: Path, routes=None, **options):
    http = FakeHttp(routes)
    reporter = Reporter(quiet=True)
    return run(_options(root, tmp_path / "cache", **options), http=http, reporter=reporter), http, reporter


@pytest.mark.parametrize("name, data, code, console, menu_reads", [
    ("a.iso", KART, "RMCP01", "Wii", True),
    ("a.gcm", PRIME, "GM8E01", "GameCube", True),
    ("a.wbfs", make_wbfs(KART), "RMCP01", "Wii", True),
    ("a.ciso", b"CISO".ljust(0x8000, b"\0") + PRIME, "GM8E01", "GameCube", True),
    ("a.rvz", make_rvz(PRIME, wii=False), "GM8E01", "GameCube", True),
    ("a.gcz", make_gcz(PRIME), "GM8E01", "GameCube", False),
    ("b.gcz", make_gcz(KART, packed=False), "RMCP01", "Wii", False),
    ("a.tgc", make_tgc(PRIME), "GM8E01", "GameCube", False),
    ("a.wad", make_wad("WALE"), "WALE", "Wii", False),
])
def test_reads_each_form(tmp_path: Path, name, data, code, console, menu_reads):
    facts = read_disc(_put(tmp_path / name, data))
    assert facts and (facts.code, facts.console, facts.menu_reads) == (code, console, menu_reads)


@pytest.mark.parametrize("data", [b"", b"junk" * 100, b"WBFS" + b"\xff" * 300, b"\x01\xc0\x0b\xb1" + b"\xff" * 300,
                                  b"\xae\x0f\x38\xa2" + b"\xff" * 300, b"RVZ\x01" + b"\xff" * 300])
def test_damaged_files_tell_nothing(tmp_path: Path, data: bytes):
    assert read_disc(_put(tmp_path / "a.iso", data)) is None
    assert read_disc(_put(tmp_path / "a.wad", data)) is None


def test_covers_are_filed_under_the_discs_code(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/whatever.wbfs", make_wbfs(KART))
    _put(root / "games/gamecube/prime.gcz", make_gcz(PRIME))
    _put(root / "games/wii/tool.dol", b"x" * 300)
    report, http, _ = _run(root, tmp_path, {
        f"{ART}/coverfullHQ/EN/RMCP01.png": image_bytes(1024, 680),
        f"{ART}/coverfull/US/GM8E01.png": image_bytes(512, 340),
    })
    assert (report.games_found, report.matched, report.unmatched) == (2, 2, [])
    assert _image(data / "covers/full/RMCP01.jpg").size == (1024, 680)
    assert _image(data / "covers/RMCP01.jpg").size == (486, 680)  # cut from the wrap
    assert (data / "covers/full/GM8E01.jpg").is_file()
    # The menu reads a WBFS's code itself, not a GCZ's.
    assert (data / "covers/ids.txt").read_text() == "plugin/dolphin/prime.gcz=GM8E01\n"
    record = json.loads((data / "metadata/RMCP01.json").read_text())
    assert (record["console"], record["title"], record["art"]["wrap"]["source"]) == ("Wii", "Mario Kart Wii", "gametdb")
    assert not [url for url, _ in http.calls if "steam" in url]

    again, http, _ = _run(root, tmp_path)
    assert again.art_downloaded == 0 and not [url for url, _ in http.calls if url.startswith(ART)]


def test_falls_back_to_another_region_then_to_the_small_front(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/kart.iso", KART)
    _put(root / "games/gamecube/prime.iso", PRIME)
    report, _, _ = _run(root, tmp_path, {
        f"{ART}/coverfullHQ/US/RMCE01.png": image_bytes(1024, 680),
        f"{ART}/cover/US/GM8E01.png": image_bytes(160, 224, fmt="JPEG"),  # (GameTDB's answers under 1000 bytes are no pictures)
    })
    sources = {r.target.code: r.art["wrap"]["source"] for r in report.results}
    assert sources == {"RMCP01": "gametdb", "GM8E01": "made"}
    assert _image(data / "covers/full/GM8E01.jpg").size == (1506, 1000)


def test_two_discs_are_one_game_and_a_file_that_does_not_tell_goes_by_its_name(tmp_path: Path):
    root, data = _setup(tmp_path)
    for disc in (1, 2):
        _put(root / f"games/gamecube/Prime (Disc {disc}).iso", PRIME)
    _put(root / "games/wii/Mario Kart Wii (Europe).iso", b"junk" * 99)
    _put(root / "games/wii/x/thing [RMCE01].iso", b"junk" * 99)
    report, _, _ = _run(root, tmp_path)
    assert {r.target.code: (len(r.target.games), r.target.match_method) for r in report.results} == {
        "GM8E01": (2, "disc"), "RMCP01": (1, "gametdb-name"), "RMCE01": (1, "file-name"),
    }
    assert "plugin/dolphin/Mario Kart Wii (Europe).iso=RMCP01" in (data / "covers/ids.txt").read_text()


def test_the_users_own_code_and_assign_come_first(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/kart.iso", KART)
    (data / "covers/ids.txt").write_text("plugin/dolphin/kart.iso=RMCE01\n")
    report, _, _ = _run(root, tmp_path)
    assert report.results[0].target.code == "RMCE01"
    report, _, _ = _run(root, tmp_path, assign={"RMCP01": "RMCP01"})
    assert report.results[0].target.code == "RMCP01"
    assert (data / "covers/ids.txt").read_text() == "plugin/dolphin/kart.iso=RMCP01\n"


def test_a_game_no_list_knows_is_reported_and_can_be_named(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/Strange Quest.iso", b"junk" * 99)
    report, http, _ = _run(root, tmp_path)
    assert report.unmatched == ["Strange Quest"]
    assert not [url for url, _ in http.calls if url.startswith(ART)]
    http = FakeHttp({f"{ART}/coverfullHQ/US/RMCE01.png": image_bytes(1024, 680)})
    answers = iter(["code:rmce01", ""])
    run(_options(root, tmp_path / "cache", interactive=True), http=http, reporter=Reporter(quiet=True),
        input_fn=lambda _: next(answers), output_fn=lambda _: None)
    assert (data / "covers/full/RMCE01.jpg").is_file()
    assert "plugin/dolphin/Strange Quest.iso=RMCE01" in (data / "covers/ids.txt").read_text()


def test_folders_come_from_the_cards_plugin(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "roms/gc/deep/a.iso", PRIME)
    _put(root / "more/b.iso", KART)
    _put(root / "games/wii/c.iso", KART)  # not one of this plugin's folders
    _put(root / "switch/dolphin/launcher.ini", b"[Library]\nSource0=sdmc:/more\nOther=/games/wii\n")
    _put(data / "plugins/cube.ini", b"[PLUGIN]\nread = disc\nfolders = /roms/gc | usb:/gc\nextensions = iso\n"
                                    b"folders_from = /switch/dolphin/launcher.ini|Library/Source\n")
    _put(data / "plugins/3ds.ini", b"read = 3ds\nfolders = /games/wii\n")
    games, warnings = scan_discs(resolve_layout(root))
    assert sorted(key for game in games for key in game.ids_keys) == ["plugin/cube/a.iso", "plugin/cube/b.iso"]
    assert not warnings


def test_a_disc_folder_can_be_given_itself(tmp_path: Path):
    root, data = _setup(tmp_path)
    _put(root / "games/wii/kart.iso", KART)
    for given in (root / "games/wii", root / "games"):
        assert resolve_layout(given).data_dir == data.resolve()
    (data / "games").rmdir()
    report, _, _ = _run(root, tmp_path)  # a card with no Switch game at all
    assert report.games_found == 1
    (root / "games/wii/kart.iso").unlink()
    (root / "games/wii").rmdir()
    with pytest.raises(LayoutError):
        resolve_layout(root)


def test_without_the_list_the_discs_codes_are_enough(tmp_path: Path):
    root, data = _setup(tmp_path)
    (tmp_path / "cache/gametdb/wiitdb.zip").unlink()
    _put(root / "games/wii/kart.iso", KART)
    _, _, reporter = _run(root, tmp_path, {f"{ART}/coverfullHQ/EN/RMCP01.png": image_bytes(1024, 680)})
    assert (data / "covers/full/RMCP01.jpg").is_file()
    assert any("codes of the discs" in warning for warning in reporter.warnings)


def test_imported_pictures_go_to_the_console_they_name(tmp_path: Path):
    library = [
        LibraryGame("switch", "0100aaaa00000000", "", ["Resident Evil 4"]),
        LibraryGame("cube", "", "G4BE08", ["Resident Evil 4"], console="GameCube"),
    ]
    def key_of(name: str) -> str:
        return next(iter(plan_import([_put(tmp_path / name, image_bytes(300, 200))], library).covers))
    assert key_of("gc_resident_evil_4_us.png") == "cube"
    assert key_of("nsw_resident_evil_4_us.png") == "switch"
    assert key_of("G4BE08.png") == "cube"
