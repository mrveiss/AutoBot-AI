# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one version token for optimistic concurrency on settings writes (#18493).

A settings read returns ``ETag: "<token>"``; a write that sends ``If-Match`` with a
token other than the current one is stale, and answers 409 without changing anything.
The token is a content hash, so it needs no extra column or counter: the backend
hashes the config it serves, the SLM hashes the row it serves, and both compare with
:func:`ensure_version_matches`. A write with no ``If-Match`` is unconditional, so a
client that has not adopted the header keeps its old behaviour.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Optional

from fastapi import HTTPException, Request, Response

ETAG_HEADER = "ETag"
IF_MATCH_HEADER = "If-Match"
#: ``code`` of the 409 body; the settings UIs key their reload prompt on it.
STALE_VERSION_CODE = "settings_version_conflict"
_ANY_VERSION = "*"


class StaleSettingsVersion(Exception):
    """The caller's ``If-Match`` token is not the current version (#18493)."""

    def __init__(self, current: str):
        super().__init__("settings were changed by someone else")
        self.current = current


def compute_settings_version(data: Any) -> str:
    """Content hash of ``data``: stable across dict key order, changes with any value."""
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def format_etag(version: str) -> str:
    """The strong-ETag header value for ``version``."""
    return f'"{version}"'


def parse_if_match(header_value: Optional[str]) -> Optional[str]:
    """The bare token in an ``If-Match`` value, ``*`` for any version, ``None`` when absent."""
    if header_value is None or not header_value.strip():
        return None
    token = header_value.strip()
    if token.startswith("W/"):
        token = token[2:]
    return token.strip('"')


def ensure_version_matches(expected: Optional[str], current: str) -> None:
    """Raise :class:`StaleSettingsVersion` unless ``expected`` is absent, ``*`` or ``current``."""
    if expected is None or expected == _ANY_VERSION or expected == current:
        return
    raise StaleSettingsVersion(current)


def stale_version_detail(current: str) -> dict:
    """The 409 body: a machine ``code`` for the UI and the current token to reload against."""
    return {"code": STALE_VERSION_CODE, "message": "Settings were changed by someone else", "version": current}


def expected_version(request: Request) -> Optional[str]:
    """The version the caller read, from its ``If-Match`` header; ``None`` for an unconditional write."""
    return parse_if_match(request.headers.get(IF_MATCH_HEADER))


def stale_conflict(exc: StaleSettingsVersion) -> HTTPException:
    """The 409 a stale write answers with: the body names the current version, the header carries it as ``ETag``."""
    return HTTPException(
        status_code=409, detail=stale_version_detail(exc.current), headers={ETAG_HEADER: format_etag(exc.current)}
    )


def publish_version(response: Response, version: str) -> None:
    """Return ``version`` as the response's ``ETag``, for the caller's next ``If-Match``."""
    response.headers[ETAG_HEADER] = format_etag(version)


def refuse_versioned_write_to_missing_row(request: Request) -> None:
    """409 for a write whose ``If-Match`` names a row that no longer exists: it was deleted since the read (#22424).

    Creating it again would undo the deletion the caller has not seen.
    """
    if expected_version(request) is not None:
        raise HTTPException(status_code=409, detail=stale_version_detail(""))


async def require_current_row_version(db: Any, row: Any, request: Request, version_of: Callable[[Any], str]) -> None:
    """With ``If-Match``: lock the row so a concurrent writer waits, then refuse a stale version.

    Re-reading under the lock sees what the writer ahead of us committed, so the compare fails and
    nothing is written. Without ``If-Match`` the write stays unconditional. ``db`` is an async
    SQLAlchemy session; ``version_of`` maps the row to its token.
    """
    expected = expected_version(request)
    if expected is None:
        return
    await db.refresh(row, with_for_update=True)
    try:
        ensure_version_matches(expected, version_of(row))
    except StaleSettingsVersion as exc:
        await db.rollback()  # release the row lock
        raise stale_conflict(exc) from exc
