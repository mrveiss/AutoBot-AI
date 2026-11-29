# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Pins the one print_step output and that script_utils reuses it (#22560)."""

import pytest

from autobot_shared import script_output


@pytest.mark.parametrize(
    "status,symbol",
    [("info", "📋"), ("success", "✅"), ("warning", "⚠️"), ("error", "❌"), ("running", "🔄"), ("bogus", "📋")],
)
def test_print_step_output(capsys, status, symbol):
    script_output.print_step("Doing it", status)
    assert capsys.readouterr().out == f"{symbol} Doing it\n"


def test_default_status_is_info(capsys):
    script_output.print_step("x")
    assert capsys.readouterr().out == "📋 x\n"
