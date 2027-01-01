# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The orphan clean-up finds a documentation file the way the indexer names it (#24433).

The real indexer writes the entries (real discovery, real ``file_path``), the real clean-up
reads them from another working directory. Only the embedding model and the store are doubles.
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from knowledge.backends import InMemoryClient
from knowledge.source_file import NOT_A_FILE, source_file_state
from knowledge.stale_filter import indexed_path
from services.knowledge import doc_indexer
from services.knowledge.doc_indexer import DocIndexerService
from tasks.knowledge_tasks import _cleanup_orphan_documents_async

FEATURES = "docs/features"


class _Embedder:
    def get_text_embedding(self, _text: str) -> list[float]:
        return [0.1] * 8


def _write(root: Path, count: int) -> None:
    (root / FEATURES).mkdir(parents=True)
    for number in range(count):
        (root / FEATURES / f"f{number}.md").write_text(f"# F{number}\n\n" + "alpha " * 80, encoding="utf-8")


async def _indexed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, count: int) -> DocIndexerService:
    """A service that has indexed *count* files, with the process standing in another folder."""
    root = tmp_path / "repo"
    _write(root, count)
    monkeypatch.setattr(doc_indexer, "HASH_CACHE_FILE", tmp_path / "hashes.json")
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    service = DocIndexerService.__new__(DocIndexerService)
    service._initialized, service._root_dir, service._llm_service = True, root, None
    service._embed_model, service._needs_reindex = _Embedder(), False
    service._collection = InMemoryClient().get_or_create_collection("autobot_docs")
    assert (await service.index_all()).success == count
    return service


async def _clean(service: DocIndexerService, dry_run: bool = False) -> dict:
    with patch("services.knowledge.doc_indexer.get_doc_indexer_service", MagicMock(return_value=service)):
        return await _cleanup_orphan_documents_async(dry_run)


def _files(service: DocIndexerService) -> set[str]:
    return {meta["file_path"] for meta in service._collection.get(include=["metadatas"])["metadatas"]}


@pytest.mark.asyncio
async def test_nothing_is_removed_when_run_from_another_folder(tmp_path, monkeypatch) -> None:
    service = await _indexed(tmp_path, monkeypatch, 2)
    before = service._collection.count()

    result = await _clean(service)

    assert (result["status"], result["scanned"], result["removed"]) == ("success", before, 0)
    assert service._collection.count() == before


@pytest.mark.asyncio
async def test_a_deleted_file_loses_only_its_own_entries(tmp_path, monkeypatch) -> None:
    service = await _indexed(tmp_path, monkeypatch, 2)
    (service._root_dir / FEATURES / "f0.md").unlink()

    preview = await _clean(service, dry_run=True)
    assert preview["removed"] == 0 and _files(service) == {f"{FEATURES}/f0.md", f"{FEATURES}/f1.md"}
    result = await _clean(service)

    assert result["status"] == "success" and result["removed"] > 0
    assert _files(service) == {f"{FEATURES}/f1.md"}


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.asyncio
async def test_a_root_that_cannot_be_read_removes_nothing(tmp_path, monkeypatch, empty) -> None:
    service = await _indexed(tmp_path, monkeypatch, 2)
    before = service._collection.count()
    service._root_dir = tmp_path / "moved"
    if empty:
        service._root_dir.mkdir()

    result = await _clean(service)

    assert (result["status"], result["reason"], result["removed"]) == ("skipped", "documentation_root_unreadable", 0)
    assert service._collection.count() == before


@pytest.mark.asyncio
async def test_a_large_orphan_share_removes_nothing_until_the_setting_allows_it(tmp_path, monkeypatch) -> None:
    service = await _indexed(tmp_path, monkeypatch, 8)
    before = service._collection.count()
    for number in range(5):
        (service._root_dir / FEATURES / f"f{number}.md").unlink()

    refused = await _clean(service)
    assert (refused["status"], refused["reason"], refused["removed"]) == ("skipped", "orphan_share_too_large", 0)
    assert service._collection.count() == before

    monkeypatch.setenv("AUTOBOT_KNOWLEDGE_ORPHAN_MAX_SHARE", "1.0")
    allowed = await _clean(service)
    assert allowed["status"] == "success"
    assert _files(service) == {f"{FEATURES}/f{number}.md" for number in (5, 6, 7)}


@pytest.mark.parametrize("path", ["web/docs.example.com/guide", "https://example.com/a", "/elsewhere/a.md", "../a.md"])
def test_an_entry_that_is_not_a_file_below_the_root_is_never_judged(tmp_path, path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    assert source_file_state(path, tmp_path) == NOT_A_FILE


def test_a_web_page_hit_is_not_judged_by_the_hash_cache() -> None:
    hit = {"metadata": {"source": "autobot_documentation", "file_path": "web/docs.example.com/guide"}}
    assert indexed_path(hit) == ""


@pytest.mark.asyncio
async def test_a_file_without_entries_is_indexed_again_despite_its_hash(tmp_path, monkeypatch) -> None:
    service = await _indexed(tmp_path, monkeypatch, 2)
    assert service.needs_indexing() is False
    service._collection.delete(where={"file_path": f"{FEATURES}/f0.md"})
    assert service.needs_indexing() is True

    result = await service.index_all()

    assert (result.success, result.skipped) == (1, 1)
    assert _files(service) == {f"{FEATURES}/f0.md", f"{FEATURES}/f1.md"}
