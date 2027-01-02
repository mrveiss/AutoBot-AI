# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How one source's code index is laid out in Redis, and what a store failure is (#24409).

A file's entry is keyed by its ABSOLUTE path, so two indexed folders of one source never overwrite each
other, and a file under both is held once. Entries of the older, relative form are not read: a search of a
source that holds only those says the index has to be built again, and they expire on their own.

An element name maps to the set of files that declare it; the places themselves are read from each file's
current entry, so a re-index replaces them and a renamed or removed declaration is not found.
"""

import asyncio
import glob
import json
import os
from typing import Any, Awaitable, Dict, List, Mapping

from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_utils import decode_redis_value
from constants.ttl_constants import TTL_24_HOURS

logger = get_logger(__name__)

#: Written into every index record; a record without it belongs to the older key form and is indexed again.
KEY_FORMAT = 2


class CodeIndexError(RuntimeError):
    """The index could not be built or read: a failure, never an empty result. Its text holds no path."""


class CodeIndexStale(CodeIndexError):
    """The source has no index in the current form; only an index run can change that."""


class CodeNotIndexed(CodeIndexStale):
    """The source was never indexed."""


INDEX_TO_BE_REBUILT = "The code index has to be built again"
NOT_INDEXED = "The code of this source has not been indexed"


def file_key(scope: str, path: str) -> str:
    return f"{scope}file:{path}"


def file_key_pattern(scope: str, root: str | None = None) -> str:
    """Every file entry of the scope; with ``root``, only those under that folder."""
    if root is None:
        return f"{scope}file:/*"
    folder = glob.escape(root.rstrip(os.sep).replace("\\", "\\\\"))  # a folder name is no pattern
    return f"{scope}file:{folder}{os.sep}*"


def language_key(scope: str, language: str) -> str:
    """The set of one language's files; its members are absolute paths."""
    return f"{scope}language:{language}"


def language_key_pattern(scope: str) -> str:
    return f"{scope}language:*"


def element_key(scope: str, element_type: str, name: str) -> str:
    """The set of files that declare ``name``."""
    return f"{scope}element_files:{element_type}:{name}"


def _parsed(raw: Any) -> Dict[str, Any]:
    """A stored JSON object; empty for a missing or unreadable one."""
    try:
        data = json.loads(raw) if raw is not None else {}
    except (TypeError, ValueError) as exc:
        logger.error("Unreadable code index value: %s", exc)
        return {}
    return data if isinstance(data, dict) else {}


def _forget_elements(client: Any, scope: str, path: str) -> None:
    """Take a file out of the sets its present entry put it in."""
    for element_type, element_list in _parsed(client.get(file_key(scope, path))).get("elements", {}).items():
        for element in element_list:
            client.srem(element_key(scope, element_type, element["name"]), path)


def store_file_entry(client: Any, scope: str, entry: Mapping[str, Any]) -> None:
    """Write one file's entry, its language membership and its elements."""
    path = os.path.join(entry["root_path"], entry["file_path"])
    _forget_elements(client, scope, path)
    client.setex(file_key(scope, path), TTL_24_HOURS, json.dumps(entry))
    members = language_key(scope, entry["language"])
    client.sadd(members, path)
    client.expire(members, TTL_24_HOURS)
    for element_type, element_list in entry["elements"].items():
        for element in element_list:
            declared_in = element_key(scope, element_type, element["name"])
            client.sadd(declared_in, path)
            client.expire(declared_in, TTL_24_HOURS)


def remove_file_entry(client: Any, scope: str, path: str, language: str) -> None:
    """Forget a file that no longer has anything to index."""
    _forget_elements(client, scope, path)
    client.delete(file_key(scope, path))
    client.srem(language_key(scope, language), path)


def current_record(client: Any, index_key: str) -> Dict[str, Any]:
    """What the last index run recorded under ``index_key``; empty if there is none in the current form."""
    data = _parsed(client.get(index_key))
    return data if data.get("key_format") == KEY_FORMAT else {}


async def from_store(request: Awaitable[Any]) -> Any:
    """Await one store request; any failure of it is a failed index, never an empty answer."""
    try:
        return await request
    except Exception as exc:
        logger.error("Code index store request failed: %s", type(exc).__name__)
        raise CodeIndexError("The code index could not be read") from exc


def _element_places(
    client: Any, scope: str, element_type: str, name: str, language: str | None, limit: int
) -> List[Dict[str, Any]]:
    places: List[Dict[str, Any]] = []
    for path in sorted(decode_redis_value(m) for m in client.smembers(element_key(scope, element_type, name))):
        entry = _parsed(client.get(file_key(scope, path)))
        if not entry or not os.path.exists(path):  # expired, or the file is gone
            continue
        if language and entry["language"] != language:  # before the limit, or others would fill it
            continue
        places.extend(
            {
                "file_path": entry["file_path"],
                "root_path": entry["root_path"],
                "line_number": element.get("line_number", 0),
                "context": element.get("context", ""),
            }
            for element in entry["elements"].get(element_type, [])
            if element["name"] == name
        )
        if len(places) >= limit:
            break
    return places[:limit]


async def element_entries(
    client: Any, scope: str, element_type: str, name: str, language: str | None, limit: int
) -> List[Dict[str, Any]]:
    """Where ``name`` is declared as ``element_type``, from the files' current entries."""
    return await from_store(asyncio.to_thread(_element_places, client, scope, element_type, name, language, limit))
