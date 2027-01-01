# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No connector stores a private key: the source is left out, or the key is masked in it (#24170)."""

import base64
import json
import random
import string
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from knowledge.connectors import web_crawler
from knowledge.connectors.claim import ingest_report, leave_out_key_material, new_tally
from knowledge.connectors.external_adapter import ExternalConnectorAdapter
from knowledge.connectors.models import ConnectorConfig, ContentResult, SourceLeftOut

_ARMOUR = "-----{} PRIVATE " + "KEY-----"
_BODY = base64.b64encode(b"\x01" * 48).decode()
_PASTED = "\n".join(["How we signed in:", _ARMOUR.format("BEGIN"), _BODY, _ARMOUR.format("END"), "More text."])
_KEY_FILE = "PuTTY-User-" + "Key-File-3: ssh-ed25519\nEncryption: none\n"


def _content(text: str) -> ContentResult:
    return ContentResult(source_id="s1", content=text, content_type="text/plain", metadata={})


@pytest.fixture
def store(monkeypatch) -> AsyncMock:
    """The knowledge base every connector stores into."""
    kb = AsyncMock()
    kb.store_fact.return_value = {"status": "success", "fact_id": "s1"}
    monkeypatch.setattr("knowledge.get_knowledge_base", AsyncMock(return_value=kb))
    monkeypatch.setattr("knowledge.connectors.base.settle_stored_source", AsyncMock())
    return kb


@pytest.fixture
def connector(store) -> ExternalConnectorAdapter:
    return ExternalConnectorAdapter(
        ConnectorConfig(connector_id="x1", connector_type="external_adapter", name="x", config={"entrypoint": "x"})
    )


def _random_text(length: int, alphabet: str) -> str:
    return "".join(random.Random(24170).choices(alphabet, k=length))


_BASE64 = string.ascii_letters + string.digits
_PGP = "\n".join(
    ["-----BEGIN PGP PRIVATE " + "KEY BLOCK-----", "", _random_text(64, _BASE64), _random_text(64, _BASE64)]
)
_CUT_OFF = "\n".join([_ARMOUR.format("BEGIN"), _random_text(64, _BASE64), _random_text(64, _BASE64)])
_JWK = json.dumps({"kty": "RSA", "n": "AQAB", "d": _random_text(342, _BASE64 + "-_")})


@pytest.mark.parametrize("text", [_KEY_FILE, _PGP, _CUT_OFF, _JWK], ids=["key-file", "pgp", "cut-off", "jwk"])
async def test_a_key_the_store_would_not_mask_as_a_whole_is_left_out(text: str) -> None:
    """The store's other rules can mask a part of such a key, and the rest would be kept."""
    with pytest.raises(SourceLeftOut, match="s1"):
        await leave_out_key_material(text, "s1", {})


@pytest.mark.parametrize("text", [_PASTED, "How to make a key.", ""], ids=["pasted-key", "text", "empty"])
async def test_a_text_the_store_keeps_no_key_of_is_taken_in(text: str) -> None:
    await leave_out_key_material(text, "s1", {})


@pytest.mark.parametrize(
    "value",
    [_PASTED, {"files": [{"text": _KEY_FILE}]}, {"key": json.loads(_JWK)}, _PASTED.splitlines()],
    ids=["text", "nested", "jwk-object", "lines"],
)
async def test_a_key_in_the_metadata_is_left_out(connector, store, value) -> None:
    """The store masks nothing there, so a pasted key counts as well."""
    content = _content("notes")
    content.metadata = {"title": "How to make a key", "field": value}
    with pytest.raises(SourceLeftOut):
        await connector._ingest_content(content)
    store.store_fact.assert_not_awaited()


async def test_metadata_that_only_names_a_key_is_taken_in(connector, store) -> None:
    content = _content("notes")
    content.metadata = {"title": f"The error at {_ARMOUR.format('BEGIN')}", "tags": ["pem", _ARMOUR.format("BEGIN")]}
    assert await connector._ingest_content(content) == "success"
    store.store_fact.assert_awaited_once()


async def test_every_connector_asks_before_it_stores(connector, store) -> None:
    with pytest.raises(SourceLeftOut):
        await connector._ingest_content(_content(_KEY_FILE))
    store.store_fact.assert_not_awaited()

    assert await connector._ingest_content(_content("notes")) == "success"
    store.store_fact.assert_awaited_once()


async def test_a_record_with_a_key_is_counted_and_is_no_error(connector, monkeypatch) -> None:
    """An error would keep the cursor where it is, and every run would read this record again."""
    monkeypatch.setattr(connector, "_convert_record", lambda stream, data: _content(data["text"]))
    tally = new_tally("x1")

    for text in (_KEY_FILE, "notes"):
        await connector._handle_record({"stream": "s", "record": {"data": {"text": text}}}, tally)

    assert (tally.added, tally.sources_left_out, tally.errors) == (1, 1, [])


async def test_a_page_with_a_key_is_counted_and_is_not_tried_again(connector, monkeypatch) -> None:
    monkeypatch.setattr(web_crawler, "_fetch_result_to_content", lambda page, _connector_id: _content(page.markdown))
    pages = [SimpleNamespace(url=f"https://example.org/{i}", markdown=text) for i, text in enumerate((_KEY_FILE, "a"))]
    tally, not_stored = new_tally("x1"), []

    await web_crawler._ingest_results_to_kb(pages, connector, tally, not_stored)

    assert (tally.added, tally.sources_left_out, tally.errors, not_stored) == (1, 1, [], [])
    assert ingest_report(tally) == {"stored": 1, "duplicate": 0, "failed": 1}


def test_a_crawl_that_stored_nothing_says_so() -> None:
    tally = new_tally("x1")
    tally.sources_left_out = 1

    assert ingest_report(tally)["success"] is False


async def test_the_fields_added_at_the_store_are_checked_too(connector, store) -> None:
    """#24296: what is checked is what is stored, with the connector's own fields."""
    content = ContentResult(source_id="s1", content="notes", content_type=_KEY_FILE, metadata={})
    with pytest.raises(SourceLeftOut):
        await connector._ingest_content(content)
    store.store_fact.assert_not_awaited()


async def test_a_field_of_the_source_that_is_replaced_at_the_store_is_not_judged(connector, store) -> None:
    content = _content("notes")
    content.metadata = {"source_type": _PASTED}  # the connector writes its own value over it

    assert await connector._ingest_content(content) == "success"
    assert store.store_fact.await_args.args[1]["source_type"] == "connector"
