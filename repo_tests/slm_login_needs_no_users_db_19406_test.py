# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM owns the first login, so nothing but the two user routers reaches autobot_users (#19406).

``docker-smoke-test.yml`` proves it live on a compose stack. That job runs only for Docker paths,
so this keeps the boundary on every PR: a login or startup path that imports the engine fails here.
Startup and ``/health`` may only ask whether that database answers (#23431), through functions that never raise.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._tracked import tracked_paths_under

from autobot_shared.testfile_names import is_test_filename

SLM = repo_root() / "autobot-slm-backend"
USERS_DB_ACCESS = re.compile(r"\bget_autobot_(?:db|session|session_maker|engine)\b")
USERS_DB_CHECK = re.compile(r"\b(?:verify_autobot_users_database|users_databases_health|health_check_autobot)\b")
ALLOWED = {"user_management/database.py", "api/autobot_users.py", "api/autobot_teams.py"}
REPORT_ONLY = {"user_management/database.py", "main.py", "api/health.py"}


def _is_test(relative: str) -> bool:
    return relative.startswith("tests/") or is_test_filename(relative, include_js=False, include_conftest=False)


def users_db_readers(sources: dict[str, str], access: re.Pattern[str] = USERS_DB_ACCESS) -> set[str]:
    return {path for path, text in sources.items() if access.search(text)}


def _source_paths(root: Path) -> list[str]:
    """Non-test SLM python, relative to the repository root as a reach declaration's scope is."""
    base = root / SLM.name
    return sorted(
        path.relative_to(root).as_posix()
        for path in tracked_paths_under(base, "*.py")
        if not _is_test(path.relative_to(base).as_posix())
    )


REACH = declare(
    "slm-users-db-scan",
    discover=_source_paths,
    what="non-test SLM python source",
    roots=(SLM.name,),
    # Exact pin (#22887): #22848's 15-shim deletion (PR #22849) landed with growth=15; the base is now 342.
)


def _sources() -> dict[str, str]:
    paths = {path.relative_to(SLM).as_posix(): path for path in tracked_paths_under(SLM, "*.py")}
    return {name: path.read_text(encoding="utf-8") for name, path in paths.items() if not _is_test(name)}


def test_only_the_user_routers_reach_autobot_users() -> None:
    sources = _sources()
    REACH.completed(list(sources))
    assert users_db_readers(sources) == ALLOWED
    assert users_db_readers(sources, USERS_DB_CHECK) == REPORT_ONLY


def test_a_login_path_that_reaches_it_is_caught_and_a_slm_session_is_not() -> None:
    planted = {
        "api/auth.py": "from user_management.database import get_autobot_db\n",
        "api/nodes.py": "from user_management.database import get_slm_db\n",
    }
    assert users_db_readers(planted) == {"api/auth.py"}
