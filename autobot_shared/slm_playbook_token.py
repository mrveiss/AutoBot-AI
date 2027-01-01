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
from autobot_shared.env_utils import env_as_set, parse_int_or_default
from autobot_shared.secret_file import (
    SLM_ENV_FILE_CANDIDATES,
    SLM_KEYS_FILE,
    SecretFileError,
    read_persisted_keys,
    read_secret_file,
)
from autobot_shared.ssot_constants import TTL_1_MINUTE, TTL_5_MINUTES, TTL_10_MINUTES

#: The ``token_type`` claim, which makes it purpose-bound for ``is_purpose_bound`` too.
TOKEN_TYPE = "slm_playbook"  # nosec B105  # a claim's value, not a credential
#: Who the token is, in ``sub`` and in the audit trail: a service, never a person.
SUBJECT = "service:slm-playbook"
SERVICE_NAME = "slm-playbook"

_KEY_LABEL = b"autobot/slm-playbook-token/v1"
#: The SLM's code, installed beside this package: its unit's working directory.
_SLM_BACKEND_DIR = Path(__file__).parents[1] / "autobot-slm-backend"


def token_ttl_seconds(values: Mapping[str, str]) -> int:
    """How long a token lives, by the SLM's settings in *values*, kept between one and ten minutes."""
    name = "SLM_PLAYBOOK_TOKEN_TTL_SECONDS"
    ttl = parse_int_or_default(name, values.get(name), TTL_5_MINUTES)
    return min(max(ttl, TTL_1_MINUTE), TTL_10_MINUTES)


def _signing_key(slm_secret: str) -> str:
    return hmac.new(slm_secret.encode("utf-8"), _KEY_LABEL, hashlib.sha256).hexdigest()


def mint_token(slm_secret: str, ttl_seconds: int = TTL_5_MINUTES) -> str:
    """One new token signed for *slm_secret*, the SLM's signing secret."""
    claims = {"sub": SUBJECT, "service": SERVICE_NAME, "token_type": TOKEN_TYPE, "jti": secrets.token_urlsafe(16)}
    return encode_jwt(claims, secret=_signing_key(slm_secret), expires_delta=timedelta(seconds=ttl_seconds))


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


def load_slm_settings(secrets_file: Path) -> Dict[str, str]:
    """What the SLM's settings see: its env files, the environment over them, and *secrets_file* on top.

    *secrets_file* is what its unit loads into the environment. A file this user cannot read is skipped,
    as the SLM's settings skip it. A variable that is set but empty overrides the env files, as it does there.
    """
    values: Dict[str, str] = {}
    for name in SLM_ENV_FILE_CANDIDATES:
        path = _SLM_BACKEND_DIR / name  # an absolute name stays as it is
        if os.access(path, os.R_OK):
            values.update(parse_env_file(path))
    environment = {
        "SLM_JWT_SECRET_FILE": env_as_set("SLM_JWT_SECRET_FILE"),
        "SLM_SECRET_KEY": env_as_set("SLM_SECRET_KEY"),
        "SLM_DATA_DIR": env_as_set("SLM_DATA_DIR"),
        "SLM_PLAYBOOK_TOKEN_TTL_SECONDS": env_as_set("SLM_PLAYBOOK_TOKEN_TTL_SECONDS"),
    }
    values.update({name: value for name, value in environment.items() if value is not None})
    if os.access(secrets_file, os.R_OK):
        values.update(parse_env_file(secrets_file))
    return values


def resolve_slm_secret(values: Mapping[str, str]) -> str:
    """The signing secret in the SLM's own order: the secret FILE, the variable, the persisted key.

    ``""`` when there is none. Nothing is ever generated here: only the SLM creates its key.
    """
    path = (values.get("SLM_JWT_SECRET_FILE") or "").strip()
    if path:
        return read_secret_file("SLM_JWT_SECRET_FILE", path)
    configured = values.get("SLM_SECRET_KEY") or ""
    if configured:
        # Signed with exactly as written, as the SLM verifies. A blank one signs nothing.
        return configured if configured.strip() else ""
    # "data" is the SLM's own default. A relative directory, an empty one too, is under its working directory.
    data_dir = _SLM_BACKEND_DIR / values.get("SLM_DATA_DIR", "data")
    return read_persisted_keys(data_dir / SLM_KEYS_FILE).get("SLM_SECRET_KEY", "")


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Print one token; 1, with a text that holds no value, when there is no secret to sign with."""
    parser = argparse.ArgumentParser(description="A short-lived SLM service token for a playbook (#20248)")
    parser.add_argument("--secrets-file", type=Path, required=True)
    args = parser.parse_args(argv)
    token = None
    # shared loggers print to stdout, which the caller reads
    with contextlib.suppress(EnvFileUnreadable, SecretFileError), contextlib.redirect_stdout(sys.stderr):
        values = load_slm_settings(args.secrets_file)
        slm_secret = resolve_slm_secret(values)
        token = mint_token(slm_secret, token_ttl_seconds(values)) if slm_secret else None
    if token is None:
        sys.stderr.write("no SLM signing secret is readable here, so no playbook token was made (#20248)\n")
        return 1
    sys.stdout.write(token + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
