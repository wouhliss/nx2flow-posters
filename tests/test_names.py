from __future__ import annotations

import pytest

from nx2flow_posters.gametdb import GameTDB, _parse_xml
from nx2flow_posters.names import clean_title
from tests.builders import make_tdb_xml

TITLES = [
    "The Legend of Zelda: Breath of the Wild", "The Legend of Zelda: Link's Awakening", "Super Mario Odyssey",
    "Mario Kart 8 Deluxe", "Hades", "Hades II", "Hollow Knight: Silksong", "Final Fantasy VII", "Xenoblade Chronicles 2",
    "The Way", "Way", "1-2-Switch", "Among Us", "Dark Souls: Remastered", "Pokémon Violet", "Splatoon 3",
    "Octopath Traveler II", "Stardew Valley", "Mega Man X Legacy Collection", "Skyrim", "Skyrim Anniversary Edition",
    "NBA 2K24 Kobe Bryant Edition", "Rocket League Ultimate Edition", "Rocket League Collector's Edition",
    "Monster Hunter Rise", "Super Mario Party Jamboree", "Mario + Rabbids Kingdom Battle", "The Last Cube",
    "Desktop Baseball", "Poly Bridge 3", "Fit Boxing 北斗の拳 お前はもう痩せている", "The Mahjong (EN,JA)",
]
DB = GameTDB(_parse_xml(make_tdb_xml([
    # "The Way" has the code that ranks first, which must not win it "Way".
    {"code": f"C{index:03d}" + ("E" if title == "Way" else "A"), "title": title} for index, title in enumerate(TITLES)
])))


@pytest.mark.parametrize("name, wanted", [
    ("Super.Mario.Odyssey.NSW-VENOM", "Super Mario Odyssey"),
    ("Super_Mario_Odyssey_[0100000000010000][v0]_(1.2_GB)", "Super Mario Odyssey"),
    ("Super Mario Odyssey - 0100000000010000", "Super Mario Odyssey"),
    ("Hades v1.0.36688", "Hades"),
    ("Hades II [Update] + 2 DLC", "Hades II"),
    ("Hades.UPDATE.v65536.NSP", "Hades"),
    ("Legend of Zelda, The - Breath of the Wild (World) (En,Ja)", "The Legend of Zelda - Breath of the Wild"),
    # Nothing here is a release tag.
    ("1-2-Switch", "1-2-Switch"),
    ("AMONG US", "AMONG US"),
    ("V-Rally 4", "V-Rally 4"),
    ("Split NSP", "Split NSP"),
    ("Mr. Driller DrillLand", "Mr. Driller DrillLand"),
    ("[0100000000010000]", "[0100000000010000]"),
])
def test_clean_title(name: str, wanted: str):
    assert clean_title(name) == wanted


@pytest.mark.parametrize("query, wanted, exact", [
    ("Super.Mario.Odyssey.NSW-VENOM", "Super Mario Odyssey", True),
    ("Legend of Zelda, The - Breath of the Wild", TITLES[0], True),
    ("The Legend of Zelda™: Breath of the Wild – Nintendo Switch 2 Edition", TITLES[0], True),
    ("The Legend of Zelda: Link’s Awakening", TITLES[1], True),
    ("Final Fantasy 7", "Final Fantasy VII", True),
    ("Octopath Traveler 2", "Octopath Traveler II", True),
    ("Way", "Way", True),
    ("Skyrim", "Skyrim", True),
    ("Mahjong", "The Mahjong (EN,JA)", True),
    ("Mario Kart 8", "Mario Kart 8 Deluxe", False),
    ("DARK SOULS™", "Dark Souls: Remastered", False),
    ("Skyrim Special Edition", "Skyrim", False),
    ("Zelda Breath of the Wild", TITLES[0], False),
    ("Stardew Valey", "Stardew Valley", False),
    ("Rocket League", "Rocket League Ultimate Edition", False),
    ("Monster Hunter Rise + Sunbreak", "Monster Hunter Rise", False),
    ("Super Mario Party Jamboree – Nintendo Switch 2 Edition + Jamboree TV", "Super Mario Party Jamboree", True),
])
def test_names_that_match(query: str, wanted: str, exact: bool):
    found = DB.match([query])
    assert found is not None and DB.get(found.code).title == wanted
    assert found.exact is exact


@pytest.mark.parametrize("query", [
    "Splatoon 2", "Hollow Knight", "Xenoblade Chronicles", "Mega Man 10", "Mega Man 10 Legacy Collection",
    "Pokémon Scarlet", "Final Fantasy VIII", "The Legend of Zelda", "Odyssey",
    "The Lost Cube", "Mario + Rabbids Sparks of Hope", "Desktop Basketball", "Bridge! 3", "Fit Boxing", "", "™", "0100000000010000",
])
def test_another_game_of_a_series_is_not_a_match(query: str):
    assert DB.match([query]) is None


def test_a_sure_match_of_any_name_beats_an_unsure_one_of_the_first():
    found = DB.match(["Mario Kart 8", "Hades"])
    assert found is not None and DB.get(found.code).title == "Hades"


def test_suggestions():
    assert DB.suggest(["Xenoblade Chronicles"])[0].title == "Xenoblade Chronicles 2"
    assert DB.suggest(["Zelda the Awakening of Link"])[0].title == TITLES[1]
    assert DB.suggest(["Pokemon Pokopia"]) == []


def test_one_malformed_entry_does_not_lose_the_list():
    xml = make_tdb_xml([{"code": "AAAAA", "title": "Good"}, {"code": "BBBBA", "title": "Bad\x0bChar"}, {"code": "CCCCA", "title": "Cats X Dogs"}])
    xml = xml.replace(b"Cats X Dogs", b"Cats & Dogs").replace(b"<id>AAAAA</id>", b"<id>AAAAA</id></broken>")
    assert [(game.code, game.title) for game in _parse_xml(xml)] == [("BBBBA", "BadChar"), ("CCCCA", "Cats & Dogs")]
