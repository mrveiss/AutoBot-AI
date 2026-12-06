# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#22744 -- a locale-inputs.txt entry must be a safe repo-relative path, in Python and in the shell reader.

One case table drives both validators (``services.slm_locale_inputs.validate_locale_input`` and
``locale_input_valid`` in ``autobot-slm-frontend/scripts/locale-inputs-lib.sh``), so they cannot drift apart.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.slm_locale_inputs import read_slm_locale_inputs, validate_locale_input  # noqa: E402

_LIB = Path(__file__).resolve().parents[3] / "autobot-slm-frontend" / "scripts" / "locale-inputs-lib.sh"
_VALID = ["scripts/lift_locale_translations.py", "autobot-frontend/src/i18n/locales/", ".hidden/x", "a..b/c"]
_INVALID = ["", ".", "..", "../x", "a/../b", "a/..", "./a", "a/./b", "a/.", "/etc/passwd", "-rf", "-"]


@pytest.mark.parametrize("entry", _VALID)
def test_python_accepts_safe_entry(entry):
    assert validate_locale_input(entry) == entry


@pytest.mark.parametrize("entry", _INVALID)
def test_python_rejects_unsafe_entry(entry):
    with pytest.raises(ValueError):
        validate_locale_input(entry)


@pytest.mark.parametrize("entry", _VALID + _INVALID)
def test_shell_validator_agrees_with_python(entry):
    proc = subprocess.run(
        ["sh", "-c", '. "$1" && locale_input_valid "$2"', "sh", str(_LIB), entry], check=False, capture_output=True
    )
    assert (proc.returncode == 0) == (entry in _VALID)


def test_reader_rejects_a_bad_declaration(tmp_path):
    decl = tmp_path / "autobot-slm-frontend" / "scripts" / "locale-inputs.txt"
    decl.parent.mkdir(parents=True)
    decl.write_text("# c\nok/path/\n../escape\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_slm_locale_inputs(str(tmp_path))
