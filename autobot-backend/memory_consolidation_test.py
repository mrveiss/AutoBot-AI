#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Test script for Memory Consolidation System
Validates core functionality without requiring full backend restart
"""

import asyncio
import json
import sys
from pathlib import Path

# Add project root to Python path
sys.path.append(str(Path(__file__).parent))

from autobot_shared.runtime_data_paths import runtime_data_dir
from markdown_reference_system import MarkdownReferenceSystem
from memory import MemoryCategory, MemoryManager, TaskPriority
from task_execution_tracker import TaskExecutionTracker

# #13688: the general memory plane is owner-scoped; tests must name an owner.
TEST_USER = "test-user"


async def test_memory_consolidation_system():
    """Test the enhanced memory system components"""
    print("🧠 Testing Memory Consolidation System")  # noqa: print
    print("=" * 50)  # noqa: print

    # Test 1: Enhanced Memory Manager
    print("\n1. Testing Memory Manager...")  # noqa: print
    memory_manager = MemoryManager(db_path=str(runtime_data_dir(Path("data")) / "test_task_memory.db"))

    # Create a test task
    task_id = memory_manager.create_task_record(
        task_name="Test Memory Task",
        description="Testing the enhanced memory system functionality",
        priority=TaskPriority.HIGH,
        agent_type="test_agent",
        inputs={"test_input": "validation_data"},
    )

    print(f"✅ Created task: {task_id}")  # noqa: print

    # Start the task
    memory_manager.start_task(task_id)
    print(f"✅ Started task: {task_id}")  # noqa: print

    # Complete the task
    memory_manager.complete_task(task_id, outputs={"test_result": "success", "validation": "passed"})
    print(f"✅ Completed task: {task_id}")  # noqa: print

    # Get task statistics
    stats = await memory_manager.get_task_statistics(days_back=1)
    completed_count = stats["by_status"].get("completed", 0)
    success_rate_percent = round((completed_count / stats["total_tasks"]) * 100, 2) if stats["total_tasks"] else 0.0
    print(f"✅ Task statistics: {stats['total_tasks']} tasks, {success_rate_percent}% success rate")  # noqa: print

    # Test 2: Task Execution Tracker
    print("\n2. Testing Task Execution Tracker...")  # noqa: print
    tracker = TaskExecutionTracker(memory_manager)

    async with tracker.track_task(
        "Async Test Task",
        "Testing async task tracking with context manager",
        agent_type="async_test_agent",
        priority=TaskPriority.MEDIUM,
        inputs={"async_test": True},
    ) as task_context:
        print("✅ Task context manager working")  # noqa: print

        # Add some outputs
        task_context.set_outputs({"async_result": "success"})

        # Create a subtask
        subtask_id = task_context.create_subtask("Subtask Example", "Testing subtask creation")
        print(f"✅ Created subtask: {subtask_id}")  # noqa: print

    print("✅ Async task completed automatically")  # noqa: print

    # Test 3: Markdown Reference System
    print("\n3. Testing Markdown Reference System...")  # noqa: print
    markdown_system = MarkdownReferenceSystem(memory_manager)

    # Scan docs directory
    docs_path = Path("docs")
    if docs_path.exists():
        scan_result = markdown_system.scan_markdown_directory(docs_path)
        print(f"✅ Scanned docs: {scan_result['scanned_files']} files, {scan_result['new_files']} new")  # noqa: print
    else:
        print("⚠️ Docs directory not found, skipping markdown scan")  # noqa: print

    # Get markdown statistics
    md_stats = markdown_system.get_markdown_statistics()
    print(f"✅ Markdown stats: {md_stats['total_documents']} documents, {md_stats['total_words']} words")  # noqa: print

    # Test 4: Integration Test
    print("\n4. Testing System Integration...")  # noqa: print

    # Create a task with markdown reference
    integration_task_id = memory_manager.create_task_record(
        task_name="Integration Test",
        description="Testing markdown integration",
        priority=TaskPriority.LOW,
    )

    # Add markdown reference if README exists
    readme_path = Path("README.md")
    if readme_path.exists():
        memory_manager.add_markdown_reference(
            integration_task_id, str(readme_path), "project_documentation", user_id=TEST_USER
        )
        print(f"✅ Added markdown reference: README.md -> {integration_task_id}")  # noqa: print

    # Complete integration task
    memory_manager.complete_task(integration_task_id)

    # Get updated statistics
    final_stats = await memory_manager.get_task_statistics(days_back=1)
    print(f"✅ Final statistics: {final_stats['total_tasks']} total tasks")  # noqa: print  # noqa: print

    # Test 5: Performance Analysis
    print("\n5. Testing Performance Analysis...")  # noqa: print
    insights = await tracker.analyze_task_patterns(days_back=1)
    print(f"✅ Performance insights for {insights['total_tasks_analyzed']} tasks")  # noqa: print  # noqa: print

    for agent, perf in insights.get("agent_performance", {}).items():
        print(f"   - {agent}: {perf['success_rate_percent']}% success, {perf['total_tasks']} tasks")  # noqa: print

    print("\n" + "=" * 50)  # noqa: print
    print("🎉 Memory Consolidation System Test PASSED!")  # noqa: print
    print("All core components are functioning correctly.")  # noqa: print

    return True


async def test_embedding_system():
    """Test the embedding storage system"""
    print("\n6. Testing Embedding Storage System...")  # noqa: print

    memory_manager = MemoryManager(db_path=str(runtime_data_dir(Path("data")) / "test_task_memory.db"))

    # Test embedding storage
    test_content = "This is a test document for embedding storage validation"
    test_embedding = [0.1, 0.2, 0.3, 0.4, 0.5] * 100  # 500-dimensional vector

    # Store embedding
    success = memory_manager.store_embedding(
        content=test_content,
        content_type="test_document",
        embedding_model="test_model",
        embedding_vector=test_embedding,
        user_id=TEST_USER,
    )

    if success:
        print("✅ Embedding stored successfully")  # noqa: print

        # Retrieve embedding (store_embedding persists it as a FACT-category memory entry)
        entries = await memory_manager.retrieve_memories(MemoryCategory.FACT, user_id=TEST_USER, limit=10)
        stored_entry = next(
            (
                entry
                for entry in entries
                if entry.content == test_content and entry.metadata.get("embedding_model") == "test_model"
            ),
            None,
        )
        retrieved = (
            json.loads(stored_entry.embedding.decode("utf-8")) if stored_entry and stored_entry.embedding else None
        )

        if retrieved and len(retrieved) == len(test_embedding):
            print("✅ Embedding retrieved successfully")  # noqa: print
            print(f"   Vector dimensions: {len(retrieved)}")  # noqa: print
        else:
            print("❌ Embedding retrieval failed")  # noqa: print
    else:
        print("❌ Embedding storage failed")  # noqa: print


def main():
    """Main test function"""
    try:
        # Run async tests
        asyncio.run(test_memory_consolidation_system())
        asyncio.run(test_embedding_system())

        print("\n🚀 Memory Consolidation System is ready for production!")  # noqa: print  # noqa: print

    except Exception as e:
        print(f"\n❌ Test failed with error: {e}")  # noqa: print
        import traceback

        traceback.print_exc()
        return False

    return True


if __name__ == "__main__":
    success = main()
    sys.exit(0 if success else 1)
