"""Work out who says each quotation, with the ModernBookNLP model.

The model compares every quotation with every place where a character is mentioned near it.
It was made for this task (https://arxiv.org/abs/2608.02359, MIT licence).
"""
import bisect
import math
import re
from collections import defaultdict

from .speech import quotes
from .voices import VoiceError, best_card, reason, say

REPOSITORY, REVISION = "gasmichel/ModernBookNLP", "d04801da0336dbec4e38126bc225f54563b1eb95"
BASE_MODEL, BASE_REVISION = "answerdotai/ModernBERT-large", "45bb4654a4d5aaff24dd11d4781fa46d39bf8c13"
WINDOW, STEP = 2000, 1000  # words read at a time, and how far to move on
SWITCH = 2.0  # how strongly the turns of a dialogue count against the model
LEAST = -12.0  # the smallest chance, as a logarithm, that still counts
WORD = re.compile(r"\w+|[^\w\s]")


class SpeakerModel:
    def __init__(self, device="auto"):
        try:
            import torch
            from huggingface_hub import hf_hub_download
            from safetensors.torch import load_file
            from transformers import AutoTokenizer, ModernBertConfig, ModernBertModel
        except ImportError:
            raise VoiceError("Finding the speakers needs the graphics card version of the app. "
                             "See the guide on the GitHub page.") from None

        say("Loading the model that finds the speakers (the first time, it downloads 1.6 GB)...")
        self._torch = torch
        weights = load_file(hf_hub_download(REPOSITORY, "ModernBERT_T2000.safetensors", revision=REVISION))
        # Not compiled, because that writes to ~/.triton, and in Docker the app may not write there.
        config = ModernBertConfig.from_pretrained(BASE_MODEL, revision=BASE_REVISION, attn_implementation="sdpa",
                                                  reference_compile=False)
        self._tokenizer = AutoTokenizer.from_pretrained(BASE_MODEL, revision=BASE_REVISION)
        self._reader = ModernBertModel(config)
        self._reader.load_state_dict(_part(weights, "bert."))
        size = config.hidden_size
        self._compare = torch.nn.Sequential(
            torch.nn.Linear(size * 4, size * 2), torch.nn.BatchNorm1d(size * 2), torch.nn.GELU(),
            torch.nn.Linear(size * 2, 1))
        self._compare.load_state_dict(_part(weights, "proj."))
        self._reader.eval()
        self._compare.eval()
        self.trouble = None  # why the graphics card is not used
        self._device = self._card = "cpu"
        if device != "cpu" and torch.cuda.is_available():
            self._card = best_card(torch)
            self._use(self._card)

    @property
    def device(self) -> str:
        return "CPU" if self._device == "cpu" else "graphics card"

    def _use(self, device):
        self._device = device
        self._reader.to(device)
        self._compare.to(device)

    def scores(self, text, speech, mentions):
        """How well each mention fits as the speaker of each quotation: one row per quotation."""
        if self._device != self._card:  # its memory was full before, but another program may be done with it now
            self._try_card(self._use, self._card)
        if self._device != "cpu":
            found = self._try_card(self._scores, text, speech, mentions)
            if found is not None:
                self.trouble = None
                return found
        return self._scores(text, speech, mentions)

    def _try_card(self, work, *details):
        """Do this on the graphics card. If that fails, go on with the CPU and return None."""
        try:
            return work(*details)
        except RuntimeError as error:
            full = isinstance(error, self._torch.OutOfMemoryError)
            trouble = "its memory is full" if full else reason(error)
            if trouble != self.trouble:
                say(f"The graphics card could not be used ({reason(error)}). Continuing on the CPU.")
            self.trouble = trouble
            if not full:
                self._card = "cpu"  # it will not work the next time either
        # Outside the "except", because the error holds on to the memory that was in use.
        self._use("cpu")
        self._torch.cuda.empty_cache()
        return None

    def _scores(self, text, speech, mentions):
        torch = self._torch
        encoded = self._tokenizer(text, return_offsets_mapping=True)
        starts, ends = zip(*encoded["offset_mapping"][1:-1])  # without the marks at both ends

        def ends_of(spans):
            """What the model knows at the first and the last token of each span."""
            first = [bisect.bisect_right(ends, a) + 1 for a, _ in spans]
            last = [bisect.bisect_left(starts, b) for _, b in spans]
            return torch.cat((known[first], known[last]), -1)

        with torch.inference_mode(), torch.autocast("cuda", torch.bfloat16, enabled=self._device != "cpu"):
            tokens = torch.tensor([encoded["input_ids"]], device=self._device)
            known = self._reader(input_ids=tokens).last_hidden_state[0]
            left, right = ends_of(speech), ends_of(mentions)
            pairs = torch.cat((left.repeat_interleave(len(right), 0), right.repeat(len(left), 1)), -1)
            return self._compare(pairs).float().view(len(left), len(right)).tolist()


