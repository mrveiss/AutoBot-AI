# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The migrated caller for the #13640 allocator.

``_build_full_prompt`` assembles four competing sections — retrieved knowledge,
the trajectory reference block, conversation history, and the user's message —
and before #13640 concatenated all four with no budget whatsoever. These tests
prove the assembly now fits the model window and reports what it shed.
"""

import time
from unittest.mock import patch

import pytest

import security.content_firewall as firewall
from chat_workflow.llm_handler import LLMHandlerMixin
from context_window_manager import ContextSection, ContextWindowManager
from security.content_firewall import ContentSource, get_content_firewall

CHARS_PER_TOKEN = 4


def _handler():
    return LLMHandlerMixin.__new__(LLMHandlerMixin)


def _text(tokens: int, ch: str = "x") -> str:
    return ch * (tokens * CHARS_PER_TOKEN)


class TestPromptFitsTheWindow:
    def test_oversized_prompt_is_reduced_to_the_budget(self):
        """Before #13640 this concatenation had no budget at all."""
        handler = _handler()
        cwm = ContextWindowManager()

        knowledge = _text(20_000, "k")
        conversation = _text(20_000, "c")
        trajectory = _text(20_000, "t")
        message = "what changed in the deploy?"

        untrimmed = len(knowledge + conversation + trajectory + message) // CHARS_PER_TOKEN
        prompt = handler._build_full_prompt(knowledge, conversation, message, trajectory, model_name=None)
        after = cwm.estimate_tokens(prompt)

        budget = cwm.get_adaptive_context_length(None)
        assert untrimmed > budget, "fixture must actually overflow for this to mean anything"
        assert after < untrimmed
        assert after <= budget * 1.05, f"expected ~{budget} tokens, got {after}"

    def test_the_user_message_always_survives(self):
        """Priority ordering must never cost the user their own question."""
        handler = _handler()
        message = "PLEASE_KEEP_THIS_EXACT_QUESTION"

        prompt = handler._build_full_prompt(_text(50_000, "k"), _text(50_000, "c"), message, _text(50_000, "t"))

        assert message in prompt

    def test_trajectory_is_shed_before_conversation(self):
        """The untrusted reference block is the least valuable section.

        Asserts on the allocator's own report, not on character counts of the
        assembled prompt: the earlier version of this test passed just as
        happily with the priorities reversed, because `max_share` alone (0.2 vs
        0.5) satisfied a `count("t") < count("c")` comparison, and the prompt
        template contains literal "t" and "c" of its own.
        """
        handler = _handler()

        # The 28,172-token budget this assertion was calibrated for: the two larger sections' shares fill it
        # exactly, so the trajectory has nothing left (the real budget is now the sent window, #22016).
        with (
            patch.object(ContextWindowManager, "get_prompt_budget", lambda self, model=None: 28_172),
            patch("chat_workflow.llm_handler.logger") as log,
        ):
            handler._build_full_prompt(_text(20_000, "k"), _text(20_000, "c"), "question", _text(20_000, "t"))

        [call] = [c for c in log.info.call_args_list if c.args and "#13640" in str(c.args[0])]
        dropped = call.args[6]
        assert "trajectory" in dropped, f"trajectory must be dropped first, got dropped={dropped!r}"
        assert "conversation" not in dropped, "conversation outranks trajectory and must survive it"


