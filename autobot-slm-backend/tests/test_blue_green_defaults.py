# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Keep blue-green request and database defaults aligned (#23540)."""

from pathlib import Path

import pytest

from testkit.module_stubs import StubSet


@pytest.fixture(scope="module")
def blue_green_models():
    """Load real models in isolation from the SLM conftest stubs."""
    modules = StubSet()
    try:
        modules.evict("models")
        modules.evict("sqlalchemy", only_stubs=True)
        modules.import_real("sqlalchemy.orm")
        root = Path(__file__).resolve().parents[1] / "models"
        modules.install_package("models", root)
        database = modules.import_real("models.database")
        schemas = modules.import_real("models.schemas")
        defaults = modules.import_real("models.blue_green_defaults")
        yield database.BlueGreenDeployment, schemas.BlueGreenCreate, defaults
    finally:
        modules.restore()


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
