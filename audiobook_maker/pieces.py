"""Split chapters into short pieces that a voice model can read in one go."""
import re

MAX_CHARS = 350
PARAGRAPH_PAUSE = 0.6
SENTENCE_PAUSE = 0.2

ABBREVIATIONS = re.compile(
    r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|St|Sr|Jr|Rev|Hon|Capt|Col|Gen|Lt|Sgt|vs|etc|No|Vol|pp|e\.g|i\.e)|\b[A-Z])\.$")
SENTENCE_END = re.compile(r"[.!?…][\"'”’)\]]*\s+")


def sentences(text: str) -> list[str]:
    found, start = [], 0
    for match in SENTENCE_END.finditer(text):
        if ABBREVIATIONS.search(text[start:match.end()].rstrip()):
            continue
        found.append(text[start:match.end()].strip())
        start = match.end()
    if text[start:].strip():
        found.append(text[start:].strip())
    return found


def _shorten(sentence: str) -> list[str]:
    """Break an overlong sentence at a comma-like mark, or between words."""
    parts = []
    while len(sentence) > MAX_CHARS:
        window = sentence[:MAX_CHARS]
        cut = max(window.rfind(mark) + 1 for mark in ("; ", ": ", ", ", "— ", "—"))
        if cut < MAX_CHARS // 3:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = MAX_CHARS
        parts.append(sentence[:cut].strip())
        sentence = sentence[cut:].strip()
    return [*parts, sentence] if sentence else parts


def split(paragraphs: list[str]) -> list[tuple[str, float]]:
    """Return (text, seconds of silence after it) for each piece."""
    pieces = []
    for paragraph in paragraphs:
        if not re.search(r"\w", paragraph):  # a line of asterisks between scenes
            if pieces:
                pieces[-1] = (pieces[-1][0], PARAGRAPH_PAUSE * 2)
            continue
        current, group = "", []
        for part in (p for s in sentences(paragraph) for p in _shorten(s)):
            if current and len(current) + len(part) + 1 > MAX_CHARS:
                group.append(current)
                current = part
            else:
                current = f"{current} {part}".strip()
        group.append(current)
        group = [g for g in group if re.search(r"\w", g)]
        pieces += [(g, SENTENCE_PAUSE) for g in group[:-1]] + [(group[-1], PARAGRAPH_PAUSE)]
    return pieces