class TestMessageIsReservedNotTrimmed:
    def test_a_modest_message_does_not_evict_sections_that_fit_beside_it(self):
        """#13640 review B2: the message used to be entered as a trimmable peer.

        At priority 100 it won every contest, wiping knowledge, history and
        trajectory to make room for text that was then restored in full. With
        the message reserved out of the budget instead, sections that genuinely
        fit alongside it are kept.
        """
        handler = _handler()
        message = "what changed in the deploy?"

        prompt = handler._build_full_prompt("KB-KEEP", "HISTORY-KEEP", message, "TRAJ-KEEP")

        assert message in prompt
        assert "KB-KEEP" in prompt
        assert "HISTORY-KEEP" in prompt
        assert "TRAJ-KEEP" in prompt

    def test_a_message_larger_than_the_window_survives_and_is_reported_honestly(self):
        """When the message alone exhausts the budget there is genuinely no room
        for context — but the message is still never truncated, and the logged
        total is the real one rather than the budget the code aimed at."""
        handler = _handler()
        cwm = ContextWindowManager()
        huge_message = _text(50_000, "m")

        with patch("chat_workflow.llm_handler.logger") as log:
            prompt = handler._build_full_prompt("KB", "HISTORY", huge_message, "TRAJ")

        assert huge_message in prompt, "the user's own message is never truncated"
        assert cwm.estimate_tokens(prompt) >= 50_000

        [call] = [c for c in log.info.call_args_list if c.args and "#13640" in str(c.args[0])]
        assert call.args[2] >= 50_000, "reported total must include the message actually shipped"

    def test_reported_totals_include_the_message(self):
        """The logged number must be what was actually shipped."""
        handler = _handler()

        with patch("chat_workflow.llm_handler.logger") as log:
            handler._build_full_prompt(_text(20_000, "k"), _text(20_000, "c"), _text(500, "m"), _text(20_000, "t"))

        [call] = [c for c in log.info.call_args_list if c.args and "#13640" in str(c.args[0])]
        before, after, _budget, message_tokens = call.args[1], call.args[2], call.args[3], call.args[4]
        assert message_tokens == 500
        assert before >= 60_000 + 500
        assert after >= message_tokens, "the message is part of the shipped total"


class TestUnderBudgetUnchanged:
    def test_a_small_prompt_is_untouched(self):
        """AC: under-budget input passes through byte-identical."""
        handler = _handler()
        knowledge = "KB: the deploy ran at 09:00."
        conversation = "User: hi\nAssistant: hello"
        trajectory = "Past: similar deploy question"
        message = "what changed?"

        prompt = handler._build_full_prompt(knowledge, conversation, message, trajectory)

        assert knowledge in prompt
        assert conversation in prompt
        assert trajectory in prompt
        assert message in prompt


class TestNonFatal:
    def test_allocation_failure_falls_back_to_untrimmed_sections(self):
        """A budgeting error must never cost the user their turn."""
        handler = _handler()

        with patch("context_window_manager.ContextWindowManager") as cls:
            cls.side_effect = RuntimeError("config unreadable")
            prompt = handler._build_full_prompt("KB", "HISTORY", "MESSAGE", "TRAJ")

        assert "KB" in prompt
        assert "HISTORY" in prompt
        assert "MESSAGE" in prompt

    def test_trimming_is_logged_not_silent(self):
        """AC: what was lost is reportable, not silently dropped."""
        handler = _handler()

        with patch("chat_workflow.llm_handler.logger") as log:
            handler._build_full_prompt(_text(50_000, "k"), _text(50_000, "c"), "q", _text(50_000, "t"))

        messages = [str(c.args[0]) for c in log.info.call_args_list if c.args]
        assert any("#13640" in m and "trimmed" in m for m in messages), messages


class TestBudgetNeverExceedsTheDeclaredWindow:
    def test_a_model_declaring_less_than_the_sent_window_is_budgeted_to_its_own(self):
        """#22016: the sent num_ctx (8,192) must not lift the budget past a smaller declared window."""
        manager = ContextWindowManager()

        with patch.object(manager, "get_adaptive_context_length", return_value=4096):
            assert 0 < manager.get_prompt_budget(None) < 4096


# --- #23796: the budget never leaves a content-firewall frame open ---


async def _firewalled(text: str, source: ContentSource = ContentSource.RAG) -> str:
    """*text* as the real content firewall hands it on."""
    return (await get_content_firewall().inspect(text, source=source)).content


def _fitted_sections(budget: int, knowledge: str = "", trajectory: str = "") -> tuple[str, str]:
    """``(knowledge, trajectory)`` after the real allocator, at *budget* prompt tokens."""
    with patch.object(ContextWindowManager, "get_prompt_budget", lambda self, model=None: budget):
        fitted = _handler()._allocate_prompt_sections(knowledge, trajectory, "", "q", None)
    return fitted[0], fitted[1]


