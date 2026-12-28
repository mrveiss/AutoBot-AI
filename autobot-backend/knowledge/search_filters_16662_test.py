# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The permission helpers fail closed, and the pre-filter admits everything
check_access would allow (#16662)."""

import pytest

from knowledge.ownership import KnowledgeOwnership
from knowledge.search_filters import (
    augment_search_request_with_permissions,
    build_chromadb_permission_filter,
    can_read_fact_as_person,
    filter_search_results_by_permission,
)

USER = "user-1"
ORG = "org-1"
GROUP = "grp-1"


def _matches(where: dict, meta: dict) -> bool:
    """Evaluate the subset of ChromaDB's where syntax the pre-filter uses."""
    if "$or" in where:
        return any(_matches(clause, meta) for clause in where["$or"])
    if "$and" in where:
        return all(_matches(clause, meta) for clause in where["$and"])
    ((key, cond),) = where.items()
    if isinstance(cond, dict):
        ((op, operand),) = cond.items()
        if op == "$in":
            return meta.get(key) in operand
        raise AssertionError(f"unsupported operator {op}")
    return meta.get(key) == cond


def _fact(visibility, access_level="user", owner="someone-else", **extra) -> dict:
    return {"owner_id": owner, "visibility": visibility, "access_level": access_level, **extra}


# Every fact here is one check_access lets USER read; the pre-filter must admit each.
_READABLE = [
    _fact("private", owner=USER),
    _fact("system"),
    _fact("public"),
    _fact("organization", organization_id=ORG),
    _fact("group", group_ids=GROUP),
    _fact("shared", shared_with=f"{USER}, other"),
    _fact("private", access_level="general"),
    _fact("private", access_level="autobot"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("meta", _READABLE, ids=lambda m: f"{m['visibility']}/{m['access_level']}")
async def test_the_pre_filter_admits_every_fact_check_access_allows(meta):
    mgr = KnowledgeOwnership(redis_client=object())
    assert await mgr.check_access("f", USER, meta, user_org_id=ORG, user_group_ids=[GROUP]) is True
    where = await build_chromadb_permission_filter(USER, user_org_id=ORG, user_group_ids=[GROUP])
    assert _matches(where, meta), "a pre-filter narrower than check_access drops a readable fact"


@pytest.mark.asyncio
async def test_no_ownership_manager_means_no_results():
    results = [{"id": "f", "metadata": _fact("private")}]
    assert await filter_search_results_by_permission(results, USER, ownership_manager=None) == []


@pytest.mark.asyncio
async def test_an_admin_read_is_not_narrowed_and_passes_the_admin_input_through():
    original = {"collection": {"$ne": "research"}}
    assert await augment_search_request_with_permissions("q", "admin-1", original_where=original, is_admin=True) == (
        original
    )
    mgr = KnowledgeOwnership(redis_client=object())
    results = [{"id": "f", "metadata": _fact("private")}]
    kept = await filter_search_results_by_permission(results, "admin-1", ownership_manager=mgr, is_admin=True)
    assert kept == results
    assert await filter_search_results_by_permission(results, "admin-1", ownership_manager=mgr) == []


class _OrmUser:
    """Attribute-only stand-in for the ORM User: no ``.get``."""

    def __init__(self, user_id, role):
        self.id = user_id
        self.role = role
        self.org_id = None
        self.team_memberships = []


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "user"])
async def test_can_read_fact_gives_a_dict_user_and_an_orm_user_the_same_verdict(role):
    from unittest.mock import AsyncMock, MagicMock

    from knowledge.search_filters import can_read_fact

    verdicts = []
    for user in ({"user_id": "u1", "role": role}, _OrmUser("u1", role)):
        mgr = MagicMock()
        mgr.check_access = AsyncMock(return_value=True)
        await can_read_fact(mgr, "f", {}, user)
        kwargs = mgr.check_access.await_args.kwargs
        verdicts.append((kwargs["user_id"], kwargs["is_admin"]))
    assert verdicts[0] == verdicts[1] == ("u1", role == "admin")


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["admin", "user"])
@pytest.mark.parametrize(
    ("meta", "allowed"),
    [
        (_fact("private"), False),
        (_fact("organization", organization_id="org-2"), False),
        (_fact("private", owner=USER), True),
        (_fact("organization", organization_id=ORG), True),
    ],
    ids=["someone-elses", "another-org", "own", "own-org"],
)
async def test_can_read_fact_as_person_ignores_the_admin_role(role, meta, allowed):
    """What an admin cannot read as a person stays closed to them here (#16654)."""
    mgr = KnowledgeOwnership(redis_client=object())
    user = {"user_id": USER, "org_id": ORG, "role": role}
    assert await can_read_fact_as_person(mgr, "f", meta, user) is allowed


def test_can_write_fact_is_the_owner_or_an_admin_for_dict_and_orm_users():
    """One write decision (#18184): the owner and an admin write; a reader, or anyone on an ownerless fact, does not."""
    from knowledge.search_filters import can_write_fact

    owned = {"owner_id": "alice"}
    for user in ({"user_id": "alice", "role": "user"}, _OrmUser("alice", "user")):
        assert can_write_fact(owned, user)
        assert not can_write_fact({"owner_id": "bob"}, user)
        assert not can_write_fact({}, user)
    for user in ({"user_id": "root", "role": "admin"}, _OrmUser("root", "admin")):
        assert can_write_fact({"owner_id": "bob"}, user) and can_write_fact({}, user)


def test_an_int_owner_id_is_writable_by_an_admin_only():
    """An ORM caller's id is stringified, so a stored int owner id never equals it: only an admin writes (#18184)."""
    from knowledge.search_filters import can_write_fact

    fact = {"owner_id": 7}
    assert not can_write_fact(fact, _OrmUser(7, "user"))
    assert can_write_fact(fact, _OrmUser(7, "admin"))
    assert can_write_fact(fact, {"user_id": "root", "role": "admin"})
