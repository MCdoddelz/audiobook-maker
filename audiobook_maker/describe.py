"""Let the local AI model describe the voice of a character, from what the book says about them."""
import re

from .people import GENERAL, TEXT, _object
from .speech import quotes

LONGEST = 500  # characters of a description
PASSAGES, LINES = 14, 12  # how much of the book the model sees
PASSAGE, LINE = 700, 250  # characters of each

# Words in passages that tell how somebody sounds, how old they are, or where they come from.
SOUND = re.compile(r"\b(voices?|accents?|tones?|dialect|hoarse\w*|husky|gruff\w*|shrill\w*|whisper\w*|growl\w*|"
                   r"mutter\w*|murmur\w*|drawl\w*|stammer\w*|croak\w*|squeak\w*|boom\w*|bark\w*|loud\w*|soft\w*|"
                   r"quiet\w*|deep\w*|harsh\w*|sharply|coldly|cheerful\w*)\b", re.I)
PERSON = re.compile(r"\b(aged?|old|elderly|young\w*|years|boy|girl|child|middle-aged|gr[ae]y|tall|short|fat|stout|thin|"
                    r"Irish\w*|Scot\w*|Welsh\w*|English\w*|American|French\w*|German|Russian|Italian|Spanish|Indian|"
                    r"Cockney|proud\w*|gentle\w*|nervous\w*|fierce\w*|stern\w*|sly\w*|shy\w*|bitter\w*|kind\w*)\b", re.I)

INSTRUCTIONS = """You choose the voices for an audiobook. From passages of a novel, describe how one character sounds, so that a voice generator can make the voice.

- clues: in at most 50 words, what the passages tell about this character's sex, age, origin, temper and way of speaking. Passages also describe other people, so make sure who is meant.
- description: one or two short sentences for the voice generator, in plain English.

The description:
- starts with the age and sex, such as "A woman in her fifties" or "A ten-year-old boy". For an animal or a creature, describe a person with a voice that fits, such as "A gloomy old man" for a sad donkey.
- names an accent only if the book tells where the character comes from or lives, such as "British" for a novel set in London.
- tells the pitch and sound of the voice, such as deep, light, rough, soft, clear or hoarse.
- tells the usual manner of speaking, such as slow, brisk, dry, warm or nervous. Not a mood of one scene.
- never mentions names, looks, clothes, jobs that cannot be heard, or events of the story.

Where the book does not tell, choose what fits the character and sets the voice apart from other characters.

Example: "An elderly Scottish man with a deep, rough voice. He speaks slowly and sounds tired but kind."
"""
VOICE = _object(clues=TEXT, description=TEXT)


def _spread(items, count):
    """At most this many items, from all over the book."""
    return items if len(items) <= count else [items[n * len(items) // count] for n in range(count)]


def passages(book, person) -> list[str]:
    """The paragraphs that tell most about this person, in the order of the book."""
    names = [name for name in (person["name"], *person["aliases"]) if not GENERAL.match(name)] or [person["name"]]
    named = re.compile(rf"(?<!\w)({'|'.join(map(re.escape, sorted(names, key=len, reverse=True)))})(?!\w)")
    found = [p.strip() for c in book["chapters"] if c["include"] for p in c["text"].split("\n") if named.search(p)]

    def telling(number):
        text = found[number]
        at = [match.start() for match in named.finditer(text)]

        def near(words):  # what stands close to the name is probably about them
            return sum(any(abs(match.start() - place) < 200 for place in at) for match in words.finditer(text))
        return 2 * min(near(SOUND), 3) + min(near(PERSON), 4) + (3 if number < 3 else 0)
    best = sorted(range(len(found)), key=lambda number: -telling(number))[:PASSAGES]
    return [_around(found[number], named) for number in sorted(best)]


def _around(text, named) -> str:
    start = max(0, min(named.search(text).start() - PASSAGE // 3, len(text) - PASSAGE))
    return text[start:start + PASSAGE]


def lines(book, person) -> list[str]:
    said = [chapter["text"][a:b] for chapter in book["chapters"] if chapter["include"]
            for (a, b), who in zip(quotes(chapter["text"]), chapter["speakers"]) if who == person["id"]]
    return [line[:LINE] for line in _spread([line for line in said if len(line) > 40] or said, LINES)]


def describe(book, person, ollama) -> str:
    """One or two sentences about how this character sounds."""
    about = "\n".join(f"- {text}" for text in passages(book, person)) or "- none"
    says = "\n".join(f"- {text}" for text in lines(book, person)) or "- none"
    names = ", ".join([person["name"], *person["aliases"][:4]])
    answer = ollama.ask(INSTRUCTIONS, f"Novel: {book['title']}, by {book['author']}\n"
                                      f"Character: {names} ({person['gender']})\n\n"
                                      f"Passages that name the character:\n{about}\n\nThe character says:\n{says}", VOICE)
    return " ".join(answer.get("description", "").split())[:LONGEST]
