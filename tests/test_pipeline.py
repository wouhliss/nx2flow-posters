from __future__ import annotations

import io
import json
import urllib.parse
from pathlib import Path

from PIL import Image

from nx2flow_posters.http import Response
from nx2flow_posters.nx2flow import resolve_layout
from nx2flow_posters.pipeline import Options, Reporter, parse_view_folders, run
from tests.builders import (
    image_bytes,
    make_game_folder,
    make_nsp,
    make_nup,
    write_tdb_cache,
)
from tests.fakes import FakeHttp

SGDB_BASE = "https://www.steamgriddb.com/api/v2"

TDB_ENTRIES = [
    {
        "code": "FRESH",
        "name": "Fresh Game (EN,FR)",
        "title": "Fresh Game",
        "publisher": "TDB Publisher",
        "developer": "TDB Dev",
        "genres": ["action", "adventure"],
        "synopsis": "A freshly matched game.",
        "date": {"year": "2024", "month": "5", "day": "6"},
        "ratings": {"ESRB": "T"},
    },
    {
        "code": "OTHER",
        "name": "Other Game",
        "title": "Other Game",
        "publisher": "Other Publisher",
        "developer": "Other Dev",
        "genres": ["puzzle"],
        "date": {"year": "2023", "month": "1", "day": "1"},
    },
    {
        "code": "MYSTC",
        "name": "Mystery Game",
        "title": "Mystery Game",
        "publisher": "Mystery Publisher",
        "genres": ["mystery"],
    },
    {
        "code": "WRONG",
        "name": "Wrong Match",
        "title": "Wrong Match",
        "publisher": "Wrong Publisher",
    },
]


def _card(tmp_path: Path, *, games: bool = True) -> tuple[Path, Path, Path]:
    root = tmp_path / "sd"
    data = root / "nx2-flow"
    games_dir = data / "games"
    games_dir.mkdir(parents=True)
    (data / "covers" / "full").mkdir(parents=True)
    return root, data, games_dir


def _routes() -> dict[str, Response | bytes]:
    wrap_fresh = image_bytes(1294, 1000, (180, 30, 30), fmt="JPEG")
    front_fresh = image_bytes(615, 1000, (190, 40, 40), fmt="JPEG")
    wrap_other = image_bytes(1294, 1000, (30, 160, 40), fmt="JPEG")
    return {
        "https://art.gametdb.com/switch/coverfullHQ/US/FRESH.jpg": wrap_fresh,
        "https://art.gametdb.com/switch/coverHQ/US/FRESH.jpg": front_fresh,
        "https://art.gametdb.com/switch/coverfullHQ/US/OTHER.jpg": wrap_other,
        # OTHER's front is deliberately missing so it has to come from the wrap.
    }


def _make_fixture(tmp_path: Path, *, views: bool = False) -> tuple[Path, Path, Path, Path]:
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    icon = image_bytes(300, 300, (10, 90, 200), fmt="JPEG")
    make_game_folder(games_dir / "Fresh Game", "0100aaaa00000000", "Fresh Game", "Local Publisher", icon=icon)
    (games_dir / "Other Game [0100bbbb00000000].nsp").write_bytes(make_nsp("0100bbbb00000000"))
    (games_dir / "Mystery.nup").write_bytes(make_nup("0100cccc00000000", "Mystery", "Local Mystery Pub", icon=icon))
    if views:
        (data / "views.txt").write_text(
            "# views\n"
            "view\tFavourites\tpicks\n"
            "pick\t/nx2-flow/games/Other Game [0100bbbb00000000].nsp\n"
            "folder\tMy Faves\n"
            "in\t/nx2-flow/games/Fresh Game\n"
            "folder\tOther/Unsafe:Name\n"
            "in\t/nx2-flow/games/Other Game [0100bbbb00000000].nsp\n",
            encoding="utf-8",
        )
    return root, data, games_dir, cache


def _options(root: Path, cache: Path, **kwargs) -> Options:
    defaults = dict(layout=resolve_layout(root), cache_dir=cache, jobs=2, folder_pictures=True)
    defaults.update(kwargs)
    return Options(**defaults)


def _image(path: Path) -> Image.Image:
    return Image.open(io.BytesIO(path.read_bytes()))


