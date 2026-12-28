# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A module imported again for one test is not left behind for the next one (#16562)."""

import importlib
import sys

import pytest

import autobot_shared
from autobot_shared import jina_parser
from autobot_shared.testkit.module_loader import reimport_source, reimporting

_NAME = "autobot_shared.jina_parser"


def _is_back() -> bool:
    return sys.modules[_NAME] is jina_parser and autobot_shared.jina_parser is jina_parser


def test_the_loaded_module_is_back_in_both_places_after_a_fresh_import() -> None:
    with reimporting(_NAME):
        assert importlib.import_module(_NAME) is not jina_parser
        assert autobot_shared.jina_parser is not jina_parser

    assert _is_back()


def test_the_loaded_module_is_back_when_the_block_raises() -> None:
    with pytest.raises(LookupError):
        with reimporting(_NAME):
            importlib.import_module(_NAME)
            raise LookupError

    assert _is_back()


def test_the_source_is_read_from_a_fresh_import() -> None:
    assert "def parse_jina_output" in reimport_source(_NAME)
    assert _is_back()
