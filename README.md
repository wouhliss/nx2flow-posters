# nx2flow-posters

An offline artwork and metadata preparation tool for [nx2-flow](https://github.com/Olmectron/nx2-flow) game libraries. It scans a folder of games, works out which game each one is (by title ID, then by name), downloads posters, icons, backgrounds and metadata, and lays them out exactly where nx2-flow reads them — so the console's views look complete without the console itself ever going online.

It runs on **Windows, Linux and macOS** with Python 3.10+ and [Pillow](https://python-pillow.org/). [certifi](https://pypi.org/project/certifi/) is used too when it is installed.

- **No API key needed**, and **Switch 2 titles are covered**: see [Sources](#sources).
- **In French first**: covers, titles and descriptions, in English where there is no French one. See [Language](#language).
- **GameCube and Wii games** too: see [GameCube and Wii](#gamecube-and-wii).
- **Posters / covers**: whole case wraps (`covers/full/`) and flat fronts (`covers/`). GameTDB's scans first; otherwise made from Steam's portrait cover or the eShop's square one.
- **Icons / tiles** in `cache/<title id>.jpg`, square 256×256 as nx2-flow requires. Uses a game folder's own icon or a NUP's embedded icon first; otherwise the eShop icon, a SteamGridDB square/icon, or a clean square crop of the cover.
- **Backgrounds** from the eShop (store banner, screenshots) or Steam: `backgrounds/<title id>/`, resized for the menu.
- **Metadata** from GameTDB: titles, publisher, developer, release date, genres, players, ratings, descriptions and localized titles stored as JSON in `metadata/`; plus `cache/<id>.nspfacts` so nx2-flow shows clean title/publisher for NSP files without console keys, and `info.txt` title repair for unpacked game folders that have no usable title (optional full metadata fill with `--update-info-txt`).
- **Offline name index** `covers/gametdb-names.txt` in the menu's own format.
- **Interactive search for unmatched games**: when no GameTDB entry is found automatically, the tool asks you for a game name, lists matching GameTDB entries to choose from, and offers a SteamGridDB search when GameTDB has no entry at all. Your picks are saved so you are not asked again.
- **Your own covers**: `--import-covers DIR` takes case wraps and fronts you saved with your browser, matches them to your games by file name, resizes and files them.
- **View folder pictures** for folders defined in `views.txt` (`folders/<folder name>.png`).
- Optional `--offline-menu-cfg` to switch `menu.cfg` to offline-only cover behaviour.

> **Not affiliated with Nintendo, Olmectron, GameTDB or SteamGridDB.** This tool downloads no games, keys or console files. Artwork and metadata belong to their respective owners; use it only with games and artwork you are entitled to use.

## Sources

Each picture is taken from the first source that has it. A source that is down or lacks the game is passed over.

| Source | Key | Used for |
|---|---|---|
| The game's own files | no | name, icon |
| [GameTDB](https://www.gametdb.com/) | no | real case wraps and fronts, metadata, for Switch, GameCube and Wii (it has no Switch 2 list) |
| [SteamGridDB](https://www.steamgriddb.com/) | **optional** | covers, icons, logos, backgrounds, only when you give a key |
| [Steam](https://store.steampowered.com/) | no | portrait covers and wide pictures for games also sold on PC (exact name only) |
| Nintendo eShop, through [titledb](https://github.com/blawar/titledb) | no | **names by title ID**, icons, banners, screenshots, for Switch **and Switch 2** |
| Nintendo of Europe's game search | no | the same, for a title ID that list lacks or when it can't be had |
| [nlib.cc](https://api.nlib.cc/) | no | mirror of the eShop icon and banner (Switch only) |

The eShop has no portrait covers, so a Switch 2 exclusive gets a poster made of its whole square cover over a blurred copy of itself.

The eShop list is about 28 MB to download. It is cut down to about 8 MB (the French one, with its descriptions, about 17 MB), kept in the cache folder and refreshed after 7 days. The French list is read first; the US one is only downloaded when a game isn't in it or needs its English name, then the UK and Japanese ones for title IDs still missing.

Pictures already on the card are kept. Use `--force` to replace them.

## What nx2-flow reads

From nx2-flow's `menu/source/covers.h`, `covers.cpp`, `style.cpp`, `library.cpp` and `library.h`:

| File on the SD card | What it is |
|---|---|
| `/nx2-flow/covers/full/<ID>.jpg` (or `.png`/`.jpeg`) | Whole case wrap: back, spine and front. Preferred by case-turning views. |
| `/nx2-flow/covers/<ID>.jpg` (or `.png`/`.jpeg`) | Front cover only. Used for flat covers and as fallback. |
| `/nx2-flow/covers/ids.txt` | Lines `<title id>=<GameTDB code>`. Ties a 16-hex title ID to the code GameTDB files its art under. |
| `/nx2-flow/covers/gametdb-names.txt` | GameTDB names index (`<code>\t<namekey>`), the menu's fallback when a game has no code. |
| `/nx2-flow/cache/<title id>.jpg` | Square game icon/tile (the menu only accepts square JPEGs). |
| `/nx2-flow/cache/<title id>.nspfacts` | Lines `key=value`. The menu shows its `title` and `publisher`. `size` and `bits` are the console's: once `size` matches the NSP, the menu no longer reads the NSP itself, and `bits=32` marks a 32-bit game. This tool never writes them. |
| `/nx2-flow/backgrounds/<title id>/<picture>` | A game's own background pictures for a style's `selected` layer. The menu picks one at random; keep them reasonably small. |
| `/nx2-flow/folders/<folder name>.png` (or `.jpg`) | Square picture for a folder in `views.txt` (`/ \ : * ? " < > |` in the folder name become `_`). |
| `/nx2-flow/<title id>/info.txt` (in a game folder) | `title_id`, `title`, `publisher`, `version`, etc. for unpacked game folders. |

`<ID>` may be the 16-hex title ID or the GameTDB code. This tool files art under the **title ID** (or under a safe title for games with no title ID), and writes the code mapping to `ids.txt`; the menu finds it either way.

Extended metadata from GameTDB (synopsis, genres, ratings, …) is not shown by nx2-flow's own views. It is written to `metadata/` for companion tools, cataloguing or future use. The metadata that nx2-flow *does* display (title and publisher in the shelf) is supplied through `cache/<id>.nspfacts` and, optionally, folder `info.txt`.

## Installation

### Windows

1. Install [Python 3.10 or newer](https://www.python.org/downloads/windows/) (tick **Add python.exe to PATH**).
2. Open PowerShell or Command Prompt in this folder and run:

   ```powershell
   py -3 -m pip install -r requirements.txt
   ```

   (or install the tool itself with `py -3 -m pip install .`, which adds the `nx2flow-posters` command).

3. Run it with the included launcher (no installation step needed):

   ```bat
   nx2posters.cmd "E:\nx2-flow\games"
   ```

   or `py -3 nx2posters.py "E:\nx2-flow\games"`, or `nx2flow-posters ...` if you installed the package.

### Linux / macOS

```bash
python3 -m pip install -r requirements.txt      # Pillow and certifi
./nx2posters /media/SD/nx2-flow/games
```

If your system Python is "externally managed" (common on recent Debian/Ubuntu/Fedora), either install Pillow through your package manager (for example `sudo apt install python3-pil`) or use a virtual environment:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
./nx2posters /media/SD/nx2-flow/games
```

To install the command system-wide for your user:

```bash
python3 -m pip install --user .
nx2flow-posters /media/SD/nx2-flow/games
```

## Quick start

Point the tool at any of these:

- the **SD card root** that contains `nx2-flow/` (`E:\` or `/media/SD`);
- the **nx2-flow data folder** itself (`E:\nx2-flow`);
- the **games folder** (`E:\nx2-flow\games`, or any other folder);
- or use explicit `--card`, `--out` and `--games` options.

```bash
# A card's games folder (most common)
./nx2posters /media/SD/nx2-flow/games

# The whole SD card root
./nx2posters /media/SD
./nx2posters --card E:\

# A plain folder of games staged into <folder>/nx2-flow, or written elsewhere
./nx2posters ~/roms
./nx2posters ~/roms --out /media/SD/nx2-flow

# Optional: use SteamGridDB's art too (free API key from steamgriddb.com > Preferences > API)
export STEAMGRIDDB_API_KEY="your-key"      # PowerShell: $env:STEAMGRIDDB_API_KEY="your-key"
./nx2posters /media/SD/nx2-flow/games --backgrounds 2

# Later, with no network at all: refresh metadata/ids from the cached GameTDB list
./nx2posters /media/SD/nx2-flow/games --offline

# Use covers you saved in your browser
./nx2posters /media/SD/nx2-flow/games --import-covers ~/Downloads/covers

# Make the card itself stop attempting online cover lookups
./nx2posters /media/SD/nx2-flow/games --offline-menu-cfg
```

The tool prints progress per game and a summary at the end. When no list can tell which game it is and you are running in a terminal, it asks you for a name to search (see below). In scripts or non-interactive runs, unmatched games are listed with a hint and the rest of the library is still processed.

## What it scans

The scanner follows nx2-flow's own discovery rules (`menu/source/library.cpp`, `nup.cpp`):

- **NUP** containers, whole or split into parts: `.nup.001`, `.nup.part1`, `.nup.aa`, `.nu0`, `Game.001.nup`, `Game.part1.nup`, or a folder of bare `00`, `01`, … files. It reads the NUP superblock, table of contents and package fact blocks (title, publisher, version, icon, NACP/NPDM) without reading the game's data.
- **NSP** files, whole or split (`.nsp.001`, `.nsp.part1`). The title ID comes from the ticket name in the PFS0 header, or from `[0100…]` in the filename. The title is the one the console read with its keys (`cache/<id>.nspfacts`), when it has; otherwise the filename without its release tags (`Super.Mario.Odyssey.NSW-GROUP` is "Super Mario Odyssey").
- **Game card dumps (`.xci`)**, whole or split. A title ID is read from `[0100…]` in the filename or from the menu's cached `cache/<hash>.xcigames` file. Multi-game dumps cached by the menu are split into their games.
- **Unpacked game folders** (`exefs/main` or `exefs.nsp` plus `romfs.bin`, `romfs/`, `rom32.map` or `romfs.map`). Metadata is read from `info.txt`, `direct.txt`, `exefs/main.npdm` and `control.nacp` / `control/control.nacp` (including Horizon OS 21+ compressed NACP). If none of those gives a real title, the tool also checks `cache/<title id>.nspfacts` and `cache/library.txt`. The title found for a folder that had none is written into its `info.txt`, so nx2-flow shows it too (not into the folders of updates and DLC). Folder icons (`icon.jpg`, `icon.png`, `icon_*.dat`) are picked up.
- A game whose files hold no title is named by its **title ID**, from the eShop list. If the ID isn't there, it is called what the nearest folder around it with a real name is called, if no other game is in there. Otherwise it is shown by its title ID. Numbers, versions, title IDs, `base`, `updates` and `dlc` (`Game/updates/65536`) are never taken for a title.
- A game alone in its folder is also looked up by the folder's name, and any game by the name you gave it in the menu (`names.txt`) and by its title in every language of its control data.
- Nested folders up to three levels below the games folder (as nx2-flow does). Hidden folders and asset folders (`covers`, `cache`, `styles`, `backgrounds`, `folders`, `metadata`, …) are skipped.
- NSP updates (ID ending `800`) and DLC that belong to a base game in the same folder are folded into it so they don't produce stray entries.

GameCube and Wii games are found through the menu's plugins: see [GameCube and Wii](#gamecube-and-wii). Homebrew `.nro` programs and other plugins' games (3DS, DS...) are not scanned.

## Language

French comes first everywhere; `--language EN` puts English first instead.

- **Covers**: GameTDB's French ones, at any size, before others. It has few French Switch covers: the European box in English comes next, then the American one. An American GameCube or Wii disc gets the European game's French cover.
- **Titles, descriptions, banners and screenshots**: the French eShop list, GameTDB's French texts, then the English ones. Steam's pictures are asked for in French too.
- **Matching** still knows the English names, so files can be called either way.
- `--region` chooses the covers alone: `--region auto` goes by each game's own code, as the menu does.
- Covers already on the card are kept. To replace them with French ones, run once with `--force`; covers you imported yourself stay.

The tool's own messages are in English. The menu names a game by the title in its files when there is one, whatever this tool finds.

## GameCube and Wii

nx2-flow lists GameCube and Wii games through its Dolphin plugin (`docs/plugins/dolphin.ini` in nx2-flow, to be put in `/nx2-flow/plugins/`). The same command does their covers too, nothing more to type:

```bat
nx2posters.cmd "E:\nx2-flow\games"
```

- **Where**: the folders the plugin on the card names (every plugin with `read = disc`), and those in dolphin-nx's own settings. When the plugin isn't on the card yet: `/games/wii`, `/games/gamecube` and `/wbfs`. Disc images in the games folder are found as well. You can also give such a folder itself (`E:\games\wii`).
- **Which game**: by the code in the disc's header (`RMCP01`), in ISO, GCM, WBFS, CISO, RVZ, WIA, GCZ, TGC and WAD files, whatever they are called. For a file that doesn't tell, a code in its name or its folder's (`[RMCP01]`), then its name, with its region (`(Europe)`) if it is there. `.dol` and `.elf` programs are left out.
- **Covers** are filed under that code, where the menu looks: `covers/full/<code>.jpg` and `covers/<code>.jpg`. When the menu can't read the code itself (GCZ, TGC, WAD), a line `plugin/dolphin/<file>=<code>` is added to `covers/ids.txt`. A line that is there already decides which cover a game gets.
- **Fallbacks**, in order: GameTDB's large wrap, its smaller one, the same game's in another region, SteamGridDB (with a key), GameTDB's small front made into a case, then [the covers you download by hand](#covers-you-download-by-hand). Steam and the eShop aren't asked: under the same name they have remakes and ports.
- **Region**: French covers first, then by the disc's region: see [Language](#language).
- **Icons** aren't made: the menu shows the disc's own banner. **Backgrounds** need a SteamGridDB key.

## GameTDB matching and metadata

GameTDB's public Switch list (`switchtdb.zip`) needs **no key**. It is downloaded once, cached in a per-user cache folder (`~/.cache/nx2flow-posters` on Linux, `~/Library/Caches/nx2flow-posters` on macOS, `%LOCALAPPDATA%\nx2flow-posters\cache` on Windows) and refreshed automatically after 7 days, or with `--refresh-gametdb`.

Each game title is matched against every GameTDB name (all locale titles and the database name), using a normalized key that ignores case, punctuation, accents and trademarks (`™`, `®`), treats `&` and `and` alike, and supports non-Latin titles such as Japanese. When several GameTDB codes share a name, region-free/US entries are preferred.

Matching goes from strict to less strict, and every name of a game is tried strictly first:

1. **The same name**, as above, also without release tags in a filename.
2. **The same name spelled another way**: `Octopath Traveler 2` / `II`, `Legend of Zelda, The - …`, `… - Nintendo Switch 2 Edition`.
3. **A close name**: another edition (`Mario Kart 8` / `Mario Kart 8 Deluxe`), a series' name cut short (`Zelda Breath of the Wild`), or one misspelled word. It is accepted only when exactly one game fits and the numbers agree, so `Splatoon 2` never becomes `Splatoon 3`. These are listed as "Matched under another name" for you to check, and aren't written to `ids.txt`; correct a wrong one with `--assign "Title=CODE" --force`.

For a game that still has no match, the most similar GameTDB entries are listed with their codes: in the prompt below, or in the summary of a non-interactive run.

### Interactive search for unmatched games

A game found in the eShop list is never asked about. When no list has a game and stdin/stdout are a terminal, the tool lists the most similar GameTDB entries to pick from. When there are none, or you type another name, it asks for a **game name to search**:

```text
No GameTDB match for "Pokemon Pokopia" (0100f00d00000000).
  Folder: 0100f00d00000000
  Game name to search GameTDB [Enter = skip, 's' = SteamGridDB, code:XXXXX = set code]: Pokemon Pokopia
  No GameTDB entries match "Pokemon Pokopia".
  Search SteamGridDB for "Pokemon Pokopia" instead? [Y/n]:
```

- Typing a name searches the local GameTDB list (partial names, word order, accents and small typos are handled), shows up to 10 numbered candidates with code, region, publisher and year, and lets you pick one. The choice is saved to `covers/ids.txt`, so later runs match automatically.
- If GameTDB has no matching entry, the tool offers to search **SteamGridDB** instead (needs an API key and a connection; not available with `--offline`). Pick a numbered result and it is saved in `metadata/sgdb-matches.json`; artwork is downloaded from that SteamGridDB game and later runs reuse the pick without asking or searching again.
- You can also enter `code:XXXXX` to set a GameTDB code by hand, `s` to go straight to SteamGridDB, or press Enter to skip the game.
- `--no-interactive` disables the prompts. When input is piped or run from a script, prompts are skipped automatically.

A newly released game can be missing from GameTDB altogether, as **Pokémon Pokopia** is. The eShop list usually has it, and then nothing is asked. The SteamGridDB search is for games neither list has.

If a title doesn't match and you prefer the command line:

```bash
# Assign by game title or directly by 16-hex title ID (repeatable)
./nx2posters /media/SD/nx2-flow/games --assign "My Game=ABCDE"
./nx2posters /media/SD/nx2-flow/games --assign "0100123456780000=ABCDE"

# Or edit covers/ids.txt on the card; existing mappings are always respected
echo "0100123456780000=ABCDE" >> /media/SD/nx2-flow/covers/ids.txt
```

Existing lines in `covers/ids.txt` are never overwritten unless you pass `--rematch-ids` (fresh name matches then replace stale mappings) or name the game with `--assign`, by title or title ID, which always wins. A wrong region or edition can be corrected the same way.

## Covers you download by hand

[The Cover Project](https://www.thecoverproject.net/) has scans of many real case covers, Switch 2 included, but only lets people in, not tools. So this tool never contacts it. When a run in a terminal ends with games that have no real case cover, it lists them and asks:

```text
2 games have no real case cover, only a made-up one or none:
   1. Mario Tennis Fever
      https://www.thecoverproject.net/view.php?searchstring=Mario+Tennis+Fever
   2. Pokémon Pokopia
      https://www.thecoverproject.net/view.php?searchstring=Pok%C3%A9mon+Pokopia
  Download the covers you want in your browser, then give the folder they are in.
  Folder or file [Enter = finish, 'o' = open the pages in your browser, 'd' = your Downloads folder]:
```

- `o` opens the pages for you. Leave the tool waiting while you download.
- Give a folder, and every picture named like one of these games is imported. The names the site gives its files are fine. A name that only comes close is asked about first.
- Give a single picture whose name says nothing, and you choose its game by number.
- The list then shows what is left, until you press Enter.
- Covers imported this way are kept by later runs, `--force` included. `--no-ask-covers` turns the question off.

## Importing a folder of covers

For sites this tool can't download from, or games GameTDB doesn't have, save the pictures into a folder and run:

```bash
./nx2posters /media/SD/nx2-flow/games --import-covers ~/Downloads/covers
```

- **Names**: a picture is matched by its file name: the game's title (`Mario Tennis Fever.jpg`, `nsw_mario_tennis_fever_us.jpg`), its title ID (`0400d4201c6ea000.jpg`) or its GameTDB code. Titles are compared as described above, and each match is listed as it is made.
- **Shapes**: a landscape picture is a whole case wrap (back, spine, front) and is resized to 1294×1000; the front is cut from it. A portrait one is a front cover, 615×1000; if the game has no case wrap from anywhere, one is made around it. Other shapes, such as squares, are left out.
- JPEG, PNG and WebP are read, in the folder and the folders in it. Of several pictures for the same game, the largest is used. Your files are not changed.
- An imported picture replaces the one the game has, without `--force`, and later runs keep it. An imported front leaves a real case wrap as it is; a made-up one is made again around it. A later `--force` run keeps imported covers. To be rid of one, delete it from `covers/`.
- Pictures that weren't used are listed at the end with the reason.

## GameTDB metadata

Metadata written from GameTDB includes: code, title, GameTDB name, type, region, languages, publisher, developer, release date (plus regional dates where present), genres, input/Wi-Fi player counts, play modes, age ratings and descriptors, synopsis, and every localized title/synopsis that has content.

## Output layout

Inside the resolved `nx2-flow` data folder:

```text
covers/
  full/<title id>.jpg             whole case wraps (1294×1000, as made by the companion)
  <title id>.jpg                  flat fronts (615×1000)
  ids.txt                         <title id>=<GameTDB code> (existing lines kept)
  gametdb-names.txt               GameTDB name index in the menu's format
cache/
  <title id>.jpg                  256×256 square icons
  <title id>.nspfacts             title/publisher the menu shows for NSPs
backgrounds/
  <title id>/eshop-*.jpg          eShop banner and screenshots, at most 1920 px wide
  <title id>/steam-<id>.jpg, sgdb-<id>.jpg   from Steam or SteamGridDB
folders/
  <view folder name>.png          256×256 pictures for views.txt folders
metadata/
  index.json                      summary of every scanned title
  <title id>.json                 full record per game (local facts + GameTDB metadata + art status)
  sgdb-matches.json               SteamGridDB game picks from interactive search (art key -> {"id", "name"})
menu.cfg                          only edited with --offline-menu-cfg
```

Image shapes follow nx2-flow's companion app: wraps are 1294×1000 (front 615 + spine 64 + back 615), fronts 615×1000 (GameCube and Wii: as GameTDB has them, 1024×680 wraps, or 1506×1000 when made here), icons 256×256 square JPEG, backgrounds at most 1920 px wide, folder pictures 256×256 PNG.

### `metadata/index.json` (schema 1)

```json
{
  "schema": 1,
  "generated_by": "nx2flow-posters 1.3.1",
  "generated_at": "2026-12-28T20:00:00Z",
  "gametdb_version": "20261228224314",
  "game_count": 2,
  "games": [
    {
      "key": "01007ef00011e000",
      "title_id": "01007ef00011e000",
      "title": "The Legend of Zelda: Breath of the Wild",
      "publisher": "Nintendo",
      "developer": "Nintendo",
      "release_date": "2017-03-03",
      "genres": ["action", "adventure", "role-playing"],
      "gametdb_code": "AAAAA",
      "gametdb_match": "gametdb-name",
      "sgdb_game_id": null,
      "art": {"wrap": true, "front": true, "icon": true, "backgrounds": 1},
      "file": "metadata/01007ef00011e000.json"
    }
  ]
}
```

Each per-game file contains the local scan facts (`sources`, `local_title`, `version`, `publisher`), the full `gametdb` object (including `synopsis` and `locales`), `sgdb_game_id` when a SteamGridDB game was chosen, per-art status (`downloaded` / `imported` / `existing` / `missing` / `failed` / `skipped` with relative file paths) and any errors for that game. Records are written even for unmatched games, with `gametdb: null`. `gametdb_match` is `gametdb-name`, `gametdb-close` (a close name, see above), `ids.txt`, `assigned`, `manual-search` (interactive GameTDB pick) or `manual` (typed code).

## How existing files are treated

- By default the tool **only fills gaps**: an existing wrap, front cover, icon or background folder is kept and reported as `(kept)`. Existing `covers/ids.txt` mappings and what the console wrote in `cache/<id>.nspfacts` are preserved; only missing fields are filled in. A `size` that an earlier version of this tool wrote there is removed, so that the console reads the NSP and learns whether it is 32-bit.
- `--force` downloads and overwrites artwork, cleans up stale `sgdb-*` backgrounds and alternate-extension covers for the same game (so the menu doesn't keep showing an old file filed under the GameTDB code), and rewrites the metadata records. Console-extracted `nspfacts`/`xcigames` data is still preserved.
- Writes are atomic (temporary `.part` file, then replace), so an interrupted run doesn't leave half-written images.
- `--skip wrap,front,icon,background,metadata,folder-pictures` disables individual kinds (aliases: `covers`, `cover`, `wraps`, `backgrounds`).
- `--backgrounds N` (default 1) sets how many backgrounds to save per game; `--no-backgrounds` disables that entirely.
- `--quality high|medium|low` chooses which GameTDB picture sizes are tried first (`coverfullHQ` → `coverfullM` → `coverfull`; `coverHQ` → `coverM` → `cover`). High is the default and matches nx2-flow's Switch 2 default.
- `--language FR|EN` (default FR): see [Language](#language).
- `--region auto|US|EN|JA|KO|FR|DE|ES|IT|NL|PT|RU|AU|ZH` tries a GameTDB region first (default: the language's). `auto` follows the code, as the menu does.
- `--interactive` / `--no-interactive` controls the name-search prompts for unmatched games. Interactive prompts are on by default when running in a terminal and skipped automatically when input is piped.
- `--jobs N` processes N games in parallel (default 4).

## SteamGridDB (optional)

SteamGridDB is one more source, for those who want its fan-made art. With a key, its covers and backgrounds are tried before those of Steam and the eShop.

1. Create a free account at [steamgriddb.com](https://www.steamgriddb.com/), then go to **Preferences → API** and copy your key.
2. Provide it in one of these ways (first match wins):
   - `--sgdb-key KEY` on the command line (use `--sgdb-key ""` to ignore a key stored on the card);
   - the `STEAMGRIDDB_API_KEY` or `SGDB_KEY` environment variable;
   - an existing `sgdb_key=` line in the card's `menu.cfg`.
3. The key is only sent as an `Authorization: Bearer …` header to `www.steamgriddb.com`; it is never written to the card by this tool and never sent to image CDNs.

Without a key, every kind of picture still comes from the other [sources](#sources).

If SteamGridDB refuses the key, the tool warns once and continues with the other sources.

## Keeping the console offline

nx2-flow does **not** contact the internet on its own during normal use; it only downloads when asked in **Settings → Covers** (and only when a game lacks art). With all artwork already in place, the console needs no internet access.

For extra assurance, `--offline-menu-cfg` edits `menu.cfg` (keeping comments, order and unknown keys) to set:

```ini
cover_match=off
backgrounds=off
```

and removes `sgdb_key`. This does not hide any graphics; it only disables the menu's online lookups/downloads. If you later want to download from the console again, change those values back in Settings or in `menu.cfg`.

Use `--offline` on the PC afterwards to run with no network requests at all, relying on the cached GameTDB list.

### `--update-info-txt` (optional)

For unpacked game folders only, this fills missing `title` and `publisher` (and `title_id` if absent) in the folder's `info.txt` from GameTDB. Existing non-empty values, comments and unknown keys are kept. This changes files inside your game folders, so it is off by default, with one exception: when a folder has no usable title at all (its name/title is only a title ID or number) and a match is chosen through interactive search, the chosen title is written to its `info.txt` automatically. For NSP files, `cache/<id>.nspfacts` is written automatically unless you pass `--no-nsp-facts`.

## Windows notes

- `CERTIFICATE_VERIFY_FAILED` for a site that opens in your browser: Python doesn't see every root certificate Windows trusts. Install the up-to-date list with `py -3 -m pip install --upgrade certifi`.
- Use quotes around paths with spaces: `nx2posters.cmd "D:\Games\My Switch Games"`.
- `nx2posters.cmd` uses `py -3` when available and falls back to `python`.
- ANSI colour is not required; output is plain text, and stdout/stderr are switched to UTF-8 where supported.
- The SD card can be exFAT or FAT32; files written are small (wraps are typically 1–3 MB).
- Long folder and file names are handled through `pathlib`; no platform-specific commands are called by the tool.

## Limitations

- GameTDB's **Switch** list and its **Wii** one (with the GameCube's) are used; it has none for Switch 2, whose titles come from the eShop list. 3DS, DS and other plugin sites are not downloaded.
- XCI files contain no plaintext title ID; provide `[0100…]` in the filename or let nx2-flow's `cache/<hash>.xcigames` cache identify them. Without either, only a name-based SteamGridDB background could be filed (under the file's name).
- Heavily shortened or edited titles (`BOTW`, `Skyrim` for `The Elder Scrolls V: Skyrim`) are suggested at most, not matched automatically, unless the title ID tells the game; use the interactive search, `--assign` or `ids.txt`.
- A game absent from GameTDB (for example Pokémon Pokopia in the current list) cannot get GameTDB metadata or a GameTDB code; it gets the eShop's name, publisher, date, genres and pictures instead. You can import a cover, or add a `code:XXXXX` if one becomes available.
- A generic square crop of the front cover is used as an icon only when no real icon is available (no folder/NUP icon, no SteamGridDB square/icon). It is valid for the menu, not always as pretty as the real icon.
- `--update-info-txt` and the metadata JSON do not make nx2-flow display synopses/genres: those are stored for other tools; nx2-flow's own views show title, publisher, version, art and backgrounds.
- Homebrew, and plugin games other than GameCube and Wii, are out of scope.

## Development and tests

The test suite uses synthetic NUP/NSP/XCI/folder fixtures and mocked HTTP responses; it never downloads real artwork.

```bash
python3 -m pip install -e . pytest
pytest
```

or, without installing:

```bash
PYTHONPATH=src python3 -m pytest
```

(plus Pillow and pytest available on `PYTHONPATH`).

Source layout:

```text
src/nx2flow_posters/
  cli.py        argument parsing and summary
  nx2flow.py    card layout detection, key=value settings, safe names, atomic writes
  scanner.py    NUP/NSP/XCI/folder scanning and header/NACP/NPDM parsing
  discs.py      GameCube and Wii games: the menu's plugins and disc headers
  names.py      cleaning file/release names, comparing titles
  gametdb.py    GameTDB download/cache, XML parsing, matching, names file, regions
  eshop.py      eShop title list: names and pictures by title id, no key
  steam.py      Steam covers and wide pictures, no key
  byhand.py     asking for covers the user downloads by hand
  importer.py   matching the user's own cover pictures to games
  sgdb.py       SteamGridDB client (optional key)
  images.py     Pillow conversions (wrap composition, icons, fronts, backgrounds, folder PNGs)
  pipeline.py   orchestration: matching, downloads, ids.txt, nspfacts, metadata, folder pictures
  certificates.py  the HTTPS roots Python may lack on Windows
  http.py       urllib-based GET client with retries and size limits
```

## License

MIT (see `LICENSE`). This project is an independent helper and is not affiliated with or endorsed by Nintendo, Olmectron, GameTDB or SteamGridDB.
