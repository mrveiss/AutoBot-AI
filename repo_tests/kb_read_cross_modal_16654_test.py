# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#16654: the KB read guard sees ``cross_modal_search``, and counts it filtered only with a principal."""

from repo_tests.kb_read_visibility_guard_test import kb_reads

_CALL = "async def f(search_engine):\n    return await search_engine.cross_modal_search('q', 'text'{extra})\n"


def test_a_cross_modal_search_without_a_principal_is_unfiltered():
    assert kb_reads(_CALL.format(extra="")) == [("f", 2, False)]


def test_a_cross_modal_search_with_a_principal_is_filtered():
    assert kb_reads(_CALL.format(extra=", principal=p")) == [("f", 2, True)]
