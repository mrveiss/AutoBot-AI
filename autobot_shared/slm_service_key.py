# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM's one signing key for the backend's internal routes (#20750).

The backend's service-auth middleware admits ``/api/internal/...`` only with an HMAC signature, and no
installer or updater ever gave the SLM a key to sign with. The key lives in two places: the SLM's
secrets file (``SLM_SERVICE_KEY``), which signs, and Redis, where the backend looks it up.

``ensure`` (installer and builtin updater, on the SLM) creates it only when BOTH places are confirmed
empty, puts the same key back when the Redis copy expired, and renews the expiry when both hold the
same key. Every other state is reported and nothing is changed: replacing a stored credential needs a
person's approval (#17038). ``sign`` prints the headers of one request, for the playbooks.

No key, signature or header is ever logged. At import this module needs the standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Mapping, Optional, Sequence

from autobot_shared.env_file import EnvFileUnreadable, parse_env_file, parse_env_text
from autobot_shared.env_utils import env_str
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.security.constant_time import secure_compare
from autobot_shared.service_signing import service_key_name, sign_request

SERVICE_ID_ENV = "SLM_SERVICE_ID"
SERVICE_KEY_ENV = "SLM_SERVICE_KEY"  # pragma: allowlist secret -- a variable's name
SECRETS_FILE_ENV = "SLM_SECRETS_FILE"  # pragma: allowlist secret -- a variable's name
DEFAULT_SERVICE_ID = "slm-backend"

CREATED = "created"
PUT_BACK = "put_back"
RENEWED = "renewed"
ONLY_IN_REDIS = "only_in_redis"
DIFFERENT = "different"
FILE_UNREADABLE = "file_unreadable"
REDIS_UNREADABLE = "redis_unreadable"
FILE_NOT_PRIVATE = "file_not_private"

#: Characters of a key this module creates: 256 bits in hex.
_KEY_LENGTH = 64

#: A comment as long as the line of such a key: it holds the place in the file while Redis is asked.
_RESERVED_LINE = b"#" * (len(SERVICE_KEY_ENV) + 1 + _KEY_LENGTH) + b"\n"

_NOTHING_CHANGED = "Nothing was changed; replacing a stored key needs a person's approval (#17038)."

#: What the update summary says for each outcome. Fixed texts: none can carry a value.
REPORTS = {
    CREATED: "created; the SLM can now sign its requests to the backend",
    PUT_BACK: "the copy in Redis was gone; the SLM's same key was put back",
    RENEWED: "in place on both sides; its expiry was renewed",
    ONLY_IN_REDIS: f"FINDING #20750: Redis holds a key for the SLM, but its secrets file has none. {_NOTHING_CHANGED}",
    DIFFERENT: f"FINDING #20750: the SLM's key and the one in Redis differ. {_NOTHING_CHANGED}",
    FILE_UNREADABLE: "FINDING #20750: the SLM's secrets file could not be read or written, so the SLM has no key.",
    REDIS_UNREADABLE: "FINDING #20750: Redis could not be read, so no key was created: one may exist.",
    FILE_NOT_PRIVATE: "FINDING #20750: every user of the machine can open the SLM's secrets file; no key was written.",
}


class SigningKeyMissing(Exception):
    """There is no key to sign with. The request must not be sent: it is never sent unsigned."""

    def __init__(self) -> None:
        super().__init__("the SLM has no service key to sign with; the next update creates or reports it (#20750)")


def _key_in(values: Mapping[str, str]) -> str:
    """The signing key among parsed env *values*, ``""`` when none; an ``export`` line counts as a key."""
    return (values.get(SERVICE_KEY_ENV) or values.get(f"export {SERVICE_KEY_ENV}") or "").strip()


def service_id() -> str:
    """The id the SLM signs as."""
    return env_str(SERVICE_ID_ENV, DEFAULT_SERVICE_ID).strip()


