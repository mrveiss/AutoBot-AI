# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""CORS exposes the headers cross-origin frontends read: ETag (#18482), realtime voice (#17736), not-stored (#23753)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from autobot_shared.knowledge_headers import NOT_INDEXED_REASON_HEADER
from autobot_shared.realtime_headers import REALTIME_PROVIDER_HEADER, REALTIME_SESSION_ID_HEADER
from autobot_shared.settings_version import ETAG_HEADER
from initialization.middleware import configure_cors

_ORIGIN = "https://frontend.example.test"


@pytest.mark.parametrize(
    "header", [ETAG_HEADER, REALTIME_SESSION_ID_HEADER, REALTIME_PROVIDER_HEADER, NOT_INDEXED_REASON_HEADER]
)
def test_cross_origin_reply_exposes_header(header):
    app = FastAPI()

    @app.get("/probe")
    def probe():
        return {"ok": True}

    configure_cors(app, allow_origins=[_ORIGIN])
    resp = TestClient(app).get("/probe", headers={"Origin": _ORIGIN})
    exposed = resp.headers.get("access-control-expose-headers", "")
    assert header.lower() in [name.strip().lower() for name in exposed.split(",")]
