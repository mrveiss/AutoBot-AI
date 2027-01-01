# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The user's terms reach the engine call as a prompt, and nothing else changes (#20099).

The terms here are made-up words. Whether a listed term is then recognised depends on the model and the audio, and
is not something a stand-in engine can show.
"""

import asyncio
from unittest.mock import MagicMock

import numpy as np
import pytest

from media.audio import pipeline as audio_pipeline
from media.audio import term_hint
from media.audio.term_hint import MAX_PROMPT_TOKENS, hinting, with_hint


class _Ids(list):
    def to(self, device):
        return self


def _prompt_ids(text, return_tensors):
    return _Ids(text)  # one token a character


def _pipe():
    pipe = MagicMock(return_value={"text": "what was said"})
    pipe.tokenizer.get_prompt_ids.side_effect = _prompt_ids
    return pipe


def _sent(pipe) -> dict:
    return pipe.call_args.kwargs["generate_kwargs"]


def _recorded_file(pipe, language: str = "") -> str:
    return audio_pipeline.transcribe_path(pipe, "speech.wav", language=language).text


@pytest.fixture(autouse=True)
def samples(monkeypatch):
    monkeypatch.setattr(audio_pipeline, "pcm_for_model", lambda path, long=None: np.zeros(1600, dtype=np.float32))


@pytest.mark.parametrize("language", ["", "lv"])
def test_without_terms_the_engine_call_is_the_same(language):
    pipe, expected = _pipe(), {"language": language} if language else {}
    with hinting([]):
        _recorded_file(pipe, language)
    assert _sent(pipe) == expected
    pipe.tokenizer.get_prompt_ids.assert_not_called()


def test_the_terms_reach_the_engine_call_for_a_file():
    pipe = _pipe()
    with hinting(["Zorblat", "Quennix"]):
        text = _recorded_file(pipe, "en")
    assert "".join(_sent(pipe)["prompt_ids"]) == "Zorblat, Quennix"
    assert _sent(pipe)["language"] == "en"
    assert text == "what was said"  # nothing is rewritten after recognition


def test_the_terms_reach_the_engine_call_for_samples_and_keep_its_settings():
    pipe = _pipe()
    with hinting(["Zorblat"]):
        audio_pipeline.transcribe_array(pipe, np.zeros(1600), 16_000, generate_kwargs={"num_beams": 2})
    assert _sent(pipe)["num_beams"] == 2
    assert "".join(_sent(pipe)["prompt_ids"]) == "Zorblat"


def test_the_terms_end_with_their_block():
    pipe = _pipe()
    with hinting(["Zorblat"]):
        pass
    _recorded_file(pipe)
    assert _sent(pipe) == {}


@pytest.mark.asyncio
async def test_two_users_speech_at_once_keeps_its_own_terms():
    first, second, both_set = _pipe(), _pipe(), asyncio.Barrier(2)

    async def recognise(pipe, term):
        with hinting([term]):
            await both_set.wait()
            await asyncio.to_thread(_recorded_file, pipe)

    await asyncio.gather(recognise(first, "Zorblat"), recognise(second, "Quennix"))
    assert "".join(_sent(first)["prompt_ids"]) == "Zorblat"
    assert "".join(_sent(second)["prompt_ids"]) == "Quennix"


def test_the_prompt_is_bounded_and_keeps_whole_terms_in_order():
    terms = [f"term{index:02d}-abcdefghij" for index in range(30)]
    with hinting(terms):
        prompt = "".join(with_hint(_pipe(), None)["prompt_ids"])
    assert len(prompt) <= MAX_PROMPT_TOKENS
    kept = prompt.split(", ")
    assert kept == terms[: len(kept)] and len(kept) < len(terms)


def test_a_model_that_builds_no_prompt_is_called_without_a_hint():
    pipe = MagicMock(tokenizer=object())
    given = {"language": "en"}
    with hinting(["Zorblat"]):
        assert with_hint(pipe, given) is given
    assert term_hint._TERMS.get() == ()
