"""Let a local AI model in Ollama list the people of a book."""
import json
import os
import re
import urllib.error
import urllib.request
from collections import Counter

DEFAULT_MODEL = "gemma4:12b-it-qat"
PASSAGE = 12000  # characters read at a time
CONTEXT = 8192  # tokens, enough for a passage, the people known so far and the answer

# Words that fit many people, so they do not tell who is meant.
GENERAL = re.compile(
    r"^((the|a|an|my|your|his|her|our|their|this|that|old|young|little|poor|dear|good|other|first|second)\s+)*"
    r"(man|woman|boy|girl|child|lady|gentleman|person|people|fellow|sir|madam|ma'am|miss|mister|mr\.?|mrs\.?|"
    r"dear|darling|friend|father|mother|brother|sister|son|daughter|husband|wife|uncle|aunt|"
    r"i|me|he|she|him|her|they|them|we|you|it|who|narrator|the narrator|storyteller)$", re.I)

VAGUE = re.compile(r"(a|an|my|your|his|her|its|our|their|this|that|some|one)\s", re.I)

FIND = """You help to make an audiobook with a different voice for each character of a novel.
List every character in the passage who says something, or who is named. Animals and creatures count if they talk.

- name: the fullest name in the passage. For somebody without a name, the description the passage uses, such as "the landlady".
- also_called: other names and descriptions for the same character, copied exactly from the passage. Never pronouns.
- gender: female or male, judged from words such as she, he, Mrs and Mr. Use unknown only if nothing tells.
- storyteller: the name of the character who tells the story as "I" outside the dialogue. Empty if nobody does.

If a character is already on the list of known characters, use the same name as there.
"""
SAME = """These are the characters found in one novel, with their gender and other names.
Some entries may be the same character under two names, such as "Miss Reed" and "Anna Reed".
- groups: the numbers of the entries that are certainly the same character. People of one family are different characters. If you are not certain, leave them out.
- storyteller: the number of the character who tells the story as "I", or -1 if nobody on the list does.
"""


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties)}


def _array(items):
    return {"type": "array", "items": items}


TEXT = {"type": "string"}
FOUND = _object(storyteller=TEXT, characters=_array(_object(
    name=TEXT, also_called=_array(TEXT), gender={"type": "string", "enum": ["female", "male", "unknown"]})))
JOINED = _object(groups=_array(_array({"type": "integer"})), storyteller={"type": "integer"})


class OllamaError(Exception):
    """Ollama cannot be used; the message says why and what to do."""


class Ollama:
    def __init__(self, model=DEFAULT_MODEL):
        host = os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434"
        # Not "localhost": Windows tries that as an IPv6 address first, which costs 2 seconds every time.
        host = host.replace("0.0.0.0", "127.0.0.1")
        self._address = host if "://" in host else f"http://{host}"
        self.model = model
        self.speed = None  # tokens per second, in the last answer

    def _call(self, path, body=None, timeout=900):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._address + path, data, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            try:
                message = json.load(error).get("error", "")
            except ValueError:
                message = ""
            raise OllamaError(f"Ollama reported a problem: {message or error}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            raise OllamaError("Ollama is not answering. Install it from ollama.com, or start it with: "
                              "ollama serve") from None

    def models(self) -> list[str]:
        return sorted(m["name"] for m in self._call("/api/tags", timeout=5)["models"])

    def check(self):
        installed = self.models()
        if self.model not in installed and f"{self.model}:latest" not in installed:
            raise OllamaError(f"The model {self.model} is not downloaded yet. "
                              f"Run this in a terminal: ollama pull {self.model}")

    def ask(self, instructions, text, shape) -> dict:
        body = {"model": self.model, "format": shape, "stream": False, "think": False, "keep_alive": "10m",
                "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": text}],
                "options": {"num_ctx": CONTEXT, "num_predict": 2000, "temperature": 0}}
        for attempt in range(2):
            reply = self._call("/api/chat", body)
            if reply.get("eval_duration"):  # in nanoseconds
                self.speed = reply["eval_count"] / reply["eval_duration"] * 1e9
            answer = reply["message"]["content"]
            try:
                return json.loads(answer)
            except ValueError:  # cut off in the middle
                body["options"]["temperature"] = 0.5
        return {}

    def device(self) -> str | None:
        """Where the loaded model runs."""
        for model in self._call("/api/ps", timeout=5)["models"]:
            if model["name"] in (self.model, f"{self.model}:latest") and model.get("size"):
                share = model.get("size_vram", 0) / model["size"]
                return "graphics card" if share > 0.99 else "CPU" if share < 0.01 else "graphics card and CPU together"
        return None

    def unload(self):
        """Free the graphics memory."""
        self._call("/api/generate", {"model": self.model, "keep_alive": 0})


def passages(texts: list[str]) -> list[str]:
    """Cut the chapters into parts of at most PASSAGE characters, between paragraphs."""
    parts = []
    for text in texts:
        current = ""
        for paragraph in text.split("\n"):
            if current and len(current) + len(paragraph) > PASSAGE:
                parts.append(current)
                current = ""
            current += paragraph[:PASSAGE] + "\n"
        if re.search(r"\w", current):
            parts.append(current)
    return parts


