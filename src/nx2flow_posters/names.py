"""Game names: cleaning file/release names and comparing titles.

Two kinds of normalization are used for matching:

* ``match_key``: the title as written, ignoring case, accents and punctuation;
* ``loose_words``: words with the differences people and stores disagree on
  removed ("Octopath Traveler II" / "2", "&" / "and", "- Nintendo Switch 2
  Edition", "Legend of Zelda, The").
"""

from __future__ import annotations

import html
import re
import unicodedata

_TRADEMARKS_RE = re.compile(r"[™®©℠]")
_APOSTROPHES_RE = re.compile(r"['’‘ʼ`´]")
_BRACKETS_RE = re.compile(r"\[[^\[\]]*\]|\([^()]*\)|\{[^{}]*\}")
_TITLE_ID_RE = re.compile(r"(?<![0-9A-Za-z])0[0-9a-fA-F]{15}(?![0-9A-Za-z])")

# From one of these on, a file name is about the release and not the game.
_RELEASE_MARK_RE = re.compile(
    r"(?:[.\-+]\s*(?:NS[PZ]|XC[IZ])|[\s.\-+]+(?:"
    r"NSW2?|eShop"
    r"|v(?:er(?:sion)?)?[\s.]?\d+(?:\.\d+)*[a-z]?"
    r"|\d+\.\d+\.\d+(?:\.\d+)*"
    r"))(?=$|[\s.\-+]).*$",
    re.IGNORECASE,
)
_TRAILING_TAG_RE = re.compile(
    r"[\s.\-+]+(?:(?:\d+[\s.]*)?DLCs?|UPD(?:ATE)?|BASE(?:[\s.]?GAME)?|REPACK|PROPER|MULTi\d*|USA|EUR|JPN|KOR|CHN)$",
    re.IGNORECASE,
)
_ARTICLE_LAST_RE = re.compile(r"^(?P<name>[^,]+), (?P<article>The|An|A|Les|Le|La|Los|Las|El|Die|Der|Das)\b(?P<rest>.*)$")
_PLATFORM_RE = re.compile(
    r"[\s\-–—:]+(?:for\s+)?(?:the\s+)?Nintendo\s+Switch(?:\s*2)?(?:\s+Edition(?:\s*\+.*)?)?\s*$", re.IGNORECASE
)

# I, V and X are left alone: "Mega Man X" is not "Mega Man 10".
_ROMAN = {
    "ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7", "viii": "8", "ix": "9",
    "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15", "xvi": "16",
}
_EDITION_WORDS = {
    "edition", "deluxe", "complete", "definitive", "digital", "ultimate", "gold", "standard", "special",
    "premium", "enhanced", "remastered", "collectors", "limited", "launch", "anniversary", "goty", "bundle",
}
# A trailing run of the words above only counts when it has one of these.
_EDITION_ANCHORS = {"edition", "deluxe", "goty", "remastered", "definitive", "complete"}


def strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def match_key(name: str) -> str:
    """Unicode-aware matching key: accents folded, punctuation and spaces dropped."""
    text = _TRADEMARKS_RE.sub("", html.unescape(name)).strip()
    return "".join(ch for ch in strip_accents(text).casefold() if ch.isalnum())


def words(name: str) -> list[str]:
    """Lower-case accent-free words; "Link's" is one word."""
    text = _APOSTROPHES_RE.sub("", _TRADEMARKS_RE.sub("", html.unescape(name)))
    text = strip_accents(text).casefold()
    return "".join(ch if ch.isalnum() else " " for ch in text).split()


def article_first(name: str) -> str:
    """"Legend of Zelda, The - Breath of the Wild" as it is usually written."""
    match = _ARTICLE_LAST_RE.match(name)
    if not match:
        return name
    return f"{match['article']} {match['name']}{match['rest']}"


def clean_title(name: str) -> str:
    """The game's title out of a file, folder or release name.

    ``name`` has no file ending any more. Text that would leave nothing is kept.
    """
    original = " ".join(name.split())
    text = name.replace("_", " ")
    previous = None
    while previous != text:  # (brackets in brackets)
        previous = text
        text = _BRACKETS_RE.sub(" ", text)
    text = _TITLE_ID_RE.sub(" ", text).strip()
    text = _RELEASE_MARK_RE.sub("", text)
    if " " not in text:
        text = re.sub(r"\.(?=\S)", " ", text)  # Scene.Style.Names
    previous = None
    while previous != text:
        previous = text
        text = _TRAILING_TAG_RE.sub("", text)
    text = article_first(" ".join(text.split()).strip(" -+.,"))
    return text if match_key(text) else original


def loose_words(name: str) -> tuple[str, ...]:
    """Words of a title without the spellings that differ from list to list."""
    text = _PLATFORM_RE.sub("", _TRADEMARKS_RE.sub("", html.unescape(name)))
    found = [_ROMAN.get(word, word) for word in words(article_first(text)) if word not in ("and", "the")]
    return tuple(found) or tuple(words(name))


def without_edition(title_words: tuple[str, ...]) -> tuple[str, ...]:
    """``title_words`` without "Deluxe Edition", "Game of the Year Edition"..., if any."""
    end = len(title_words)
    while end > 1:
        if title_words[end - 1] in _EDITION_WORDS:
            end -= 1
        elif end > 3 and title_words[end - 3 : end] == ("game", "of", "year"):
            end -= 3
        else:
            break
    dropped = title_words[end:]
    return title_words[:end] if _EDITION_ANCHORS & set(dropped) else title_words


def without_extras(name: str) -> str:
    """"Monster Hunter Rise" of "Monster Hunter Rise + Sunbreak"; '' when there are none.

    "Mario + Rabbids Kingdom Battle" is a name: too little is before its plus.
    """
    base = name.split(" + ", 1)[0]
    return base if base != name and len(loose_words(base)) >= 3 else ""


def numbers(title_words: tuple[str, ...]) -> list[str]:
    """What tells one game of a series from the next: numbers and single letters."""
    return sorted(
        word for word in title_words
        if any(ch.isdigit() for ch in word) or (len(word) == 1 and word.isascii() and word != "a")
    )
