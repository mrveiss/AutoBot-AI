#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Test script to compare LangChain vs LlamaIndex Redis vector store integrations
for the AutoBot project's existing Redis data.
"""

import asyncio
import logging
import sys
import time
from pathlib import Path

from autobot_shared.network_constants import ServiceURLs
from autobot_shared.paths import project_root
from autobot_shared.redis_client import require_redis_client
from autobot_shared.redis_management.database_names import database_number
from autobot_shared.redis_management.endpoint import resolve_redis_endpoint

# The sibling helper module lives beside this script; put its directory on the path so the import
# resolves when the file is imported (pytest, tooling) as well as when it is run.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from langchain_redis_arm import INSTALL_HINT, NOT_MEASURED, ModernArmUnavailable, load_redis_vector_store  # noqa: E402

# Add the project root to the Python path
sys.path.insert(0, str(project_root()))

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)


class SearchIndexUnavailable(RuntimeError):
    """The database cannot hold a search index, so the probe that needs one was not run."""


def _require_indexable(database: str) -> None:
    """Refuse a database Redis Search cannot index: FT.CREATE works in database 0 only."""
    number = database_number(database)
    if number != 0:
        raise SearchIndexUnavailable(
            f"the '{database}' database is number {number}, and Redis Search keeps indexes in database 0 only. "
            "Test documents must not be written to database 0, which holds live data."
        )


async def test_redis_connection():
    """Test basic Redis connectivity"""
    logger.info("=== Testing Redis Connection ===")
    try:
        client = require_redis_client(database="knowledge", decode_responses=True)
        client.ping()
        logger.info("✅ Redis connection successful")

        # Check existing indices
        try:
            indices = client.execute_command("FT._LIST")
            logger.info(f"Available indices: {indices}")
        except Exception as e:
            logger.warning(f"Could not list indices: {e}")

        # Count existing vectors
        try:
            keys = client.scan_iter(match="llama_index*")
            vector_count = sum(1 for _ in keys)
            logger.info(f"Existing vector documents: {vector_count}")
        except Exception as e:
            logger.warning(f"Could not count vectors: {e}")

        return True
    except Exception as e:
        logger.error(f"❌ Redis connection failed: {e}")
        return False


async def test_llamaindex_redis():
    """Test LlamaIndex Redis integration with existing data"""
    logger.info("\n=== Testing LlamaIndex Redis Integration ===")
    try:
        _require_indexable("knowledge")
        from llama_index.core import StorageContext, VectorStoreIndex
        from llama_index.embeddings.ollama import OllamaEmbedding
        from llama_index.vector_stores.redis import RedisVectorStore
        from llama_index.vector_stores.redis.schema import RedisVectorStoreSchema

        # Create schema matching existing data
        schema = RedisVectorStoreSchema(
            index_name="llama_index",
            prefix="llama_index/vector",
            overwrite=False,  # Don't overwrite existing index
        )

        # Initialize vector store
        # The store creates a missing index as it is built; this probe only reads, so a missing one fails it here.
        require_redis_client(database="knowledge").execute_command("FT.INFO", "llama_index")
        # The database goes in the URL: the store ignores a ``redis_kwargs`` db.
        vector_store = RedisVectorStore(
            schema=schema, redis_url=resolve_redis_endpoint().url(database_number("knowledge"))
        )

        # Test embedding model
        embed_model = OllamaEmbedding(model_name="nomic-embed-text:latest", base_url=ServiceURLs.OLLAMA_LOCAL)

        # Create index from existing vector store
        storage_context = StorageContext.from_defaults(vector_store=vector_store)
        index = VectorStoreIndex.from_vector_store(
            vector_store=vector_store,
            storage_context=storage_context,
            embed_model=embed_model,
        )

        # Test query
        query_engine = index.as_query_engine()
        test_query = "deployment configuration"

        # Wrap synchronous call in thread to prevent blocking
        response = await asyncio.to_thread(query_engine.query, test_query)

        logger.info(f"✅ LlamaIndex query successful: {len(response.source_nodes)} results")
        for i, node in enumerate(response.source_nodes[:2]):
            logger.info(f"  Result {i+1}: {node.text[:100]}... (score: {node.score})")

        return True, len(response.source_nodes)

    except SearchIndexUnavailable as exc:
        logger.warning("LlamaIndex probe NOT RUN: %s", exc)
        return False, 0
    except Exception as e:
        logger.error(f"❌ LlamaIndex Redis test failed: {e}")
        import traceback

        logger.error(traceback.format_exc())
        return False, 0


def _create_vector_store(modern_langchain: bool, embeddings):
    """
    Create LangChain Redis vector store.

    Helper for test_langchain_redis (#825).

    #14871: this used to re-decide which package to use by catching its own
    ImportError, independently of the caller's ``modern_langchain`` flag. On a
    machine without langchain-redis that silently handed the LEGACY class the
    MODERN keyword arguments. The store class is now chosen once, by the
    caller, and passed down.

    Args:
        modern_langchain: Whether the modern langchain-redis package is in use
        embeddings: Embeddings instance

    Returns:
        Vector store instance
    """
    if modern_langchain:
        LangChainRedisStore = load_redis_vector_store()
    else:
        from langchain_community.vectorstores.redis import Redis as LangChainRedisStore

    if modern_langchain:
        return LangChainRedisStore(
            index_name="autobot_langchain",
            embedding=embeddings,
            # This store takes the test documents below, so it stays out of the knowledge database.
            redis_url=resolve_redis_endpoint().url(database_number("prompts")),
        )
    else:
        return LangChainRedisStore(
            # Takes the test documents too, so it also stays out of the knowledge and main databases.
            redis_url=resolve_redis_endpoint().url(database_number("prompts")),
            index_name="autobot_langchain_legacy",
            embedding_function=embeddings.embed_query,
            content_key="text",
            metadata_key="metadata",
            vector_key="vector",
        )


async def _test_existing_data_access(embeddings):
    """
    Try to access existing LlamaIndex data.

    Helper for test_langchain_redis (#825).

    Args:
        embeddings: Embeddings instance

    Returns:
        Tuple of (success, count)
    """
    try:
        LangChainRedisStore = load_redis_vector_store()
    except ModernArmUnavailable as exc:
        logger.warning("Existing-data access NOT ATTEMPTED: %s", exc)
        return False, 0

    try:
        _require_indexable("knowledge")
        existing_store = LangChainRedisStore(
            index_name="llama_index",
            embedding=embeddings,
            redis_url=resolve_redis_endpoint().url(database_number("knowledge")),
        )

        existing_results = await asyncio.to_thread(existing_store.similarity_search, "deployment configuration", k=3)
        logger.info(f"✅ Accessed existing data: {len(existing_results)} results")
        return True, len(existing_results)

    except Exception as e:
        logger.warning(f"Could not access existing data: {e}")
        return False, 0


async def test_langchain_redis():
    """Test LangChain Redis integration with existing data.

    Returns ``(success, count, arm)``. The third element is #14871: a run on
    the LEGACY langchain_community store returns ``success=True`` exactly like
    a run on the modern one, so a caller reading two elements cannot tell
    which library it just measured — and the recommendation in ``main`` is
    drawn from that number.
    """
    logger.info("\n=== Testing LangChain Redis Integration ===")
    arm = NOT_MEASURED
    try:
        _require_indexable("prompts")  # before the store is built: building it creates the index
        # #14871: this probe's try body was an empty `pass`, so the import it
        # was meant to attempt had been stripped and `modern_langchain` was
        # unconditionally True. The script logged "Using new langchain-redis
        # package" on every machine, installed or not, and then built the legacy
        # store with modern keyword arguments. The probe now actually probes.
        try:
            load_redis_vector_store()
            modern_langchain = True
            arm = "langchain-redis"
            logger.info("Modern arm: using the langchain-redis package")
        except ModernArmUnavailable as exc:
            modern_langchain = False
            logger.warning(
                "MODERN ARM NOT MEASURED - falling back to the legacy "
                "langchain_community Redis store. This run compares one "
                "library, not two (%s). Install it with: %s",
                exc,
                INSTALL_HINT,
            )

        try:
            from langchain_ollama import OllamaEmbeddings
        except ImportError:
            from langchain_community.embeddings import OllamaEmbeddings

            logger.warning("langchain-ollama not installed, using deprecated " "langchain_community fallback")

        # Initialize embedding model
        embeddings = OllamaEmbeddings(model="nomic-embed-text:latest", base_url=ServiceURLs.OLLAMA_LOCAL)

        vector_store = _create_vector_store(modern_langchain, embeddings)

        # Test with a simple document to see if it can connect
        test_docs = ["This is a test document for LangChain Redis integration"]
        test_metadata = [{"source": "test", "type": "integration_test"}]

        # Add test document
        doc_ids = await asyncio.to_thread(vector_store.add_texts, test_docs, metadatas=test_metadata)
        logger.info(f"✅ Added test document with IDs: {doc_ids}")

        # Test similarity search
        results = await asyncio.to_thread(vector_store.similarity_search, "test document", k=3)

        logger.info(f"✅ LangChain similarity search successful: {len(results)} results")
        for i, doc in enumerate(results[:2]):
            logger.info(f"  Result {i+1}: {doc.page_content[:100]}...")

        # Try to access existing LlamaIndex data by changing index
        if modern_langchain:
            success, count = await _test_existing_data_access(embeddings)
            if success:
                return True, count, arm
            return True, len(results), arm

        return True, len(results), arm

    except SearchIndexUnavailable as exc:
        logger.warning("LangChain probe NOT RUN, nothing was written: %s", exc)
        return False, 0, NOT_MEASURED
    except Exception as e:
        logger.error(f"❌ LangChain Redis test failed: {e}")
        import traceback

        logger.error(traceback.format_exc())
        return False, 0, arm


async def compare_performance():
    """Compare performance characteristics"""
    logger.info("\n=== Performance Comparison ===")

    # Test LlamaIndex performance
    llamaindex_time = 0
    llamaindex_results = 0
    try:
        start_time = time.time()
        success, count = await test_llamaindex_redis()
        llamaindex_time = time.time() - start_time
        llamaindex_results = count if success else 0
        logger.info(f"LlamaIndex: {llamaindex_time:.2f}s, {llamaindex_results} results")
    except Exception as e:
        logger.error(f"LlamaIndex performance test failed: {e}")

    # Test LangChain performance
    langchain_time = 0
    langchain_results = 0
    langchain_arm = NOT_MEASURED
    try:
        start_time = time.time()
        success, count, langchain_arm = await test_langchain_redis()
        langchain_time = time.time() - start_time
        langchain_results = count if success else 0
        logger.info(f"LangChain ({langchain_arm}): {langchain_time:.2f}s, {langchain_results} results")
    except Exception as e:
        logger.error(f"LangChain performance test failed: {e}")

    return {
        "llamaindex": {"time": llamaindex_time, "results": llamaindex_results},
        # #14871: which arm produced this number, threaded end-to-end the way
        # redis_final_analysis and redis_vector_analysis thread it. Without it
        # the recommendation below reads a legacy measurement as a modern one.
        "langchain": {"time": langchain_time, "results": langchain_results, "arm": langchain_arm},
    }


async def analyze_existing_data():
    """Analyze the structure of existing Redis vector data"""
    logger.info("\n=== Analyzing Existing Redis Data ===")
    try:
        client = require_redis_client(database="knowledge", decode_responses=True)

        # Get sample documents
        sample_keys = list(client.scan_iter(match="llama_index/vector*", count=5))
        logger.info(f"Sample keys: {len(sample_keys)}")

        if sample_keys:
            sample_doc = client.hgetall(sample_keys[0])
            logger.info("Sample document structure:")
            for key, value in sample_doc.items():
                if key == "vector":
                    logger.info(f"  {key}: <binary vector data - {len(value)} bytes>")
                elif key == "_node_content":
                    logger.info(f"  {key}: <node metadata - {len(value)} chars>")
                else:
                    logger.info(f"  {key}: {str(value)[:100]}...")

        # Check index configuration
        try:
            index_info = client.execute_command("FT.INFO", "llama_index")
            vector_config = None
            for i in range(0, len(index_info), 2):
                if index_info[i] == "attributes":
                    attrs = index_info[i + 1]
                    for j in range(0, len(attrs), 6):
                        if j + 1 < len(attrs) and attrs[j + 1] == "vector":
                            vector_config = attrs[j : j + 6]
                            break

            if vector_config:
                logger.info(f"Vector field config: {vector_config}")

        except Exception as e:
            logger.warning(f"Could not get index info: {e}")

        return sample_doc if sample_keys else {}

    except Exception as e:
        logger.error(f"❌ Data analysis failed: {e}")
        return {}


async def main():
    """Main comparison function"""
    logger.info("Starting Redis Vector Store Comparison")

    # Test basic connectivity
    redis_ok = await test_redis_connection()
    if not redis_ok:
        logger.error("Redis connection failed - cannot proceed")
        return

    # Analyze existing data structure
    await analyze_existing_data()

    # Compare implementations
    performance = await compare_performance()

    # Generate recommendation
    logger.info("\n=== RECOMMENDATION ===")

    # #14871: every branch below reasons about how "LangChain" performed. If the
    # modern arm never ran, the number came from the legacy
    # langchain_community store and naming LangChain either way describes a
    # comparison that did not happen.
    if performance["langchain"]["arm"] == NOT_MEASURED:
        logger.warning(
            "The modern langchain-redis arm was NOT MEASURED - any LangChain "
            "number below came from the legacy langchain_community store. "
            "The reason is logged above. If the package is missing, install it and re-run: %s",
            INSTALL_HINT,
        )

    if performance["llamaindex"]["results"] > 0 and performance["langchain"]["results"] > 0:
        logger.info("Both implementations can access data successfully")

        if performance["llamaindex"]["time"] < performance["langchain"]["time"]:
            logger.info("✅ RECOMMEND: Stick with LlamaIndex (faster performance)")
        else:
            logger.info("✅ RECOMMEND: Consider LangChain (better performance)")

    elif performance["llamaindex"]["results"] > 0:
        logger.info("✅ RECOMMEND: Fix and keep LlamaIndex (can access existing data)")

    elif performance["langchain"]["results"] > 0:
        logger.info("✅ RECOMMEND: Migrate to LangChain (working implementation)")

    else:
        logger.info("❌ Both implementations have issues - need deeper investigation")

    logger.info(f"\nPerformance summary: {performance}")


if __name__ == "__main__":
    asyncio.run(main())
