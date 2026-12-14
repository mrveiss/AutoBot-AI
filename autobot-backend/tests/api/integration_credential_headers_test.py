# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Integration routes take credentials from headers, never the query string (#22637)."""

import pytest

from api import (
    integration_cicd,
    integration_cloud,
    integration_communication,
    integration_database,
    integration_github,
    integration_microsoft365,
    integration_monitoring,
    integration_project_management,
    integration_version_control,
)
from api.integration_credential_headers import (
    HEADER_API_KEY,
    HEADER_APP_KEY,
    HEADER_CREDENTIAL_REF,
    HEADER_PAT,
)

CREDENTIAL_NAMES = {
    "token",
    "api_key",
    "app_key",
    "credentials",
    "api_secret",
    "client_secret",
    "secret",
    "password",
}
ROUTERS = [
    integration_cicd.router,
    integration_cloud.router,
    integration_communication.router,
    integration_database.router,
    integration_github.router,
    integration_microsoft365.router,
    integration_monitoring.router,
    integration_project_management.router,
    integration_version_control.router,
]


def _dependants():
    for router in ROUTERS:
        for route in router.routes:
            yield route.path, route.dependant


def _params(dependant, kind: str):
    """``kind`` params of a dependant and every sub-dependency: the credential-ref header lives in one (#22637)."""
    yield from getattr(dependant, kind)
    for sub in dependant.dependencies:
        yield from _params(sub, kind)


@pytest.mark.parametrize("path,dependant", list(_dependants()))
def test_no_credential_in_query_string(path, dependant):
    query_names = {p.name for p in _params(dependant, "query_params")}
    assert not (query_names & CREDENTIAL_NAMES), path


def test_credentials_are_header_parameters():
    header_aliases = set()
    for _path, dependant in _dependants():
        header_aliases.update(p.alias for p in _params(dependant, "header_params"))
    expected = {
        HEADER_PAT,
        HEADER_API_KEY,
        HEADER_APP_KEY,
        HEADER_CREDENTIAL_REF,
    }
    assert expected <= header_aliases


def test_every_integration_router_is_listed():
    """A new integration_*.py router must be added to ROUTERS, not skipped."""
    import importlib
    from pathlib import Path

    stems = sorted(p.stem for p in Path(integration_cicd.__file__).parent.glob("integration_*.py"))
    on_disk = []
    for stem in stems:
        module = importlib.import_module(f"api.{stem}")
        if hasattr(module, "router"):
            on_disk.append(module.router)
    assert {id(r) for r in on_disk} <= {id(r) for r in ROUTERS}
