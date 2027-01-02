# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The last finished result of every Codebase Analytics analysis, kept per source (#20491).

One compressed Redis entry for each source and :class:`AnalysisSection`. A finished run replaces
it and renews its retention; a run that fails or does not finish writes nothing. A result above
``LAST_RESULT_MAX_BYTES`` is replaced by a marker, so a reader learns that the latest finished
run was too large to keep. Writing never fails the analysis; reading tells "none" from
"could not read". The kept copy quotes the scanned source with its credentials masked. A source that
no longer exists gets nothing, and a write that takes too long is given up.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from autobot_shared.env_utils import env_float_clamped, env_int_clamped
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_async_redis_client
from autobot_shared.secret_redaction import (
    REDACTED_PLACEHOLDER,
    MatchPolicy,
    is_credential_entry,
    redact_content,
    redact_source_literals,
    redact_text,
)
from autobot_shared.source_id import source_scoped_prefix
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
#: The longest one write (the existence check, the connection, the store) may take.
LAST_RESULT_WRITE_TIMEOUT_SECONDS = env_float_clamped(
    "AUTOBOT_LAST_ANALYSIS_RESULT_WRITE_TIMEOUT_SECONDS", 5.0, 0.1, 60.0, positive_finite=True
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


#: The two lines of the config-duplicates report that give a value and the field that holds it.
_REPORT_BLOCK = "\nValue: "
_REPORT_FIELD_RE = re.compile(r"\(dataclass (\w+)\)")


def _names_a_secret(name: Any, value: Any, policy: MatchPolicy = MatchPolicy.SOURCE_LITERAL) -> bool:
    return isinstance(name, str) and is_credential_entry(name, value, policy)


def _contexts(entry: dict) -> list[str]:
    """The quoted contexts of every place a config-duplicate entry lists."""
    places = [place for key in ("sources", "duplicates", "locations") for place in _as_list(entry.get(key))]
    return [str(place.get("context", "")) for place in places if isinstance(place, dict)]


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _entry_is_secret(entry: dict, copy: dict) -> bool:
    """Whether the value of one finding is a credential: by its name, or because its own quote masked it."""
    value = entry.get("value", entry.get("default_value"))
    if _names_a_secret(entry.get("variable_name"), value, MatchPolicy.BROAD):
        return True
    if _names_a_secret(entry.get("env_var_name"), value):
        return True
    fields = [context.removeprefix("dataclass ") for context in _contexts(entry) if context.startswith("dataclass ")]
    if any(_names_a_secret(field, value) for field in fields):
        return True
    if not isinstance(value, str) or not value:
        return False
    quotes = ("context", "current_usage")
    return any(str(entry.get(key, "")).count(value) > str(copy.get(key, "")).count(value) for key in quotes)


def _masked_entry(entry: dict, hidden: set[str]) -> dict:
    copy = {key: _masked(item, hidden, key) for key, item in entry.items()}
    if not _entry_is_secret(entry, copy):
        return copy
    hidden.update(item for key in ("value", "default_value") if isinstance(item := entry.get(key), str) and item)
    secret = [key for key in ("value", "default_value") if copy.get(key)]
    if entry.get("variable_name"):
        secret += [key for key in ("context", "current_usage") if copy.get(key)]
    return {**copy, **dict.fromkeys(secret, REDACTED_PLACEHOLDER)}


def _masked_report(report: str, hidden: set[str]) -> str:
    """The config-duplicates report without the values held by a field with a credential name."""
    blocks = report.split(_REPORT_BLOCK)
    for index in range(1, len(blocks)):
        if not any(_names_a_secret(name, "set") for name in _REPORT_FIELD_RE.findall(blocks[index])):
            continue
        head, newline, rest = blocks[index].partition("\n")
        literal, _, count = head.rpartition(" (")
        if literal[:1] in ("'", '"'):
            hidden.add(ast.literal_eval(literal))
        blocks[index] = f"'{REDACTED_PLACEHOLDER}' ({count}{newline}{rest}"
    return _REPORT_BLOCK.join(blocks)


def _masked(value: Any, hidden: set[str], field: str = "") -> Any:
    """A copy of *value* without the credentials that its quotes of the source hold.

    *hidden* collects the values found to be credentials, for :func:`_hide`.
    """
    if isinstance(value, dict):
        return _masked_entry(value, hidden)
    if isinstance(value, (list, tuple)):
        return [_masked(item, hidden, field) for item in value]
    if isinstance(value, str) and field in _SOURCE_TEXT_FIELDS:
        text = _masked_report(value, hidden) if field == "report" else value
        return redact_content(redact_text(redact_source_literals(text)))
    return value


def _hide(value: Any, hidden: set[str], field: str = "") -> Any:
    """Mask a credential wherever else the result gives it as a value, as a recommendation's default does."""
    if isinstance(value, dict):
        return {key: _hide(item, hidden, key) for key, item in value.items()}
    if isinstance(value, list):
        return [_hide(item, hidden, field) for item in value]
    if field in ("value", "default_value") and isinstance(value, str) and value in hidden:
        return REDACTED_PLACEHOLDER
    return value


def _kept_copy(payload: dict) -> dict:
    hidden: set[str] = set()
    copy = _masked(payload, hidden)
    return _hide(copy, hidden)


def _encode(payload: dict, completed_at: str, commit: str | None) -> tuple[bytes, int]:
    """The stored bytes and the size of the JSON they came from; an oversized result becomes a marker."""
    envelope = {"completed_at": completed_at, "commit": commit, "result": _kept_copy(payload)}
    raw = json.dumps(envelope).encode("utf-8")
    size = len(raw)
    if size > LAST_RESULT_MAX_BYTES:
        raw = json.dumps({**envelope, "result": None}).encode("utf-8")
    return zlib.compress(raw), size


def _decode(raw: bytes) -> StoredResult:
    envelope = json.loads(zlib.decompress(raw).decode("utf-8"))
    return StoredResult(envelope["completed_at"], envelope["commit"], envelope["result"])


async def _write(section: AnalysisSection, source_id: str, blob: bytes) -> None:
    from api.source_scope import source_is_gone  # lazy: the registry is reached through the layer above

    if await source_is_gone(source_id):
        logger.info("Source %s no longer exists: its %s result is not kept", source_id, section.value)
        return
    await (await _redis()).set(_key(source_id, section), blob, ex=LAST_RESULT_TTL_SECONDS)


async def remember_result(
    section: AnalysisSection,
    source_id: str | None,
    payload: dict,
    *,
    completed_at: str | None = None,
    commit: str | None = None,
) -> None:
    """Keep *payload* as the last finished result of *section*; never raises. No source, nothing kept.

    Awaited: the caller goes on once the copy is encoded and written, or the write is given up.
    """
    if not source_id:
        return
    try:
        finished = completed_at or datetime.now(tz=timezone.utc).isoformat()
        blob, size = await asyncio.to_thread(_encode, payload, finished, commit)
        if size > LAST_RESULT_MAX_BYTES:
            logger.warning("The %s result of source %s is too large to keep (%d bytes)", section.value, source_id, size)
        await asyncio.wait_for(_write(section, source_id, blob), timeout=LAST_RESULT_WRITE_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.warning("Could not keep the %s result of source %s: %s", section.value, source_id, type(exc).__name__)


async def names_whole_root(path: str, root: str) -> bool:
    """Whether a requested scan *path* is the source's whole *root*, not a part of it."""
    return await asyncio.to_thread(os.path.realpath, path) == await asyncio.to_thread(os.path.realpath, root)


async def covers_whole_source(run: dict, scan_dir: str, root: str) -> bool:
    """Whether a pattern run reads the source's whole *root* with no detector off."""
    every = all(value for name, value in run.items() if name.startswith("enable_"))
    return bool(root) and every and await names_whole_root(scan_dir, root)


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
