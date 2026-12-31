from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from nx2flow_posters.cli import main
from nx2flow_posters.importer import LibraryGame, find_pictures, names_in, picture_kind, plan_import
from tests.builders import image_bytes, make_game_folder, write_tdb_cache

TENNIS, FRESH = "0400d4201c6ea000", "0100aaaa00000000"


def _library() -> list[LibraryGame]:
    return [
        LibraryGame("t", TENNIS, "", ["Mario Tennis Fever"]),
        LibraryGame("f", FRESH, "FRESH", ["Fresh Game"]),
        LibraryGame("2", "", "", ["Splatoon 2"]),
        LibraryGame("s", "", "", ["Nintendo Switch Sports Resort"]),
    ]


def _save(folder: Path, name: str, width: int = 60, height: int = 98, colour=(200, 30, 30)) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(image_bytes(width, height, colour, fmt="PNG" if name.endswith("png") else "JPEG"))
    return path


@pytest.mark.parametrize("name, key", [
    ("Mario Tennis Fever.jpg", "t"),
    ("nsw_mario_tennis_fever_us.jpg", "t"),
    ("mario-tennis-fever-switch-2-cover.png", "t"),
    ("Mario Tennis Fever (USA) [NSW].jpg", "t"),
    (f"{TENNIS.upper()}.jpg", "t"),
    (f"some words [{FRESH}].jpg", "f"),
    ("FRESH.jpg", "f"),
    ("Splatoon 2.jpg", "2"),
    ("Splatoon 3.jpg", ""),
    ("ns2_nintendo_switch_sports_resort_us (1).jpg", "s"),
    ("nintendo_switch_sports_resort.jpg", "s"),
    ("holiday.jpg", ""),
    ("0100000000001234.jpg", ""),
])
def test_pictures_find_their_game(tmp_path: Path, name: str, key: str):
    plan = plan_import([_save(tmp_path, name)], _library())
    assert list(plan.covers) == ([key] if key else [])
    assert len(plan.problems) == (0 if key else 1)


def test_shapes_and_several_pictures_of_a_game(tmp_path: Path):
    assert [picture_kind(*size) for size in ((1294, 1000), (3200, 2100), (615, 1000), (600, 900), (512, 512), (1920, 1080))] == [
        "wrap", "wrap", "front", "front", "", ""]
    small = _save(tmp_path, "Fresh Game.jpg")
    large = _save(tmp_path, "Fresh Game cover.jpg", 615, 1000)
    wrap = _save(tmp_path, "Fresh Game full.jpg", 1294, 1000)
    square = _save(tmp_path, "Mario Tennis Fever.png", 100, 100)
    broken = tmp_path / "Splatoon 2.jpg"
    broken.write_bytes(b"not a picture")
    plan = plan_import([small, large, wrap, square, broken], _library())
    assert {kind: cover.path for kind, cover in plan.covers["f"].items()} == {"front": large, "wrap": wrap}
    assert len(plan.problems) == 3 and list(plan.covers) == ["f"]


def test_names_and_the_tools_own_folders(tmp_path: Path):
    assert "us" in names_in("nsw_us_box") and "" not in names_in("nsw_us_box")
    own = _save(tmp_path / "covers", "Own.jpg")
    theirs = _save(tmp_path / "more", "Theirs.jpg")
    assert find_pictures(tmp_path, leave_out=[own.parent]) == [theirs]


def _colour(path: Path, x: int) -> tuple[int, ...]:
    return Image.open(io.BytesIO(path.read_bytes())).convert("RGB").getpixel((x, 100))


def test_import_from_the_command_line(tmp_path: Path, capsys):
    data = tmp_path / "sd" / "nx2-flow"
    make_game_folder(data / "games" / "Fresh Game", FRESH, "Fresh Game", "Pub")
    make_game_folder(data / "games" / "Tennis", TENNIS, "Mario Tennis Fever", "Pub")
    write_tdb_cache(tmp_path / "cache", [{"code": "FRESH", "name": "Fresh Game", "title": "Fresh Game"}])
    # A cover that is there already, under the game's code as well: the import replaces it.
    _save(data / "covers" / "full", "FRESH.png", 1294, 1000, (0, 0, 250))
    pictures = tmp_path / "Downloads"
    _save(pictures, "nsw_fresh_game_us.jpg", 2588, 2000, (0, 200, 0))
    _save(pictures, "mario tennis fever.jpg", 600, 900, (200, 0, 0))
    _save(pictures, "holiday.jpg", 600, 900)
    argv = ["--card", str(tmp_path / "sd"), "--cache-dir", str(tmp_path / "cache"), "--offline", "--no-interactive",
            "--import-covers", str(pictures)]
    assert main(argv) == 0
    out = capsys.readouterr()
    assert "3 imported" in out.out  # a wrap and the front cut from it; a front
    assert "holiday.jpg" in out.out + out.err

    full = data / "covers" / "full"
    assert not (full / "FRESH.png").exists()
    for title_id, green in ((FRESH, True), (TENNIS, False)):
        with Image.open(full / f"{title_id}.jpg") as wrap, Image.open(data / "covers" / f"{title_id}.jpg") as front:
            assert wrap.size == (1294, 1000) and front.size == (615, 1000)
        red, greenness, _ = _colour(full / f"{title_id}.jpg", 1000)
        assert (greenness > red) is green
    assert (pictures / "nsw_fresh_game_us.jpg").is_file()  # the user's files stay

    assert main([*argv[:-1], str(tmp_path / "nowhere")]) == 2
