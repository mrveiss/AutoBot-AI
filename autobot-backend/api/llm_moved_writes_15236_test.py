# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The writes ``api/llm.py`` no longer takes name a route that is served (#15236)."""

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import embeddings
from api import llm as llm_api
from auth_middleware import check_admin_permission

_SLM_CONTRACT = Path(__file__).resolve().parents[2] / "autobot-slm-frontend" / "src" / "types" / "generated" / "api.ts"


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    app.include_router(llm_api.router, prefix="/api/llm")
    app.dependency_overrides[check_admin_permission] = lambda: True
    return TestClient(app)


@pytest.mark.parametrize(
    "route, redirect",
    [
        ("config", "/api/settings/admin/llm"),
        ("provider", "/api/settings/admin/llm"),
        ("embedding", "/api/embeddings/switch"),
    ],
)
def test_a_refused_write_names_where_the_setting_is_changed(client, route, redirect):
    answer = client.post(f"/api/llm/{route}", json={})

    assert answer.status_code == 410
    assert answer.json()["redirect"] == redirect
    assert redirect in answer.json()["detail"]


def test_the_named_routes_are_served():
    contract = _SLM_CONTRACT.read_text(encoding="utf-8")
    assert f'"{llm_api.SLM_LLM_SETTINGS_ROUTE}": {{' in contract
    assert '"/api/slm/config": {' not in contract  # control: the path named before is not in it

    served = {f"/api/embeddings{route.path}" for route in embeddings.router.routes if "POST" in route.methods}
    assert llm_api.EMBEDDING_SWITCH_ROUTE in served