def test_full_pipeline_game_tdb_only(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path, views=True)
    http = FakeHttp(_routes())
    reporter = Reporter(quiet=True)
    report = run(_options(root, cache, update_info_txt=True), http=http, reporter=reporter)

    assert report.games_found == 3
    assert report.targets == 3
    assert report.matched == 2  # Fresh Game and Other Game by name; Mystery does not match
    assert report.unmatched == ["Mystery"]
    assert not reporter.warnings, reporter.warnings

    # Covers and wraps are filed by title id.
    fresh_id, other_id, mystery_id = "0100aaaa00000000", "0100bbbb00000000", "0100cccc00000000"
    assert _image(data / "covers" / "full" / f"{fresh_id}.jpg").size == (1294, 1000)
    assert _image(data / "covers" / f"{fresh_id}.jpg").size == (615, 1000)
    assert _image(data / "covers" / "full" / f"{other_id}.jpg").size == (1294, 1000)
    # Front for Other Game was cut from its wrap.
    assert _image(data / "covers" / f"{other_id}.jpg").size == (615, 1000)
    # No art for the unmatched game.
    assert not (data / "covers" / "full" / f"{mystery_id}.jpg").exists()
    assert not (data / "covers" / f"{mystery_id}.jpg").exists()

    # Icons: Fresh Game's own folder icon, Other Game's cropped from its front.
    assert _image(data / "cache" / f"{fresh_id}.jpg").size == (256, 256)
    assert _image(data / "cache" / f"{other_id}.jpg").size == (256, 256)

    # NSP facts let the menu show GameTDB's title/publisher without console keys.
    facts = (data / "cache" / f"{other_id}.nspfacts").read_text(encoding="utf-8")
    assert facts.splitlines() == ["title=Other Game", "publisher=Other Publisher"]
    assert report.nsp_facts_written == 1
    assert not (data / "cache" / f"{fresh_id}.nspfacts").exists()  # folder game, not NSP

    # ids.txt has the two matched games, lower-case title ids.
    ids = (data / "covers" / "ids.txt").read_text(encoding="utf-8")
    assert f"{fresh_id}=FRESH" in ids and f"{other_id}=OTHER" in ids and mystery_id not in ids
    # Console's own name list was written.
    names = (data / "covers" / "gametdb-names.txt").read_text(encoding="utf-8")
    assert "FRESH\tfreshgame" in names and "OTHER\tothergame" in names

    # Metadata index and per-game records.
    index = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    assert index["game_count"] == 3 and index["gametdb_version"] == "20260101000000"
    by_id = {g["title_id"]: g for g in index["games"] if g["title_id"]}
    assert by_id[fresh_id]["title"] == "Fresh Game"
    assert by_id[fresh_id]["publisher"] == "Local Publisher"  # local publisher wins in the summary
    assert by_id[fresh_id]["developer"] == "TDB Dev"
    assert by_id[fresh_id]["gametdb_code"] == "FRESH"
    assert by_id[fresh_id]["art"] == {"wrap": True, "front": True, "icon": True, "backgrounds": 0}
    fresh_record = json.loads((data / by_id[fresh_id]["file"]).read_text(encoding="utf-8"))
    assert fresh_record["gametdb"]["synopsis"] == "A freshly matched game."
    assert fresh_record["gametdb"]["ratings"] == {"ESRB": "T"}
    assert fresh_record["sources"][0]["path"] == "/nx2-flow/games/Fresh Game"
    mystery = next(g for g in index["games"] if g["title"] == "Mystery")
    assert mystery["gametdb_code"] is None and mystery["art"]["wrap"] is False

    # --update-info-txt added publisher/title? Fresh Game's info.txt already had both, so keep local values.
    info = (games_dir / "Fresh Game" / "info.txt").read_text(encoding="utf-8")
    assert "publisher=Local Publisher" in info and "TDB Publisher" not in info
    assert report.info_updated == 0

    # Folder pictures for views.txt folders.
    assert _image(data / "folders" / "My Faves.png").size == (256, 256)
    assert (data / "folders" / "Other_Unsafe_Name.png").is_file()
    assert report.folder_pictures_written == 2

    # Network was only used for GameTDB art, never for SGDB (no key).
    assert all("gametdb" in url for url, _ in http.calls)
    assert not any("steamgriddb" in url for url, _ in http.calls)

    # No leftover temporary .part files.
    leftovers = list(data.rglob("*.part"))
    assert leftovers == []