def _part(weights, prefix):
    return {name[len(prefix):]: value for name, value in weights.items() if name.startswith(prefix)}


def find_mentions(text: str, people: list[dict], speech) -> list[tuple[int, int, int]]:
    """Every (start, end, person id) where a person's name or description stands in the text."""
    owner = {}
    for person in people:
        for name in (person["name"], *person["aliases"]):
            key = _plain(name)
            # The same name can fit two people. Leave it to the one it names in full, or the one listed first.
            if key and (key not in owner or _plain(person["name"]) == key):
                owner[key] = person["id"]
    if not owner:
        return []
    names = sorted(owner, key=len, reverse=True)
    pattern = re.compile(r"(?<!\w)(?:%s)(?!\w)" % "|".join(map(_loosely, names)), re.I)
    found = []
    for match in pattern.finditer(text.replace("’", "'")):
        words = match[0]
        key = _plain(words)
        if key not in owner:  # written with or without the dot of "Mr."
            key = next(n for n in names if _bare(n) == _bare(key))
        # "Rose" is a name and "rose" is not, but "the landlady" may start with a capital.
        if words.islower() and not key.startswith(("the ", "a ", "an ")) and " " not in key:
            continue
        found.append((*match.span(), owner[key]))
    teller = next((p["id"] for p in people if p.get("storyteller")), None)
    if teller is not None:
        spoken = [a for a, _ in speech]
        for match in re.finditer(r"\bI\b", text):
            at = bisect.bisect_right(spoken, match.start()) - 1
            if at < 0 or match.start() >= speech[at][1]:
                found.append((*match.span(), teller))
    return sorted(found)


def _loosely(name: str) -> str:
    """A pattern for the name, with any spaces and with or without the dot of "Mr."."""
    return re.sub(r"\b(mr|mrs|ms|dr|st)(\\\.)?(?=\\s)", r"\1\\.?", re.escape(name).replace(r"\ ", r"\s+"))


def _bare(name: str) -> str:
    return re.sub(r"\b(mr|mrs|ms|dr|st)\.", r"\1", name)


def _plain(name: str) -> str:
    return re.sub(r"\s+", " ", name.replace("’", "'")).strip().lower()


def attribute(text: str, people: list[dict], model, progress=lambda done, total: None) -> list[int | None]:
    """The person id for each quotation of the text, or None where nobody fits."""
    return _agree(text, _fits(text, people, model, progress))


