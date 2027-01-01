# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Base Media Pipeline
# Issue #735: Organize media processing into dedicated pipelines

"""Base abstract class for media processing pipelines."""

import time
from abc import ABC, abstractmethod
from typing import Any, ClassVar, Dict, List

from autobot_shared.logging_manager import get_logger
from media.core.types import MediaInput, MediaType, PipelineMetrics, ProcessingResult


class MediaPipeline(ABC):
    """
    Abstract base class for media processing pipelines.

    Each media type (image, audio, video, etc.) should implement this
    interface to provide consistent processing capabilities.
    """

    def __init__(self, pipeline_name: str):
        """
        Initialize pipeline.

        Args:
            pipeline_name: Name identifier for this pipeline
        """
        self.pipeline_name = pipeline_name
        self.logger = get_logger(f"{__name__}.{pipeline_name}")
        self.metrics = PipelineMetrics()
        self._enabled = True

    @abstractmethod
    def supports(self, media_type: MediaType) -> bool:
        """
        Check if this pipeline supports the given media type.

        Args:
            media_type: The media type to check

        Returns:
            True if supported, False otherwise
        """
        raise NotImplementedError

    @abstractmethod
    async def process(self, media_input: MediaInput) -> ProcessingResult:
        """
        Process media input and return result.

        Args:
            media_input: Input data to process

        Returns:
            Processing result with data and metadata
        """
        raise NotImplementedError

    def enable(self) -> None:
        """Enable this pipeline for processing."""
        self._enabled = True
        self.logger.info("Pipeline '%s' enabled", self.pipeline_name)

    def disable(self) -> None:
        """Disable this pipeline from processing."""
        self._enabled = False
        self.logger.info("Pipeline '%s' disabled", self.pipeline_name)

    def is_enabled(self) -> bool:
        """Check if pipeline is enabled."""
        return self._enabled

    def get_metrics(self) -> PipelineMetrics:
        """Get current pipeline metrics."""
        return self.metrics

    def reset_metrics(self) -> None:
        """Reset pipeline metrics to zero."""
        self.metrics = PipelineMetrics()
        self.logger.debug("Pipeline '%s' metrics reset", self.pipeline_name)

    def _update_metrics(self, result: ProcessingResult) -> None:
        """Update pipeline metrics based on result. Helper for process()."""
        self.metrics.total_processed += 1

        if result.success:
            self.metrics.successful += 1
            # Update average confidence
            total_confidence = self.metrics.average_confidence * (self.metrics.successful - 1) + result.confidence
            self.metrics.average_confidence = total_confidence / self.metrics.successful
        else:
            self.metrics.failed += 1

        # Update average processing time
        total_time = self.metrics.average_time * (self.metrics.total_processed - 1) + result.processing_time
        self.metrics.average_time = total_time / self.metrics.total_processed


