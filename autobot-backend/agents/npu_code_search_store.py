# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How one source's code index is laid out in Redis, and what a store failure is (#24409).

A file's entry is keyed by its ABSOLUTE path, so two indexed folders of one source never overwrite each
other, and a file under both is held once. Entries of the older, relative form are not read; the deletes
of a whole source still remove them, and they expire on their own.
"""

import asyncio
import json
import os
from typing import Any, Awaitable, Dict, List, Mapping

from autobot_shared.logging_manager import get_logger
from constants.ttl_constants import TTL_24_HOURS

logger = get_logger(__name__)

#: Written into every index record; a record without it belongs to the older key form and is indexed again.
KEY_FORMAT = 2


class CodeIndexError(RuntimeError):
    """The index could not be built or read: a failure, never an empty result. Its text holds no path."""


def file_key(scope: str, path: str) -> str:
    return f"{scope}file:{path}"


def file_key_pattern(scope: str) -> str:
    return f"{scope}file:/*"


def language_key(scope: str, language: str) -> str:
    """The set of one language's files; its members are absolute paths."""
    return f"{scope}language:{language}"


def language_key_pattern(scope: str) -> str:
    return f"{scope}language:*"


def store_file_entry(client: Any, scope: str, entry: Mapping[str, Any]) -> None:
    """Write one file's entry, its language membership and its elements."""
    path = os.path.join(entry["root_path"], entry["file_path"])
    client.setex(file_key(scope, path), TTL_24_HOURS, json.dumps(entry))
    members = language_key(scope, entry["language"])
    client.sadd(members, path)
    client.expire(members, TTL_24_HOURS)
    for element_type, element_list in entry["elements"].items():
        for element in element_list:
            element_key = f"{scope}element:{element_type}:{element['name']}"
            element_data = {
                "file_path": entry["file_path"],
                "root_path": entry["root_path"],
                "line_number": element.get("line_number", 0),
                "context": element.get("context", ""),
            }
            client.lpush(element_key, json.dumps(element_data))
            client.expire(element_key, TTL_24_HOURS)


def remove_file_entry(client: Any, scope: str, path: str, language: str) -> None:
    """Forget a file that no longer has anything to index."""
    client.delete(file_key(scope, path))
    client.srem(language_key(scope, language), path)


def current_record(client: Any, index_key: str) -> Dict[str, Any]:
    """What the last index run recorded under ``index_key``; empty if there is none in the current form."""
    raw = client.get(index_key)
    try:
        data = json.loads(raw) if raw is not None else {}
    except (TypeError, ValueError) as exc:
        logger.error("Unreadable code index record: %s", exc)
        return {}
    return data if isinstance(data, dict) and data.get("key_format") == KEY_FORMAT else {}


async def from_store(request: Awaitable[Any]) -> Any:
    """Await one store request; any failure of it is a failed index, never an empty answer."""
    try:
        return await request
    except Exception as exc:
        logger.error("Code index store request failed: %s", type(exc).__name__)
        raise CodeIndexError("The code index could not be read") from exc


async def element_entries(client: Any, key: str, limit: int) -> List[Any]:
    """The stored places of one element name."""
    return await from_store(asyncio.to_thread(lambda: client.lrange(key, 0, limit)))
