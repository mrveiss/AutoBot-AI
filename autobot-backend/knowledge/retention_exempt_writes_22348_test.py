# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Only the connectors and the Claude-memory importer write a fact that retention keeps for ever (#22348).

The real ``store_fact``, ``update_fact`` and bulk methods run; only persistence and the duplicate check are replaced,
so what is asserted is the metadata that would have been stored.
"""

import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from api import knowledge_maintenance
from api.schemas_knowledge import UpdateFactRequest
from knowledge.adapters.okf_adapter import OKFAdapter
from knowledge.bulk import BulkOperationsMixin
from knowledge.claude_memory_importer import CATEGORY, import_claude_memory
from knowledge.connectors.base import CONNECTOR_SOURCE_TYPE, AbstractConnector
from knowledge.connectors.models import ContentResult
from knowledge.fact_stream import is_retention_exempt
from knowledge.schemas import BulkCategoryUpdateResponse, ImportKnowledgeResponse
from knowledge.write_scope import RESERVED_CATEGORY, add_document_as, caller_write_scope, internal_write_scope
from llm_shared.run_credentials import llm_principal_scope
from testkit.fake_claim_store import fact_claim_store  # noqa: F401 -- autouse
from tests.helpers._fake_kb import FactsFakeKB
from tools.tool_registry import ToolRegistry

CLAIMS = [
    {"source_type": CONNECTOR_SOURCE_TYPE},
    {"source_type": f" {CONNECTOR_SOURCE_TYPE} "},  # the provenance reader strips it
    {"category": CATEGORY},
]
ADMIN = {"user_id": "admin-1", "role": "admin"}
USER = {"user_id": "user-1", "role": "user"}


class _KB(FactsFakeKB, BulkOperationsMixin):
    """The real write methods over a dict of ``fact id -> metadata``."""

    def __init__(self, **facts):
        super().__init__()
        self.facts = facts
        self.duplicate = None

    async def add_document(self, content, metadata=None, doc_id=None):
        return await self.store_fact(content, metadata, doc_id)

    def get_fact(self, fact_id):
        return {"fact_id": fact_id, "metadata": self.facts[fact_id]} if fact_id in self.facts else None

    async def _check_for_duplicates(self, *_args, **_kwargs):
        return self.duplicate

    async def _store_and_vectorize_fact(self, fact_id, _content, metadata, **_kwargs):
        self.facts[fact_id] = dict(metadata)
        return {"status": "success", "fact_id": fact_id}

    async def _fact_exists(self, fact_id):
        return fact_id in self.facts

    async def _read_fact_for_write(self, fact_id):
        return ({"content": "old text", "timestamp": ""}, dict(self.facts[fact_id])) if fact_id in self.facts else None

    async def _refresh_content_hash(self, *_args):
        pass

    async def _durable_update_or_adopt(self, fact_id, _content, metadata, **_kwargs):
        self.facts[fact_id] = dict(metadata)
        return True


async def _agent_tool(kb, claim):
    with llm_principal_scope("user-1", "org-1"):
        return await ToolRegistry(knowledge_base=kb).store_fact("text", dict(claim))


async def _route_without_a_scope(kb, claim):
    return await kb.store_fact("text", dict(claim))


async def _admin_scope(kb, claim):
    with caller_write_scope("admin-1", None, "admin"):
        return await kb.store_fact("text", dict(claim))


async def _watch_folder(kb, claim):
    """An internal writer that stores a category a person chose."""
    with internal_write_scope():
        return await kb.add_document("text", dict(claim))


async def _bulk_import(kb, claim):
    fact = {"content": "text", "metadata": dict(claim)}
    return await kb.import_facts(data=json.dumps([fact]), skip_duplicates=False)


async def _okf_import(kb, claim, overwrite=False):
    adapter = OKFAdapter(kb)
    facts = [{"fact_id": "f1", "content": "text", "metadata": dict(claim)}]
    with patch.object(adapter, "import_from_okf", AsyncMock(return_value={"status": "success", "facts": facts})):
        return await adapter.import_into_kb("bundle", overwrite=overwrite)


STORES = {
    "agent tool": _agent_tool,
    "mcp, user": lambda kb, claim: add_document_as(kb, USER, content="text", metadata=dict(claim)),
    "mcp, admin": lambda kb, claim: add_document_as(kb, ADMIN, content="text", metadata=dict(claim)),
    "no scope": _route_without_a_scope,
    "admin scope": _admin_scope,
    "watch folder": _watch_folder,
    "bulk import": _bulk_import,
    "okf import": _okf_import,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", CLAIMS, ids=["connector", "padded connector", "claude memory"])
@pytest.mark.parametrize("path", STORES)
async def test_a_stored_fact_cannot_claim_the_exemption(path, claim):
    kb = _KB()
    await STORES[path](kb, {**claim, "title": "kept"})

    [metadata] = kb.facts.values()
    assert not is_retention_exempt(metadata)
    assert metadata["title"] == "kept"


async def _put_route(kb, body: dict):
    handler = inspect.unwrap(knowledge_maintenance.update_fact)
    request = SimpleNamespace(app=SimpleNamespace())
    with patch.object(knowledge_maintenance, "get_or_create_knowledge_base", AsyncMock(return_value=kb)):
        return await handler(True, "f1", UpdateFactRequest(**body), request)


async def _bulk_overwrite(kb, claim):
    fact = {"fact_id": "f1", "content": "text", "metadata": dict(claim)}
    return await kb.import_facts(data=json.dumps([fact]), skip_duplicates=False, overwrite_existing=True)


async def _okf_overwrite(kb, claim):
    kb.duplicate = {"status": "duplicate"}
    return await _okf_import(kb, claim, overwrite=True)


UPDATES = {
    "put route": lambda kb, claim: _put_route(kb, {"metadata": dict(claim)}),
    "bulk import, overwrite": _bulk_overwrite,
    "okf import, overwrite": _okf_overwrite,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("claim", CLAIMS[:2], ids=["connector", "padded connector"])
@pytest.mark.parametrize("path", UPDATES)
async def test_an_update_drops_a_claimed_source_type_and_applies_the_rest(path, claim):
    kb = _KB(f1={"category": "notes", "source_type": "manual_upload"})
    await UPDATES[path](kb, {**claim, "title": "new"})

    assert not is_retention_exempt(kb.facts["f1"])
    assert (kb.facts["f1"]["title"], kb.facts["f1"]["source_type"]) == ("new", "manual_upload")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", UPDATES)
async def test_an_update_into_the_reserved_category_is_refused(path):
    """Refused, not dropped: a person chose the category, and a dropped one would be reported as saved."""
    kb = _KB(f1={"category": "notes"})
    if path == "put route":
        with pytest.raises(HTTPException) as refused:
            await UPDATES[path](kb, CLAIMS[2])
        assert (refused.value.status_code, refused.value.detail) == (400, RESERVED_CATEGORY)
    else:
        await UPDATES[path](kb, CLAIMS[2])

    assert kb.facts["f1"] == {"category": "notes"}


@pytest.mark.asyncio
async def test_a_bulk_category_change_to_the_reserved_category_fails_for_each_fact():
    kb = _KB(f1={"category": "notes"})

    assert (await kb.bulk_update_category(["f1"], CATEGORY))["errors"] == ["f1"]
    assert (await kb.bulk_update_category(["f1"], "guides"))["updated"] == 1
    assert kb.facts["f1"]["category"] == "guides"


@pytest.mark.asyncio
async def test_a_bulk_category_change_answers_what_the_route_declares():
    """#23998: ``errors`` was a number where the response model takes a list, so the route failed after writing."""
    kb = _KB(f1={"category": "notes"})

    answer = BulkCategoryUpdateResponse(**await kb.bulk_update_category(["f1", "gone"], "guides"))

    assert (answer.updated, answer.errors) == (1, ["gone"])