class BasePipeline(MediaPipeline):
    """
    Base implementation of MediaPipeline with common functionality.

    Subclasses can override specific methods while inheriting shared logic.

    Subclasses declare two class-level constants — ``PIPELINE_NAME`` and
    ``SUPPORTED_TYPES`` — which serve as defaults when the constructor is
    called with no arguments (the historical ``Pipeline()`` factory call).
    Factory callers (``cls(name, supported_types)``) keep working because
    explicit args still override the class-level defaults. This eliminated
    five identical ``__init__`` blocks across the document/link/audio/video/
    image subclasses (#6779, follow-up to #6755 / #6660).
    """

    # Subclasses override these. ``None`` here means "no default" — passing
    # ``None`` to ``__init__`` then raises so we never silently construct
    # a misconfigured pipeline.
    PIPELINE_NAME: ClassVar[str | None] = None
    SUPPORTED_TYPES: ClassVar[List[MediaType] | None] = None

    def __init__(
        self,
        pipeline_name: str | None = None,
        supported_types: List[MediaType] | None = None,
    ):
        """
        Initialize base pipeline.

        Args:
            pipeline_name: Name identifier for this pipeline.  Falls back to
                the subclass's ``PIPELINE_NAME`` class attribute when omitted.
            supported_types: Media types this pipeline supports.  Falls back
                to the subclass's ``SUPPORTED_TYPES`` class attribute when
                omitted.
        """
        resolved_name = pipeline_name if pipeline_name is not None else self.PIPELINE_NAME
        if resolved_name is None:
            raise TypeError(
                f"{type(self).__name__} requires 'pipeline_name' argument or " "PIPELINE_NAME class attribute"
            )
        resolved_types = supported_types if supported_types is not None else self.SUPPORTED_TYPES
        if resolved_types is None:
            raise TypeError(
                f"{type(self).__name__} requires 'supported_types' argument or " "SUPPORTED_TYPES class attribute"
            )
        super().__init__(resolved_name)
        self.supported_types = resolved_types

    def supports(self, media_type: MediaType) -> bool:
        """Check if media type is in supported types list."""
        return media_type in self.supported_types

    async def process(self, media_input: MediaInput) -> ProcessingResult:
        """
        Process media with error handling and metrics tracking.

        Args:
            media_input: Input to process

        Returns:
            Processing result
        """
        if not self.is_enabled():
            return ProcessingResult(
                result_id=f"{self.pipeline_name}_{media_input.media_id}",
                media_id=media_input.media_id,
                media_type=media_input.media_type,
                intent=media_input.intent,
                success=False,
                confidence=0.0,
                result_data=None,
                processing_time=0.0,
                error_message=f"Pipeline '{self.pipeline_name}' is disabled",
            )

        if not self.supports(media_input.media_type):
            return ProcessingResult(
                result_id=f"{self.pipeline_name}_{media_input.media_id}",
                media_id=media_input.media_id,
                media_type=media_input.media_type,
                intent=media_input.intent,
                success=False,
                confidence=0.0,
                result_data=None,
                processing_time=0.0,
                error_message=(f"Media type {media_input.media_type.value} " f"not supported by {self.pipeline_name}"),
            )

        start_time = time.time()
        try:
            result = await self._process_impl(media_input)
            result.processing_time = time.time() - start_time
            self._update_metrics(result)
            return result

        except Exception as e:
            processing_time = time.time() - start_time
            self.logger.error("Pipeline '%s' processing failed: %s", self.pipeline_name, e)
            result = ProcessingResult(
                result_id=f"{self.pipeline_name}_{media_input.media_id}",
                media_id=media_input.media_id,
                media_type=media_input.media_type,
                intent=media_input.intent,
                success=False,
                confidence=0.0,
                result_data=None,
                processing_time=processing_time,
                error_message=str(e),
            )
            self._update_metrics(result)
            return result

    @abstractmethod
    async def _process_impl(self, media_input: MediaInput) -> ProcessingResult:
        """
        Actual processing implementation (override in subclasses).

        Args:
            media_input: Input to process

        Returns:
            Processing result
        """
        raise NotImplementedError


class ResultDataPipeline(BasePipeline):
    """A pipeline that analyzes its input into a dict and scores it (document, image, video, link)."""

    @abstractmethod
    async def _analyze(self, media_input: MediaInput) -> Dict[str, Any]:
        """Turn the input into the result data."""
        raise NotImplementedError

    @abstractmethod
    def _calculate_confidence(self, result_data: Dict[str, Any]) -> float:
        """How far the result data can be trusted, 0 to 1."""
        raise NotImplementedError

    async def _process_impl(self, media_input: MediaInput) -> ProcessingResult:
        """Analyze the input, score the result and wrap both."""
        result_data = await self._analyze(media_input)
        return ProcessingResult(
            result_id=f"{self.PIPELINE_NAME}_{media_input.media_id}",
            media_id=media_input.media_id,
            media_type=media_input.media_type,
            intent=media_input.intent,
            success=True,
            confidence=self._calculate_confidence(result_data),
            result_data=result_data,
            processing_time=0.0,  # Set by BasePipeline
        )
