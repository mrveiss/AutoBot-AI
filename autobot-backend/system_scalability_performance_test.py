# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""How the cost of AutoBot's components grows with many keys, many requests and many rounds.

Split from ``system_benchmarks_performance_test.py`` (#15409), whose header says what a budget here means.
"""

import asyncio
import time
from unittest.mock import AsyncMock, patch

import psutil
import pytest

from autobot_shared.perf_work_budget import assert_within_work_budget, recording_work_units
from config.manager import ConfigManager
from multimodal_processor import (
    ModalityType,
    MultiModalInput,
    MultimodalProcessingIntent,
    MultiModalProcessor,
)
from testkit.multimodal_result import PROCESS_CALIBRATED_UNDER, mock_processed_result

pytestmark = pytest.mark.performance


@pytest.fixture(autouse=True)
def _record_work_units(record_property):
    """#15055: send every measurement to the junit XML, green runs included."""
    with recording_work_units(record_property):
        yield


class TestScalabilityBenchmarks:
    """Test system scalability characteristics"""

    def test_config_scalability_with_many_keys(self):
        """Test config manager scalability with many configuration keys"""
        config_manager = ConfigManager()

        # Add many configuration keys
        num_keys = 1000
        start_time = time.time()

        for i in range(num_keys):
            config_manager.set_nested(f"scale_test.section_{i // 100}.key_{i}", f"value_{i}")

        set_time = (time.time() - start_time) * 1000

        # Setting 1000 keys should be reasonable
        assert_within_work_budget(set_time, 6.0, f"Setting {num_keys} config keys")

        # Test retrieval performance with many keys
        start_time = time.time()
        for i in range(0, num_keys, 10):  # Test every 10th key
            value = config_manager.get_nested(f"scale_test.section_{i // 100}.key_{i}")
            assert value == f"value_{i}"

        get_time = (time.time() - start_time) * 1000
        assert_within_work_budget(get_time, 1.0, "Reading config keys with many configs loaded")

    @pytest.mark.asyncio
    async def test_multimodal_processor_scalability(self):
        """Test multi-modal processor scalability with many concurrent requests"""
        processor = MultiModalProcessor()

        # Create many test inputs
        num_inputs = 50
        inputs = [
            MultiModalInput(
                input_id=f"scale_test_{i}",
                modality_type=ModalityType.TEXT,
                intent=MultimodalProcessingIntent.DECISION_MAKING,
                data=f"Scale test {i}",
            )
            for i in range(num_inputs)
        ]

        # Mock processor for consistent results. #13162: `_store_result` is
        # mocked for the same reason as in the concurrency benchmark of the other file — it
        # writes every result to the shared SQLite memory database, whose write
        # lock serializes concurrent callers, so it measured disk contention
        # rather than the processor's scalability. The budget is unchanged.
        with (
            patch.object(processor.context_processor, "process", new_callable=AsyncMock) as mock_process,
            patch.object(processor, "_store_result", new_callable=AsyncMock),
        ):
            mock_process.return_value = mock_processed_result(processing_time=0.02)

            # Process all inputs concurrently
            start_time = time.time()
            tasks = [processor.process(inp) for inp in inputs]
            results = await asyncio.gather(*tasks)
            total_time = (time.time() - start_time) * 1000

            # Should handle many concurrent requests efficiently
            assert_within_work_budget(
                total_time, 30.0, f"Scaling to {num_inputs} concurrent requests", PROCESS_CALIBRATED_UNDER
            )
            assert len(results) == num_inputs
            assert all(r.success for r in results)

    def test_memory_usage_stability(self):
        """Test memory usage stability under load"""
        import gc

        config_manager = ConfigManager()
        # #13199: pin the sync cache — get_nested() would otherwise reload from disk
        # after CACHE_DURATION (30s) and discard the keys written below, making the
        # loop measure an empty config instead of a populated one.
        config_manager.CACHE_DURATION = float("inf")
        process = psutil.Process()

        # Get baseline memory
        gc.collect()
        initial_memory = process.memory_info().rss / 1024 / 1024

        # Perform many operations.
        # #13199: use the nested writer/readers consistently — get_config_section()
        # traverses dot paths, so keys written with the flat set()/get() pair were
        # invisible to it and the section loop would have measured empty dicts.
        for iteration in range(10):
            # Add many configs
            for i in range(100):
                config_manager.set_nested(f"memory_test.iter_{iteration}.key_{i}", f"data_{i}")

            # Get many configs
            for i in range(100):
                config_manager.get_nested(f"memory_test.iter_{iteration}.key_{i}")

            # Get sections
            for i in range(10):
                config_manager.get_config_section(f"memory_test.iter_{iteration}")

        # Check final memory
        gc.collect()
        final_memory = process.memory_info().rss / 1024 / 1024
        memory_growth = final_memory - initial_memory

        # Memory growth should be reasonable (less than 100MB)
        assert memory_growth < 100.0, f"Excessive memory growth: {memory_growth}MB"
