from audiobook_maker.pronounce import plain_number, pronounce
from test_web import Narrator, add, finish, web  # noqa: F401


def test_words_are_replaced_whole_and_once():
    words = [("Hermione", "Her-my-oh-nee"), ("Polish", "Poh-lish"), ("Mount Doom", "Mount Dume"), ("Doom", "Dum"), ("gif", "jif")]
    assert pronounce("Hermione's cat. HERMIONE! Hermiones?", words) == "Her-my-oh-nee's cat. Her-my-oh-nee! Hermiones?"
    assert pronounce("Polish the Polish silver, then polish it.", words) == "Poh-lish the Poh-lish silver, then polish it."
    assert pronounce("Mount\nDoom, the Doom. A Gif.", words) == "Mount Dume, the Dum. A jif."
    assert pronounce("Doom", [("Doom", "Gif"), ("gif", "jif")]) == "Gif"


def test_only_sentences_with_the_word_are_read_again(web):  # noqa: F811
    book, other = add(web), add(web)
    for path in (book, other):
        web.patch(f"{path}/chapters/1", json={"text": "Siobhan waved.\n\nNobody waved back."})
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"
    Narrator.spoken.clear()
    words = [{"word": "Siobhan", "sound": "Shiv-awn", "everywhere": True}, {"word": "Unused", "sound": "x"}]
    shown = web.put(f"{book}/pronunciation", json=words).json
    assert shown["changed"] and len(shown["pronunciation"]) == 2
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"
    assert Narrator.spoken == ["Shiv-awn waved."]
    assert web.get(other).json["pronunciation"] == [words[0]]

    # The word for all books can be left out of the list again, and the text itself never changed.
    assert web.put(f"{other}/pronunciation", json=[]).json["pronunciation"] == []
    assert "Siobhan waved." in web.get(f"{book}/chapters/1").json["text"]
    assert web.get(book).json["changed"]
    assert web.put(f"{book}/pronunciation", json=[{"word": " ", "sound": "x"}]).status_code == 400
    assert web.post(f"{book}/sample", json={"word": "Siobhan", "sound": "Shiv-awn"}).status_code == 200
    assert Narrator.spoken[-1] == "Shiv-awn waved."


def test_roman_numbers_in_headings():
    assert plain_number("CHAPTER XIV. The Storm") == "CHAPTER 14. The Storm"
    assert plain_number("Part I") == "Part 1" and plain_number("Book IX: Rain") == "Book 9: Rain"
    for text in ("Book I gave to her.", "Part of it.", "She read chapter XIV."):
        assert plain_number(text) == text
