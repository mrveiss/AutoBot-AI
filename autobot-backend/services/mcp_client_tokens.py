# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The stored records of the MCP client tokens (#6453, #22818, #22437). Token secrets are stored as a digest.

Redis layout (database ``main``)::

    mcp:token:by_digest:{digest}  JSON record {token_id, scopes, label, created_at, last_used, minted_by}
    mcp:token:id:{token_id}       "sha256:{digest}", to find the record for the list and for a revoke
    mcp:tokens:index              set of token ids; a token that is not in it is refused

A token in the older form has its record under ``mcp:token:by_secret:{secret}`` and the secret under its id, and
no ``minted_by``. It keeps working as it is. Nothing here changes its form except :func:`rekey_token`, which only
the approved action calls (``services/mcp_token_rekey_action.py``, #17038).

Every function takes the caller's Redis client and raises the class of error it raises: a caller that cannot read
refuses.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Literal

from redis.exceptions import RedisError, WatchError

from autobot_shared.content_digest import content_digest
from autobot_shared.redis_utils import decode_redis_value

#: The scope whose tools check the person who minted the token (#22437).
CODE_SCOPE = "code"
_INDEX_KEY = "mcp:tokens:index"
#: Marks the value under a token id as a digest. An older value is a bare secret, which never holds a colon.
_DIGEST_MARK = "sha256:"
#: A record that is in use changes while it is re-keyed; each change is one more try.
_REKEY_TRIES = 5


def _digest_record_key(digest: str) -> str:
    return f"mcp:token:by_digest:{digest}"


def _old_record_key(secret: str) -> str:
    return f"mcp:token:by_secret:{secret}"


def _id_key(token_id: str) -> str:
    return f"mcp:token:id:{token_id}"


@contextmanager
def _no_command_in_errors() -> Iterator[None]:
    """A Redis error keeps its class and loses its text, which can quote the command and so an older record key."""
    try:
        yield
    except RedisError as exc:
        exc.args = (f"the MCP client token store answered with {type(exc).__name__}",)
        raise exc from None


async def store_token(redis: Any, secret: str, record: dict[str, Any]) -> None:
    """Store the *record* of a new token under the digest of its *secret*; the secret itself is not stored."""
    digest = content_digest(secret)
    pipe = redis.pipeline()
    pipe.set(_digest_record_key(digest), json.dumps(record, ensure_ascii=False))
    pipe.set(_id_key(record["token_id"]), _DIGEST_MARK + digest)
    pipe.sadd(_INDEX_KEY, record["token_id"])
    await pipe.execute()


async def use_token(redis: Any, secret: str) -> dict[str, Any] | None:
    """The record of the token with this *secret*, stamped as used now; None when there is none.

    The digest is asked first and, after the older form, again: an approved re-key can move the record between two
    steps. A token that is not in the list is refused: minting adds it to the list with its record, in one
    transaction. The stamp writes over a record, never a new one, so a token removed meanwhile is refused (#24080).
    """
    key = _digest_record_key(content_digest(secret))
    with _no_command_in_errors():
        for candidate in (key, _old_record_key(secret), key):
            if (raw := await redis.get(candidate)) is None:
                continue
            record = json.loads(decode_redis_value(raw))
            if not await redis.sismember(_INDEX_KEY, record["token_id"]):
                return None
            record["last_used"] = time.time()
            if await redis.set(candidate, json.dumps(record, ensure_ascii=False), xx=True):
                return record
    return None


async def _old_secret_or_digest(redis: Any, token_id: str) -> tuple[str | None, str] | None:
    """``(secret, digest)`` of a token in the older form, ``(None, digest)`` of any other, None for no such token."""
    if (raw := await redis.get(_id_key(token_id))) is None:
        return None
    value = decode_redis_value(raw)
    if value.startswith(_DIGEST_MARK):
        return None, value.removeprefix(_DIGEST_MARK)
    return value, content_digest(value)


async def _record_keys(redis: Any, token_id: str) -> list[str]:
    """Every key the record of *token_id* can be under, the older form first; empty for no such token."""
    if (found := await _old_secret_or_digest(redis, token_id)) is None:
        return []
    secret, digest = found
    return [*([_old_record_key(secret)] if secret else []), _digest_record_key(digest)]


async def _token_ids(redis: Any) -> list[str]:
    return sorted(decode_redis_value(token_id) for token_id in await redis.smembers(_INDEX_KEY))


async def list_tokens(redis: Any) -> list[dict[str, Any]]:
    """The record of every token; an id whose record is gone is left out."""
    records = []
    with _no_command_in_errors():
        for token_id in await _token_ids(redis):
            for key in await _record_keys(redis, token_id):
                if (raw := await redis.get(key)) is not None:
                    records.append(json.loads(decode_redis_value(raw)))
                    break
    return records


async def remove_token(redis: Any, token_id: str) -> bool:
    """Remove a token in every form it can have; False when there is no such token."""
    with _no_command_in_errors():
        if not (keys := await _record_keys(redis, token_id)):
            return False
        pipe = redis.pipeline()
        pipe.srem(_INDEX_KEY, token_id)  # first: a refused transaction is reported for its first command
        pipe.delete(_id_key(token_id))
        pipe.delete(*keys)
        await pipe.execute()
    return True


async def older_form_ids(redis: Any) -> list[str]:
    """The ids of the tokens that are still stored in the older form."""
    found = [(token_id, await _old_secret_or_digest(redis, token_id)) for token_id in await _token_ids(redis)]
    return [token_id for token_id, stored in found if stored is not None and stored[0] is not None]


async def _move_record(pipe: Any, token_id: str) -> bool:
    """One try of :func:`rekey_token`: False when the token is not in the older form, ``WatchError`` on a change."""
    await pipe.watch(_id_key(token_id))
    secret, digest = await _old_secret_or_digest(pipe, token_id) or (None, "")
    if secret is None:
        return False
    old_key = _old_record_key(secret)
    await pipe.watch(old_key)
    raw = await pipe.get(old_key)
    pipe.multi()
    if raw is not None:
        pipe.set(_digest_record_key(digest), raw)
        pipe.delete(old_key)
    pipe.set(_id_key(token_id), _DIGEST_MARK + digest)
    await pipe.execute()
    return True


async def rekey_token(redis: Any, token_id: str) -> Literal["rekeyed", "unchanged", "busy"]:
    """Store one token of the older form as a digest. Only the approved action calls this (#17038).

    One transaction, so the token works before and after it and there is no state in between. A use or a revoke at
    the same moment makes it try again; ``busy`` means it is still in the older form and still works.
    """
    with _no_command_in_errors():
        async with redis.pipeline(transaction=True) as pipe:
            for _ in range(_REKEY_TRIES):
                try:
                    return "rekeyed" if await _move_record(pipe, token_id) else "unchanged"
                except WatchError:
                    await pipe.reset()
    return "busy"


__all__ = ["list_tokens", "older_form_ids", "rekey_token", "remove_token", "store_token", "use_token"]
