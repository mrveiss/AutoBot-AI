# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Stores that are true caches, so they take a reason here instead of a ``Concept`` (#17450).

A true cache holds only what can be computed or read again from somewhere else: losing it costs
time and nothing else. ``{concept: reason}``, the concept spelled as the guard prints it, such as
``process <path>:<Class.attr>`` or ``redis <family>``. State that would be missed is not a cache.
"""

TRUE_CACHES: dict[str, str] = {
    "redis ?autobot-backend/agents/development_speedup_agent.py": (
        "the last analysis report of a folder, with a TTL, computed from its files; the next analysis computes "
        "it again. The entry covers every unreadable key of this module, so a new one here has to be a cache too"
    ),
    "redis ?autobot-backend/code_analysis/src/env_analyzer.py": (
        "the environment analysis of one analysed root, with a TTL, computed from its files; the next analysis "
        "reads them again. The entry covers every unreadable key of this module, so a new one here has to be a "
        "cache too"
    ),
    "process autobot-backend/api/codebase_analytics/endpoints/environment.py:_env_analysis_cache": (
        "the last environment analysis of each source, computed from its checkout; the next analysis request "
        "computes it again"
    ),
    "process autobot-backend/api/codebase_analytics/endpoints/environment.py:_env_analysis_full_cache": (
        "the same analysis uncut, for the export; running the analysis again fills it"
    ),
    "process autobot-backend/api/voice_access.py:_builtin_ids": (
        "the built-in voice ids each speech service reported, with a time limit; the next check asks the service again"
    ),
    "process autobot-backend/hardware_acceleration.py:HardwareAccelerationManager.detection_failed": (
        "the detector kinds that failed at the last detection; detection at the next start writes it again"
    ),
    "process autobot-backend/llm_shared/vision_capability.py:_cache": (
        "what a runtime said a model can do, with a time limit; the next image asks the runtime again"
    ),
    "process autobot-backend/tools/tool_records.py:_cache": (
        "views derived from the tool declarations in the code; the first access after a start builds them again"
    ),
    "process autobot_shared/llm_provider_names.py:_KNOWN_NAMES": (
        "provider names safe to repeat in a message; registering the providers at the next start adds them again"
    ),
    "process autobot_shared/npu/worker_requests.py:_task_types": (
        "the task types each worker listed in its last health answer; the next health check asks the worker again"
    ),
    "redis ?autobot-backend/tools/description_compressor.py": (
        "compressed tool descriptions under a hash of the tool spec, with a TTL; a miss compresses it again. "
        "The entry covers every unreadable key of this module, so a new one here has to be a cache too"
    ),
}
