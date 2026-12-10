# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Memory Manager Package - Modularized architecture (Issue #10666 B2 consolidation)

This package consolidates 5 memory manager implementations into a single canonical
MemoryManager, SOLID-principles-based and modular.

Package Structure:
- enums.py: Shared enumeration types
- models.py: Data models (TaskExecutionRecord, MemoryEntry)
- protocols.py: Interface definitions (ITaskStorage, IGeneralStorage, ICacheManager)
- storage/: Storage implementations
  - task_storage.py: Task execution history
  - general_storage.py: Category-based memory
- cache.py: LRU caching implementation
- monitor.py: System memory monitoring
- working_memory.py: Redis-backed session-scoped short-term memory
- essential_story.py: Always-loaded compact memory summary for LLM prompts
- agent_diary.py: Per-agent cross-session journal backed by knowledge base
- manager.py: Canonical MemoryManager class (composes all subsystems + provider router)
- compat.py: Backward compatibility wrappers

All memory subsystems (WorkingMemoryService, EssentialStoryGenerator,
AgentDiaryService) and the provider-routing sub-layer are exposed as properties
on MemoryManager so agents access them via ``self.memory_manager.working_memory``,
``self.memory_manager.provider``, etc., without direct subsystem imports.

For backward compatibility, all exports from the original unified_memory_manager.py
are re-exported here.
"""

from autobot_shared.sqlite_adapters import register_datetime_adapters

# Every store under this package (and markdown_reference_system, which opens the same database) binds
# datetimes to sqlite; register the explicit adapters once, before any of them can (#22933).
register_datetime_adapters()

# Memory Subsystems (exposed via MemoryManager properties)
from .agent_diary import AgentDiaryService

# Cache and Monitor
from .cache import LRUCacheManager

# Backward Compatibility Wrappers
from .compat import (
    LongTermMemoryManager,
    get_long_term_memory_manager,
)

# Enums
from .enums import MemoryCategory, StorageStrategy, TaskPriority, TaskStatus
from .essential_story import EssentialStoryGenerator

# Canonical Manager (composes all subsystems above)
# #13722: get_memory_manager is canonical and lives beside the class it builds.
from .manager import MemoryManager, get_memory_manager

# Data Models
from .models import MemoryEntry, TaskExecutionRecord
from .monitor import MemoryMonitor

# Protocols
from .protocols import ICacheManager, IGeneralStorage, ITaskStorage

# Storage Components
from .storage import GeneralStorage, OwnerScopeError, TaskStorage
from .working_memory import WorkingMemoryService

__all__ = [
    # Memory subsystems
    "AgentDiaryService",
    "EssentialStoryGenerator",
    "WorkingMemoryService",
    # Enums
    "TaskStatus",
    "TaskPriority",
    "MemoryCategory",
    "StorageStrategy",
    # Data Models
    "TaskExecutionRecord",
    "MemoryEntry",
    # Protocols
    "ITaskStorage",
    "IGeneralStorage",
    "ICacheManager",
    # Components
    "TaskStorage",
    "GeneralStorage",
    "OwnerScopeError",
    "LRUCacheManager",
    "MemoryMonitor",
    # Canonical Manager
    "MemoryManager",
    # Compatibility Wrappers
    "LongTermMemoryManager",
    # Global Instances
    "get_memory_manager",
    "get_long_term_memory_manager",
]
