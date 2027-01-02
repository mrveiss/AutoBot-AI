# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A frozen unconnected-code entry follows its moved file, and brings nothing else with it (#14822)."""

from repo_tests import _unconnected_code as uc
from repo_tests._paths import repo_root

_OLD = "route:autobot-backend/plugin_manager.py:GET /x"
_NEW = "route:autobot-backend/api/plugins.py:GET /x"


def test_an_entry_is_matched_under_the_path_its_file_moved_to() -> None:
    assert uc.with_moves({_OLD: "#10603"}, repo_root()) == {_OLD, _NEW}


def test_nothing_follows_while_the_old_file_is_still_there(tmp_path) -> None:
    old = tmp_path / "autobot-backend" / "plugin_manager.py"
    old.parent.mkdir(parents=True)
    old.write_text("", encoding="utf-8")
    assert uc.with_moves({_OLD: "#10603"}, tmp_path) == {_OLD}
