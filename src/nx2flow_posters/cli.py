"""Command line interface for nx2flow-posters."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Sequence

from . import APP_NAME, __version__
from .nx2flow import LayoutError, default_cache_dir, resolve_layout

REGIONS = ("auto", "US", "EN", "JA", "KO", "FR", "DE", "ES", "IT", "NL", "PT", "RU", "AU", "ZH")
LANGUAGES = ("FR", "EN")
SKIP_CHOICES = ("wrap", "front", "icon", "background", "metadata", "folder-pictures")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nx2flow-posters",
        description=(
            "Scan an nx2-flow games folder, and the card's GameCube and Wii games, download covers, icons, backgrounds and metadata from "
            "GameTDB, the Nintendo eShop and Steam (no key needed), and lay everything out on the "
            "SD card so nx2-flow's views look complete without the console going online."
        ),
        epilog=(
            "Examples:\n"
            "  nx2flow-posters /media/SD/nx2-flow/games\n"
            "  nx2flow-posters --card E:\\\n"
            "  nx2flow-posters /games --out /media/SD/nx2-flow --assign \"My Game=AAAAA\"\n"
            "  nx2flow-posters --card /media/SD --offline --force\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "path",
        nargs="?",
        help="games folder, nx2-flow folder, or SD card root (contains nx2-flow/). "
             "For a plain folder, assets go to <folder>/nx2-flow unless --out/--card is given.",
    )
    parser.add_argument("--card", metavar="ROOT", help="SD card root (the folder that contains nx2-flow/)")
    parser.add_argument("--games", metavar="DIR", help="games folder to scan (overrides menu.cfg's games= and <nx2-flow>/games)")
    parser.add_argument("--out", metavar="DIR", help="nx2-flow data folder to write into (covers/, cache/, backgrounds/, metadata/)")

    art = parser.add_argument_group("artwork")
    art.add_argument("--sgdb-key", metavar="KEY", help="optional SteamGridDB API key, to try its art too (else STEAMGRIDDB_API_KEY/SGDB_KEY, else menu.cfg's sgdb_key)")
    art.add_argument("--backgrounds", type=int, default=1, metavar="N", help="backgrounds per game (default: 1; 0 disables)")
    art.add_argument("--no-backgrounds", action="store_true", help="do not download backgrounds")
    art.add_argument("--quality", choices=("high", "medium", "low"), default="high", help="GameTDB picture size (default: high)")
    art.add_argument("--language", type=str.upper, choices=LANGUAGES, default="FR",
                     help="language of covers, titles and descriptions; English where there is none (default: FR)")
    art.add_argument("--region", choices=REGIONS, default="",
                     help="GameTDB region whose covers are tried first, or auto: by the game's code (default: the language's)")
    art.add_argument("--skip", action="append", default=[], metavar="KINDS",
                     help="comma-separated things to skip: wrap,front,icon,background,metadata,folder-pictures")
    art.add_argument("--import-covers", metavar="DIR",
                     help="use cover pictures you saved in this folder (case wraps or fronts), matched to your games by file name; "
                          "they replace the covers those games have")
    art.add_argument("--force", action="store_true", help="overwrite artwork that already exists and refresh its metadata")
    art.add_argument("--folder-pictures", action=argparse.BooleanOptionalAction, default=True,
                     help="give folders in views.txt a square picture from their games' art (default: on)")

    meta = parser.add_argument_group("matching and metadata")
    meta.add_argument("--assign", action="append", default=[], metavar="GAME=CODE",
                      help="tie a title id or game title to a GameTDB code (repeatable); ids are saved to covers/ids.txt")
    meta.add_argument("--rematch-ids", action="store_true",
                      help="let a fresh exact name match replace an existing covers/ids.txt mapping (manual --assign still wins)")
    meta.add_argument("--refresh-gametdb", action="store_true", help="download the GameTDB and eShop lists again even if the cache is fresh")
    meta.add_argument("--offline", action="store_true", help="make no network requests; use the cached lists only")
    meta.add_argument("--cache-dir", metavar="DIR", help="where to keep the cached game lists (default: per-user cache folder)")
    meta.add_argument("--update-info-txt", action="store_true",
                      help="fill missing title/publisher (and title_id) in unpacked game folders' info.txt from GameTDB")
    meta.add_argument("--nsp-facts", action=argparse.BooleanOptionalAction, default=True,
                      help="write cache/<id>.nspfacts with GameTDB title/publisher so the menu shows them without console keys (default: on)")
    meta.add_argument("--offline-menu-cfg", action="store_true",
                      help="edit menu.cfg so the console never tries online cover lookups (cover_match=off, backgrounds=off, removes sgdb_key)")

    run = parser.add_argument_group("running")
    run.add_argument("--interactive", action=argparse.BooleanOptionalAction, default=True,
                     help="when no list can name a game, ask for a name to search GameTDB/SteamGridDB (default: on in a terminal)")
    run.add_argument("--ask-covers", action=argparse.BooleanOptionalAction, default=True,
                     help="list the games without a real cover, with where to download it by hand, and ask for the folder "
                          "you saved them in (default: on in a terminal)")
    run.add_argument("--jobs", type=int, default=4, metavar="N", help="parallel games to process (default: 4)")
    run.add_argument("--quiet", "-q", action="store_true", help="suppress progress output (errors and the summary are still shown)")
    run.add_argument("--verbose", "-v", action="store_true", help="show extra detail (paths, matches, SGDB notes)")
    run.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return parser


def _parse_skip(values: Sequence[str], parser: argparse.ArgumentParser) -> set[str]:
    skip: set[str] = set()
    for value in values:
        for part in value.split(","):
            name = part.strip().lower().replace("_", "-")
            if not name:
                continue
            if name.startswith("--"):
                name = name[2:]
            if name == "covers":
                skip.update(("wrap", "front"))
                continue
            if name == "wraps":
                name = "wrap"
            elif name == "backgrounds":
                name = "background"
            elif name == "cover":
                name = "front"
            if name not in SKIP_CHOICES:
                parser.error(f"unknown --skip value '{part.strip()}'; choose from {', '.join(SKIP_CHOICES)}")
            skip.add(name)
    return skip


def _parse_assign(values: Sequence[str], parser: argparse.ArgumentParser) -> dict[str, str]:
    out: dict[str, str] = {}
    for value in values:
        if "=" not in value:
            parser.error(f"--assign needs GAME=CODE, got '{value}'")
        game, code = value.split("=", 1)
        game, code = game.strip(), code.strip().upper()
        if not game or not code or not code.isalnum() or len(code) > 16:
            parser.error(f"--assign needs GAME=CODE with an alphanumeric GameTDB code, got '{value}'")
        out[game] = code
    return out


def _resolve_sgdb_key(args: argparse.Namespace, data_dir: Path) -> str:
    if args.sgdb_key is not None:
        return args.sgdb_key.strip()
    for env_name in ("STEAMGRIDDB_API_KEY", "SGDB_KEY"):
        value = os.environ.get(env_name, "").strip()
        if value:
            return value
    # Reuse the key nx2-flow itself may already have on the card.
    try:
        from .nx2flow import read_settings

        return read_settings(data_dir / "menu.cfg").get("sgdb_key", "").strip()
    except OSError:
        return ""


def _configure_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def main(argv: Sequence[str] | None = None) -> int:
    _configure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    skip = _parse_skip(args.skip, parser)
    assignments = _parse_assign(args.assign, parser)
    if args.backgrounds < 0:
        parser.error("--backgrounds must be 0 or more")
    if args.no_backgrounds:
        args.backgrounds = 0
        skip.add("background")
    if args.jobs < 1:
        parser.error("--jobs must be 1 or more")

    try:
        if args.out is not None and args.path is not None and args.games is None:
            layout = resolve_layout(None, out=args.out, games=args.path)
        else:
            layout = resolve_layout(args.path, card=args.card, games=args.games, out=args.out)
    except LayoutError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    import_covers = Path(args.import_covers).expanduser() if args.import_covers else None
    if import_covers is not None and not import_covers.is_dir():
        print(f"error: --import-covers folder does not exist: {import_covers}", file=sys.stderr)
        return 2

    cache_dir = Path(args.cache_dir).expanduser() if args.cache_dir else default_cache_dir()
    key = "" if args.offline else _resolve_sgdb_key(args, layout.data_dir)

    try:
        from .pipeline import Options, Reporter, run
    except ImportError as exc:
        print(
            "error: Pillow is required for image work. Install it with:\n"
            "  python -m pip install Pillow\n"
            f"(import error: {exc})",
            file=sys.stderr,
        )
        return 2

    reporter = Reporter(quiet=args.quiet, verbose=args.verbose)
    interactive = bool(args.interactive and sys.stdin.isatty() and sys.stdout.isatty())
    options = Options(
        layout=layout,
        cache_dir=cache_dir,
        sgdb_key=key,
        backgrounds=args.backgrounds,
        quality=args.quality,
        region=args.region,
        language=args.language,
        skip=skip,
        force=args.force,
        refresh_gametdb=args.refresh_gametdb,
        offline=args.offline,
        assign=assignments,
        rematch_ids=args.rematch_ids,
        update_info_txt=args.update_info_txt,
        nsp_facts=args.nsp_facts,
        folder_pictures=args.folder_pictures,
        offline_menu_cfg=args.offline_menu_cfg,
        interactive=interactive,
        jobs=args.jobs,
        quiet=args.quiet,
        verbose=args.verbose,
        import_covers=import_covers,
        ask_covers=args.ask_covers,
    )

    try:
        report = run(options, reporter=reporter)
    except Exception as exc:
        # Expected tool errors (GameTDB, scan, filesystem) carry readable messages.
        from .gametdb import GameTDBError
        from .scanner import ScanError

        if isinstance(exc, (GameTDBError, ScanError, LayoutError)):
            reporter.error(str(exc))
            return 1
        if isinstance(exc, OSError):
            reporter.error(f"file system error: {exc}")
            return 1
        raise

    if report.games_found == 0:
        reporter.error(f"no games found in {layout.games_dir}")
        return 1

    unmatched = [title for title in report.unmatched if title]
    sgdb_part = f", {report.sgdb_matched} via SteamGridDB" if report.sgdb_matched else ""
    eshop_part = f", {report.eshop_matched} via the Nintendo eShop list" if report.eshop_matched else ""
    lines = [
        "",
        f"Done: {report.games_found} game entr{'y' if report.games_found == 1 else 'ies'} "
        f"({report.targets} title group{'s' if report.targets != 1 else ''}), "
        f"{report.matched} matched on GameTDB{sgdb_part}{eshop_part}, {len(unmatched)} unmatched.",
        f"Artwork: {report.art_downloaded} downloaded, " + (f"{report.art_imported} imported, " if report.art_imported else "")
        + f"{report.art_kept} already present, {report.art_failed} failed.",
    ]
    if "metadata" not in skip:
        lines.append(f"Metadata: {report.metadata_written} game record(s) in {layout.data_dir / 'metadata' / 'index.json'}.")
    if args.update_info_txt:
        lines.append(f"info.txt files updated: {report.info_updated}.")
    if report.nsp_facts_written:
        lines.append(f"NSP metadata (cache/<id>.nspfacts) written: {report.nsp_facts_written}.")
    if report.folder_pictures_written:
        lines.append(f"View folder pictures written: {report.folder_pictures_written}.")
    if unmatched:
        shown = ", ".join(unmatched[:8]) + (f" and {len(unmatched) - 8} more" if len(unmatched) > 8 else "")
        lines.append(f"Unmatched: {shown}")
        for title, games in report.suggestions.items():
            lines.append(f'  "{title}" may be: ' + ", ".join(f"{game.title} [{game.code}]" for game in games))
        if not interactive:
            lines.append("  Run in a terminal (without --no-interactive) to search for unmatched games by name, or use --assign.")
        lines.append("  Fix a match with --assign \"Game Title=GAMETDB_CODE\" or add <title id>=<code> to covers/ids.txt.")
    if report.close:
        lines.append(f"Matched under a different name, please check: {len(report.close)}")
        lines.extend(f"  {line}" for line in report.close)
        lines.append("  Correct a wrong one with --assign \"Game Title=GAMETDB_CODE\" --force.")
    if report.import_problems:
        lines.append(f"Pictures not imported: {len(report.import_problems)}")
        lines.extend(f"  {problem}" for problem in report.import_problems)
        lines.append("  Name a picture after its game or its title id (0100....jpg) to have it matched.")
    if args.offline_menu_cfg:
        lines.append("menu.cfg set to offline-only cover lookups.")
    lines.append(f"Card data: {layout.data_dir}")
    for line in lines:
        reporter.always(line)

    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
