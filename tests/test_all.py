import hashlib
import json
import subprocess
import urllib.error
import zipfile

import numpy as np
import pytest

from audiobook_maker import build, voices
from audiobook_maker.epub import BookError, read_epub
from audiobook_maker.pieces import MAX_CHARS, plan, sentences, split

OPF = """<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/">
<metadata><dc:title>Tea; a = Story</dc:title><dc:creator>A. Writer</dc:creator></metadata><manifest>
<item id="n" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
<item id="a" href="a%20b.xhtml" media-type="application/xhtml+xml"/>
<item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="n"/><itemref idref="a"/><itemref idref="c"/></spine></package>"""
NAV = """<html xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc"><a href="a%20b.xhtml#one">One</a>
<a href="a%20b.xhtml#two">Two</a></nav></body></html>"""
TEXT = """<html xmlns:epub="http://www.idpf.org/2007/ops"><body><h1>Tea</h1><h2 id="one">One</h2>
<p><span>O</span>nce there <i>was</i> tea.<a epub:type="noteref" href="#x">1</a> Good<sup>2</sup>.</p>
<div>Loose text<p>Inner.</p>after</div><h2><a id="two"/>Two</h2><p>End.</p></body></html>"""


def make_epub(path, extra=None):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="O/p.opf"/></rootfiles></container>')
        for name, data in {"O/p.opf": OPF, "O/nav.xhtml": NAV, "O/a b.xhtml": TEXT,
                           "O/c.xhtml": "<html><body><p>Continued.</p></body></html>", **(extra or {})}.items():
            z.writestr(name, data)
    return path


def test_epub_chapters_and_text(tmp_path):
    book = read_epub(make_epub(tmp_path / "b.epub"))
    assert (book.title, book.author) == ("Tea; a = Story", "A. Writer")
    assert [c.title for c in book.chapters] == ["Tea", "One", "Two"]
    assert book.chapters[1].paragraphs == ["One", "Once there was tea. Good.", "Loose text", "Inner.", "after"]
    assert book.chapters[2].paragraphs == ["Two", "End.", "Continued."]


@pytest.mark.parametrize("algorithm,ok", [("http://www.idpf.org/2008/embedding", True),
                                          ("http://www.w3.org/2001/04/xmlenc#aes128-cbc", False)])
def test_copy_protection(tmp_path, algorithm, ok):
    path = make_epub(tmp_path / "b.epub", {"META-INF/encryption.xml":
                     f'<encryption><EncryptedData><EncryptionMethod Algorithm="{algorithm}"/></EncryptedData></encryption>'})
    if ok:
        read_epub(path)
    else:
        with pytest.raises(BookError, match="copy-protected"):
            read_epub(path)


def test_not_an_epub(tmp_path):
    (tmp_path / "x.epub").write_text("no")
    with pytest.raises(BookError):
        read_epub(tmp_path / "x.epub")


def test_sentences_keep_abbreviations():
    assert sentences('Mr. J. Smith left. "Why?" she said. Yes!') == ["Mr. J. Smith left.", '"Why?"', "she said.", "Yes!"]


def test_pieces_are_short_and_complete():
    text = "word, " * 200 + "end. " + "x" * 900
    pieces = [p for p, _ in split([text, "* * *", "Next."])]
    assert max(map(len, pieces)) <= MAX_CHARS
    assert "".join("".join(pieces).split()) == "".join((text + "Next.").split())


class Fake:
    name = "CPU"

    def __init__(self):
        self.calls = 0

    def speak(self, text, voice, speed):
        self.calls += 1
        return np.full(2400, 0.2, dtype=np.float32)


def broken(fails_from=1, fails_to=10**9):
    class Gpu(Fake):
        name = "graphics card"

        def speak(self, *args):
            audio = super().speak(*args)
            if fails_from <= self.calls <= fails_to:
                raise RuntimeError("HIP error")
            return audio
    return Gpu


def test_falls_back_when_card_is_missing_or_fails():
    def missing():
        raise ImportError("No module named 'torch'")
    assert voices.Narrator("auto", missing, Fake).name == "CPU"
    assert voices.Narrator("auto", broken(), Fake).name == "CPU"


def test_first_failure_is_retried():
    assert voices.Narrator("auto", broken(1, 1), Fake).name == "graphics card"


def test_falls_back_in_the_middle_of_a_book():
    narrator = voices.Narrator("auto", broken(3), Fake)
    narrator.speak("a", "af_heart", 1)
    assert narrator.name == "graphics card"
    assert narrator.speak("b", "af_heart", 1).size
    assert narrator.name == "CPU"


def test_gpu_only_does_not_fall_back():
    with pytest.raises(voices.VoiceError):
        voices.Narrator("gpu", broken(), Fake)


def test_damaged_audio_is_refused():
    for bad in ([], np.zeros(10), [np.nan, 1]):
        with pytest.raises(voices.VoiceError):
            voices.checked(bad)


def test_book_resumes_and_has_chapters(tmp_path):
    book = read_epub(make_epub(tmp_path / "b.epub"))
    engine, work, out = Fake(), tmp_path / "w", tmp_path / "it's.m4b"
    plans = [plan("\n".join(c.paragraphs), "af_heart") for c in book.chapters]
    narrator = voices.Narrator("cpu", cpu=lambda: engine)
    build.generate(plans, narrator, 1.0, work, lambda *_: None)
    calls = engine.calls
    wavs = build.generate(plans, narrator, 1.0, work, lambda *_: None)
    assert engine.calls == calls
    build.write_m4b(book, book.chapters, wavs, out, work)
    info = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", "-show_chapters", "-show_format", str(out)]))
    assert [c["tags"]["title"] for c in info["chapters"]] == ["Tea", "One", "Two"]
    assert info["format"]["tags"]["title"] == "Tea; a = Story"


def test_a_download_is_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr(voices, "data_folder", lambda: tmp_path)
    monkeypatch.setattr(voices.time, "sleep", lambda seconds: None)
    good, tries = tmp_path / "good", []
    good.write_bytes(b"model")

    def busy(url):
        tries.append(url)
        if len(tries) < 3:
            raise urllib.error.HTTPError(url, 503, "busy", {}, None)
        return open(good, "rb")
    monkeypatch.setattr(voices.urllib.request, "urlopen", busy)
    assert voices.download("a.bin", "x", hashlib.sha256(b"model").hexdigest()).read_bytes() == b"model"
    assert len(tries) == 3
    monkeypatch.setattr(voices.urllib.request, "urlopen", lambda url: (_ for _ in ()).throw(urllib.error.HTTPError(url, 503, "busy", {}, None)))
    with pytest.raises(voices.VoiceError, match="could not be downloaded"):
        voices.download("b.bin", "x", "")
