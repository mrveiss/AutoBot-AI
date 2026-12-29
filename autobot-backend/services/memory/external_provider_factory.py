# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""External Provider Factory (Issue #4344)"""

import threading
from enum import Enum

from autobot_shared.logging_manager import get_logger
from autobot_shared.single_flight import SingleFlight
from autobot_shared.ssot_config import config

logger = get_logger(__name__)


class ProviderType(str, Enum):
    """Enum for supported external provider types."""

    REDIS = "redis"
    MILVUS = "milvus"


class ExternalProviderFactory:
    """Factory for creating and managing external memory providers."""

    _instance = None
    _instance_lock = threading.Lock()
    _external_provider = None
    _provider_type: ProviderType | None = None
    _setup: SingleFlight[str, None] = SingleFlight()

    def __new__(cls):
        # Issue #11637: double-checked locking for concurrent first access.
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    async def get_provider(cls, provider_type: ProviderType = None):
        """Get or create the configured external provider."""
        if provider_type is None:
            provider_type = cls._get_configured_provider()

        if provider_type is None:
            logger.info("No external provider configured")
            return None

        if cls._provider_type and cls._provider_type != provider_type:
            raise ValueError(
                f"Cannot switch from {cls._provider_type} to {provider_type}. "
                "At most one external provider allowed at a time."
            )

        if cls._external_provider is None:
            cls._provider_type = provider_type  # claimed before the first await: a second type is refused
            await cls._setup.run("external", lambda: cls._build_provider(provider_type))

        return cls._external_provider

    @classmethod
    async def _build_provider(cls, provider_type: ProviderType) -> None:
        """Publish the provider only once it initialised; a failure keeps nothing (#24257)."""
        try:
            provider = cls._create_provider(provider_type)
            await provider.initialize()
        except BaseException:
            cls._provider_type = None
            raise
        cls._external_provider = provider
        logger.info("Initialized external provider: %s", provider_type)

    @classmethod
    def _get_configured_provider(cls) -> ProviderType | None:
        try:
            provider_name = getattr(config, "external_memory_provider", None)
            if provider_name:
                return ProviderType(provider_name.lower())
        except (ValueError, AttributeError):
            logger.debug("No external memory provider configured")
        return None

    @classmethod
    def _create_provider(cls, provider_type: ProviderType):
        if provider_type == ProviderType.REDIS:
            from .redis_provider import RedisMemoryProvider

            return RedisMemoryProvider()
        elif provider_type == ProviderType.MILVUS:
            from .milvus_provider import MilvusMemoryProvider

            return MilvusMemoryProvider(
                host=getattr(config, "milvus_host", "localhost"),
                port=getattr(config, "milvus_port", 19530),
            )
        else:
            raise ValueError(f"Unsupported provider type: {provider_type}")

    @classmethod
    async def close(cls) -> None:
        pending = cls._setup.live("external")
        if pending:  # a provider still being set up is closed too
            await cls._setup.wait(pending)
        if cls._external_provider:
            try:
                await cls._external_provider.close()
                cls._external_provider = None
                cls._provider_type = None
                logger.info("External provider closed")
            except Exception as e:
                logger.error(f"Error closing external provider: {e}")

    @classmethod
    async def health_check(cls) -> bool:
        try:
            provider = await cls.get_provider()
            return True if provider is None else await provider.health_check()
        except Exception as e:
            logger.error(f"External provider health check failed: {e}")
            return False
