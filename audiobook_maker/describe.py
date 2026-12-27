"""Let the local AI model choose or describe the voice of a character, from what the book says about them."""
import re

from .cast import QWEN
from .people import GENERAL, TEXT, _array, _object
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

SOUNDS = {
    "qwen_rose": "British woman in her thirties, warm and friendly",
    "qwen_grace": "American woman in her thirties, calm, clear and gentle",
    "qwen_maeve": "Irish woman in her thirties, soft and melodic",
    "qwen_nora": "American woman in her forties, low, smoky, confident and dry",
    "qwen_lily": "American woman in her early twenties, light and lively",
    "qwen_victoria": "upper-class British woman in her fifties, crisp, commanding and stern",
    "qwen_edith": "British woman of seventy-five, soft, raspy, kind and slow",
    "qwen_ivy": "girl of ten, high, curious and playful",
    "qwen_arthur": "British man in his forties, calm and thoughtful",
    "qwen_james": "American man in his forties, warm, rich and friendly",
    "qwen_callum": "Scottish man in his thirties, lively and warm",
    "qwen_leo": "American man of twenty-two, light and energetic",
    "qwen_edmund": "upper-class British man in his fifties, refined, precise and aloof",
    "qwen_victor": "man in his fifties, very deep, gravelly and menacing, for villains and hard men",
    "qwen_walter": "American man of seventy-five, weathered, hoarse, slow and kind",
    "qwen_sam": "boy of ten, high and lively",
}
CHOICES = 4
CHOOSE = """You choose the voices for an audiobook. From passages of a novel, decide which of the voices on the list fit one character.

- clues: in at most 40 words, what the passages tell about this character's age, origin, temper and way of speaking. Passages also describe other people, so make sure who is meant.
- voices: the four voices that fit best, the best one first.

Age matters most: a child gets a child's voice, an old person an old voice, and an adult never a child's voice. Temper comes next, and then the accent. In a novel set in Britain, prefer British voices over American ones if the age and temper fit. Judge animals and creatures by their temper, as if they were people.
"""


# What the short description of a voice is made of: where from, how old, and how it sounds.
ORIGIN = r"British|English|Scottish|Irish|Welsh|American|Southern|Texan|New York|Cockney|Australian|Canadian|Indian|French|German|Italian|Spanish|Russian|Scandinavian|Danish|Swedish|Norwegian|African|Caribbean|Jamaican|Asian|Chinese|Japanese"
AGE = r"boy|girl|child|teenage\w*|young|middle-aged|elderly|old"
MANNER = (r"high-pitched|high|low|deep|light|soft|rough|raspy|creaky|hoarse|gravelly|husky|smoky|harsh|gruff|shrill|squeaky|booming|loud|"
          r"smooth|breathy|nasal|crisp|clear|bright|warm|gentle|kind|friendly|cheerful|lively|energetic|playful|calm|slow|brisk|fast|tired|"
          r"weary|gloomy|sad|nervous|timid|shy|stern|commanding|cold|dry|sarcastic|bored|sly|oily|menacing|refined|whispering|melodic")


def short(prompt) -> str:
    """Two or three words from the prompt, for the menus."""
    def words(pattern, count):
        return list(dict.fromkeys(match[0] for match in re.finditer(rf"(?<![\w-])({pattern})(?![\w-])", prompt, re.I)))[:count]
    found = [*words(ORIGIN, 1), *(words("boy|girl|child", 1) or words(AGE, 1))]
    found += [word.lower() for word in words(MANNER, 3 - len(found))]
    return ", ".join(found) or " ".join(prompt.split()[:4]).strip(" .,")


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


def _about(book, person) -> str:
    about = "\n".join(f"- {text}" for text in passages(book, person)) or "- none"
    says = "\n".join(f"- {text}" for text in lines(book, person)) or "- none"
    names = ", ".join([person["name"], *person["aliases"][:4]])
    return (f"Novel: {book['title']}, by {book['author']}\nCharacter: {names} ({person['gender']})\n\n"
            f"Passages that name the character:\n{about}\n\nThe character says:\n{says}")


def fitting(book, person, ollama) -> list[str]:
    """The ready-made Qwen voices that fit this character, the best one first."""
    voices = {voice.removeprefix("qwen_"): voice for voice in QWEN.get(person["gender"]) or SOUNDS}
    listed = "\n".join(f"- {name}: {SOUNDS[voice]}" for name, voice in voices.items())
    answer = ollama.ask(CHOOSE, f"{_about(book, person)}\n\nVoices:\n{listed}",
                        _object(clues=TEXT, voices=_array({"type": "string", "enum": list(voices)})))
    return list(dict.fromkeys(voices[name] for name in answer.get("voices", []) if name in voices))[:CHOICES]


def describe(book, person, ollama) -> str:
    """One or two sentences about how this character sounds."""
    answer = ollama.ask(INSTRUCTIONS, _about(book, person), VOICE)
    return " ".join(answer.get("description", "").split())[:LONGEST]
