"""Search words of a title. The app has the same rules in Folding.swift; both are tested
against folding-cases.json, so change them together."""

import unicodedata

LETTERS = str.maketrans({
    "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ß": "ss", "ı": "i",
    "ς": "σ",  # only at the end of a word, so capitals would differ
    "½": " 1/2",
})


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower().translate(LETTERS))
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def pieces(text: str) -> list[list[str]]:
    """The words of each space-separated piece: "Spider-Man 2" gives [[spider, man], [2]]."""
    split = ("".join(c if c.isalnum() else " " for c in piece).split() for piece in fold(text).split())
    return [words for words in split if words]


def words(title: str) -> list[str]:
    """Words to index. A piece with punctuation inside is also indexed joined up."""
    found = []
    for piece in pieces(title):
        found += piece
        if len(piece) > 1:
            found.append("".join(piece))
    return found


def key(title: str) -> str:
    """The whole title as words, for exact matches."""
    return " ".join(word for piece in pieces(title) for word in piece)
