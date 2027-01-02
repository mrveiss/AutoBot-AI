# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Pipeline Runner - Orchestrator for ECL pipeline execution.

Issue #759: Knowledge Pipeline Foundation - Extract, Cognify, Load (ECL).
"""

from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from knowledge.ingest_sanitize import INJECTION_ROUTE, sanitize_fact_content

from .base import PipelineContext, PipelineResult
from .registry import TaskRegistry

logger = get_logger(__name__)


class PipelineRunner:
    """
    Orchestrates Extract → Cognify → Load pipeline execution.

    Loads task configurations, instantiates tasks from registry,
    executes stages in sequence with batching, and tracks metrics.
    """

    def __init__(self, pipeline_config: Dict[str, Any]):
        """
        Initialize pipeline runner with configuration.

        Args:
            pipeline_config: Pipeline configuration dict with stages
        """
        self.config = pipeline_config
        self.batch_size = pipeline_config.get("batch_size", 10)

    async def run(self, input_data: Any, context: PipelineContext) -> PipelineResult:
        """
        Execute complete ECL pipeline.

        Args:
            input_data: Raw input data (document text, file path, etc.)
            context: Pipeline execution context

        Returns:
            Pipeline execution result with metrics
        """
        start_time = now_utc()
        result = PipelineResult(document_id=context.document_id, started_at=start_time)

        stage = "extract"
        try:
            extracted_data = await self._run_extract_stage(input_data, context)
            result.chunks_processed = len(extracted_data)

            stage = "cognify"
            cognified_data = await self._run_cognify_stage(extracted_data, context)
            self._update_result_counts(result, cognified_data)

            stage = "load"
            await self._run_load_stage(cognified_data, context)

        except Exception as e:
            logger.error("Pipeline error for doc %s in the %s stage: %s", context.document_id, stage, e)
            # #17274: the run endpoint answers with this list, so it names the stage and not the exception's text.
            result.errors.append(f"The {stage} stage failed; the server log has the cause.")

        end_time = now_utc()
        result.completed_at = end_time
        result.duration_seconds = (end_time - start_time).total_seconds()

        return result

    async def _run_extract_stage(self, input_data: Any, context: PipelineContext) -> List[Any]:
        """
        Run Extract stage tasks. Helper for run (Issue #665).

        Args:
            input_data: Raw input data
            context: Pipeline context

        Returns:
            List of extracted data objects
        """
        # #13708 round 4 + #17033: every extract task below (classify_document,
        # chunk_text, extract_metadata) receives the same input_data, so
        # sanitizing it once here, before chunking, means every chunk, RAPTOR
        # summary and entity/relationship derived from those chunks is already
        # clean by the time chromadb_loader.py/sqlite_loader.py persist them.
        # Guarded to a str the same way SemanticChunker.process() checks shape.
        #
        # `sanitize_fact_content` and not its two halves: it is the declared rule
        # for text entering the KB (`sanitize_fact_content`) and it fixes the order
        # -- injection pass, THEN credential redaction -- plus the provenance
        # stamp. Calling `sanitize_for_storage` and `redact_content` separately
        # here would be a second definition of one question, in the module that
        # can least afford it.
        #
        # It has to happen on THIS path or not at all: the load stage writes
        # straight to the stores (chromadb_loader.py, sqlite_loader.py,
        # redis_graph_loader.py), so nothing here reaches store_fact's chokepoint
        # in knowledge/facts.py's `store_fact`. The ECL path is 1 of 26 writers that
        # bypass it; the class is #17649.
        if isinstance(input_data, str):
            context.metadata.setdefault(INJECTION_ROUTE, "ecl_pipeline")
            input_data, context.metadata = sanitize_fact_content(input_data, context.metadata)

        extract_config = self.config.get("extract", [])
        extracted_data = []

        for task_config in extract_config:
            task_name = task_config["task"]
            task_class = TaskRegistry.get_task("extract", task_name)
            if task_class is None:
                raise ValueError(f"Extractor '{task_name}' not registered")
            task_instance = task_class(**task_config.get("params", {}))

            async for item in task_instance.process(input_data, context):
                extracted_data.append(item)

        logger.info("Extract stage: %d items", len(extracted_data))
        return extracted_data

    async def _run_cognify_stage(self, extracted_data: List[Any], context: PipelineContext) -> Dict[str, List[Any]]:
        """
        Run Cognify stage tasks. Helper for run (Issue #665).

        Args:
            extracted_data: Extracted data from previous stage
            context: Pipeline context

        Returns:
            Dict of cognified data by category
        """
        cognify_config = self.config.get("cognify", [])
        context.chunks = extracted_data

        for task_config in cognify_config:
            task_name = task_config["task"]
            task_class = TaskRegistry.get_task("cognify", task_name)
            if task_class is None:
                raise ValueError(f"Cognifier '{task_name}' not registered")
            task_instance = task_class(**task_config.get("params", {}))
            context = await task_instance.process(context)

        cognified_data: Dict[str, List[Any]] = {
            "entities": list(context.entities),
            "relationships": list(context.relationships),
            "events": list(context.events),
            "summaries": list(context.summaries),
        }

        self._log_cognify_stats(cognified_data)
        return cognified_data

    def _log_cognify_stats(self, cognified_data: Dict[str, List[Any]]) -> None:
        """
        Log cognify stage statistics. Helper for _run_cognify_stage (Issue #665).

        Args:
            cognified_data: Cognified data dict
        """
        logger.info(
            "Cognify stage: %d entities, %d relationships, %d events, %d summaries",
            len(cognified_data["entities"]),
            len(cognified_data["relationships"]),
            len(cognified_data["events"]),
            len(cognified_data["summaries"]),
        )

    async def _run_load_stage(self, cognified_data: Dict[str, List[Any]], context: PipelineContext) -> None:
        """
        Run Load stage tasks. Helper for run (Issue #665).

        Args:
            cognified_data: Cognified data to persist
            context: Pipeline context
        """
        load_config = self.config.get("load", [])

        context.entities = cognified_data.get("entities", [])
        context.relationships = cognified_data.get("relationships", [])
        context.events = cognified_data.get("events", [])
        context.summaries = cognified_data.get("summaries", [])

        for task_config in load_config:
            task_name = task_config["task"]
            task_class = TaskRegistry.get_task("load", task_name)
            if task_class is None:
                raise ValueError(f"Loader '{task_name}' not registered")
            task_instance = task_class(**task_config.get("params", {}))
            await task_instance.load(context)

        logger.info("Load stage: persisted all data")

    def _update_result_counts(self, result: PipelineResult, cognified_data: Dict[str, List[Any]]) -> None:
        """
        Update result with cognified data counts. Helper for run (Issue #665).

        Args:
            result: Pipeline result to update
            cognified_data: Cognified data dict
        """
        result.entities_extracted = len(cognified_data.get("entities", []))
        result.relationships_extracted = len(cognified_data.get("relationships", []))
        result.events_extracted = len(cognified_data.get("events", []))
        result.summaries_generated = len(cognified_data.get("summaries", []))