@pytest.mark.asyncio
async def test_an_import_answers_what_the_route_declares():
    """#23998: the same number instead of a list, so an import failed after it stored the facts."""
    kb = _KB(f1={"category": "notes"})
    facts = [{"content": "new"}, {"content": ""}, {"content": "again", "fact_id": "f1"}]

    result = await kb.import_facts(data=json.dumps(facts), skip_duplicates=False)
    answer = ImportKnowledgeResponse(**result)

    assert (answer.imported, len(answer.validation_errors)) == (1, 1)
    assert [error["fact_id"] for error in answer.errors] == ["f1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"category": CATEGORY}, {"metadata": {"category": CATEGORY}}])
async def test_a_fact_in_the_reserved_category_may_be_edited_there(body):
    """The Manage page sends the unchanged category back with every edit."""
    kb = _KB(f1={"category": CATEGORY})

    assert (await _put_route(kb, {**body, "content": "new text"}))["status"] == "success"
    assert is_retention_exempt(kb.facts["f1"])


@pytest.mark.asyncio
@pytest.mark.parametrize("exempt", [CLAIMS[0], CLAIMS[2]], ids=["connector", "claude memory"])
async def test_an_edit_of_an_exempt_fact_keeps_its_exemption(exempt):
    """``update_fact`` merges; the Manage page sends the whole metadata back with the title changed."""
    kb = _KB(f1={**exempt, "title": "old", "source_id": "s1"})
    await _put_route(kb, {"metadata": {**exempt, "title": "new"}})

    assert is_retention_exempt(kb.facts["f1"])
    assert (kb.facts["f1"]["title"], kb.facts["f1"]["source_id"]) == ("new", "s1")


async def _sync(kb):
    connector = SimpleNamespace(
        config=SimpleNamespace(connector_id="c1", verification_mode="unverified"),
        connector_type="gdrive",
        logger=MagicMock(),
    )
    item = ContentResult(source_id="s1", content="text", content_type="text/plain", metadata={"title": "doc"})
    with patch("knowledge.get_knowledge_base", AsyncMock(return_value=kb)):
        await AbstractConnector._ingest_content(connector, item)


@pytest.mark.asyncio
async def test_a_connector_sync_and_its_repeat_are_exempt():
    kb = _KB()
    for _ in range(2):
        await _sync(kb)
        [metadata] = kb.facts.values()
        assert is_retention_exempt(metadata)


@pytest.fixture
def memory_dir(tmp_path):
    memory = "---\nname: example\ndescription: An example.\nmetadata:\n  type: feedback\n---\n\nDo the thing.\n"
    (tmp_path / "example.md").write_text(memory, encoding="utf-8")
    return tmp_path


@pytest.mark.asyncio
async def test_the_claude_memory_importer_writes_and_updates_exempt_facts(memory_dir):
    kb = _KB()

    first = await import_claude_memory(kb, memory_dir, "admin-1")
    [metadata] = kb.facts.values()
    assert first.created == 1 and is_retention_exempt(metadata)

    second = await import_claude_memory(kb, memory_dir, "admin-1")
    [metadata] = kb.facts.values()
    assert second.updated == 1 and is_retention_exempt(metadata)


@pytest.mark.asyncio
@pytest.mark.parametrize("exempt", [CLAIMS[0], CLAIMS[2]], ids=["connector", "claude memory"])
async def test_a_restored_backup_keeps_the_exemption_the_fact_had(exempt):
    kb = _KB()
    backup = [{"fact_id": "f1", "content": "text", "metadata": dict(exempt)}]
    results = await kb._restore_facts_from_backup(backup, False, True, False)

    assert results["restored"] == 1 and is_retention_exempt(kb.facts["f1"])
    await kb.store_fact("text", dict(exempt), "f2")
    assert not is_retention_exempt(kb.facts["f2"]), "the restore's permission ends with the restore"


@pytest.mark.asyncio
async def test_the_put_route_reports_a_saved_edit_as_saved_and_applies_the_category():
    """#23998: it answered 500 after every saved edit, looking for ``success`` in a result that says ``status``."""
    kb = _KB(f1={"category": "notes", "title": "old"})

    for body in ({"category": "guides"}, {"content": "new text", "metadata": {"title": "new"}}):
        answer = await _put_route(kb, body)
        assert (answer["status"], answer["fact_id"]) == ("success", "f1")
    assert (kb.facts["f1"]["category"], kb.facts["f1"]["title"]) == ("guides", "new")


@pytest.mark.asyncio
async def test_the_put_route_still_tells_a_missing_fact_and_a_failed_write():
    with pytest.raises(HTTPException) as missing:
        await _put_route(_KB(), {"category": "guides"})
    kb = _KB(f1={})
    kb._durable_update_or_adopt = AsyncMock(side_effect=RuntimeError("write failed"))
    with pytest.raises(HTTPException) as failed:
        await _put_route(kb, {"category": "guides"})

    assert (missing.value.status_code, failed.value.status_code) == (404, 500)
