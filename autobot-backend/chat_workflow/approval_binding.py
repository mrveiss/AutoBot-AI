# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bind a person's yes in the chat interrupt to the calls they were shown (#18430).

The interrupt used to show the FIRST call needing approval while a single "yes" approved the whole batch,
and the decision outlived the batch in the checkpointed state. Now the interrupt shows every such call,
and the stored decision carries the HMAC fingerprints of exactly those calls; the dispatch seam lets a call
through line 2 only if its fingerprint is among them. The client's resume payload contributes only
``approved`` and ``reason`` -- never the bound set. It also names the card it answers, which is only compared
(``for_this_card``).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any, Dict, FrozenSet, List, Mapping, Sequence, Tuple

from autobot_shared.secret_redaction import redact_nested
from chat_workflow.typed_values import mask_typed, scrub, scrub_own
from services.ai_line_enforcement import shown_call_fingerprint

#: Set on a planned call by the verifier's plan-time check, never from the model: the reason the card shows (#21843).
VERIFIER_FLAG_KEY = "verifier_flag"
#: Set on a typing call: that a value is hidden, or that nothing says what field a readable one goes into (#24000).
TARGET_NOTE_KEY = "target_note"
_TARGET_NOTE = "The target of this value does not show whether it is a password field."
_HIDDEN_NOTE = "A value is hidden because the target looks like a password field."
_HIDDEN_FLAG = "(its explanation is hidden, as it could repeat a typed password)"
#: Starts every plan id whose card id needs no key. A plan without it raised its card before that was so.
_PLAN_PREFIX = "p2-"


def new_plan_id() -> str:
    """The ``approval_plan_id`` of a newly planned pass."""
    return _PLAN_PREFIX + uuid.uuid4().hex


def _params(tool_call: Mapping[str, Any]) -> Dict[str, Any]:
    params = tool_call.get("params") or tool_call.get("arguments") or {}
    return params if isinstance(params, dict) else {"value": repr(params)}


