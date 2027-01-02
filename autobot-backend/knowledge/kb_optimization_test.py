#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Test knowledge base with GPU-optimized semantic chunking
Verifies that the knowledge base is using 5x faster processing.
"""

import asyncio
import os
import sys
import tempfile

import pytest

from autobot_shared.live_service_probe import require_real_redis_client
from autobot_shared.ssot_config import config

# Add AutoBot to path
sys.path.insert(0, config.project_root)

from knowledge_base import get_knowledge_base
from utils.semantic_chunker_gpu import get_gpu_semantic_chunker


@pytest.fixture(autouse=True)
def _require_real_redis(request) -> None:
    """Skip a marked test when a knowledge base cannot be built here (#14930, #14932).

    ``get_knowledge_base()`` needs a real Redis client and a real chromadb. A run
    that sets ``AUTOBOT_LIVE_TESTS``, as the marker tests workflow does, gives an
    ``integration`` item the real client; any other run keeps the backend
    conftest's stand-in. That conftest stubs chromadb in every run (#MVA-1119),
    so the marked test still skips under it.

    Both conditions are structural (is the real module installed?), not the
    test's own failure: a knowledge base that fails to initialise with both
    installed fails the test, which is the point.

    Scoped to ``integration``-marked items only. Both files in this directory
    pair the marked test with a hermetic one that needs no Redis at all and runs
    on the PR unit gate; guarding those too would silently disable a passing
    gate test, which is the same class of damage this change exists to undo.
    """
    if request.node.get_closest_marker("integration") is None:
        return
    require_real_redis_client("the knowledge base")
    chromadb = sys.modules.get("chromadb")
    if chromadb is not None and not isinstance(vars(chromadb).get("__file__"), str):
        pytest.skip("the knowledge base needs a real chromadb, and the backend conftest stubs it (#MVA-1119)")


# Test document content
TEST_DOCUMENT_CONTENT = """
AutoBot System Architecture and Design Philosophy

AutoBot represents a sophisticated autonomous Linux administration platform designed to revolutionize system management through intelligent automation. The system architecture is built upon several foundational pillars that ensure reliability, scalability, and intelligent decision-making capabilities.

Core System Components

The AutoBot architecture consists of multiple interconnected components working in harmony. The central coordination engine manages task orchestration, resource allocation, and decision-making processes. This engine interfaces with specialized subsystems including the knowledge management system, task execution framework, monitoring and alerting infrastructure, and communication interfaces.

The knowledge management system serves as the brain of AutoBot, utilizing advanced natural language processing and machine learning techniques to understand system states, documentation, and user requests. This system continuously learns from interactions and system behaviors, building a comprehensive understanding of Linux environments and best practices.

Task Execution Framework

AutoBot's task execution framework provides the hands-on capability to perform system administration tasks. This framework includes secure command execution, file system operations, package management, service control, and configuration management. Each operation is performed with appropriate security measures and logging to ensure system integrity and auditability.

The framework employs intelligent error handling and recovery mechanisms. When operations fail, AutoBot analyzes the failure conditions, consults its knowledge base, and attempts alternative approaches or provides detailed diagnostics to system administrators.

Monitoring and Intelligence

Continuous monitoring forms a critical component of AutoBot's operations. The system monitors system health metrics, security indicators, performance characteristics, and user activity patterns. This monitoring data feeds into the intelligence engine, which uses machine learning algorithms to predict potential issues, optimize system performance, and recommend preventive actions.

The monitoring system is designed to be minimally invasive while providing comprehensive coverage of system activities. It integrates with existing system monitoring tools and can adapt to various Linux distributions and configurations.

Security and Reliability

Security considerations are paramount in AutoBot's design. All operations are performed within well-defined security boundaries, with comprehensive audit logging and permission management. The system implements principle of least privilege, ensuring that operations are performed with minimal necessary permissions.

Reliability is ensured through robust error handling, graceful degradation capabilities, and comprehensive testing procedures. AutoBot maintains detailed logs of all operations and decisions, enabling thorough analysis and troubleshooting when needed.

Communication and Integration

AutoBot provides multiple interfaces for interaction including command-line interfaces, web-based dashboards, API endpoints, and integration with existing management tools. These interfaces are designed to accommodate different user preferences and integration requirements.

The system can operate in various modes ranging from fully autonomous operation to advisory mode where human approval is required for significant changes. This flexibility allows organizations to adopt AutoBot gradually and adjust the level of automation based on their comfort and requirements.

Future Development and Extensibility

AutoBot's architecture is designed for extensibility and future enhancement. The modular design allows for easy addition of new capabilities, integration with emerging technologies, and adaptation to evolving system administration practices.

The platform includes comprehensive APIs for third-party integrations and custom extensions. This enables organizations to tailor AutoBot to their specific environments and requirements while maintaining the core reliability and security characteristics.

Performance and Scalability

Performance optimization is a key consideration in AutoBot's implementation. The system is designed to operate efficiently on various hardware configurations while scaling to manage large infrastructure deployments. Resource usage is carefully optimized to minimize impact on system performance while maintaining comprehensive functionality.

The architecture supports distributed deployment scenarios where multiple AutoBot instances can coordinate activities across large-scale infrastructure environments. This distributed approach ensures that the system can handle enterprise-scale deployments while maintaining responsiveness and reliability.
"""


@pytest.mark.integration
async def test_knowledge_base_optimization():
    """A directory of one document is ingested, then found again by search.

    Requires a fully initialised KnowledgeBase (Redis 'knowledge' database plus
    ChromaDB): without one, get_knowledge_base() raises RuntimeError. It cannot
    run on the PR unit gate, where no such stack exists, so it is marked
    integration (#13551).
    """
    kb = await get_knowledge_base()
    stats = await kb.get_stats()
    assert stats.get("status") == "online", f"knowledge base is not online: {stats}"

    with tempfile.TemporaryDirectory() as temp_dir:
        with open(os.path.join(temp_dir, "test_document.txt"), "w", encoding="utf-8") as handle:
            handle.write(TEST_DOCUMENT_CONTENT)
        results = await kb.add_documents_from_directory(temp_dir, pattern="*.txt")

    assert results == {"status": "success", "total_files": 1, "success_count": 1, "error_count": 0}

    hits = await kb.search(query="AutoBot architecture", top_k=3)
    assert hits, "search found nothing after a document was added"
    assert any("AutoBot" in hit["content"] for hit in hits), f"no hit carries the added text: {hits}"
    assert all(isinstance(hit["score"], (int, float)) for hit in hits)


async def test_chunker_optimization_status():
    """The semantic chunker the factory hands out is the GPU one."""
    chunker = get_gpu_semantic_chunker()

    assert type(chunker).__name__ == "GPUSemanticChunker"
    assert hasattr(chunker, "get_performance_stats")
    assert hasattr(chunker, "gpu_batch_size")


if __name__ == "__main__":

    async def main():
        await test_chunker_optimization_status()
        await test_knowledge_base_optimization()

    asyncio.run(main())
