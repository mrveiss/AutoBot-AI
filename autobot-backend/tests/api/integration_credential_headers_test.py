# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Integration routes take credentials from headers, never the query string (#22637)."""

import pytest

from api import (
    integration_cicd,
    integration_github,
    integration_monitoring,
    integration_project_management,
    integration_version_control,
)
from api.integration_credential_headers import (
    HEADER_API_KEY,
    HEADER_APP_KEY,
    HEADER_CREDENTIALS,
    HEADER_PAT,
)

CREDENTIAL_NAMES = {"token", "api_key", "app_key", "credentials", "api_secret", "password"}
ROUTERS = [
    integration_cicd.router,
    integration_github.router,
    integration_monitoring.router,
    integration_project_management.router,
    integration_version_control.router,
]


def _dependants():
    for router in ROUTERS:
        for route in router.routes:
            yield route.path, route.dependant


@pytest.mark.parametrize("path,dependant", list(_dependants()))
def test_no_credential_in_query_string(path, dependant):
    query_names = {p.name for p in dependant.query_params}
    assert not (query_names & CREDENTIAL_NAMES), path


def test_credentials_are_header_parameters():
    header_aliases = set()
    for _path, dependant in _dependants():
        header_aliases.update(p.alias for p in dependant.header_params)
    expected = {HEADER_PAT, HEADER_API_KEY, HEADER_APP_KEY, HEADER_CREDENTIALS}
    assert expected <= header_aliases