def ai_line_calls_shown(shown: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """What the interrupt displays for every call that needs a person: tool and redacted params.

    The card shows the redacted params while the fingerprint binds the raw ones, so an element name the redactor
    masks on the card is still the exact name the browser worker enforces (#23348). A value typed into a password
    field is masked in the call that types it and in that call's own text, never in another call (#24000).
    """
    return [_shown_call(tc) for tc in shown]


def _shown_call(tc: Mapping[str, Any]) -> Dict[str, Any]:
    typed = mask_typed(tc.get("name", ""), _params(tc))
    notes = [note for note, applies in ((_HIDDEN_NOTE, typed.hidden), (_TARGET_NOTE, typed.unjudged)) if applies]
    flag = tc.get(VERIFIER_FLAG_KEY)
    return {
        "tool": tc.get("name", ""),
        "params": redact_nested(typed.params),
        **({VERIFIER_FLAG_KEY: scrub_own(flag, typed.secrets) or _HIDDEN_FLAG} if flag else {}),
        **({TARGET_NOTE_KEY: " ".join(notes)} if notes else {}),
    }


def _note_lines(calls: Sequence[Mapping[str, Any]]) -> str:
    return "\n".join(f"{c['tool']}: {c[TARGET_NOTE_KEY]}" for c in calls if c.get(TARGET_NOTE_KEY))


def _flag_lines(calls: Sequence[Mapping[str, Any]]) -> str:
    """One line per call the verifier flagged: the card's text must say what the person is saying yes to (#21843)."""
    return "\n".join(
        f"The adversarial verifier flagged {c['tool']}. The verifier said: \"{c[VERIFIER_FLAG_KEY]}\""
        for c in calls
        if c.get(VERIFIER_FLAG_KEY)
    )


def calls_summary(calls: Sequence[Mapping[str, Any]]) -> str:
    """``tool {params}`` of the first call: the card's line for a call with no shell command (#19957)."""
    first = calls[0]
    params = first.get("params") or {}
    return (
        f"{first.get('tool', '')} {json.dumps(params, sort_keys=True, default=str)}"
        if params
        else first.get("tool", "")
    )


def _card_command(pending: Mapping[str, Any], calls: Sequence[Mapping[str, Any]]) -> str:
    """The pending shell command, or the first call's summary; ``(+N more)`` whenever the card covers several."""
    text = pending.get("command") or calls_summary(calls)  # #19957: a non-command tool has none
    return f"{text} (+{len(calls) - 1} more)" if len(calls) > 1 else text


def card_id(state: Mapping[str, Any], shown: Sequence[Mapping[str, Any]]) -> str:
    """A card id stable across re-emission: the session, the plan that held the calls and what was shown (#19951).

    ``approval_plan_id`` is minted per planned pass (never the planner's ``plan_id``) and checkpointed, so a resume
    re-derives the same id while the same calls held in another pass or turn get a new one (the pass counter alone
    restarts every turn). The stream keeps it as the message id, so a decided card is never shown again.
    A plain digest of the redacted shown calls, with no per-process key: every worker derives the same id.
    """
    calls = sorted(json.dumps(c, sort_keys=True, default=str) for c in ai_line_calls_shown(shown))
    seed = json.dumps([state["session_id"], state.get("approval_plan_id", ""), calls])
    return "approval-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def approval_card(state: Mapping[str, Any], shown: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The interrupt payload the chat UI renders: every shown call, and a one-line command for a non-shell tool."""
    pending, calls, cid = shown[0], ai_line_calls_shown(shown), card_id(state, shown)
    own = mask_typed(pending.get("name", ""), _params(pending)).secrets  # empty unless it typed a password
    texts = (scrub_own(pending.get("description", ""), own), _flag_lines(calls), _note_lines(calls))
    return {
        "id": cid,
        "type": "command_approval_request",
        "content": "\n".join(t for t in texts if t),
        "metadata": {
            "command": scrub(_card_command(pending, calls), own),
            "host": pending.get("host", ""),
            "risk_level": pending.get("risk_level", "medium"),
            "session_id": state["session_id"],
            "terminal_session_id": state["terminal_session_id"],
            "calls": calls,
            "card_id": cid,  # what the page sends back; a restored card's message id is not this
        },
    }


def for_this_card(decision: Any, state: Mapping[str, Any], shown: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """*decision* when it names the card of *shown*; otherwise the same without its yes, under that card's id.

    A card raised before plan ids were prefixed carries an id that cannot be derived again. The resume route has
    compared the answer's id with the waiting card's, and no plan made since lacks the prefix, so it need only name one.
    """
    answer = decision if isinstance(decision, Mapping) else {}
    named, own = answer.get("card_id"), card_id(state, shown)
    before_prefix = not str(state.get("approval_plan_id") or "").startswith(_PLAN_PREFIX)
    if named == own or (named and before_prefix):
        return dict(answer)
    return {**answer, "approved": False, "card_id": own}  # a denial keeps its reason (the eval harness has no card)


def bind_decision(decision: Any, shown: Sequence[Mapping[str, Any]], card: str = "") -> Dict[str, Any]:
    """The decision to keep in state: the client's yes/no, bound to the fingerprints of ``shown``.

    *card* is the id of the card answered, as ``for_this_card`` accepted it: a continued run may repeat only its answer.
    """
    answer = decision if isinstance(decision, Mapping) else {}
    approved = answer.get("approved") is True
    return {
        "approved": approved,
        "card_id": card,
        "reason": str(answer.get("reason") or ""),
        "bound": [shown_call_fingerprint(tc.get("name", ""), _params(tc)) for tc in shown] if approved else [],
        # #21843: the yes given on a card that displayed the verifier's flag; a yes without it never lifts a flag.
        "flag_seen": (
            [shown_call_fingerprint(tc.get("name", ""), _params(tc)) for tc in shown if tc.get(VERIFIER_FLAG_KEY)]
            if approved
            else []
        ),
    }


def bound_answer(decision: Any, state: Mapping[str, Any], shown: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """The decision ``request_approval`` keeps: the answer for this card, bound to the calls it showed."""
    answer = for_this_card(decision, state, shown)
    return bind_decision(answer, shown, str(answer.get("card_id") or ""))


def decision_fingerprints(decision: Mapping[str, Any]) -> Tuple[FrozenSet[str], FrozenSet[str]]:
    """``(approved, flag_seen)`` fingerprints a stored decision lifts onto the iteration context (#18430, #21843)."""
    if not decision.get("approved"):
        return frozenset(), frozenset()
    return frozenset(decision.get("bound") or ()), frozenset(decision.get("flag_seen") or ())
