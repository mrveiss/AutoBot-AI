# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The vault client sends the internal key through the one reader, and never as an empty header (#23533).

The suite stubs ``vault_client`` in ``sys.modules``, so ``_auth_headers`` is compiled from source.
"""

import ast
from pathlib import Path
from types import SimpleNamespace

from autobot_shared import node_proxy

_SOURCE = Path(__file__).resolve().parents[1] / "user_management" / "services" / "vault_client.py"


def _auth_headers():
    fn = next(
        n for n in ast.parse(_SOURCE.read_text(encoding="utf-8")).body if getattr(n, "name", "") == "_auth_headers"
    )
    ns = {
        "node_proxy": node_proxy,
        "sign_request": lambda *args: {"X-Service-Signature": "hmac"},
        "time": SimpleNamespace(time=lambda: 0.0),
        "_SERVICE_ID": "svc",
        "_SERVICE_KEY": "k",
    }
    exec(compile(ast.Module([fn], []), "vault_client.py", "exec"), ns)
    return ns["_auth_headers"]


def test_the_internal_key_rides_in_the_header_from_the_shared_reader(monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "k")
    assert _auth_headers()("GET", "/p") == {"X-Internal-API-Key": "k"}


def test_no_key_falls_back_to_hmac_and_sends_no_empty_header(monkeypatch):
    monkeypatch.setenv("AUTOBOT_INTERNAL_API_KEY", "")
    headers = _auth_headers()("GET", "/p")
    assert "X-Internal-API-Key" not in headers and headers == {"X-Service-Signature": "hmac"}
