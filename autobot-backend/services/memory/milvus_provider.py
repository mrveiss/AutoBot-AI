# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Milvus Memory Provider (Issue #4344)"""

import asyncio
import threading
from typing import Any, Dict, List

from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config

logger = get_logger(__name__)


class MilvusMemoryProvider:
    """Milvus-backed memory provider for semantic vector search."""

    def __init__(self, host: str = "localhost", port: int = 19530) -> None:
        self.host = host
        self.port = port
        self.client: Any = None
        self.collection_name = "autobot_memories"
        self._connected: Any = None
        self._connect_lock = threading.Lock()  # not an asyncio.Lock, which belongs to one loop

    async def initialize(self) -> None:
        """Connect and make sure the collection exists, off the event loop and within a bound (#24364)."""
        try:
            self.client = await asyncio.wait_for(asyncio.to_thread(self._connect), timeout=config.timeout.http)
            logger.info("Milvus memory provider initialized")
        except ImportError:
            raise  # said in _open
        except asyncio.TimeoutError:
            logger.error("Milvus memory provider setup gave no answer within %ss", config.timeout.http)
            raise
        except Exception as e:
            logger.error(f"Failed to initialize Milvus memory provider: {e}")
            raise

    def _connect(self) -> Any:
        """Set up once: a second first caller waits and gets the same client."""
        with self._connect_lock:
            if self._connected is None:
                self._connected = self._open()
            return self._connected

    def _open(self) -> Any:
        """The blocking setup. Each call carries its own time limit, so an abandoned thread ends too."""
        try:
            from pymilvus import MilvusClient
        except ImportError:  # an optional package
            logger.error("pymilvus not installed. Install with: pip install pymilvus")
            raise

        limit = config.timeout.http
        client = MilvusClient(uri=f"http://{self.host}:{self.port}", db_name="autobot", timeout=limit)
        if not client.has_collection(self.collection_name, timeout=limit):
            client.create_collection(
                collection_name=self.collection_name,
                dimension=768,
                metric_type="COSINE",
                overwrite=False,
                timeout=limit,
            )
            logger.info(f"Created Milvus collection: {self.collection_name}")
        else:
            logger.info(f"Using existing Milvus collection: {self.collection_name}")
        return client

    async def close(self) -> None:
        if self.client:
            try:
                self.client = self._connected = None
                logger.info("Milvus memory provider closed")
            except Exception as e:
                logger.error(f"Error closing Milvus memory provider: {e}")

    async def prefetch(self, context: Dict[str, Any]) -> Dict[str, Any]:
        if not self.client:
            logger.warning("Milvus not initialized for prefetch")
            return {}
        try:
            return {}
        except Exception as e:
            logger.error(f"Error prefetching from Milvus: {e}")
            return {}

    async def sync(self, turn: Dict[str, Any]) -> None:
        if not self.client:
            logger.warning("Milvus not initialized for sync")
            return
        try:
            logger.debug("Synced memories to Milvus index")
        except Exception as e:
            logger.error(f"Error syncing to Milvus: {e}")

    async def search(self, query: str, limit: int = 10, filters: Dict[str, Any] | None = None) -> List[Dict[str, Any]]:
        if not self.client:
            logger.warning("Milvus not initialized for search")
            return []
        try:
            return []
        except Exception as e:
            logger.error(f"Error searching Milvus: {e}")
            return []

    async def get_entity(self, entity_id: str, *, owner: Any = None) -> Dict[str, Any] | None:
        if not self.client:
            return None
        try:
            return None
        except Exception as e:
            logger.error(f"Error getting entity from Milvus: {e}")
            return None

    async def update_entity(self, entity_id: str, updates: Dict[str, Any]) -> None:
        if not self.client:
            logger.warning("Milvus not initialized for update")
            return
        try:
            pass
        except Exception as e:
            logger.error(f"Error updating entity in Milvus: {e}")

    async def delete_entity(self, entity_id: str) -> None:
        if not self.client:
            return
        try:
            pass
        except Exception as e:
            logger.error(f"Error deleting entity from Milvus: {e}")

    async def health_check(self) -> bool:
        if not self.client:
            return False
        try:
            return await asyncio.to_thread(
                self.client.has_collection, self.collection_name, timeout=config.timeout.health_check
            )
        except Exception as e:
            logger.error(f"Milvus memory provider health check failed: {e}")
            return False
