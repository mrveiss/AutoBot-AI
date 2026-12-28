#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22560: the backend's print_step is the shared one, not a re-declared copy."""

from autobot_shared import script_output
from utils import script_utils


def test_module_print_step_is_the_shared_function():
    assert script_utils.print_step is script_output.print_step


def test_script_formatter_print_step_is_the_shared_function():
    assert script_utils.ScriptFormatter.print_step is script_output.print_step