def _plain(name) -> str:
    return re.sub(r"\s+", " ", name.replace("’", "'")).strip().lower()


class _People:
    def __init__(self, text):
        self._text = _plain(text)
        self.found: list[dict] = []
        self.storytellers = Counter()

    def _in_book(self, name):
        return re.search(rf"(?<!\w){re.escape(_plain(name))}(?!\w)", self._text)

    def names(self, person):
        return {_plain(n) for n in (person["name"], *person["aliases"])}

    def add(self, name, aliases, gender):
        name = re.sub(r"\s+", " ", name).strip()
        if not name or re.fullmatch(r"(I|me|you|he|she|we|they|it|(the )?(narrator|storyteller)|unknown)", name, re.I):
            return
        if name[0].islower() or VAGUE.match(name):  # "its captain" is "the captain" to everybody else
            plain = VAGUE.sub("the ", name)
            name = plain if self._in_book(plain) else name
        aliases = [a.strip() for a in aliases if a.strip() 
                   and not GENERAL.match(a.strip()) and not VAGUE.match(a.strip()) and self._in_book(a)]
        person = next((p for p in self.found if _plain(name) in self.names(p)), None)
        if person is None:
            if not self._in_book(name) and not aliases:
                return
            person = {"name": name, "aliases": [], "genders": Counter(), "seen": 0}
            self.found.append(person)
        person["seen"] += 1
        person["genders"][gender] += gender != "unknown"
        taken = {n for p in self.found for n in self.names(p)}
        for alias in aliases:
            if _plain(alias) not in taken:
                person["aliases"].append(alias)
                taken.add(_plain(alias))

    def known(self) -> str:
        # The people met most often, so that a long list does not crowd out the passage.
        often = sorted(self.found, key=lambda p: -p["seen"])[:60]
        return "\n".join("- " + ", ".join([p["name"], *p["aliases"][:3]]) for p in often) or "- none yet"

    def join(self, group) -> list[dict]:
        """Make one person of a group. Return that person, followed by the ones who are gone."""
        people = [self.found[n] for n in dict.fromkeys(group) if 0 <= n < len(self.found)]
        people = [p for p in people if p is not None]
        genders = {_gender(p) for p in people} - {"unknown"}
        if len(people) < 2 or len(genders) > 1:
            return []
        first = max(people, key=lambda p: p["seen"])
        for other in people:
            if other is not first:
                first["aliases"] += [n for n in (other["name"], *other["aliases"]) if n not in first["aliases"]]
                first["genders"] += other["genders"]
                first["seen"] += other["seen"]
                self.found[next(i for i, p in enumerate(self.found) if p is other)] = None
        return [first, *(p for p in people if p is not first)]


def _show_name(person) -> dict:
    """Show a real name, not a description such as "the landlady", if the book gives one."""
    names = [person["name"], *person["aliases"]]
    name = next((n for n in names if n[0].isupper() and not n.lower().startswith("the ")), names[0])
    return {"name": name, "aliases": [n for n in names if n != name]}


def _gender(person) -> str:
    counts = +person["genders"]
    return counts.most_common(1)[0][0] if counts else "unknown"


def find_people(texts: list[str], ollama, progress=lambda done, total: None) -> list[dict]:
    """The people of the book: name, aliases, gender, and whether they tell the story."""
    people, parts = _People("\n".join(texts)), passages(texts)
    for number, part in enumerate(parts):
        progress(number, len(parts))
        answer = ollama.ask(FIND, f"Known characters:\n{people.known()}\n\nPassage:\n{part}", FOUND)
        for one in answer.get("characters", []):
            people.add(one["name"], one["also_called"], one["gender"])
        if answer.get("storyteller", "").strip():
            people.storytellers[_plain(answer["storyteller"])] += 1
        else:
            people.storytellers[""] += 1
    progress(len(parts), len(parts))

    # Someone tells the story as "I" only if most passages say so; a letter or a tale inside it does not count.
    told = Counter({name: count for name, count in people.storytellers.items() if name})
    told_by_one = told.total() > people.storytellers[""]
    teller = next((p for name, _ in told.most_common() for p in people.found if name in people.names(p)), None)
    if len(people.found) > 1:
        # The rarest names are left out if the list is too long for one question.
        numbered = sorted(range(len(people.found)), key=lambda n: -people.found[n]["seen"])[:150]
        listed = "\n".join(f"{n}: {', '.join([p['name'], *p['aliases'][:4]])} ({_gender(p)})"
                           for n in numbered for p in [people.found[n]])
        answer = ollama.ask(SAME, listed, JOINED)
        number = answer.get("storyteller", -1)
        if teller is None and 0 <= number < len(people.found):
            teller = people.found[number]
        for group in answer.get("groups", []):
            joined = people.join(group)
            if joined and any(teller is p for p in joined):
                teller = joined[0]
    found = [{**_show_name(p), "gender": _gender(p), "storyteller": told_by_one and p is teller}
             for p in people.found if p]
    if told_by_one and teller is None:
        found.append({"name": "The storyteller", "aliases": [], "gender": "unknown", "storyteller": True})
    return found
