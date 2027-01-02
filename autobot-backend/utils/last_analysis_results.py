# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The last finished result of every Codebase Analytics analysis, kept per source (#20491).

One compressed Redis entry for each source and :class:`AnalysisSection`. A finished run replaces
it and renews its retention; a run that fails or does not finish writes nothing. A result above
``LAST_RESULT_MAX_BYTES`` is replaced by a marker, so a reader learns that the latest finished
run was too large to keep. Writing never fails the analysis; reading tells "none" from
"could not read". The kept copy quotes the scanned source with its credentials masked.
"""

from __future__ import annotations

import asyncio
import json
import os
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from api.source_scope import source_scoped_prefix
from autobot_shared.env_utils import env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.secret_redaction import (
    REDACTED_PLACEHOLDER,
    MatchPolicy,
    is_credential_field,
    redact_content,
    redact_text,
)
from autobot_shared.ssot_constants import TTL_1_HOUR, TTL_90_DAYS, TTL_365_DAYS

logger = get_logger(__name__)

RESULT_PREFIX = "analysis_last:"
LAST_RESULT_TTL_SECONDS = env_int_clamped(
    "AUTOBOT_LAST_ANALYSIS_RESULT_TTL_SECONDS", TTL_90_DAYS, TTL_1_HOUR, TTL_365_DAYS
)
#: Size of the JSON before compression.
LAST_RESULT_MAX_BYTES = env_int_clamped(
    "AUTOBOT_LAST_ANALYSIS_RESULT_MAX_BYTES", 32 * 1024 * 1024, 1024, 256 * 1024 * 1024
)


#: Fields of a result that quote the scanned source. Credentials in them are masked in the kept copy.
_SOURCE_TEXT_FIELDS = frozenset(
    {
        "canonical_code",
        "code_snippet",
        "context",
        "current_code",
        "current_usage",
        "default_value",
        "optimized_code",
        "report",
        "representative_code",
        "value",
    }
)


class AnalysisSection(str, Enum):
    """Every analysis whose result is kept; the only place that lists them."""

    DEPENDENCIES = "dependencies"
    IMPORT_TREE = "import_tree"
    DUPLICATES = "duplicates"
    PATTERN_SUMMARY = "pattern_summary"
    BUG_PREDICTION = "bug_prediction"
    SECURITY_SCORE = "security_score"
    CALL_GRAPH = "call_graph"
    SECURITY_FINDINGS = "security_findings"
    PERFORMANCE_FINDINGS = "performance_findings"
    REDIS_FINDINGS = "redis_findings"
    API_ENDPOINTS = "api_endpoints"
    ENVIRONMENT = "environment"
    OWNERSHIP = "ownership"
    CONFIG_DUPLICATES = "config_duplicates"
    HEALTH_SCORE = "health_score"
    PERFORMANCE_SCORE = "performance_score"
    REDIS_HEALTH_SCORE = "redis_health_score"
    QUALITY_SCORE = "quality_score"


@dataclass(frozen=True)
class StoredResult:
    """One kept run. ``result`` is None when the run's result was too large to keep."""

    completed_at: str | None
    commit: str | None
    result: dict[str, Any] | None


class LastResultUnreadable(RuntimeError):
    """The store could not be read: not the same as there being no result."""


def _key(source_id: str, section: AnalysisSection) -> str:
    return f"{source_scoped_prefix(RESULT_PREFIX, source_id)}{section.value}"


async def _redis() -> Any:
    """The binary client of the analytics Redis; raises when there is no connection."""
    redis = await get_async_redis_client(database="analytics", decode_responses=False)
    if redis is None:
        raise ConnectionError("no connection to the analytics Redis")
    return redis


def _masked(value: Any, field: str = "") -> Any:
    """A copy of *value* without the credentials that its quotes of the source hold."""
    if isinstance(value, dict):
        copy = {key: _masked(item, key) for key, item in value.items()}
        name = value.get("variable_name")
        if isinstance(name, str) and is_credential_field(name, MatchPolicy.BROAD):
            copy.update({key: REDACTED_PLACEHOLDER for key in ("value", "context", "current_usage") if copy.get(key)})
        return copy
    if isinstance(value, (list, tuple)):
        return [_masked(item, field) for item in value]
    if isinstance(value, str) and field in _SOURCE_TEXT_FIELDS:
        return redact_content(redact_text(value))
    return value


def _encode(payload: dict, completed_at: str, commit: str | None) -> tuple[bytes, int]:
    """The stored bytes and the size of the JSON they came from; an oversized result becomes a marker."""
    envelope = {"completed_at": completed_at, "commit": commit, "result": _masked(payload)}
    raw = json.dumps(envelope).encode("utf-8")
    size = len(raw)
    if size > LAST_RESULT_MAX_BYTES:
        raw = json.dumps({**envelope, "result": None}).encode("utf-8")
    return zlib.compress(raw), size


def _decode(raw: bytes) -> StoredResult:
    envelope = json.loads(zlib.decompress(raw).decode("utf-8"))
    return StoredResult(envelope["completed_at"], envelope["commit"], envelope["result"])


async def remember_result(
    section: AnalysisSection,
    source_id: str | None,
    payload: dict,
    *,
    completed_at: str | None = None,
    commit: str | None = None,
) -> None:
    """Keep *payload* as the last finished result of *section*; never raises. No source, nothing kept."""
    if not source_id:
        return
    try:
        finished = completed_at or datetime.now(tz=timezone.utc).isoformat()
        blob, size = await asyncio.to_thread(_encode, payload, finished, commit)
        if size > LAST_RESULT_MAX_BYTES:
            logger.warning("The %s result of source %s is too large to keep (%d bytes)", section.value, source_id, size)
        await (await _redis()).set(_key(source_id, section), blob, ex=LAST_RESULT_TTL_SECONDS)
    except Exception as exc:
        logger.warning("Could not keep the %s result of source %s: %s", section.value, source_id, type(exc).__name__)


def names_whole_root(path: str, root: str) -> bool:
    """Whether a requested scan *path* is the source's whole *root*, not a part of it."""
    return os.path.realpath(path) == os.path.realpath(root)


async def remember_unfiltered(section: AnalysisSection, source_id: str, payload: dict, *filters: Any) -> None:
    """:func:`remember_result` for a request that may narrow its answer: kept only when no filter is set."""
    if not any(filters):
        await remember_result(section, source_id, payload)


async def last_analysis_result(section: AnalysisSection, source_id: str) -> StoredResult | None:
    """The kept run of *section*, or None when there is none; raises :class:`LastResultUnreadable`."""
    try:
        raw = await (await _redis()).get(_key(source_id, section))
        return None if raw is None else await asyncio.to_thread(_decode, raw)
    except Exception as exc:
        logger.warning("Could not read the %s result of source %s: %s", section.value, source_id, type(exc).__name__)
        raise LastResultUnreadable("the last result could not be read") from exc


async def forget_source(source_id: str) -> None:
    """Remove the kept results of a source that a person removed; never raises."""
    try:
        keys = [_key(source_id, section) for section in AnalysisSection]
        await (await _redis()).delete(*keys)
    except Exception as exc:
        logger.warning("Could not remove the kept results of source %s: %s", source_id, type(exc).__name__)
