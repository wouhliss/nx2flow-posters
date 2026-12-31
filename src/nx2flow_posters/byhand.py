"""Asks for covers the user downloads by hand from The Cover Project.

That site has a check that only lets people in, so this tool never contacts it:
it says which games have no real cover, prints an address for each, and takes
the folder (or file) the user saved the pictures to.
"""

from __future__ import annotations

import re
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Callable

SITE = "https://www.thecoverproject.net/"
_PAGES_AT_ONCE = 8


def search_address(title: str) -> str:
    """The site's search for a game. It looks for the words as given, so signs it may not have are left out."""
    plain = " ".join(re.sub("[\u2122\u00ae\u00a9\u2120]", "", title).split())
    return f"{SITE}view.php?{urllib.parse.urlencode({'searchstring': plain})}"


def typed_path(text: str) -> Path:
    """A path as typed, pasted or dropped on a terminal: quoted, with "\\ " for spaces, or as file://."""
    text = text.strip()
    if text.startswith("& "):  # PowerShell, for a dropped file
        text = text[2:].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    elif text.startswith("file://"):
        text = urllib.parse.unquote(text[7:])
        text = re.sub(r"^/(?=[A-Za-z]:)", "", text)  # file:///C:/...
    elif "\\ " in text and not Path(text).expanduser().exists():
        text = re.sub(r"\\(.)", r"\1", text)
    return Path(text).expanduser()


def ask_for_covers(
    missing: Callable[[], list[str]],
    take: Callable[[Path], None],
    ask: Callable[[str], str | None],
    say: Callable[[str], None],
    *,
    open_page: Callable[[str], object] = webbrowser.open,
    searched_as: Callable[[str], str] = lambda title: title,
) -> None:
    """List the games of ``missing`` and hand every path given to ``take``, until none is left or the user stops.

    ``searched_as``: what the site calls a game, in English.
    """
    shown: list[str] = []
    opened = 0
    while True:
        titles = missing()
        if not titles:
            say("  Every game has a real cover now.")
            return
        if titles != shown:
            shown, opened = titles, 0
            say("")
            say(f"{len(titles)} game{' has' if len(titles) == 1 else 's have'} no real case cover, only a made-up one or none:")
            for number, title in enumerate(titles, 1):
                say(f"  {number:>2}. {title}")
                say(f"      {search_address(searched_as(title))}")
            say("  Download the covers you want in your browser, then give the folder they are in.")
        answer = ask("  Folder or file [Enter = finish, 'o' = open the pages in your browser, 'd' = your Downloads folder]: ")
        if answer is None or not answer.strip():
            return
        word = answer.strip().lower()
        if word == "o":
            pages = shown[opened:opened + _PAGES_AT_ONCE] or shown[:_PAGES_AT_ONCE]
            opened = opened + len(pages) if opened < len(shown) else len(pages)
            try:
                for title in pages:
                    open_page(search_address(searched_as(title)))
            except (OSError, webbrowser.Error) as exc:
                say(f"  The browser could not be opened ({exc}). Use the addresses above.")
                continue
            if opened < len(shown):
                say(f"  Opened {opened} of {len(shown)}. 'o' opens the next ones.")
            continue
        path = Path.home() / "Downloads" if word == "d" else typed_path(answer)
        if not path.exists():
            say(f"  There is nothing at {path}.")
            continue
        take(path)
