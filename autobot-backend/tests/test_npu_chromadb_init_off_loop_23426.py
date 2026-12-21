# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: ``NPUSemanticSearch._initialize_chromadb`` makes its blocking Chroma calls off the event loop."""

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import npu_semantic_search as mod


class _Client:
    def __init__(self, seen):
        self.seen = seen

    def get_collection(self, name):
        self.seen.append(("get_collection", threading.get_ident()))
        return SimpleNamespace(name=name)


def test_the_client_and_collections_are_opened_on_a_worker_thread(monkeypatch):
    seen = []
    monkeypatch.setattr(mod, "CHROMADB_AVAILABLE", True)

    def open_client(**kwargs):
        seen.append(("client", threading.get_ident()))
        return _Client(seen)

    monkeypatch.setattr(mod, "get_default_client", open_client)
    monkeypatch.setattr(mod, "config", SimpleNamespace(misc=SimpleNamespace(hnsw_quantization_type="")))
    engine = mod.NPUSemanticSearch.__new__(mod.NPUSemanticSearch)
    engine.chroma_client = None
    engine.collections = {}
    engine.chroma_db_path = Path("unused")
    engine.collection_names = {"text": "t", "image": "i"}

    loop_thread = []

    async def run():
        loop_thread.append(threading.get_ident())
        await engine._initialize_chromadb()

    asyncio.run(run())

    assert [kind for kind, _ in seen] == ["client", "get_collection", "get_collection"]
    assert all(tid != loop_thread[0] for _, tid in seen), "a Chroma call ran on the event-loop thread"
    assert set(engine.collections) == {"text", "image"}


def test_a_failed_open_leaves_no_client(monkeypatch):
    monkeypatch.setattr(mod, "CHROMADB_AVAILABLE", True)

    def boom(**kwargs):
        raise RuntimeError("chroma down")

    monkeypatch.setattr(mod, "get_default_client", boom)
    monkeypatch.setattr(mod, "config", SimpleNamespace(misc=SimpleNamespace(hnsw_quantization_type="")))
    engine = mod.NPUSemanticSearch.__new__(mod.NPUSemanticSearch)
    engine.chroma_client = object()
    engine.collections = {}
    engine.chroma_db_path = Path("unused")
    engine.collection_names = {"text": "t"}
    asyncio.run(engine._initialize_chromadb())
    assert engine.chroma_client is None