def _fits(text, people, model, progress) -> list[dict[int, float]]:
    """How well each person fits as the speaker of each quotation."""
    speech = quotes(text)
    mentions = find_mentions(text, people, speech)
    words = [m.span() for m in WORD.finditer(text)]
    fits: list[dict[int, float]] = [{} for _ in speech]
    if not speech or not mentions:
        return fits

    # The model learned from text with spaces around every word and mark, so it is given the same.
    begins = [a for a, _ in words]

    def word_at(position):
        return max(bisect.bisect_right(begins, position) - 1, 0)

    speech_words = [(word_at(a), word_at(b - 1)) for a, b in speech]
    mention_words = [(word_at(a), word_at(b - 1), who) for a, b, who in mentions]
    windows = range(0, max(len(words) - WINDOW + STEP, 1), STEP)
    best_distance = [None] * len(speech)
    for number, first in enumerate(windows):
        last = min(first + WINDOW, len(words)) - 1
        middle = first + WINDOW / 2
        # Each quotation is judged in the window where it is nearest to the middle.
        here = []
        for index, (a, b) in enumerate(speech_words):
            distance = abs((a + b) / 2 - middle)
            if a >= first and a <= last and (best_distance[index] is None or distance < best_distance[index]):
                best_distance[index] = distance
                here.append(index)
        near = [m for m in mention_words if m[0] >= first and m[1] <= last]
        if here and near:
            parts, places, length = [], {}, 0
            for index in range(first, last + 1):
                a, b = words[index]
                if index > first and "\n" in text[words[index - 1][1]:a]:
                    parts.append("\n\n")
                    length += 2
                places[index] = (length, length + b - a)
                parts.append(text[a:b] + " ")
                length += b - a + 1

            def place(a, b):
                return places[a][0], places[min(b, last)][1]
            rows = model.scores("".join(parts), [place(*speech_words[i]) for i in here],
                                [place(a, b) for a, b, _ in near])
            for index, row in zip(here, rows):
                a, b = speech_words[index]
                best = defaultdict(lambda: float("-inf"))
                for (start, end, who), score in zip(near, row):
                    if end < a or start > b:  # people rarely name themselves in what they say
                        best[who] = max(best[who], score)
                if best:
                    fits[index] = dict(best)
        progress(number + 1, len(windows))
    return fits


def _agree(text, fits) -> list[int | None]:
    """Choose the speakers so that they also make sense together.

    One paragraph has one speaker, and in a dialogue the next paragraph is somebody else.
    """
    speech = quotes(text)
    turns, ends = [], []  # the quotations of each paragraph; how it ends
    for index, (start, end) in enumerate(speech):
        between = text[speech[index - 1][1]:start] if index else ""
        if index and "\n" not in between:
            turns[-1].append(index)
        else:
            follows = bool(index) and not re.search(r"\w", between.split("\n", 1)[1])
            unfinished = follows and text[speech[index - 1][1] - 1] not in "”’\"'"
            turns.append([index])
            ends.append("same" if unfinished else "other" if follows else "free")

    speakers: list[int | None] = [None] * len(speech)
    best, steps = {None: 0.0}, []  # the best total for each last speaker, and who came before them
    for turn, link in zip(turns, ends):
        chances = _chances([fits[index] for index in turn])
        if not chances:
            chances = {None: 0.0}
        reached = {}
        for who, chance in chances.items():
            def total(before):
                same = before == who and who is not None
                cost = {"same": 0 if same else SWITCH, "other": SWITCH if same else 0, "free": 0}[link]
                return best[before] - cost
            before = max(best, key=total)
            reached[who] = (total(before) + chance, before)
        best = {who: score for who, (score, _) in reached.items()}
        steps.append({who: before for who, (_, before) in reached.items()})
    who = max(best, key=best.get)
    for turn, step in zip(reversed(turns), reversed(steps)):
        for index in turn:
            speakers[index] = who
        who = step[who]
    return speakers


def _chances(fits) -> dict[int, float]:
    """The logarithm of each person's chance to say these quotations of one paragraph."""
    together = defaultdict(float)
    people = {who for fit in fits for who in fit}
    for fit in fits:
        if fit:
            top = max(fit.values())
            whole = math.log(sum(math.exp(score - top) for score in fit.values())) + top
            for who in people:
                together[who] += max(fit.get(who, float("-inf")) - whole, LEAST)
    return dict(together)
