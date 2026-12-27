"""Replaces names and made-up words with how they should sound."""
import re
from functools import lru_cache


@lru_cache(maxsize=2000)
def _pattern(word):
    """A word with a capital, such as Polish, leaves the word without one alone. Other words match any spelling."""
    inner = r"\s+".join(map(re.escape, word.split()))
    either = rf"{inner}|{r'\s+'.join(map(re.escape, word.upper().split()))}"
    return re.compile(rf"(?<!\w)(?:{either})(?!\w)", 0 if word != word.lower() else re.I)


def pronounce(text: str, entries) -> str:
    """entries is a list of (word, how it sounds). A replaced word is not replaced again."""
    if not entries:
        return text
    found = sorted((match.start(), -match.end(), sound) for word, sound in entries
                   for match in _pattern(word).finditer(text))
    parts, at = [], 0
    for start, end, sound in found:
        if start >= at:
            parts += [text[at:start], sound]
            at = -end
    return "".join([*parts, text[at:]])


HEADING = re.compile(r"(\W*(?:chapter|part|book|volume|act|section|letter)\s+)([IVXLC]+)(?=[.:]|\s*[—–-]|\W*$)", re.I)
NUMERALS = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def plain_number(text: str) -> str:
    """Write "Chapter XII" as "Chapter 12", because voices stumble over Roman numerals."""
    match = HEADING.match(text)
    if not match or not match[2].isupper():
        return text
    digits = [NUMERALS[letter] for letter in match[2]]
    number = sum(-a if a < b else a for a, b in zip(digits, [*digits[1:], 0]))
    return f"{match[1]}{number}{text[match.end():]}"


def contains(text: str, word: str) -> bool:
    return bool(_pattern(word).search(text))
