"""The characters of a book, and the voice that reads each of them.

A person is a main character with a voice of their own, or is read by the standard female or male voice.
"""
import math
import re
from collections import Counter

from .speech import lines_by_speaker
from .voices import QWEN_VOICES, kind

# Kokoro voices from best to worst, as graded by the makers of Kokoro:
# https://huggingface.co/hexgrad/Kokoro-82M/blob/main/VOICES.md
# Nicole is graded higher, but whispers, so she comes after the voices that suit most books.
BEST = {
    "female": ["af_heart", "af_bella", "bf_emma", "af_aoede", "af_kore", "af_sarah", "bf_isabella",
               "af_nicole", "af_nova", "af_alloy", "af_sky", "bf_alice", "bf_lily", "af_jessica", "af_river"],
    "male": ["am_fenrir", "am_michael", "am_puck", "bm_george", "bm_fable", "bm_lewis", "bm_daniel", "am_echo",
             "am_eric", "am_liam", "am_onyx", "am_adam", "am_santa"],
}
# In the order they are given to characters: unusual voices last.
QWEN = {"female": list(QWEN_VOICES)[:8], "male": list(QWEN_VOICES)[8:]}
VOICES = {"kokoro": BEST, "qwen": QWEN}
RECOMMENDED = {"female": 6, "male": 5}  # how many of the best to recommend: women graded C+ or better, men C or better
MAIN_SHARE = 0.02  # of all lines
MAIN_CHAPTERS = 3  # fewer in a short book


def new_person(cast, name, gender, aliases=(), main=False, voice=None, storyteller=False) -> dict:
    person = {"id": max((p["id"] for p in cast), default=0) + 1, "name": name, "aliases": list(aliases),
              "gender": gender, "main": main, "voice": voice, "storyteller": storyteller}
    cast.append(person)
    return person


def own_voices(person) -> dict:
    """The prompt for a voice of this person, and the voices made for them, oldest first."""
    return person.get("own") or {"prompt": "", "voices": []}


def suggest(book, wanted, previous=(), series=()) -> list[int]:
    """Drop people who say nothing, choose the main characters, and give each another voice of the wanted kind.

    People who were in previous, or in another book of the series, keep the voice they had there. The series comes
    first for people whose voice was given by the app ("auto") and not chosen by the user.

    Returns the ids of the main characters whose voice was not chosen before.
    """
    new = []
    lines = lines_by_speaker(book["chapters"])
    talking = [c for c in book["chapters"] if any(c["speakers"])]
    chapters = Counter(who for c in talking for who in {w for w in c["speakers"] if w})
    cast = sorted((p for p in book["cast"] if lines[p["id"]]), key=lambda p: -lines[p["id"]])
    used = {book["voice"], book["female"], book["male"]}
    chosen = {plain(p["name"]): p for p in previous}
    kept = [chosen[plain(p["name"])] for p in cast if plain(p["name"]) in chosen]
    used |= {p["voice"] for p in kept if p["main"]}
    known = copy_voices([p for p in cast if chosen.get(plain(p["name"]), {"auto": True}).get("auto")], series)
    used |= {p["voice"] for p in cast if p["id"] in known}
    for person in cast:
        before = chosen.get(plain(person["name"]))
        person["auto"] = not before or bool(before.get("auto"))
        if person["id"] in known:
            continue
        if before:
            person.update(main=before["main"], voice=before["voice"], own=own_voices(before))
            continue
        person["main"] = person["storyteller"] or (
            lines[person["id"]] >= MAIN_SHARE * sum(lines.values())
            and chapters[person["id"]] >= min(MAIN_CHAPTERS, math.ceil(len(talking) / 4)))
        if person["main"] and not person["storyteller"]:
            person["voice"] = free_voice(person["gender"], used, wanted)
            used.add(person["voice"])
            new.append(person["id"])
    book["cast"] = cast
    return new


def copy_voices(cast, series: list[list[dict]]) -> set[int]:
    """Give people the voice they have in another book of the series, the nearest book first.

    Only main characters have a voice to copy. Returns the ids of the people who were recognized.
    """
    found = set()
    for people in series:
        people = [p for p in people if p["main"] and p["voice"]]
        for same in (lambda a, b: plain(a["name"]) == plain(b["name"]), lambda a, b: _names(a) & _names(b)):
            for person in cast:
                if person["id"] in found or person["storyteller"]:
                    continue
                fits = [p for p in people if same(person, p) and {person["gender"], p["gender"]} != {"female", "male"}]
                if len(fits) == 1:  # with two, it is not clear who it is
                    people.remove(fits[0])
                    person.update(main=True, voice=fits[0]["voice"], own=own_voices(fits[0]))
                    found.add(person["id"])
    return found


def _names(person) -> set[str]:
    return {plain(name) for name in (person["name"], *person["aliases"])}


def free_voice(gender, used, wanted) -> str | None:
    """The best voice of this kind that nobody uses yet. None means the narrator's voice."""
    return _free(wanted, gender, used) if gender in BEST else None


def give_voices(book, choices: dict[int, list]):
    """Give people the first of their choices that nobody else has, also if they had a standard voice.

    choices are voices for each id, the best first.
    """
    used = Counter([book["voice"], book["female"], book["male"],
                    *(p["voice"] for p in book["cast"] if p["main"] and p["id"] not in choices)])
    for person in book["cast"]:  # those who say most come first
        if fits := choices.get(person["id"]):
            person["main"], person["voice"] = True, min(fits, key=lambda voice: used[voice])
            used[person["voice"]] += 1


def _free(wanted, gender, used):
    voices = VOICES[wanted][gender]
    return next((v for v in voices if v not in used), voices[0])


def change_all(book, wanted):
    """Give the narrator and everyone else a voice of this kind. Voices that already are stay as they are."""
    people = [p for p in book["cast"] if p["main"] and p["voice"]]
    places = [(book, "voice"), (book, "female"), (book, "male"), *((p, "voice") for p in people)]
    used = {place[key] for place, key in places}
    for place, key in places:
        if kind(place[key]) != wanted:
            gender = next((g for g in BEST if any(place[key] in v[g] for v in VOICES.values())), place.get("gender", key))
            gender = gender if gender in BEST else "female"  # a described voice of someone whose gender is unknown
            place[key] = _free(wanted, gender, used)
            used.add(place[key])


def voice_of(book, who) -> str:
    person = next((p for p in book["cast"] if p["id"] == who), None) if who else None
    if person is None:
        return book["voice"]
    if person["main"]:
        return person["voice"] or book["voice"]
    return book.get(person["gender"]) or book["voice"]


def same_series(one, other) -> bool:
    """"The Tea Books" and "Tea Books series" are the same."""
    return _series_name(one) == _series_name(other)


def _series_name(name) -> str:
    return re.sub(r"^the | series$", "", plain(name))


def plain(name) -> str:
    return re.sub(r"\s+", " ", name).strip().lower()
