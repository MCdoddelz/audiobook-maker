"""Find the quoted speech in a text, and keep track of who says it."""
import re
from collections import Counter
from difflib import SequenceMatcher

OPENING = re.compile(r"[\s(\[—–-]")  # what may stand before an opening quotation mark
SPOKEN = re.compile(r"[,.!?…;:—–-][\"'”’)\]]*$")
NARRATOR = 0  # the speaker number of words in quotation marks that nobody says aloud


def quotes(text: str) -> list[tuple[int, int]]:
    """Where speech starts and ends, with its quotation marks, in reading order.

    A quotation that runs on into the next paragraph is one entry per paragraph.
    """
    found, start = [], 0
    ends = _double if len(re.findall('[“”"]', text)) * 3 >= len(re.findall(r"(?<!\w)[‘'](?=\w)", text)) else _single
    for paragraph in text.split("\n"):
        found += [(start + a, start + b) for a, b in ends(paragraph) if _is_speech(paragraph, a, b)]
        start += len(paragraph) + 1
    return found


def _double(paragraph):
    spans, opened = [], None
    for match in re.finditer('[“”"]', paragraph):
        at, mark = match.start(), match[0]
        if opened is None:
            if mark != "”":
                opened = at
        elif mark != "“":
            spans.append((opened, at + 1))
            opened = None
    # Without a closing mark, the speech goes on in the next paragraph.
    return spans if opened is None else [*spans, (opened, len(paragraph.rstrip()))]


def _single(paragraph):
    spans, opened = [], None
    for match in re.finditer("[‘’']", paragraph):
        at, mark = match.start(), match[0]
        before, after = paragraph[at - 1:at], paragraph[at + 1:at + 2]
        if opened is None:
            starts = mark == "‘" or mark == "'" and (not before or OPENING.match(before))
            if starts and after.strip():
                opened = at
        elif mark != "‘" and not after.isalnum() and (SPOKEN.search(before) or not re.match(r"\w", before)):
            spans.append((opened, at + 1))  # other marks are apostrophes, as in "dogs' tails" and "don't"
            opened = None
    return spans if opened is None else [*spans, (opened, len(paragraph.rstrip()))]


def _is_speech(paragraph, start, end) -> bool:
    """Tell speech from words that are only named or doubted, as in: the word "tea"."""
    inside = paragraph[start + 1:end].strip()
    if not re.search(r"\w", inside):
        return False
    alone = not re.search(r"\w", paragraph[:start]) or not re.search(r"\w", paragraph[end:])
    introduced = re.search(r"[,:—–-]\s*$", paragraph[:start])
    return bool(SPOKEN.search(inside) or alone or introduced)


def follow_edit(before: str, after: str, speakers: list) -> list:
    """Give each quotation of the edited text the speaker it had before the edit."""
    old, new = ([text[a:b] for a, b in quotes(text)] for text in (before, after))
    moved = [None] * len(new)
    for change, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if change == "equal" or change == "replace" and b - a == d - c:
            moved[c:d] = speakers[a:b]
    return moved


def lines_by_speaker(chapters) -> Counter:
    return Counter(who for chapter in chapters for who in chapter["speakers"] if who)
