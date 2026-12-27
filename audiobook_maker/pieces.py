"""Split chapters into short pieces that a voice model can read in one go."""
import re

from .voices import kind

MAX_CHARS = 350
MAX_CHARS_QWEN = 230  # it reads shorter pieces more reliably
PARAGRAPH_PAUSE = 0.6
SENTENCE_PAUSE = 0.2
VOICE_PAUSE = 0.1  # between a quotation and the words around it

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


def _shorten(sentence: str, limit: int) -> list[str]:
    """Break an overlong sentence at a comma-like mark, or between words."""
    parts = []
    while len(sentence) > limit:
        window = sentence[:limit]
        cut = max(window.rfind(mark) + 1 for mark in ("; ", ": ", ", ", "— ", "—"))
        if cut < limit // 3:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = limit
        parts.append(sentence[:cut].strip())
        sentence = sentence[cut:].strip()
    return [*parts, sentence] if sentence else parts


def split(paragraphs: list[str], limit=MAX_CHARS) -> list[tuple[str, float]]:
    """Return (text, seconds of silence after it) for each piece."""
    pieces = []
    for paragraph in paragraphs:
        if not re.search(r"[^\W_]", paragraph):  # a line of asterisks between scenes
            if pieces:
                pieces[-1] = (pieces[-1][0], PARAGRAPH_PAUSE * 2)
            continue
        current, group = "", []
        for part in (p for s in sentences(paragraph) for p in _shorten(s, limit)):
            if current and len(current) + len(part) + 1 > limit:
                group.append(current)
                current = part
            else:
                current = f"{current} {part}".strip()
        group.append(current)
        group = [g for g in group if re.search(r"[^\W_]", g)]
        pieces += [(g, SENTENCE_PAUSE) for g in group[:-1]] + [(group[-1], PARAGRAPH_PAUSE)]
    return pieces


def plan(text: str, narrator: str, speech=(), voices=()) -> list[tuple[str, str, float]]:
    """Return (text, voice, seconds of silence after it) for each piece.

    speech holds the start and end of each quotation, and voices the voice that reads it.
    """
    found, start, spoken = [], 0, list(zip(speech, voices))
    for paragraph in text.split("\n"):
        end, at, parts = start + len(paragraph), start, []
        while spoken and spoken[0][0][0] < end:
            (first, last), voice = spoken.pop(0)
            parts += [(text[at:first], narrator), (text[first:last], voice)]
            at = last
        parts.append((text[at:end], narrator))
        start = end + 1

        joined = []
        for words, voice in parts:
            if joined and (joined[-1][1] == voice or not re.search(r"[^\W_]", words)):
                joined[-1] = (joined[-1][0] + words, joined[-1][1])
            elif words.strip():
                joined.append((words, voice))
        if len(joined) > 1 and not re.search(r"[^\W_]", joined[0][0]):
            joined[:2] = [(joined[0][0] + joined[1][0], joined[1][1])]

        pieces = [(words, voice, pause) for part, voice in joined
                  for words, pause in split([part.strip()], MAX_CHARS_QWEN if kind(voice) == "qwen" else MAX_CHARS)]
        if pieces:
            # Only the last piece ends the paragraph; the others end where the voice changes.
            pieces = [(words, voice, VOICE_PAUSE if pause == PARAGRAPH_PAUSE else pause)
                      for words, voice, pause in pieces[:-1]] + [pieces[-1]]
            found += pieces
        elif paragraph.strip() and found:  # a line of asterisks between scenes
            found[-1] = (*found[-1][:2], PARAGRAPH_PAUSE * 2)
    return found
