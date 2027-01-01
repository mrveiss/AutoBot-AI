# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A user's terms as a decoder hint for the local Whisper model (#20099).

A hint, never a replacement: a transcript is exactly what was said, and replacing words after recognition would
rewrite correct text. The terms are given to the decoder as its previous-text prompt (``prompt_ids``), which the
model may follow or not; no text is changed after it. The prompt can also make a listed term appear where something
similar was said, so how much it helps and how often it misleads are to be measured on a host.

The terms of the speech being recognised are held for the current context: ``asyncio.to_thread`` and new tasks copy
it, and two requests never share it. With none set, the engine call is exactly the one made without this module.
Terms are never logged.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, Sequence

#: Whisper's decoder holds 448 positions: the prompt, the start tokens and the text (256 new tokens in the ASR
#: pipeline's default). 160 leaves room for all three.
MAX_PROMPT_TOKENS = 160

_TERMS: ContextVar[tuple[str, ...]] = ContextVar("speech_terms", default=())


@contextmanager
def hinting(terms: Sequence[str]) -> Iterator[None]:
    """Within the block, speech recognised in this context is hinted with *terms*, and with no others."""
    token = _TERMS.set(tuple(terms))
    try:
        yield
    finally:
        _TERMS.reset(token)


def _fitting_ids(get_prompt_ids: Callable[..., Any], terms: tuple[str, ...]) -> Any:
    """The prompt ids of the terms that fit, in the user's order; None when not one does."""
    chosen: list[str] = []
    fitting = None
    for term in terms:
        ids = get_prompt_ids(", ".join([*chosen, term]), return_tensors="pt")
        if len(ids) <= MAX_PROMPT_TOKENS:
            chosen.append(term)
            fitting = ids
    return fitting


def with_hint(pipe: Any, generate_kwargs: dict | None) -> dict | None:
    """*generate_kwargs* with the current terms as ``prompt_ids``; as given when there are none.

    A model whose tokenizer builds no prompt (it is not a Whisper model) is called without a hint.
    """
    terms = _TERMS.get()
    if not terms:
        return generate_kwargs
    get_prompt_ids = getattr(getattr(pipe, "tokenizer", None), "get_prompt_ids", None)
    ids = _fitting_ids(get_prompt_ids, terms) if get_prompt_ids else None
    if ids is None:
        return generate_kwargs
    return {**(generate_kwargs or {}), "prompt_ids": ids.to(pipe.model.device)}
