# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which assistant entries a turn persists, and which model each carries (#21880, #21881).

The rule for "the same answer" (#21880). Both texts are normalised first: tool calls removed, Unicode-folded
to lower case, markdown and punctuation reduced to word separators, whitespace collapsed.
Then a model's narration is redundant when, after normalisation, it

* equals an assistant entry already in the turn, or
* is wholly contained, as a run of whole tokens, in the text of a ``respond`` tool entry of the same iteration
  (the narration says nothing the ``respond`` bubble does not). "art" is not contained in "party".

Narration that says something the ``respond`` text does not is kept. Narration that
CONTAINS the ``respond`` text plus more (a lead-in, a trailing line) is kept too: it is
the superset, and dropping it would lose words. That case is an owner ruling (#21880).

The structural rule (#21880): stored prose never contains a tool call. A parsed ``respond`` call is the answer's
own bubble (the ``respond_tool`` entry); left in the narration it made the narration look different from the answer
and both were stored. So every complete call is removed from an iteration's prose before it is split or judged
(``clean_reply_text`` keeps parsed calls on purpose; other callers rely on that, so this is a sibling used here
only), a thought left unclosed before its call ends at the call, and a call-only iteration stores no prose entry.

Every assistant entry carries the model that produced it (#21881): the model of the
streamed chunk of its own iteration, else the turn's selected model, else ``unknown``. An error and a
knowledge lookup carry none (#24536).

The surviving reply of an iteration also carries the iteration's token ``usage`` when the provider reported it
(#21880): on the prose entry, or, when the prose was dropped as a repeat of ``respond``, on the ``respond`` bubble.
"""

from __future__ import annotations

import unicodedata
import uuid
from typing import Any, Callable, Dict, Iterable, List

from autobot_shared.text_tokens import word_token_list
from chat_history.message_schema import KNOWLEDGE_LOOKUP_TYPE
from chat_workflow.thought_markers import TOOL_CALL_MARK, split_reasoning_blocks
from chat_workflow.tool_call_args import clean_reply_text, drop_marks, mark_tool_calls
from type_defs.common import MessageTypes

UNKNOWN_MODEL = "unknown"
RESPOND_TOOL_TYPE = "respond_tool"
#: Set on a stored reply that is whole, never an accumulated streaming state; a load must not merge it (#21904).
COMPLETED_KEY = "completed"


def _unmarked(text: str) -> str:
    return drop_marks(text, TOOL_CALL_MARK)


def reply_prose_text(text: str | None) -> str:
    """*text* as stored prose: cleaned, and with no tool call in it (#21880)."""
    return _unmarked(mark_tool_calls(clean_reply_text(text or ""), TOOL_CALL_MARK))


def normalize_reply(text: str | None) -> str:
    """*text* folded for comparison: no markdown, no punctuation, no case, single spaces."""
    return " ".join(word_token_list(unicodedata.normalize("NFKC", reply_prose_text(text))))


def contains_token_run(needle: str, haystack: str) -> bool:
    """True when the normalised *needle* is a contiguous run of whole tokens of the normalised *haystack*."""
    return f" {needle} " in f" {haystack} "


def later_respond_entries(workflow_messages: Iterable[Any], iteration: int) -> List[Dict[str, Any]]:
    """Minimal ``respond`` entries of iterations AFTER *iteration*, so an earlier narration is judged against them.

    The frontend hides narration that any later ``respond`` of the turn repeats; the persisted batch is built
    iteration by iteration, so without these a reload would keep what the live view hid.
    """
    found = []
    for message in workflow_messages:
        meta = getattr(message, "metadata", None) or {}
        if meta.get("message_type") == RESPOND_TOOL_TYPE and (meta.get("iteration") or 0) > iteration:
            found.append(
                {"sender": "assistant", "text": message.content, "metadata": {"message_type": RESPOND_TOOL_TYPE}}
            )
    return found


_REASONING_TYPES = frozenset({"thought", "planning"})
#: Every error message of a turn has the type ``error``, whatever its metadata holds.
_WITHOUT_MODEL_TYPES = frozenset({MessageTypes.ERROR.value, KNOWLEDGE_LOOKUP_TYPE})


def _assistant_entries(batch: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The assistant entries an answer is judged against: replies, never reasoning (a thought "42" is no answer)."""
    return [e for e in batch if e.get("sender") == "assistant" and e.get("messageType") not in _REASONING_TYPES]


def _is_respond_entry(entry: Dict[str, Any]) -> bool:
    metadata = entry.get("metadata")
    return isinstance(metadata, dict) and metadata.get("message_type") == RESPOND_TOOL_TYPE


def is_redundant_prose(content: str, batch: Iterable[Dict[str, Any]]) -> bool:
    """True when the prose *content* repeats an assistant entry in *batch* (the rule in the module docstring)."""
    narration = normalize_reply(content)
    if not narration:
        return False
    for entry in _assistant_entries(batch):
        answer = normalize_reply(entry.get("text"))
        if narration == answer:
            return True
        if _is_respond_entry(entry) and contains_token_run(narration, answer):
            return True
    return False


def model_or_unknown(model: Any) -> str:
    """*model* as a non-empty string; ``unknown`` when it is empty or not a string."""
    return model.strip() if isinstance(model, str) and model.strip() else UNKNOWN_MODEL


def is_without_model(entry: Dict[str, Any]) -> bool:
    """True for a stored entry no model wrote (#24536), by its ``messageType``: an error, or a knowledge lookup."""
    return entry.get("messageType") in _WITHOUT_MODEL_TYPES


def stamp_model(entry: Dict[str, Any], model: Any) -> None:
    """Give an assistant *entry* its model unless it already carries one (never replaces, never writes "")."""
    if entry.get("sender") != "assistant" or is_without_model(entry):
        return
    metadata = entry.get("metadata")
    if not isinstance(metadata, dict):
        return
    if not isinstance(metadata.get("model"), str) or not metadata["model"].strip():
        entry["metadata"] = {**metadata, "model": model_or_unknown(model)}


def stamp_usage(entry: Dict[str, Any] | None, usage: Any) -> None:
    """Give an assistant *entry* the iteration's token *usage* unless it has one (#21880); no usage writes nothing."""
    if entry is None or not usage or entry.get("sender") != "assistant":
        return
    metadata = entry.get("metadata")
    if isinstance(metadata, dict) and not metadata.get("usage"):
        entry["metadata"] = {**metadata, "usage": dict(usage)}


def surviving_reply(
    final_entry: Dict[str, Any] | None, tool_entries: Iterable[Dict[str, Any]]
) -> Dict[str, Any] | None:
    """The one entry that shows an iteration's answer: its prose, else the ``respond`` bubble that made it redundant.

    Narration dropped as a repeat of the ``respond`` text leaves the bubble as the reply, so the iteration's
    usage belongs on it (#21880). An iteration that only called a tool (no prose, no ``respond``), such as one cut
    off after its command ran, keeps its usage on the first assistant step it stored (#22123).
    """
    if final_entry is not None:
        return final_entry
    entries = list(tool_entries)
    respond = next((e for e in entries if _is_respond_entry(e)), None)
    return respond or next((e for e in entries if e.get("sender") == "assistant"), None)


def stable_entry_id(turn_id: str, iteration: int | None, kind: str, text: str, occurrence: int = 0) -> str:
    """The id of a prose entry that was not streamed under one (#21904).

    Scoped to the *turn* (iteration numbers restart every turn) and the entry's *occurrence* among identical ones in
    its iteration. The same turn persisted twice (a graph resume) gives the same ids, which the append merge drops;
    the same words in another turn give other ids. With no *turn_id* there is nothing to scope to: a fresh id.
    """
    if not turn_id:
        return str(uuid.uuid4())
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"autobot-reply:{turn_id}:{iteration}:{kind}:{occurrence}:{text}"))


def iteration_reply_entries(
    chat_mgr: Any,
    build_final: Callable[..., Dict[str, Any] | None],
    text: str,
    iteration: int,
    model: Any,
    streamed: tuple,
    judged_against: List[Dict[str, Any]],
    turn_id: str = "",
) -> tuple[List[Dict[str, Any]], Dict[str, Any] | None]:
    """(an iteration's thought/planning entries then its answer entry, the answer entry or None) (#21904).

    Each thought/planning block is stored typed as it is live; the answer is *text* without them, built by
    *build_final* and judged for redundancy against *judged_against*.
    """
    blocks, answer = split_reasoning_blocks(mark_tool_calls(clean_reply_text(text or ""), TOOL_CALL_MARK))
    answer = _unmarked(answer)
    seen: Dict[tuple, int] = {}
    entries = []
    for kind, body in blocks:
        body = _unmarked(body)
        if not body:
            continue
        occurrence = seen[(kind, body)] = seen.get((kind, body), -1) + 1
        meta = {"message_type": kind, "iteration": iteration, "model": model_or_unknown(model), COMPLETED_KEY: True}
        entries.append(
            chat_mgr._build_message_dict(
                "assistant",
                body,
                kind,
                meta,
                None,
                sources=[],
                message_id=stable_entry_id(turn_id, iteration, kind, body, occurrence),
                created_at=streamed[1],
            )
        )
    if streamed[0] is None:
        streamed = (stable_entry_id(turn_id, iteration, "response", answer), streamed[1])
    final = build_final(answer, judged_against, iteration=iteration, streamed=streamed, model=model)
    return entries + ([final] if final else []), final


def build_final_response_entry(
    chat_mgr: Any,
    llm_response: str,
    batch: List[Dict[str, Any]],
    iteration: int | None = None,
    streamed: tuple = (None, None),
    model: str | None = None,
) -> Dict[str, Any] | None:
    """The chat-history entry for one iteration's completed prose (#13214), or None.

    None for an empty reply, or prose that repeats an assistant entry already in *batch* (#21880). The entry keeps
    the streamed id and time (#21846), carries *model* (#21881) and ``completed`` (#21904).
    """
    content = reply_prose_text(llm_response)
    if not content or is_redundant_prose(content, batch):
        return None
    return chat_mgr._build_message_dict(
        "assistant",
        content,
        "response",
        {
            "message_type": "llm_response",
            "streamed": True,
            "model": model_or_unknown(model),
            "iteration": iteration,
            COMPLETED_KEY: True,  # a whole reply, never merged as a streaming state on load
        },
        None,
        sources=[],
        message_id=streamed[0],
        created_at=streamed[1],
    )
