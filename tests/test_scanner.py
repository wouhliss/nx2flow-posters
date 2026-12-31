from __future__ import annotations

from pathlib import Path

import pytest

from nx2flow_posters.nx2flow import LayoutError, resolve_layout, to_card_path
from nx2flow_posters.scanner import (
    fnv1a64,
    file_title_of,
    id_in_name,
    menu_name,
    nacp_info,
    npdm_program_id,
    part_name,
    read_nup,
    scan_games,
    xci_games,
)
from tests.builders import image_bytes, make_game_folder, make_nacp, make_npdm, make_nsp, make_nup


def _card(tmp_path: Path) -> Path:
    root = tmp_path / "sd"
    (root / "nx2-flow" / "games").mkdir(parents=True)
    return root


def test_part_names_follow_nupparts_rules():
    assert part_name("Game.nup.001") == part_name("Game.nup.001")
    a = part_name("Game.nup.001")
    assert (a.kind, a.index, a.stem) == ("number", 1, "Game.nup")
    b = part_name("Game.nup.part2")
    assert (b.kind, b.index, b.stem) == ("word", 2, "Game.nup")
    c = part_name("Game.nup.ab")
    assert (c.kind, c.index, c.stem) == ("letters", 1, "Game.nup")
    d = part_name("Game.nu3")
    assert (d.kind, d.index, d.stem) == ("nux", 3, "Game")
    e = part_name("Game.004.nup")
    assert (e.kind, e.index, e.stem) == ("mid", 4, "Game")
    f = part_name("Game.part5.nup")
    assert (f.kind, f.index, f.stem) == ("midword", 5, "Game")
    g = part_name("00")
    assert (g.kind, g.index, g.stem) == ("bare", 0, "")
    assert part_name(".hidden.001") is None
    assert part_name("Game.txt") is None


def test_names_of_files_and_id_in_name():
    assert file_title_of("My_Game [0100abcd00000000][v0].nsp") == "My Game"
    assert file_title_of("Game (USA).nup") == "Game"
    assert menu_name("My_Game [0100abcd00000000][v0].nsp") == "My_Game"  # as the menu shows it
    assert id_in_name("Game [0100ABCD00000000].nsp") == "0100abcd00000000"
    assert id_in_name("No id here.nsp") == ""


def test_nacp_uncompressed_and_compressed():
    plain = make_nacp("My Game", "My Publisher", "1.2.3")
    assert nacp_info(plain) == ("My Game", "My Publisher", "1.2.3")
    packed = make_nacp("Packed Game", "Packed Publisher", "2.0.0", compressed=True)
    assert nacp_info(packed) == ("Packed Game", "Packed Publisher", "2.0.0")
    assert nacp_info(b"short") == ("", "", "")


def test_npdm_program_id():
    npdm = make_npdm("0100abcd00000000")
    assert npdm_program_id(npdm) == 0x0100ABCD00000000
    assert npdm_program_id(b"not an npdm") == 0


def test_read_nup_with_facts_and_update(tmp_path: Path):
    icon = image_bytes(256, 256, fmt="JPEG")
    data = make_nup("0100aaaa00000000", "NUP Title", "NUP Publisher", version="1.0.0", icon=icon,
                    update_title_id_hex="auto", update_version=3)
    path = tmp_path / "Game.nup"
    path.write_bytes(data)
    facts, error = read_nup([path])
    assert error == ""
    assert facts.container
    assert facts.title_id == "0100aaaa00000000"
    assert facts.title == "NUP Title"
    assert facts.publisher == "NUP Publisher"
    assert facts.version == "1.0.0.3"
    assert facts.icon == icon
    assert facts.packages == 2 and facts.updates == 1


def test_read_nup_falls_back_to_npdm_and_reports_bad_files(tmp_path: Path):
    data = make_nup("0400bbbb00000001", "Unused", "Unused", with_facts=False)
    # Remove title/publisher facts: only NPDM; NUP resolves id from main.npdm.
    path = tmp_path / "NoFacts.nup"
    path.write_bytes(data)
    facts, error = read_nup([path])
    assert error == ""
    assert facts.title_id == "0400bbbb00000001"
    assert facts.title == ""

    bad = tmp_path / "Bad.nup"
    bad.write_bytes(b"not a nup container")
    facts, error = read_nup([bad])
    assert not facts.container
    assert "invalid NUP" in error