def _assert_whole_frame(section: str, framed: str) -> None:
    """*section* is *framed* with only its inner text shortened."""
    assert len(section) < len(framed)
    assert section.split("\n")[0] == framed.split("\n")[0]
    assert section.endswith(f"\n{firewall._UNTRUSTED_CLOSE}\n{firewall._SYSTEM_NOTE}")
    assert framed.startswith(section.split(f"\n{firewall._UNTRUSTED_CLOSE}")[0])


@pytest.mark.asyncio
async def test_a_trimmed_knowledge_section_keeps_its_markers_and_note():
    framed = await _firewalled("redis totals " * 1000)

    knowledge, _ = _fitted_sections(1000, knowledge=framed)

    _assert_whole_frame(knowledge, framed)
    assert "redis totals" in knowledge


@pytest.mark.asyncio
async def test_a_framed_trajectory_section_keeps_its_frame():
    """The allocator only: the text is framed here, and the chat's trajectory block has no frame yet (#23812)."""
    framed = await _firewalled("earlier answer " * 1000, ContentSource.UNKNOWN)

    _, trajectory = _fitted_sections(1000, trajectory=framed)

    _assert_whole_frame(trajectory, framed)
    assert "earlier answer" in trajectory


@pytest.mark.asyncio
async def test_a_section_with_no_room_for_its_frame_is_dropped_whole():
    framed = await _firewalled("redis totals " * 1000)

    assert _fitted_sections(40, knowledge=framed, trajectory=framed) == ("", "")


@pytest.mark.asyncio
async def test_a_trim_that_returns_too_much_cannot_leave_an_open_frame():
    framed = await _firewalled("redis totals " * 1000)
    section = ContextSection("knowledge", framed, trim=lambda content, max_chars: content)

    result = ContextWindowManager().allocate_sections([section], budget_tokens=200)

    _assert_whole_frame(result.sections[0].content, framed)
    assert len(result.sections[0].content) <= 200 * CHARS_PER_TOKEN


@pytest.mark.asyncio
async def test_text_around_several_frames_is_cut_and_each_kept_frame_stays_whole():
    first, second = await _firewalled("w " * 100), await _firewalled("z " * 100)
    noted = f"{first}\n{firewall._SANITIZED_NOTE}"
    content = f"before\n{noted}\nbetween\n{second}\nafter"

    into_second = firewall.trim_framed(content, content.index("z " * 100) + len(second) - 100)
    no_room_for_second = firewall.trim_framed(content, content.index("z " * 100))

    assert into_second.startswith(f"before\n{noted}\nbetween\n")
    assert into_second.endswith(f"\n{firewall._UNTRUSTED_CLOSE}\n{firewall._SYSTEM_NOTE}")
    assert 0 < into_second.count("z") < second.count("z")
    assert no_room_for_second == f"before\n{noted}\nbetween\n"
    assert firewall.trim_framed("plain text", 5) == "plain"


_OPENER = firewall._UNTRUSTED_OPEN.format(source="rag")
_CLOSER = f"\n{firewall._UNTRUSTED_CLOSE}\n{firewall._SYSTEM_NOTE}"
_HOSTILE_UNITS = {
    "openers without a closer": f"{_OPENER}\n",
    "partial openers": f"{_OPENER[:-3]}\n",
    "closers without an opener": f"{_CLOSER}\n",
    "partial opener then closer": f"{_OPENER[:-3]}{_CLOSER}\n",
    "whole frames": f"{_OPENER}\nx{_CLOSER}\n",
}


def _trim_seconds(unit: str, length: int) -> float:
    """CPU time to halve *length* characters of *unit* repeated: the best of three."""
    content = unit * (length // len(unit))
    times = []
    for _ in range(3):
        started = time.process_time()
        firewall.trim_framed(content, len(content) // 2)
        times.append(time.process_time() - started)
    return min(times)


@pytest.mark.parametrize("unit", _HOSTILE_UNITS.values(), ids=_HOSTILE_UNITS.keys())
def test_trimming_hostile_text_grows_with_its_length_not_its_square(unit):
    """Eight times the text: linear work costs about 8x, quadratic 64x. The floor absorbs timer noise."""
    small, large = _trim_seconds(unit, 10_000), _trim_seconds(unit, 80_000)

    assert large < 24 * max(small, 0.005), f"{small:.4f}s -> {large:.4f}s"