def test_existing_art_is_kept_unless_force(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    fresh_id = "0100aaaa00000000"
    custom_front = image_bytes(100, 100, (1, 2, 3), fmt="JPEG")
    (data / "covers" / f"{fresh_id}.jpg").write_bytes(custom_front)
    # A cover filed under the GameTDB code also counts as existing (menu checks code first).
    custom_wrap = image_bytes(200, 200, (4, 5, 6), fmt="JPEG")
    (data / "covers" / "full" / "OTHER.jpg").write_bytes(custom_wrap)
    http = FakeHttp(_routes())
    report = run(_options(root, cache, jobs=1), http=http, reporter=Reporter(quiet=True))
    assert (data / "covers" / f"{fresh_id}.jpg").read_bytes() == custom_front
    assert (data / "covers" / "full" / "OTHER.jpg").read_bytes() == custom_wrap
    assert (data / "covers" / "full" / f"{fresh_id}.jpg").is_file()  # missing wrap was still downloaded
    urls = [url for url, _ in http.calls]
    assert "https://art.gametdb.com/switch/coverHQ/US/FRESH.jpg" not in urls
    assert "https://art.gametdb.com/switch/coverfullHQ/US/OTHER.jpg" not in urls
    assert report.art_kept >= 2
    # Force replaces them and removes the stale code-named wrap so the menu shows the new one.
    http2 = FakeHttp(_routes())
    report2 = run(_options(root, cache, jobs=1, force=True), http=http2, reporter=Reporter(quiet=True))
    assert (data / "covers" / f"{fresh_id}.jpg").read_bytes() != custom_front
    assert _image(data / "covers" / f"{fresh_id}.jpg").size == (615, 1000)
    assert not (data / "covers" / "full" / "OTHER.jpg").exists()
    assert _image(data / "covers" / "full" / "0100bbbb00000000.jpg").size == (1294, 1000)
    assert report2.art_downloaded >= 4


def test_icon_can_come_from_wrap_when_front_is_skipped(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    skip = {"front", "background", "folder-pictures"}
    run(_options(root, cache, skip=skip, jobs=1), http=FakeHttp(_routes()), reporter=Reporter(quiet=True))
    other_id = "0100bbbb00000000"
    assert not (data / "covers" / f"{other_id}.jpg").exists()
    assert _image(data / "covers" / "full" / f"{other_id}.jpg").size == (1294, 1000)
    assert _image(data / "cache" / f"{other_id}.jpg").size == (256, 256)


def test_sgdb_fallbacks_backgrounds_icon_and_wrap(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100dddd00000000"
    (games_dir / "No TDB Game [0100dddd00000000].nsp").write_bytes(make_nsp(title_id))

    cover_png = image_bytes(600, 900, (200, 40, 40), fmt="PNG")
    square_png = image_bytes(512, 512, (40, 200, 40), fmt="PNG")
    hero1 = image_bytes(1920, 620, (40, 40, 200), fmt="PNG")
    hero2 = image_bytes(2400, 800, (40, 120, 200), fmt="JPEG")
    logo_png = image_bytes(400, 150, (255, 255, 255), fmt="PNG", alpha=255)

    def api(payload):
        return Response(status=200, body=json.dumps({"success": True, "data": payload}).encode("utf-8"))

    search_url = f"{SGDB_BASE}/search/autocomplete/{urllib.parse.quote('No TDB Game', safe='')}"
    routes = {
        search_url: api([{"id": 42, "name": "No TDB Game", "verified": True}]),
        f"{SGDB_BASE}/grids/game/42?dimensions=600x900,660x930&types=static&nsfw=false": api([
            {"id": 101, "url": "https://cdn.example/cover.png", "width": 600, "height": 900, "score": 5, "mime": "image/png"},
        ]),
        f"{SGDB_BASE}/grids/game/42?dimensions=512x512,1024x1024&types=static&nsfw=false": api([
            {"id": 102, "url": "https://cdn.example/square.png", "width": 512, "height": 512, "score": 5, "mime": "image/png"},
        ]),
        f"{SGDB_BASE}/heroes/game/42?types=static&nsfw=false&humor=false&mimes=image/jpeg,image/png": api([
            {"id": 202, "url": "https://cdn.example/hero2.jpg", "width": 2400, "height": 800, "score": 8, "mime": "image/jpeg"},
            {"id": 201, "url": "https://cdn.example/hero1.png", "width": 1920, "height": 620, "score": 4, "mime": "image/png"},
            {"id": 203, "url": "https://cdn.example/hero3.png", "width": 1920, "height": 620, "score": 1, "mime": "image/png"},
        ]),
        f"{SGDB_BASE}/logos/game/42?types=static&nsfw=false": api([
            {"id": 301, "url": "https://cdn.example/logo.png", "width": 400, "height": 150, "score": 1, "mime": "image/png"},
        ]),
        "https://cdn.example/cover.png": cover_png,
        "https://cdn.example/square.png": square_png,
        "https://cdn.example/hero1.png": hero1,
        "https://cdn.example/hero2.jpg": hero2,
        "https://cdn.example/hero3.png": hero1,
        "https://cdn.example/logo.png": logo_png,
    }
    http = FakeHttp(routes)
    reporter = Reporter(quiet=True)
    report = run(_options(root, cache, sgdb_key="KEY", backgrounds=2, jobs=1), http=http, reporter=reporter)
    assert report.matched == 0  # not on GameTDB; SteamGridDB covered it anyway
    assert _image(data / "covers" / "full" / f"{title_id}.jpg").size == (1294, 1000)
    assert _image(data / "covers" / f"{title_id}.jpg").size == (615, 1000)
    assert _image(data / "cache" / f"{title_id}.jpg").size == (256, 256)
    backgrounds = sorted((data / "backgrounds" / title_id).glob("sgdb-*.jpg"))
    assert [p.name for p in backgrounds] == ["sgdb-201.jpg", "sgdb-202.jpg"]
    assert _image(backgrounds[0]).size == (1920, 620)
    assert _image(backgrounds[1]).size == (1920, 640)
    # The SGDB API calls carried the bearer key; the CDN downloads did not need it.
    sgdb_calls = [(url, headers) for url, headers in http.calls if url.startswith(SGDB_BASE)]
    assert sgdb_calls and all(headers.get("Authorization") == "Bearer KEY" for _, headers in sgdb_calls)
    cdn_calls = [(url, headers) for url, headers in http.calls if url.startswith("https://cdn.example")]
    assert cdn_calls and all("Authorization" not in headers for _, headers in cdn_calls)
    # No ids.txt entry for a pure SteamGridDB match.
    assert not (data / "covers" / "ids.txt").exists() or "0100dddd00000000" not in (data / "covers" / "ids.txt").read_text()
    index = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    record = json.loads((data / index["games"][0]["file"]).read_text(encoding="utf-8"))
    assert record["gametdb"] is None and record["art"]["backgrounds"]["status"] == "downloaded"
    assert len(record["art"]["backgrounds"]["files"]) == 2


def test_sgdb_bad_key_warns_once_and_continues(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    http = FakeHttp(_routes())
    http.routes[f"{SGDB_BASE}/search/autocomplete/{urllib.parse.quote('Fresh Game', safe='')}"] = Response(status=401, body=b"{}")
    reporter = Reporter(quiet=True)
    report = run(_options(root, cache, sgdb_key="BAD", jobs=1), http=http, reporter=reporter)
    assert report.matched == 2
    # GameTDB art still arrived.
    assert _image(data / "covers" / "full" / "0100aaaa00000000.jpg").size == (1294, 1000)
    auth_warnings = [w for w in reporter.warnings if "refused the API key" in w]
    assert len(auth_warnings) == 1


def test_offline_rerun_makes_no_network_calls(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    first = run(_options(root, cache, jobs=1), http=FakeHttp(_routes()), reporter=Reporter(quiet=True))
    assert first.art_downloaded > 0
    ids_before = (data / "covers" / "ids.txt").read_text(encoding="utf-8")

    def boom(*args, **kwargs):
        raise AssertionError("offline run must not touch HTTP")

    http = FakeHttp(default=AssertionError("offline run must not touch HTTP"))
    report = run(_options(root, cache, jobs=1, offline=True, sgdb_key="SHOULD_BE_IGNORED"), http=http, reporter=Reporter(quiet=True))
    assert http.calls == []
    assert report.art_downloaded == 0 and report.art_kept > 0
    assert report.metadata_written == 3
    assert (data / "covers" / "ids.txt").read_text(encoding="utf-8") == ids_before


def test_assignments_rematch_and_info_txt(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    # Folder with only a title_id in info.txt and a custom key: GameTDB fills title/publisher.
    folder = make_game_folder(games_dir / "Mystery Folder", "0100eeee00000000", "Old", "Old", info=False)
    (folder / "info.txt").write_text("# keep me\ntitle_id=0100eeee00000000\ncustom=value\n", encoding="utf-8")
    # Folder with no info.txt at all.
    make_game_folder(games_dir / "No Info", "0100eeee00000001", "X", "Y", info=False)
    # A folder whose name matches GameTDB, with a stale mapping for the rematch test.
    make_game_folder(games_dir / "Rematch Folder", "0100eeee00000002", "Fresh Game", "Local", info=True)
    # Existing ids.txt with mappings; --assign on the second.
    (data / "covers").mkdir(exist_ok=True)
    (data / "covers" / "ids.txt").write_text(
        "0100eeee00000000=WRONG\n0100eeee00000002=WRONG\nmanual/thing=KEEP1\n", encoding="utf-8"
    )

    skip_art = {"wrap", "front", "icon", "background"}
    # Without --rematch-ids the existing mappings win over name matching.
    opts = _options(root, cache, skip=set(skip_art), jobs=1,
                    assign={"0100eeee00000001": "MYSTC", "No Info": "OTHER"})
    report = run(opts, http=FakeHttp({}), reporter=Reporter(quiet=True))
    ids = (data / "covers" / "ids.txt").read_text(encoding="utf-8")
    assert "0100eeee00000000=WRONG" in ids
    assert "0100eeee00000001=MYSTC" in ids
    assert "0100eeee00000002=WRONG" in ids
    assert "manual/thing=KEEP1" in ids
    # Title assignment only applies when no id assignment/mapping; "No Info" got MYSTC by id, so OTHER isn't written.
    assert "0100eeee00000001=OTHER" not in ids
    assert report.matched == 3

    # --rematch-ids lets a fresh exact name match replace an existing mapping.
    run(_options(root, cache, skip=set(skip_art), jobs=1, rematch_ids=True), http=FakeHttp({}), reporter=Reporter(quiet=True))
    ids = (data / "covers" / "ids.txt").read_text(encoding="utf-8")
    assert "0100eeee00000002=FRESH" in ids and "0100eeee00000000=WRONG" in ids
    assert "manual/thing=KEEP1" in ids

    # --update-info-txt fills missing fields and preserves comments/unknown keys.
    run(_options(root, cache, skip=set(skip_art), jobs=1, update_info_txt=True,
                 assign={"0100eeee00000000": "MYSTC", "0100eeee00000001": "OTHER"}),
        http=FakeHttp({}), reporter=Reporter(quiet=True))
    text = (folder / "info.txt").read_text(encoding="utf-8")
    assert "# keep me" in text and "custom=value" in text
    assert "title=Mystery Game" in text and "publisher=Mystery Publisher" in text
    assert "title=Old" not in text and "publisher=Old" not in text
    new_info = (games_dir / "No Info" / "info.txt").read_text(encoding="utf-8")
    assert "title_id=0100eeee00000001" in new_info and "title=Other Game" in new_info and "publisher=Other Publisher" in new_info


def test_folder_pictures_parse_views_and_skip_existing(tmp_path: Path):
    text = (
        "# comment\nview\tA\tgames\nfolder\tFaves\nin\t/x.nup\nin\t/y.nro\n"
        "view\tB\tall\nfolder\tSecond\nin\t/z.nup\n"
    )
    assert parse_view_folders(text) == [("Faves", ["/x.nup", "/y.nro"]), ("Second", ["/z.nup"])]
    root, data, games_dir, cache = _make_fixture(tmp_path, views=True)
    # Existing folder picture stays without --force.
    (data / "folders").mkdir(exist_ok=True)
    (data / "folders" / "My Faves.png").write_bytes(b"user picture")
    run(_options(root, cache, jobs=1), http=FakeHttp(_routes()), reporter=Reporter(quiet=True))
    assert (data / "folders" / "My Faves.png").read_bytes() == b"user picture"
    assert _image(data / "folders" / "Other_Unsafe_Name.png").size == (256, 256)
    run(_options(root, cache, jobs=1, force=True), http=FakeHttp(_routes()), reporter=Reporter(quiet=True))
    assert _image(data / "folders" / "My Faves.png").size == (256, 256)


def test_offline_menu_cfg_and_skip_options(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    (data / "menu.cfg").write_text(
        "# my settings\ngames=/nx2-flow/games\nsgdb_key=SECRET\nstyle=Coverflow\ncovers=shown\n",
        encoding="utf-8",
    )
    skip = {"wrap", "front", "icon", "background", "folder-pictures"}
    run(_options(root, cache, skip=set(skip), jobs=1, offline_menu_cfg=True), http=FakeHttp({}), reporter=Reporter(quiet=True))
    cfg = (data / "menu.cfg").read_text(encoding="utf-8")
    assert "# my settings" in cfg and "style=Coverflow" in cfg and "covers=shown" in cfg
    assert "cover_match=off" in cfg and "backgrounds=off" in cfg
    assert "sgdb_key" not in cfg
    assert not list((data / "covers" / "full").glob("*"))  # art skipped
    assert (data / "metadata" / "index.json").is_file()


def test_nsp_facts_preserve_console_data_and_can_be_disabled(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    other_id = "0100bbbb00000000"
    nsp_size = (games_dir / "Other Game [0100bbbb00000000].nsp").stat().st_size
    facts_path = data / "cache" / f"{other_id}.nspfacts"
    facts_path.parent.mkdir(parents=True, exist_ok=True)
    # Facts extracted on the console with keys: nothing missing, so leave the file byte-for-byte alone.
    original = f"bits=64\nsize={nsp_size}\ntitle=Console Title\npublisher=Console Publisher\nversion=1.0.0\n"
    facts_path.write_text(original, encoding="utf-8")
    skip_art = {"wrap", "front", "icon", "background", "folder-pictures"}
    run(_options(root, cache, skip=set(skip_art), jobs=1), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert facts_path.read_text(encoding="utf-8") == original

    # Same size but no title/publisher: fill only what is missing, keep console keys.
    facts_path.write_text(f"bits=64\nsize={nsp_size}\nversion=1.0.0\n", encoding="utf-8")
    run(_options(root, cache, skip=set(skip_art), jobs=1), http=FakeHttp({}), reporter=Reporter(quiet=True))
    merged = facts_path.read_text(encoding="utf-8")
    assert "bits=64" in merged and "version=1.0.0" in merged
    assert "title=Other Game" in merged and "publisher=Other Publisher" in merged

    # Written with a size by an earlier version of this tool, which keeps the console from ever
    # reading the NSP and learning that it is 32-bit: the size goes.
    facts_path.write_text(f"size={nsp_size}\ntitle=Stale\n", encoding="utf-8")
    run(_options(root, cache, skip=set(skip_art), jobs=1), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert facts_path.read_text(encoding="utf-8").splitlines() == ["title=Other Game", "publisher=Other Publisher"]

    # A 32-bit game the console has read stays one.
    facts_path.write_text(f"aspace=0\nbits=32\nsize={nsp_size}\n", encoding="utf-8")
    run(_options(root, cache, skip=set(skip_art), jobs=1), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert "bits=32" in facts_path.read_text(encoding="utf-8") and f"size={nsp_size}" in facts_path.read_text(encoding="utf-8")

    # Disabled: the facts file is left untouched.
    facts_path.unlink()
    report = run(_options(root, cache, skip=set(skip_art), jobs=1, nsp_facts=False), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert not facts_path.exists() and report.nsp_facts_written == 0


def test_empty_games_folder(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    reporter = Reporter(quiet=True)
    report = run(_options(root, cache, jobs=1), http=FakeHttp({}), reporter=reporter)
    assert report.games_found == 0
    assert (data / "metadata" / "index.json").is_file()
    assert json.loads((data / "metadata" / "index.json").read_text())["game_count"] == 0

    def boom(*args, **kwargs):
        raise AssertionError("offline run must not touch HTTP")


def _sgdb_json(payload) -> Response:
    return Response(status=200, body=json.dumps({"success": True, "data": payload}).encode("utf-8"))


def test_interactive_game_tdb_search_saves_choice(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    (games_dir / "Unknown Adventure [0100f00d00000000].nsp").write_bytes(make_nsp(title_id))

    answers = iter(["fresh game", "1"])
    prompts: list[str] = []
    output: list[str] = []

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    skip = {"wrap", "front", "icon", "background", "folder-pictures"}
    report = run(
        _options(root, cache, jobs=1, interactive=True, skip=skip),
        http=FakeHttp({}),
        reporter=Reporter(quiet=True),
        input_fn=input_fn,
        output_fn=output.append,
    )
    assert report.matched == 1 and report.sgdb_matched == 0 and report.unmatched == []
    result = report.results[0]
    assert result.target.code == "FRESH" and result.target.match_method == "manual-search"
    assert "0100f00d00000000=FRESH" in (data / "covers" / "ids.txt").read_text(encoding="utf-8")
    assert any("No GameTDB match" in line and "Unknown Adventure" in line for line in output)
    assert any("[FRESH] Fresh Game" in line for line in output)
    assert "Game name to search GameTDB" in prompts[0]
    assert "Choose 1-10" in prompts[1]

    index = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    summary = index["games"][0]
    assert summary["gametdb_code"] == "FRESH" and summary["gametdb_match"] == "manual-search"
    record = json.loads((data / summary["file"]).read_text(encoding="utf-8"))
    assert record["title"] == "Fresh Game"
    assert record["gametdb"]["synopsis"] == "A freshly matched game."


def _pokopia_routes() -> dict:
    cover = image_bytes(600, 900, (200, 60, 30), fmt="PNG")
    square = image_bytes(512, 512, (60, 200, 60), fmt="PNG")
    hero = image_bytes(1920, 620, (40, 60, 200), fmt="JPEG")
    logo = image_bytes(400, 150, (255, 255, 255), fmt="PNG", alpha=255)
    search_url = f"{SGDB_BASE}/search/autocomplete/{urllib.parse.quote('Pokemon Pokopia', safe='')}"
    return {
        search_url: _sgdb_json([{"id": 777, "name": "Pokemon Pokopia", "verified": True}]),
        f"{SGDB_BASE}/grids/game/777?dimensions=600x900,660x930&types=static&nsfw=false": _sgdb_json([
            {"id": 1, "url": "https://cdn.example/pokopia-cover.png", "width": 600, "height": 900, "score": 9, "mime": "image/png"},
        ]),
        f"{SGDB_BASE}/grids/game/777?dimensions=512x512,1024x1024&types=static&nsfw=false": _sgdb_json([
            {"id": 2, "url": "https://cdn.example/pokopia-square.png", "width": 512, "height": 512, "score": 9, "mime": "image/png"},
        ]),
        f"{SGDB_BASE}/heroes/game/777?types=static&nsfw=false&humor=false&mimes=image/jpeg,image/png": _sgdb_json([
            {"id": 3, "url": "https://cdn.example/pokopia-hero.jpg", "width": 1920, "height": 620, "score": 9, "mime": "image/jpeg"},
        ]),
        f"{SGDB_BASE}/logos/game/777?types=static&nsfw=false": _sgdb_json([
            {"id": 4, "url": "https://cdn.example/pokopia-logo.png", "width": 400, "height": 150, "score": 9, "mime": "image/png"},
        ]),
        "https://cdn.example/pokopia-cover.png": cover,
        "https://cdn.example/pokopia-square.png": square,
        "https://cdn.example/pokopia-hero.jpg": hero,
        "https://cdn.example/pokopia-logo.png": logo,
    }


def test_interactive_steamgriddb_search_for_unlisted_folder_game(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    # A folder game named by its title id, with no info.txt/NACP title: the bad
    # case that used to show only numbers.
    folder = make_game_folder(games_dir / title_id, title_id, "", "", info=False)
    routes = _pokopia_routes()
    answers = iter(["Pokemon Pokopia", "y", "", "1"])
    prompts: list[str] = []
    output: list[str] = []

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        return next(answers)

    http = FakeHttp(routes)
    reporter = Reporter(quiet=True)
    report = run(
        _options(root, cache, jobs=1, interactive=True, sgdb_key="KEY", backgrounds=1),
        http=http,
        reporter=reporter,
        input_fn=input_fn,
        output_fn=output.append,
    )
    assert report.matched == 0 and report.sgdb_matched == 1 and report.unmatched == []
    assert any(f'No usable game title was found for "{title_id}"' in line for line in output)
    assert any(f"Folder: {folder.name}" in line for line in output)
    assert any('No GameTDB entries match "Pokemon Pokopia"' in line for line in output)
    assert any("Pokemon Pokopia (id 777)" in line or "id 777" in line for line in output)
    assert any("Search SteamGridDB" in prompt for prompt in prompts)
    assert any(line.startswith("[1/1] Pokemon Pokopia:") for line in reporter.messages)
    # Full artwork came from the chosen SteamGridDB game.
    assert _image(data / "covers" / "full" / f"{title_id}.jpg").size == (1294, 1000)
    assert _image(data / "covers" / f"{title_id}.jpg").size == (615, 1000)
    assert _image(data / "cache" / f"{title_id}.jpg").size == (256, 256)
    assert _image(data / "backgrounds" / title_id / "sgdb-3.jpg").size == (1920, 620)
    # The folder's info.txt now carries a real title for nx2-flow's menu.
    info = (folder / "info.txt").read_text(encoding="utf-8")
    assert f"title_id={title_id}" in info and "title=Pokemon Pokopia" in info
    assert report.info_updated == 1
    # The choice (id and name) was saved for next time; ids.txt has no GameTDB code.
    saved = json.loads((data / "metadata" / "sgdb-matches.json").read_text(encoding="utf-8"))
    assert saved == {title_id: {"id": 777, "name": "Pokemon Pokopia"}}
    assert not (data / "covers" / "ids.txt").exists()
    index = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    summary = index["games"][0]
    assert summary["title"] == "Pokemon Pokopia"
    assert summary["sgdb_game_id"] == 777 and summary["gametdb_code"] is None
    record = json.loads((data / summary["file"]).read_text(encoding="utf-8"))
    assert record["title"] == "Pokemon Pokopia"
    assert record["sgdb_game_id"] == 777 and record["gametdb"] is None

    # Next run reuses the saved choice without searching (and without prompting).
    routes2 = dict(routes)
    routes2[f"{SGDB_BASE}/search/autocomplete/{urllib.parse.quote('Pokemon Pokopia', safe='')}"] = AssertionError(
        "saved SteamGridDB choice should skip the search"
    )
    http2 = FakeHttp(routes2)
    report2 = run(
        _options(root, cache, jobs=1, interactive=False, sgdb_key="KEY", backgrounds=1),
        http=http2,
        reporter=Reporter(quiet=True),
        input_fn=lambda prompt: (_ for _ in ()).throw(AssertionError("should not prompt")),
        output_fn=lambda line: None,
    )
    assert report2.sgdb_matched == 1 and report2.unmatched == []
    assert not any("/search/" in url for url, _ in http2.calls)
    assert _image(data / "backgrounds" / title_id / "sgdb-3.jpg").size == (1920, 620)
    index2 = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    assert index2["games"][0]["title"] == "Pokemon Pokopia"
    assert (folder / "info.txt").read_text(encoding="utf-8") == info


def test_interactive_skip_and_unavailable_steamgriddb(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    (games_dir / "Mystery Pokopia [0100f00d00000000].nsp").write_bytes(make_nsp(title_id))
    answers = iter(["pokopia", ""])
    output: list[str] = []

    def input_fn(prompt: str) -> str:
        return next(answers)

    skip = {"wrap", "front", "icon", "background", "folder-pictures"}
    report = run(
        _options(root, cache, jobs=1, interactive=True, skip=skip),
        http=FakeHttp({}),
        reporter=Reporter(quiet=True),
        input_fn=input_fn,
        output_fn=output.append,
    )
    assert report.matched == 0 and report.unmatched == ["Mystery Pokopia"]
    assert any('No GameTDB entries match "pokopia"' in line for line in output)
    assert any("SteamGridDB search is unavailable" in line and "no SteamGridDB API key" in line for line in output)
    assert any("Skipped" in line for line in output)
    assert not (data / "covers" / "ids.txt").exists()


def test_numeric_folder_game_interactive_tdb_pick_writes_real_title(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    folder = make_game_folder(games_dir / title_id, title_id, "", "", info=False)
    answers = iter(["fresh game", "1"])
    output: list[str] = []

    def input_fn(prompt: str) -> str:
        return next(answers)

    skip = {"wrap", "front", "icon", "background", "folder-pictures"}
    reporter = Reporter(quiet=True)
    report = run(
        _options(root, cache, jobs=1, interactive=True, skip=skip),
        http=FakeHttp({}),
        reporter=reporter,
        input_fn=input_fn,
        output_fn=output.append,
    )
    assert report.matched == 1 and report.unmatched == []
    assert any(f'No usable game title was found for "{title_id}"' in line for line in output)
    assert any(f"Folder: {folder.name}" in line for line in output)
    assert any(line.startswith("[1/1] Fresh Game:") for line in reporter.messages)
    assert report.info_updated == 1
    info = (folder / "info.txt").read_text(encoding="utf-8")
    assert f"title_id={title_id}" in info
    assert "title=Fresh Game" in info and "publisher=TDB Publisher" in info
    index = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    assert index["games"][0]["title"] == "Fresh Game"
    assert index["games"][0]["gametdb_match"] == "manual-search"

    # The repaired info.txt makes the next non-interactive run match by itself.
    report2 = run(
        _options(root, cache, jobs=1, interactive=False, skip=skip),
        http=FakeHttp({}),
        reporter=Reporter(quiet=True),
    )
    assert report2.matched == 1 and report2.unmatched == []
    assert report2.results[0].target.match_method in ("gametdb-name", "ids.txt")
    assert (folder / "info.txt").read_text(encoding="utf-8") == info


NO_ART = {"wrap", "front", "icon", "background", "folder-pictures"}


def test_close_matches_are_used_reported_and_not_made_permanent(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    (games_dir / f"Mystery Game Deluxe Edition [{title_id}].nsp").write_bytes(make_nsp(title_id))
    reporter = Reporter(quiet=True)
    report = run(_options(root, cache, skip=set(NO_ART)), http=FakeHttp({}), reporter=reporter)
    assert report.results[0].target.code == "MYSTC" and report.results[0].target.match_method == "gametdb-close"
    assert report.close == ['"Mystery Game Deluxe Edition" = [MYSTC] Mystery Game']
    assert any("Matched under another name" in line for line in reporter.messages)
    assert not (data / "covers" / "ids.txt").exists()

    # A title given with --assign wins, is kept, and replaces the title written from the wrong match.
    facts = data / "cache" / f"{title_id}.nspfacts"
    assert "title=Mystery Game" in facts.read_text(encoding="utf-8")
    report = run(_options(root, cache, skip=set(NO_ART), assign={"Mystery Game Deluxe Edition": "OTHER"}),
                 http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert report.results[0].target.match_method == "assigned" and report.close == []
    assert f"{title_id}=OTHER" in (data / "covers" / "ids.txt").read_text(encoding="utf-8")
    assert "title=Other Game" in facts.read_text(encoding="utf-8")


def test_a_saved_steamgriddb_pick_beats_a_close_match(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    (games_dir / f"Mystery Game Deluxe Edition [{title_id}].nsp").write_bytes(make_nsp(title_id))
    (data / "metadata").mkdir()
    (data / "metadata" / "sgdb-matches.json").write_text(json.dumps({title_id: {"id": 777, "name": "Mine"}}), encoding="utf-8")
    report = run(_options(root, cache, skip=set(NO_ART)), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert report.results[0].target.code == "" and report.sgdb_matched == 1


def test_unmatched_games_come_with_suggestions(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    title_id = "0100f00d00000000"
    (games_dir / f"Fresh Game Returns [{title_id}].nsp").write_bytes(make_nsp(title_id))
    report = run(_options(root, cache, skip=set(NO_ART)), http=FakeHttp({}), reporter=Reporter(quiet=True))
    assert report.unmatched == ["Fresh Game Returns"]
    assert [game.code for game in report.suggestions["Fresh Game Returns"]] == ["FRESH"]

    # In a terminal they are listed at once: a number is all that has to be typed.
    prompts: list[str] = []

    def input_fn(prompt: str) -> str:
        prompts.append(prompt)
        return "1"

    report = run(_options(root, cache, skip=set(NO_ART), interactive=True), http=FakeHttp({}), reporter=Reporter(quiet=True),
                 input_fn=input_fn, output_fn=lambda line: None)
    assert report.results[0].target.code == "FRESH" and len(prompts) == 1


def test_a_game_with_no_id_is_filed_as_the_menu_names_it(tmp_path: Path):
    root, data, games_dir = _card(tmp_path)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, TDB_ENTRIES)
    (games_dir / "Fresh_Game.NSW-GROUP.xci").write_bytes(b"no header")
    report = run(_options(root, cache, skip=set(NO_ART)), http=FakeHttp({}), reporter=Reporter(quiet=True))
    target = report.results[0].target
    assert (target.title, target.code, target.art_id) == ("Fresh Game", "FRESH", "Fresh_Game.NSW-GROUP")


def test_offline_run_without_art_makes_no_network_calls(tmp_path: Path):
    root, data, games_dir, cache = _make_fixture(tmp_path)
    http = FakeHttp({})
    report = run(_options(root, cache, offline=True), http=http, reporter=Reporter(quiet=True))
    assert report.matched == 2 and http.calls == [] and report.errors == []
