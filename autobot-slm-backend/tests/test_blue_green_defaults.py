# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Keep blue-green request and database defaults aligned (#23540)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "api"))
from _real_orm_import import SLM_ROOT, import_modules_with_real_orm  # noqa: E402

_LOAD_BY_PATH = (
    "models.blue_green_defaults",
    "models.schemas_blue_green",
    "models.database",
    "models.schemas",
)


@pytest.fixture(scope="module")
def blue_green_models():
    """The real ORM model, request schema and defaults module, held by reference.

    The root conftest binds ``models`` and ``sqlalchemy`` to stubs, so the shared helper loads each real file and
    restores ``sys.modules`` before returning; nothing outlives the call (#23540).
    """
    defaults, _, database, schemas = import_modules_with_real_orm(
        import_names=(),
        path_loaded={name: SLM_ROOT.joinpath(*name.split(".")).with_suffix(".py") for name in _LOAD_BY_PATH},
    )
    return database.BlueGreenDeployment, schemas.BlueGreenCreate, defaults


@pytest.mark.parametrize(
    ("field", "constant"),
    [
        ("health_check_interval", "DEFAULT_HEALTH_CHECK_INTERVAL"),
        ("health_check_timeout", "DEFAULT_HEALTH_CHECK_TIMEOUT"),
        ("post_deploy_monitor_duration", "DEFAULT_POST_DEPLOY_MONITOR_DURATION"),
        ("health_failure_threshold", "DEFAULT_HEALTH_FAILURE_THRESHOLD"),
    ],
)
def test_blue_green_defaults_share_one_home(blue_green_models, field: str, constant: str) -> None:
    deployment, request, defaults = blue_green_models
    expected = getattr(defaults, constant)
    assert deployment.__table__.c[field].default.arg == expected
    assert request.model_fields[field].default == expected