def test_scan_nup_whole_parts_and_nameless(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    (games / "whole.nup").write_bytes(make_nup("0100000000000001", "Whole", "Pub", icon=image_bytes(64, 64, fmt="JPEG")))
    part_data = make_nup("0100000000000002", "Split", "Pub 2")
    cut = len(part_data) // 2
    (games / "Split Game.nup.001").write_bytes(part_data[:cut])
    (games / "Split Game.nup.002").write_bytes(part_data[cut:])
    # .nu0/.nu1 style elsewhere.
    (games / "sub").mkdir()
    part2 = make_nup("0100000000000003", "Nu Split", "Pub 3")
    (games / "sub" / "Other.nu0").write_bytes(part2[: cut + 10])
    (games / "sub" / "Other.nu1").write_bytes(part2[cut + 10:])
    # Bare parts in a folder of their own.
    (games / "Bare").mkdir()
    part3 = make_nup("0100000000000004", "Bare Game", "Pub 4")
    mid = len(part3) // 3
    (games / "Bare" / "00").write_bytes(part3[:mid])
    (games / "Bare" / "01").write_bytes(part3[mid : 2 * mid])
    (games / "Bare" / "02").write_bytes(part3[2 * mid:])

    layout = resolve_layout(root)
    found, warnings = scan_games(layout)
    assert warnings == []
    by_id = {g.title_id: g for g in found}
    assert set(by_id) == {"0100000000000001", "0100000000000002", "0100000000000003", "0100000000000004"}
    assert by_id["0100000000000001"].title == "Whole" and by_id["0100000000000001"].publisher == "Pub"
    assert len(by_id["0100000000000001"].icon) > 100
    assert by_id["0100000000000002"].title == "Split"
    assert len(by_id["0100000000000002"].parts) == 2
    assert by_id["0100000000000003"].title == "Nu Split"
    assert by_id["0100000000000004"].title == "Bare Game"
    assert len(by_id["0100000000000004"].parts) == 3
    assert by_id["0100000000000004"].host_path == games / "Bare"


def test_scan_nsp_parts_updates_and_dlc(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    base = "0100cccc00000000"
    (games / "Base Game [0100cccc00000000].nsp").write_bytes(make_nsp(base))
    # Update NSP: should disappear because the base is present.
    (games / "Base Update.nsp").write_bytes(make_nsp("0100cccc00000800"))
    # DLC NSP: base + 0x1000 + 1.
    (games / "Base DLC.nsp").write_bytes(make_nsp("0100cccc00001001"))
    # Split NSP in parts.
    other = make_nsp("0100dddd00000000")
    (games / "Split NSP.nsp.001").write_bytes(other[:10])
    (games / "Split NSP.nsp.002").write_bytes(other[10:])

    layout = resolve_layout(root)
    found, _ = scan_games(layout)
    titles = {g.title: g for g in found}
    assert set(titles) == {"Base Game", "Split NSP"}
    assert titles["Base Game"].title_id == base
    assert titles["Split NSP"].title_id == "0100dddd00000000"
    assert len(titles["Split NSP"].parts) == 2
    assert titles["Split NSP"].size == len(other)


def test_scan_folder_games_and_metadata_sources(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    icon = image_bytes(256, 256, fmt="JPEG")
    make_game_folder(games / "With Info", "0100eeee00000000", "Info Title", "Info Pub", icon=icon)
    # No info.txt: direct.txt supplies id/name; NACP supplies publisher/version.
    direct = make_game_folder(games / "Direct", "0100eeee00000001", "Direct", "Direct Pub", info=False, nacp=True, compressed_nacp=True)
    (direct / "direct.txt").write_text("0100eeee00000001 1 Direct Name\nsave 10 20\n", encoding="utf-8")
    # No info.txt or direct.txt: NPDM gives the id, NACP the title/publisher.
    nacp_only = make_game_folder(games / "Nacp Only", "0100eeee00000002", "NACP Title", "NACP Pub", info=False, nacp=True)
    (nacp_only / "info.txt").unlink(missing_ok=True)
    # A NUP-looking data folder must not be mistaken for a game.
    (games / "Just Data").mkdir()
    (games / "Just Data" / "readme.txt").write_text("x", encoding="utf-8")

    layout = resolve_layout(root)
    found, _ = scan_games(layout)
    by_dir = {g.host_path.name: g for g in found}
    assert set(by_dir) == {"With Info", "Direct", "Nacp Only"}
    assert (by_dir["With Info"].title, by_dir["With Info"].publisher, by_dir["With Info"].icon_path.name) == ("Info Title", "Info Pub", "icon.jpg")
    assert (by_dir["Direct"].title_id, by_dir["Direct"].publisher, by_dir["Direct"].version) == ("0100eeee00000001", "Direct Pub", "2.0.0")
    assert (by_dir["Nacp Only"].title_id, by_dir["Nacp Only"].title, by_dir["Nacp Only"].publisher) == ("0100eeee00000002", "NACP Title", "NACP Pub")


def test_xci_title_id_and_xcigames_cache(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    (games / "Built In [0100ffff00000000].xci").write_bytes(b"XCI" + b"0" * 0x200)
    dump = games / "Card Dump.xci"
    dump.write_bytes(b"XCI" + b"1" * 0x200)
    layout = resolve_layout(root)
    card_path = to_card_path(layout, dump)
    assert card_path == "/nx2-flow/games/Card Dump.xci"
    cache = layout.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    digest = fnv1a64(card_path.encode("utf-8"))
    (cache / f"{digest}.xcigames").write_text(
        f"size={dump.stat().st_size}\n0100ffff00000001=First Game\n0100ffff00000002=Second Game\n",
        encoding="utf-8",
    )
    assert xci_games(cache, card_path, dump.stat().st_size)[0] == ("0100ffff00000001", "First Game")
    found, _ = scan_games(layout)
    titles = {g.title: g for g in found}
    assert "Built In" in titles and titles["Built In"].title_id == "0100ffff00000000"
    assert "First Game" in titles and "Second Game" in titles
    assert all(g.form == "xci" for g in found)


def test_layout_resolution_variants(tmp_path: Path):
    root = tmp_path / "card"
    data = root / "nx2-flow"
    (data / "games" / "nested").mkdir(parents=True)
    (data / "covers").mkdir()
    layout = resolve_layout(root)
    assert layout.data_dir == data.resolve()
    assert layout.games_dir == (data / "games").resolve()
    assert layout.games_card_path == "/nx2-flow/games"
    assert resolve_layout(data).data_dir == data.resolve()
    assert resolve_layout(data / "games").data_dir == data.resolve()
    # menu.cfg's games= points to another card folder.
    (root / "roms").mkdir()
    (data / "menu.cfg").write_text("# comment\ngames=/roms\n", encoding="utf-8")
    layout = resolve_layout(root)
    assert layout.games_dir == (root / "roms").resolve()
    assert layout.games_card_path == "/roms"
    # Explicit --games wins over menu.cfg.
    assert resolve_layout(root, games=data / "games").games_dir == (data / "games").resolve()
    # Plain games folder stages into <folder>/nx2-flow.
    plain = tmp_path / "roms"
    plain.mkdir()
    layout = resolve_layout(plain)
    assert layout.games_dir == plain.resolve()
    assert layout.data_dir == (plain / "nx2-flow").resolve()
    # Refuse combinations and missing folders.
    with pytest.raises(LayoutError):
        resolve_layout(root, card=root)
    with pytest.raises(LayoutError):
        resolve_layout(tmp_path / "does-not-exist")
    # Unsupported / unsafe menu.cfg games path falls back? resolved None => default games.
    (data / "menu.cfg").write_text("games=../../outside\n", encoding="utf-8")
    layout = resolve_layout(root)
    assert layout.games_dir == (data / "games").resolve()


def test_unnamed_folder_titles_use_cache_and_placeholder_detection(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    layout = resolve_layout(root)
    cache = layout.data_dir / "cache"
    cache.mkdir(parents=True, exist_ok=True)

    # Folder named by its title id, with no info.txt/NACP: only numbers until a cache names it.
    make_game_folder(games / "0100eeee00000000", "0100eeee00000000", "", "", info=False)
    found, _ = scan_games(layout)
    game = next(g for g in found if g.title_id == "0100eeee00000000")
    assert game.title == "0100eeee00000000" and game.title_unknown is True

    (cache / "0100eeee00000000.nspfacts").write_text(
        "size=123\ntitle=Cached Game\npublisher=Cached Publisher\nversion=1.2.3\n", encoding="utf-8"
    )
    found, _ = scan_games(layout)
    game = next(g for g in found if g.title_id == "0100eeee00000000")
    assert (game.title, game.publisher, game.version) == ("Cached Game", "Cached Publisher", "1.2.3")
    assert game.title_unknown is False

    # library.txt names a second folder when it has no nspfacts file.
    make_game_folder(games / "0100eeee00000001", "0100eeee00000001", "", "", info=False)
    (cache / "library.txt").write_text(
        "/nx2-flow/games/Some.nup\t100\t0\t0100eeee00000001\tLibrary Title\tLibrary Pub\t9.9\tNUP archive\t\n",
        encoding="utf-8",
    )
    found, _ = scan_games(layout)
    game = next(g for g in found if g.title_id == "0100eeee00000001")
    assert (game.title, game.publisher, game.version) == ("Library Title", "Library Pub", "9.9")

    # A numeric value in info.txt is ignored in favour of a real folder name.
    bad_info = make_game_folder(games / "Nice Folder Name", "0100eeee00000002", "", "", info=False)
    (bad_info / "info.txt").write_text(
        "title_id=0100eeee00000002\ntitle=0100eeee00000002\npublisher=Pub\n", encoding="utf-8"
    )
    found, _ = scan_games(layout)
    game = next(g for g in found if g.title_id == "0100eeee00000002")
    assert game.title == "Nice Folder Name" and game.own_title == ""
    assert game.title_unknown is True  # placeholder title still needs repair in info.txt


def _scan(root: Path) -> list:
    return scan_games(resolve_layout(root))[0]


def test_nsp_takes_the_title_the_console_read(tmp_path: Path):
    root = _card(tmp_path)
    data = make_nsp("0100000000010000")
    (root / "nx2-flow" / "games" / "smo.nsp").write_bytes(data)
    facts = root / "nx2-flow" / "cache" / "0100000000010000.nspfacts"
    facts.parent.mkdir()
    facts.write_text(f"bits=64\nsize={len(data)}\ntitle=Super Mario Odyssey\npublisher=Nintendo\nversion=1.3.0\n", encoding="utf-8")
    game, = _scan(root)
    assert (game.title, game.publisher, game.version, game.file_title) == ("Super Mario Odyssey", "Nintendo", "1.3.0", "smo")
    # This tool's own earlier match (no "bits"), and another dump's facts, are not the game's word.
    for text in (f"size={len(data)}\ntitle=A Guess\n", "bits=64\nsize=1\ntitle=Another Dump\n"):
        facts.write_text(text, encoding="utf-8")
        assert _scan(root)[0].title == "smo"


def test_titles_from_the_folder_and_from_the_menu(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    release = games / "Super.Mario.Odyssey.NSW-GROUP"
    release.mkdir()
    (release / "0100000000010000.nsp").write_bytes(make_nsp("0100000000010000"))
    (release / "0100000000010800.nsp").write_bytes(make_nsp("0100000000010800"))
    shelf = games / "Movies"  # Named as a folder of nx2-flow's own, and isn't.
    shelf.mkdir()
    (shelf / "a.nsp").write_bytes(make_nsp("0100000000020000"))
    (shelf / "b.nsp").write_bytes(make_nsp("0100000000030000"))
    (root / "nx2-flow" / "names.txt").write_text("0100000000020000=My Name For It\n", encoding="utf-8")
    by_id = {game.title_id: game for game in _scan(root)}
    assert set(by_id) == {"0100000000010000", "0100000000020000", "0100000000030000"}
    assert by_id["0100000000010000"].title == "Super Mario Odyssey"
    assert by_id["0100000000020000"].folder_title == "" and by_id["0100000000020000"].other_titles == ["My Name For It"]


def test_whole_nups_whose_names_look_like_parts(tmp_path: Path):
    root = _card(tmp_path)
    games = root / "nx2-flow" / "games"
    for number in (7, 8):
        (games / f"Some.Name.{number}.nup").write_bytes(make_nup(f"010000000000{number}000", f"Name {number}", "Pub"))
    # A run of parts with a stray one after a gap: the run is the game.
    data = make_nup("0100000000001000", "Cut", "Pub")
    (games / "Cut.nup.001").write_bytes(data[:100])
    (games / "Cut.nup.002").write_bytes(data[100:])
    (games / "Cut.nup.009").write_bytes(b"stray")
    (games / "Notes.²").write_bytes(b"not a number")
    assert [(game.title, len(game.parts)) for game in _scan(root)] == [("Cut", 2), ("Name 7", 1), ("Name 8", 1)]


def test_scan_looks_as_deep_as_the_menu(tmp_path: Path):
    root = _card(tmp_path)
    folder = root / "nx2-flow" / "games"
    for level in range(5):
        (folder / f"level{level}.nup").write_bytes(make_nup(f"010000000000{level}000", f"Level {level}", "Pub"))
        folder = folder / "deeper"
        folder.mkdir()
    assert [game.title for game in _scan(root)] == ["Level 0", "Level 1", "Level 2", "Level 3"]


def test_info_txt_from_notepad_and_every_language_of_a_nacp(tmp_path: Path):
    root = _card(tmp_path)
    folder = make_game_folder(root / "nx2-flow" / "games" / "x", "0100000000010000", "", "", info=False)
    (folder / "info.txt").write_text("title_id=0x0100ABCD00010000\ntitle=日本語の名前\n", encoding="utf-8-sig")
    nacp = bytearray(make_nacp("日本語の名前", "Pub"))
    nacp[0x300 : 0x300 + 12] = b"English Name"
    (folder / "control.nacp").write_bytes(nacp)
    game, = _scan(root)
    assert (game.title_id, game.title) == ("0100abcd00010000", "日本語の名前")
    assert game.other_titles == ["日本語の名前", "English Name"]


def test_a_card_dump_is_told_by_its_header(tmp_path: Path):
    root = _card(tmp_path)
    (root / "nx2-flow" / "games" / "Dump.nsp").write_bytes(b"\0" * 0x100 + b"HEAD" + b"\0" * 64)
    assert _scan(root)[0].form == "xci"
