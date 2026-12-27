"""Finding the speakers when the graphics card fails or is full."""
import types

import pytest

from audiobook_maker.speakers import SpeakerModel


class Full(RuntimeError):
    pass


@pytest.fixture
def model():
    """The speaker model without its weights: `model.errors` are what the card does, one for each try."""
    model = object.__new__(SpeakerModel)
    model._torch = types.SimpleNamespace(OutOfMemoryError=Full, cuda=types.SimpleNamespace(empty_cache=lambda: None))
    model._device = model._card = "cuda:0"
    model.trouble, model.errors, model.used = None, [], []

    def use(device):
        model._device = device

    def scores(*_):
        model.used.append(model._device)
        if model._device != "cpu" and model.errors and (error := model.errors.pop(0)):
            raise error
        return [[1.0]]
    model._use, model._scores = use, scores
    return model


def test_a_full_card_is_tried_again(model):
    model.errors = [Full("out of memory"), None]
    assert model.scores("", [], []) == [[1.0]]
    assert (model.device, model.trouble) == ("CPU", "its memory is full")
    assert model.scores("", [], []) == [[1.0]]
    assert (model.device, model.trouble) == ("graphics card", None)
    assert model.used == ["cuda:0", "cpu", "cuda:0"]


def test_a_card_that_cannot_be_loaded_again(model):
    model.errors = [Full("out of memory")]
    model.scores("", [], [])
    use = model._use

    def full(device):
        if device != "cpu":
            raise Full("out of memory")
        use(device)
    model._use = full
    assert model.scores("", [], []) == [[1.0]]
    assert (model.device, model.trouble) == ("CPU", "its memory is full")


def test_a_broken_card_is_not_tried_again(model):
    model.errors = [RuntimeError("HIP error: invalid device function\nmore")]
    model.scores("", [], [])
    model.scores("", [], [])
    assert model.used == ["cuda:0", "cpu", "cpu"]
    assert (model.device, model.trouble) == ("CPU", "HIP error: invalid device function")


def test_errors_on_the_cpu_are_not_hidden(model):
    model._device = model._card = "cpu"

    def broken(*_):
        raise RuntimeError("broken")
    model._scores = broken
    with pytest.raises(RuntimeError):
        model.scores("", [], [])
