from __future__ import annotations

import json
from pathlib import Path

import pytest

from nx2flow_posters.cli import _parse_assign, _parse_skip, _resolve_sgdb_key, build_parser, main
from tests.builders import make_game_folder, write_tdb_cache

ENTRIES = [{
    "code": "FRESH",
    "name": "Fresh Game",
    "title": "Fresh Game",
    "publisher": "TDB Publisher",
}]


def test_skip_and_assign_parsing():
    parser = build_parser()
    assert _parse_skip(["covers,metadata", "backgrounds", "folder_pictures"], parser) == {
        "wrap", "front", "metadata", "background", "folder-pictures"
    }
    assert _parse_skip([], parser) == set()
    with pytest.raises(SystemExit):
        _parse_skip(["not-a-thing"], parser)
    assert _parse_assign(["Fresh Game=fresh", "0100AAAA00000000=Ab12"], parser) == {
        "Fresh Game": "FRESH", "0100AAAA00000000": "AB12"
    }
    with pytest.raises(SystemExit):
        _parse_assign(["missing-equals"], parser)
    with pytest.raises(SystemExit):
        _parse_assign(["Game=bad code"], parser)


def test_sgdb_key_sources(monkeypatch, tmp_path: Path):
    (tmp_path / "menu.cfg").write_text("style=Showroom\nsgdb_key=FROM_CARD\n", encoding="utf-8")
    monkeypatch.delenv("STEAMGRIDDB_API_KEY", raising=False)
    monkeypatch.delenv("SGDB_KEY", raising=False)
    args = build_parser().parse_args([])
    assert args.sgdb_key is None
    assert _resolve_sgdb_key(args, tmp_path) == "FROM_CARD"
    monkeypatch.setenv("SGDB_KEY", "FROM_ENV")
    assert _resolve_sgdb_key(args, tmp_path) == "FROM_ENV"
    monkeypatch.setenv("STEAMGRIDDB_API_KEY", "FROM_ENV_MAIN")
    assert _resolve_sgdb_key(args, tmp_path) == "FROM_ENV_MAIN"
    args = build_parser().parse_args(["--sgdb-key", "FROM_FLAG"])
    assert _resolve_sgdb_key(args, tmp_path) == "FROM_FLAG"
    args = build_parser().parse_args(["--sgdb-key", ""])
    assert _resolve_sgdb_key(args, tmp_path) == ""


def test_cli_offline_end_to_end_and_errors(tmp_path: Path, capsys):
    sd = tmp_path / "sd"
    data = sd / "nx2-flow"
    games = data / "games"
    games.mkdir(parents=True)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, ENTRIES)
    make_game_folder(games / "Fresh Game", "0100aaaa00000000", "Fresh Game", "Local Pub")

    rc = main([str(games), "--offline", "--cache-dir", str(cache), "--jobs", "1"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Done: 1 game entry" in out and "1 matched on GameTDB" in out
    assert "GameTDB artwork is downloaded" in out or "Done:" in out
    assert (data / "metadata" / "index.json").is_file()
    assert "0100aaaa00000000=FRESH" in (data / "covers" / "ids.txt").read_text()

    # No games found -> exit 1.
    empty = tmp_path / "empty"
    empty.mkdir()
    rc = main([str(empty), "--offline", "--cache-dir", str(cache)])
    err = capsys.readouterr().err
    assert rc == 1 and "no games found" in err

    # Missing path -> exit 2 with a readable error.
    rc = main([str(tmp_path / "missing")])
    assert rc == 2

    # No cached GameTDB list in offline mode -> exit 1, readable error.
    rc = main([str(games), "--offline", "--cache-dir", str(tmp_path / "no-cache")])
    err = capsys.readouterr().err
    assert rc == 1 and "GameTDB" in err

    # --out with a positional games folder.
    out_dir = tmp_path / "other-card" / "nx2-flow"
    rc = main([str(games), "--out", str(out_dir), "--offline", "--cache-dir", str(cache), "--jobs", "1"])
    assert rc == 0
    assert (out_dir / "metadata" / "index.json").is_file()
    assert not (out_dir.parent / "nx2-flow" / "nx2-flow").exists()


def test_cli_card_mode_and_offline_menu_cfg(tmp_path: Path, capsys):
    sd = tmp_path / "sd"
    data = sd / "nx2-flow"
    games = data / "games"
    games.mkdir(parents=True)
    cache = tmp_path / "cache"
    write_tdb_cache(cache, ENTRIES)
    make_game_folder(games / "Fresh Game", "0100aaaa00000000", "Fresh Game", "Local Pub")
    (data / "menu.cfg").write_text("sgdb_key=SHOULD_NOT_BE_USED\ngames=/nx2-flow/games\n", encoding="utf-8")
    rc = main(["--card", str(sd), "--offline", "--cache-dir", str(cache), "--offline-menu-cfg",
               "--skip", "wrap,front,icon,background", "--jobs", "1"])
    assert rc == 0
    cfg = (data / "menu.cfg").read_text(encoding="utf-8")
    assert "cover_match=off" in cfg and "backgrounds=off" in cfg and "sgdb_key" not in cfg
    assert "games=/nx2-flow/games" in cfg
    summary = json.loads((data / "metadata" / "index.json").read_text(encoding="utf-8"))
    assert summary["game_count"] == 1


def test_interactive_flag_defaults():
    parser = build_parser()
    assert parser.parse_args([]).interactive is True
    assert parser.parse_args(["--no-interactive"]).interactive is False