def service_key() -> str:
    """The SLM's signing key, ``""`` when there is none.

    The process environment first, then the secrets file it was started from: a key created while the
    SLM runs works without restarting it.
    """
    key = env_str(SERVICE_KEY_ENV, "").strip()
    path = env_str(SECRETS_FILE_ENV, "").strip()
    if key or not path:
        return key
    try:
        return _key_in(parse_env_file(Path(path)))
    except EnvFileUnreadable:
        return ""  # the caller refuses with SigningKeyMissing


def signed_headers(method: str, path: str) -> Dict[str, str]:
    """The service-auth headers for one request; raises :class:`SigningKeyMissing` when there is no key."""
    key = service_key()
    if not key:
        raise SigningKeyMissing()
    return sign_request(service_id(), key, method.upper(), path, int(time.time()))


class _RedisUnreadable(Exception):
    """Redis did not answer, so what it holds is unknown -- never "none"."""


def _ask(command: Callable[..., Any], *args: Any, **options: Any) -> Any:
    """One Redis command; any failure (connection, login, circuit breaker) is the one exception above."""
    try:
        return command(*args, **options)
    except Exception:  # its text can carry the arguments, so nothing of it is kept
        raise _RedisUnreadable() from None


def _stored_key(redis: Any, name: str) -> str:
    return (decode_redis_value(_ask(redis.get, name)) or "").strip()


def _write_at(handle: BinaryIO, offset: int, data: bytes) -> None:
    handle.seek(offset)
    handle.write(data)
    handle.flush()
    os.fsync(handle.fileno())


def _reserve_line(handle: BinaryIO, raw: bytes) -> int:
    """Append a comment as long as the key's line and return where it starts.

    In place, so the file's owner and rights stay what they are. Done before Redis is written: a full disk
    or a read-only file fails here, while neither side has a key, and not after Redis got one.
    """
    lead = b"" if not raw or raw.endswith(b"\n") else b"\n"
    _write_at(handle, len(raw), lead + _RESERVED_LINE)
    return len(raw) + len(lead)


def _from(handle: BinaryIO, offset: int) -> bytes:
    """What the file holds from *offset* on now: not through *handle*'s buffer, which misses other writers."""
    return os.pread(handle.fileno(), os.fstat(handle.fileno()).st_size, offset)


def _fill_line(handle: BinaryIO, line_at: int, line: bytes) -> None:
    """Put *line* where the reserved comment stands; whatever another program added after it meanwhile stays."""
    rest, spare = _from(handle, line_at), len(_RESERVED_LINE) - len(line)
    if rest == _RESERVED_LINE:
        _write_at(handle, line_at, line)
        handle.truncate(line_at + len(line))  # another writer's key may be shorter than the reserved line
    elif rest.startswith(_RESERVED_LINE) and spare >= 0:
        _write_at(handle, line_at, line + (b"#" * (spare - 1) + b"\n" if spare else b""))
    else:
        lead = b"" if rest.endswith(b"\n") else b"\n"
        _write_at(handle, line_at + len(rest), lead + line)


def _set_if_absent(redis: Any, name: str, key: str, ttl: int) -> str:
    """What Redis holds after a write that never overwrites; ``""`` when it cannot be told.

    A confirmed write needs no second look: a failing read would leave our own key in Redis only. A lost
    write, or one whose answer never came, is read back.
    """
    with contextlib.suppress(_RedisUnreadable):
        if _ask(redis.set, name, key, nx=True, ex=ttl):
            return key
    with contextlib.suppress(_RedisUnreadable):
        return _stored_key(redis, name)
    return ""


