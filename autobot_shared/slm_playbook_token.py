# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The short-lived service token the SLM's playbooks call the SLM with (#20248).

The token is signed with a key derived from the SLM's signing secret, so no new secret is stored and
no verifier of a person's session can read it: to every one of them it is a bad signature. Which
routes accept it is the SLM's decision (``services/playbook_access.py``).

``python -m autobot_shared.slm_playbook_token --secrets-file <file>`` prints one token, for the
playbooks to run on the SLM (``_shared/tasks/slm_api_auth.yml``). No token or key is ever logged, and
neither travels on a command line. At import this module needs only what every SLM install has.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import os
import secrets
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

from autobot_shared.auth.jwt_core import decode_jwt_claims_unverified, decode_jwt_or_none, encode_jwt
from autobot_shared.env_file import EnvFileUnreadable, parse_env_file
from autobot_shared.env_utils import env_int_clamped, env_str
from autobot_shared.secret_file import SecretFileError, read_secret_file
from autobot_shared.ssot_constants import TTL_1_MINUTE, TTL_5_MINUTES, TTL_10_MINUTES

#: The ``token_type`` claim, which makes it purpose-bound for ``is_purpose_bound`` too.
TOKEN_TYPE = "slm_playbook"  # nosec B105  # a claim's value, not a credential
#: Who the token is, in ``sub`` and in the audit trail: a service, never a person.
SUBJECT = "service:slm-playbook"
SERVICE_NAME = "slm-playbook"

_KEY_LABEL = b"autobot/slm-playbook-token/v1"


def token_ttl_seconds() -> int:
    """How long a token lives. A playbook mints one right before the requests that use it."""
    return env_int_clamped("SLM_PLAYBOOK_TOKEN_TTL_SECONDS", TTL_5_MINUTES, TTL_1_MINUTE, TTL_10_MINUTES)


def _signing_key(slm_secret: str) -> str:
    return hmac.new(slm_secret.encode("utf-8"), _KEY_LABEL, hashlib.sha256).hexdigest()


def mint_token(slm_secret: str) -> str:
    """One new token signed for *slm_secret*, the SLM's signing secret."""
    claims = {"sub": SUBJECT, "service": SERVICE_NAME, "token_type": TOKEN_TYPE, "jti": secrets.token_urlsafe(16)}
    return encode_jwt(claims, secret=_signing_key(slm_secret), expires_delta=timedelta(seconds=token_ttl_seconds()))


def verified_claims(token: str, slm_secret: str) -> Optional[Dict[str, Any]]:
    """The claims of a genuine, unexpired playbook token, else ``None``.

    Any other token is passed over without a word: this runs on every request of every person too.
    """
    try:
        if decode_jwt_claims_unverified(token).get("token_type") != TOKEN_TYPE:
            return None
    except ValueError:
        return None
    if not slm_secret:
        return None
    claims = decode_jwt_or_none(token, _signing_key(slm_secret))
    if not claims or claims.get("sub") != SUBJECT or "exp" not in claims:
        return None
    return claims


def _secret_in(values: Mapping[str, str]) -> str:
    """The signing secret as the SLM's own settings pick it: the secret FILE wins over the variable."""
    path = (values.get("SLM_JWT_SECRET_FILE") or "").strip()
    if path:
        return read_secret_file("SLM_JWT_SECRET_FILE", path)
    return (values.get("SLM_SECRET_KEY") or "").strip()


def load_slm_secret(secrets_file: Path) -> str:
    """The SLM's signing secret: what its unit loads from *secrets_file*, on top of the environment."""
    values = {name: env_str(name, "") for name in ("SLM_JWT_SECRET_FILE", "SLM_SECRET_KEY")}
    if os.access(secrets_file, os.R_OK):
        values.update(parse_env_file(secrets_file))
    return _secret_in(values)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Print one token; 1, with a text that holds no value, when there is no secret to sign with."""
    parser = argparse.ArgumentParser(description="A short-lived SLM service token for a playbook (#20248)")
    parser.add_argument("--secrets-file", type=Path, required=True)
    args = parser.parse_args(argv)
    token = None
    # shared loggers print to stdout, which the caller reads
    with contextlib.suppress(EnvFileUnreadable, SecretFileError), contextlib.redirect_stdout(sys.stderr):
        slm_secret = load_slm_secret(args.secrets_file)
        token = mint_token(slm_secret) if slm_secret else None
    if token is None:
        sys.stderr.write("no SLM signing secret is readable here, so no playbook token was made (#20248)\n")
        return 1
    sys.stdout.write(token + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
