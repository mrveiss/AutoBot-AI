# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CORS exposes the settings ETag to cross-origin frontends (#18482)."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.settings_version import ETAG_HEADER
from initialization.middleware import configure_cors

_ORIGIN = "https://frontend.example.test"


def test_cross_origin_get_exposes_etag():
    app = FastAPI()

    @app.get("/probe")
    def probe():
        return {"ok": True}

    configure_cors(app, allow_origins=[_ORIGIN])
    resp = TestClient(app).get("/probe", headers={"Origin": _ORIGIN})
    exposed = resp.headers.get("access-control-expose-headers", "")
    assert ETAG_HEADER.lower() in exposed.lower()
