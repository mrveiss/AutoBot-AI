# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The claim detector of `one_claim_registry_16653_test.py` finds planted primitives and passes ordinary writes (#16653)."""

from __future__ import annotations

from repo_tests.one_claim_registry_16653_test import _sites_in_source

# --- Fixtures -----------------------------------------------------------------
#
# The tree cannot prove the matcher WOULD catch a new primitive -- every site in
# it is exempt by construction. These plant one.

_PLANTED_SET_NX = 'await client.set("lock:thing", "1", nx=True, ex=30)\n'
_PLANTED_SETNX = 'await client.setnx("lock:thing", "1")\n'
_PLANTED_LUA = "_ACQUIRE = \"\"\"redis.call('SET', KEYS[1], ARGV[1], 'NX', 'EX', ARGV[2])\"\"\"\n"
_ORDINARY_SET = 'await client.set("cache:thing", "1", ex=30)\n'
_ORDINARY_ZADD = 'await client.zadd("schedule", {"a": 1}, nx=True)\n'
_ORDINARY_LUA = '_EXAMPLE = """redis.call(\'SET\', KEYS[1], ARGV[1])"""\n'


def test_the_detector_catches_a_planted_set_nx_lease() -> None:
    assert _sites_in_source(_PLANTED_SET_NX, "planted.py") == ["planted.py:1 set-nx-ttl"]


def test_the_detector_catches_a_planted_setnx() -> None:
    assert _sites_in_source(_PLANTED_SETNX, "planted.py") == ["planted.py:1 setnx"]


def test_the_detector_catches_a_planted_lua_acquire() -> None:
    assert _sites_in_source(_PLANTED_LUA, "planted.py") == ["planted.py:1 lua-lease"]


def test_an_ordinary_set_with_a_ttl_is_not_a_claim() -> None:
    """A cache write is create-or-overwrite: no owner, nothing to lose a race for."""
    assert _sites_in_source(_ORDINARY_SET, "ordinary.py") == []


def test_a_create_if_absent_write_to_a_collection_is_not_a_claim() -> None:
    assert _sites_in_source(_ORDINARY_ZADD, "ordinary.py") == []


def test_a_lua_set_without_a_lease_token_is_not_a_claim() -> None:
    """Keeps the generated example of `redis_analysis/examples.py` out; see the registry's docstring."""
    assert _sites_in_source(_ORDINARY_LUA, "ordinary.py") == []


_PLANTED_SET_NX_NO_TTL = 'await client.set("lock:thing", "1", nx=True)\nawait client.expire("lock:thing", 30)\n'


def test_the_detector_catches_a_two_statement_lease() -> None:
    """`set(nx=True)` then `expire(...)` -- the spelling the first version missed."""
    sites = _sites_in_source(_PLANTED_SET_NX_NO_TTL, "planted.py")

    assert sites == ["planted.py:1 set-nx"], (
        "a create-if-absent write whose expiry arrives in the next statement is the same "
        "lease as `setnx` + `expire`, and must not be invisible because the TTL is not in "
        "the same call"
    )


def test_the_detector_catches_a_planted_lua_setnx() -> None:
    """`redis.call('SETNX', ...)` is the same primitive as `'SET'` with NX.

    The matcher required the literal `SET`, and the Python `setnx` arm cannot
    look inside a string -- so a Lua script spelling its acquisition `SETNX`
    was invisible to both arms at once (review finding on #17380).
    """
    source = 'SCRIPT = """\nif redis.call(\'SETNX\', KEYS[1], ARGV[1]) == 1 then\n  redis.call(\'PEXPIRE\', KEYS[1], ARGV[2])\nend\n"""\n'

    assert _sites_in_source(source, "planted.py"), "a Lua SETNX acquisition with a lease token must be caught"


def test_a_lua_setnx_without_a_lease_token_is_not_a_claim() -> None:
    """Negative control for the widened arm: NX alone is not a lease.

    Without this, the assertion above is satisfied by a matcher that flags every
    Lua script containing SETNX, which would make a watermark or a dedup key
    read as a lock.
    """
    source = 'SCRIPT = """redis.call(\'SETNX\', KEYS[1], ARGV[1])"""\n'

    assert not _sites_in_source(source, "planted.py")


def test_widening_the_lua_arm_did_not_narrow_it() -> None:
    """A plain `redis.call('SET', ...)` lease must still match.

    This is here because the first attempt at the widening wrote `SETNX?`,
    which makes only the `X` optional and therefore requires the `N` -- it
    stopped matching plain `SET` and the live site count fell from 15 to 12. A
    narrowing disguised as a widening, caught by re-measuring rather than by
    any test, so now a test holds it.
    """
    source = "SCRIPT = \"\"\"redis.call('SET', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2])\"\"\"\n"

    assert _sites_in_source(source, "planted.py"), "the plain SET spelling stopped matching"
