# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Runtime proof, run INSIDE the backend container, that the backend and the SLM share one JWT secret (#19368).

Fed on stdin by hardened-smoke-test.yml. It uses the backend's own functions, not a copy of them:
``_get_slm_signing_secret`` and ``_mint_service_jwt`` from ``services.slm_client``, and the same
``connect_no_redirect`` handshake the SLM client makes on ``/api/ws/events``, the one SLM route the backend's
service token is accepted on (the REST routes refuse a purpose-bound token). Checks, exit 1 on the first failure:

1. the signing secret equals the mounted file's content and differs from AUTOBOT_JWT_SECRET (the file wins);
2. a service token minted with it keeps the socket open (the SLM verified it);
3. a token signed with a wrong key is closed with code 4001.

Only booleans and close codes are written, never a secret or a token.
"""

import asyncio
import hashlib
import os
import secrets
import sys
from pathlib import Path

from websockets.exceptions import ConnectionClosed

from autobot_shared.slm_rest_url import rest_url
from autobot_shared.ws_no_redirect import connect_no_redirect
from services.slm_client import DEFAULT_SLM_URL, _get_slm_signing_secret, _mint_service_jwt

_WS_PATH = "/api/ws/events"
_IDLE_SECONDS = 3.0
_BAD_TOKEN_CLOSE = 4001
_ABNORMAL_CLOSE = 1006  # no close frame arrived: never a pass


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _say(message: str) -> None:
    sys.stdout.write(message + "\n")


def _fail(message: str) -> None:
    _say("FAIL: " + message)
    sys.exit(1)


async def _close_code(token: str) -> int | None:
    """The close code the SLM answers *token* with, or None only when the socket stays open.

    Open means idle for ``_IDLE_SECONDS`` or a message arrived; a close without a close frame is 1006.
    """
    url = rest_url(DEFAULT_SLM_URL, _WS_PATH).replace("http", "ws", 1)
    async with connect_no_redirect(url, subprotocols=["bearer", token], open_timeout=30) as ws:
        try:
            await asyncio.wait_for(ws.recv(), _IDLE_SECONDS)
            return None  # a message arrived: the SLM accepted the token
        except asyncio.TimeoutError:
            return None
        except ConnectionClosed as exc:
            return exc.rcvd.code if exc.rcvd else _ABNORMAL_CLOSE
    return _ABNORMAL_CLOSE


def _check_file_beats_env() -> str:
    secret = _get_slm_signing_secret() or ""
    file_value = Path(os.environ["AUTOBOT_JWT_SECRET_FILE"]).read_text(encoding="utf-8").strip()
    env_value = os.environ.get("AUTOBOT_JWT_SECRET", "")
    if _digest(secret) != _digest(file_value):
        _fail("the backend signing secret is not the mounted secret file")
    if _digest(env_value) == _digest(file_value):
        _fail("AUTOBOT_JWT_SECRET equals the file, so this run cannot show the file wins")
    _say("OK backend signing secret is the mounted file, not AUTOBOT_JWT_SECRET")
    return secret


async def main() -> None:
    secret = _check_file_beats_env()
    good = await _close_code(_mint_service_jwt(secret))
    if good is not None:
        _fail(f"the SLM closed a correctly signed service token with code {good}")
    _say("OK SLM accepted the backend's service token")
    bad = await _close_code(_mint_service_jwt("wrong-" + secrets.token_hex(16)))
    if bad != _BAD_TOKEN_CLOSE:
        _fail(f"a token signed with a wrong key got close code {bad}, expected {_BAD_TOKEN_CLOSE}")
    _say("OK SLM closed a wrong-key token with 4001")


asyncio.run(main())
