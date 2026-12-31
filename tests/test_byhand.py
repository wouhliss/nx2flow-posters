"""Covers the user downloads by hand: listed with an address, then imported from a path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from nx2flow_posters.byhand import ask_for_covers, search_address, typed_path
from nx2flow_posters.pipeline import Reporter, run
from tests.builders import image_bytes, make_game_folder, write_tdb_cache
from tests.fakes import FakeHttp
from tests.test_pipeline import TDB_ENTRIES, _card, _image, _options, _routes

TENNIS, MYSTERY, FRESH = "0400d4201c6ea000", "0100cccc00000000", "0100aaaa00000000"


def _save(path: Path, width: int, height: int, colour=(0, 200, 0)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image_bytes(width, height, colour, fmt="JPEG"))
    return path


def _setup(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    write_tdb_cache(tmp_path / "cache", TDB_ENTRIES)
    make_game_folder(games_dir / "a", FRESH, "Fresh Game", "Pub")  # GameTDB has its cover
    make_game_folder(games_dir / "b", TENNIS, "Mario Tennis Fever", "Pub")
    make_game_folder(games_dir / "c", MYSTERY, "Strange Quest", "Pub")
    return root, data


def _run(root: Path, tmp_path: Path, answers: list[str], **more):
    left, asked, said = iter(answers), [], []

    def input_fn(prompt: str) -> str:
        asked.append(prompt)
        return next(left)

    http = FakeHttp(_routes())
    report = run(_options(root, tmp_path / "cache", interactive=True, **more), http=http, reporter=Reporter(quiet=True),
                 input_fn=input_fn, output_fn=said.append)
    assert next(left, None) is None, "not every answer was asked for"
    assert not any("thecoverproject" in url for url, _ in http.calls)
    return report, asked, "\n".join(said)


# Each unlisted game is asked for a name first: Enter skips that.
SKIP_NAMES = ["", ""]


def _green(path: Path) -> bool:
    red, green, _ = _image(path).convert("RGB").getpixel((1000 if "full" in path.parts else 300, 500))
    return green > red


def test_missing_covers_are_listed_and_imported_from_a_folder(tmp_path: Path):
    root, data = _setup(tmp_path)
    downloads = tmp_path / "My Downloads"
    _save(downloads / "ns2_mario_tennis_fever_us.jpg", 2588, 2000)
    _save(downloads / "holiday.jpg", 1294, 1000)
    _save(downloads / "nsw_fresh_game_us.jpg", 1294, 1000)  # has a real cover already: left alone
    report, asked, said = _run(root, tmp_path, [*SKIP_NAMES, f'"{downloads}"', ""])
    assert "2 games have no real case cover" in said and "1 game has no real case cover" in said
    assert search_address("Mario Tennis Fever") in said and search_address("Fresh Game") not in said
    wrap = data / "covers" / "full" / f"{TENNIS}.jpg"
    assert _image(wrap).size == (1294, 1000) and _green(wrap)
    assert _green(data / "covers" / f"{TENNIS}.jpg")
    assert not _green(data / "covers" / "full" / f"{FRESH}.jpg")
    assert report.art_imported == 2
    record = json.loads((data / "metadata" / f"{TENNIS}.json").read_text(encoding="utf-8"))
    assert record["art"]["wrap"]["source"] == "imported"

    # Not asked about again, and kept by --force.
    before = wrap.read_bytes()
    for force in (False, True):
        _, _, said = _run(root, tmp_path, [*SKIP_NAMES, ""], force=force)
        assert "Mario Tennis Fever\n      https" not in said and "Strange Quest\n      https" in said
        assert wrap.read_bytes() == before


def test_one_picture_whose_name_says_nothing(tmp_path: Path):
    root, data = _setup(tmp_path)
    front = _save(tmp_path / "x" / "IMG_1234.jpg", 615, 1000)
    square = _save(tmp_path / "x" / "square.jpg", 500, 500)
    report, asked, said = _run(root, tmp_path, [*SKIP_NAMES, str(tmp_path / "nowhere"), str(square), str(front), "2", ""])
    assert "nothing at" in said and "500x500 is neither" in said
    # A front alone: the wrap is made around it.
    assert _green(data / "covers" / f"{MYSTERY}.jpg") and _green(data / "covers" / "full" / f"{MYSTERY}.jpg")
    assert any("Which game is IMG_1234.jpg for" in prompt for prompt in asked)


def test_a_name_that_only_comes_close_is_asked_about(tmp_path: Path):
    root, data = _setup(tmp_path)
    _save(tmp_path / "x" / "Strange Quest Deluxe Edition.jpg", 1294, 1000)
    _, asked, _ = _run(root, tmp_path, [*SKIP_NAMES, str(tmp_path / "x"), "n", ""])
    assert any("Is Strange Quest Deluxe Edition.jpg the cover of Strange Quest?" in prompt for prompt in asked)
    assert not (data / "covers" / "full" / f"{MYSTERY}.jpg").exists()


@pytest.mark.parametrize("more", [{"ask_covers": False}, {"skip": {"wrap"}}])
def test_not_asked_when_not_wanted(tmp_path: Path, more: dict):
    root, _ = _setup(tmp_path)
    _, _, said = _run(root, tmp_path, SKIP_NAMES, **more)
    assert "real case cover" not in said


def test_pages_are_opened_a_few_at_a_time():
    opened: list[str] = []
    answers = iter(["o", "o", ""])
    ask_for_covers(lambda: [f"Game {n}" for n in range(10)], lambda path: None, lambda prompt: next(answers),
                   lambda text: None, open_page=opened.append)
    assert len(opened) == 10 == len(set(opened))


def test_paths_as_terminals_give_them(tmp_path: Path):
    spaced = tmp_path / "my covers"
    spaced.mkdir()
    for text in (f"'{spaced}'", f' "{spaced}" ', str(spaced), str(spaced).replace(" ", "\\ "), f"& '{spaced}'",
                 "file://" + str(spaced).replace(" ", "%20")):
        assert typed_path(text) == spaced, text
    assert search_address("Pok\u00e9mon\u2122 A & B").endswith("searchstring=Pok%C3%A9mon+A+%26+B")