def _create(handle: BinaryIO, raw: bytes, redis: Any, name: str, ttl: int) -> str:
    """A new key, in Redis first; the file then takes what Redis holds, whoever's write won."""
    line_at = _reserve_line(handle, raw)
    stored = _set_if_absent(redis, name, secrets.token_hex(_KEY_LENGTH // 2), ttl)
    if not stored:
        if _from(handle, line_at) == _RESERVED_LINE:  # else something was added since, and the comment stays
            handle.truncate(len(raw))
        return REDIS_UNREADABLE
    _fill_line(handle, line_at, f"{SERVICE_KEY_ENV}={stored}\n".encode("utf-8"))
    return CREATED


def _reconcile(handle: BinaryIO, redis: Any, name: str, ttl: int) -> str:
    """Decide and apply for the open, locked secrets file; see the module docstring for the rule."""
    raw = handle.read()
    own = _key_in(parse_env_text(raw.decode("utf-8")))
    stored = _stored_key(redis, name)
    if not own:
        return ONLY_IN_REDIS if stored else _create(handle, raw, redis, name, ttl)
    if stored and not secure_compare(stored, own):
        return DIFFERENT
    if stored and _ask(redis.expire, name, ttl):
        return RENEWED
    stored = _set_if_absent(redis, name, own, ttl)  # gone, or expired just now: the same key goes back
    if not stored:
        return REDIS_UNREADABLE
    return PUT_BACK if secure_compare(stored, own) else DIFFERENT


def ensure_key(secrets_file: Path, redis: Optional[Any], service: str, ttl: int) -> str:
    """Make both places hold the same key where that replaces nothing; returns the outcome's name."""
    import fcntl  # POSIX only, as the SLM is; the signing half stays importable anywhere

    if redis is None:
        return REDIS_UNREADABLE
    try:
        with secrets_file.open("r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)  # two runs at once: the second sees what the first wrote
            if stat.S_IMODE(os.fstat(handle.fileno()).st_mode) & stat.S_IRWXO:
                return FILE_NOT_PRIVATE
            if not os.path.samestat(os.fstat(handle.fileno()), secrets_file.stat()):
                return FILE_UNREADABLE  # replaced while we waited for the lock: this is the old file
            return _reconcile(handle, redis, service_key_name(service), ttl)
    except _RedisUnreadable:
        return REDIS_UNREADABLE
    except (OSError, UnicodeDecodeError):  # never its text: a decode error quotes the file
        return FILE_UNREADABLE


def ensure_from_file(secrets_file: Path) -> str:
    """:func:`ensure_key` with the Redis the SLM itself uses; a failure to reach it is an outcome."""
    from autobot_shared.redis_client import get_redis_client
    from autobot_shared.ssot_constants import TTL_90_DAYS

    try:
        redis = _ask(get_redis_client, database="main")
    except _RedisUnreadable:
        return REDIS_UNREADABLE
    return ensure_key(secrets_file, redis, service_id(), TTL_90_DAYS)


def _arguments(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="The SLM's signing key for the backend's internal routes (#20750)")
    parser.add_argument("--secrets-file", type=Path, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("ensure", help="create, put back or renew the key; report every other state")
    sign = commands.add_parser("sign", help="print one request's headers as JSON")
    sign.add_argument("method")
    sign.add_argument("path")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """``ensure`` prints its outcome and report, ``sign`` the headers; 1 when there is nothing to sign with."""
    args = _arguments(argv)
    try:
        # What the SLM's unit loads: its Redis login and service id, on top of what the caller set.
        values = parse_env_file(args.secrets_file)
        os.environ.update(values)
        if _key_in(values):  # also from an `export` line, which `ensure` counts as a key
            os.environ[SERVICE_KEY_ENV] = _key_in(values)
    except EnvFileUnreadable:
        if args.command == "sign":
            return 1
    if args.command == "ensure":
        with contextlib.redirect_stdout(sys.stderr):  # the shared loggers print INFO to stdout; the caller parses it
            outcome = ensure_from_file(args.secrets_file)
        sys.stdout.write(json.dumps({"outcome": outcome, "report": REPORTS[outcome]}) + "\n")
        return 0
    try:
        sys.stdout.write(json.dumps(signed_headers(args.method, args.path)) + "\n")
    except SigningKeyMissing as missing:
        sys.stderr.write(f"{missing}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
