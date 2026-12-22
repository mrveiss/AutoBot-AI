# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The real-torch job installs every requirements-ci file that declares the conftest import closure (#23520).

autobot-backend/conftest.py real-loads llm_shared modules whose imports reach bcrypt, jwt, redis and sqlalchemy.
The job used to add one requirements file per failure (security for bcrypt, then storage for sqlalchemy); this
pins the whole set so the next missing package is found here, not in a red run.
"""

import re

import pytest
import yaml
from repo_tests._paths import repo_root

_WORKFLOW = repo_root() / ".github/workflows/llm-optimization-real-torch.yml"
# distribution name -> the module the closure imports (autobot_shared/auth/jwt_core.py, redis_client.py, models/*.py, ...)
_CLOSURE = (
    "fastapi",
    "pydantic",
    "starlette",
    "aiofiles",
    "aiohttp",
    "requests",
    "prometheus-client",
    "bcrypt",
    "pyjwt",
    "redis",
    "sqlalchemy",
    "pyyaml",
)


def _installed_files() -> set:
    steps = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["real-torch"]["steps"]
    (install,) = [s for s in steps if s.get("name") == "Install backend test dependencies"]
    return set(re.findall(r"-r (\S+)", install["run"]))


@pytest.mark.parametrize("dist", _CLOSURE)
def test_a_file_declaring_each_closure_package_is_installed(dist: str) -> None:
    declaring = {
        f"requirements-ci/{p.name}"
        for p in (repo_root() / "requirements-ci").glob("*.txt")
        if re.search(rf"^{re.escape(dist)}\b", p.read_text(encoding="utf-8"), re.M | re.I)
    }
    assert declaring, f"no requirements-ci file declares {dist}"
    assert declaring & _installed_files(), f"{dist} is declared only in {sorted(declaring)}; the job installs none"
