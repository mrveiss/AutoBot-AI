#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Redis Memory Graph Initialization Script

This script initializes the Redis Stack infrastructure for AutoBot's Memory Graph system,
including index creation, schema validation, data migration, and performance benchmarking.

Database: Redis Stack DB 0 (RedisSearch limitation)
Indexes and keys are the runtime's own: both are written through ``autobot_memory_graph``, so this
script holds no second copy of their names (#13552). Documents an older version seeded under
``memory:graph:*`` are left where they are.
Specification: ${AUTOBOT_PROJECT_ROOT:-/opt/autobot/code_source}/docs/database/REDIS_MEMORY_GRAPH_SPECIFICATION.md

Features:
- RedisJSON + RedisSearch index creation
- Conversation transcript migration to entity/relation graph (off, #13840)
- Index validation and performance testing
- Comprehensive logging and error handling
- Idempotent operations (safe to re-run)
- Rollback capability on failure

Usage:
    python init_memory_graph_redis.py [--migrate] [--validate] [--benchmark] [--rollback]

    --migrate is off (#13840): these entries stay off until each is found by its exact id and is removed
    together with its chat, user or secret. It writes no conversation entry and exits non-zero; other
    requested steps still run. When on, it reads AUTOBOT_LEGACY_TRANSCRIPTS_DIR (SSOT config, relative to
    AUTOBOT_BASE_DIR) -- the same directory the backend resolves (#18293).
"""

import argparse
import asyncio
import json
import logging
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import redis
from redis.commands.search.query import Query

# Runs from any directory with no PYTHONPATH: put the repository root on the path for
# `autobot_shared` (#18289) and the backend for `autobot_memory_graph` (#13552).
_REPO_ROOT = Path(__file__).resolve().parents[4]
for _path in (str(_REPO_ROOT / "autobot-backend"), str(_REPO_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from autobot_memory_graph import UNSCOPED_ALL_USERS, AutoBotMemoryGraph, OwnerScope  # noqa: E402
from autobot_memory_graph.entity_upsert import ENTITY_KEY_PREFIX  # noqa: E402
from autobot_memory_graph.held_writes import held_migration  # noqa: E402
from autobot_memory_graph.owner_index import ENTITY_INDEX_NAME, FULLTEXT_INDEX_NAME  # noqa: E402
from autobot_memory_graph.owner_scope import owner_fields  # noqa: E402
from autobot_shared.paths import project_root  # noqa: E402
from autobot_shared.redis_client import require_redis_client  # noqa: E402
from autobot_shared.redis_utils import decode_redis_value  # noqa: E402
from autobot_shared.store_authority import legacy_conversation_transcripts_dir  # noqa: E402

# #14517: the log path was a shell placeholder in a plain string literal. Python
# never expands one, so FileHandler was handed a directory that cannot exist and
# raised at import time -- every entry point in this module was dead. Resolving it
# makes the handler reachable, so the directory has to be created first: a fresh
# checkout has no logs/ at all, and FileHandler does not create parents (#13149).
_LOG_PATH = project_root() / "logs" / "database" / "memory_graph_init.log"
_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(_LOG_PATH, mode="a", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)


class MemoryGraphInitializer:
    """Initialize and configure Redis Memory Graph infrastructure"""

    def __init__(self):
        """Initialize Redis connection for Memory Graph

        NOTE: RedisSearch requires DB 0.

        The connection comes from the canonical client (#18553), which reads host, port and
        credentials from SSOT config; ``memory`` is the registry's DB 0 alias.
        """
        self.redis_database = "memory"  # RedisSearch limitation - must use DB 0

        # The runtime's index names
        self.entity_index = ENTITY_INDEX_NAME
        self.fulltext_index = FULLTEXT_INDEX_NAME

        # The runtime graph (initialized on first use) and the one event loop it runs on
        self._graph: Optional[AutoBotMemoryGraph] = None
        self._runner = asyncio.Runner()

        # Connection client (initialized in connect())
        self.redis_client: Optional[redis.Redis] = None

        # Backup tracking for rollback
        self.backup_data: Dict[str, Any] = {}
        self.created_indexes: List[str] = []

    def connect(self) -> bool:
        """Establish connection to Redis Stack

        Returns:
            True if connection successful, False otherwise
        """
        try:
            logger.info("Connecting to Redis database '%s' (DB 0)...", self.redis_database)
            logger.info("Using key prefix: %s", ENTITY_KEY_PREFIX)

            # Keep binary for vector operations; ping to test the connection
            self.redis_client = require_redis_client(database=self.redis_database, decode_responses=False)
            self.redis_client.ping()
            logger.info("✓ Redis connection established successfully")

            # Verify Redis modules
            if not self._verify_redis_modules():
                logger.error("Required Redis modules not available")
                return False

            return True

        except (redis.ConnectionError, ConnectionError) as e:
            logger.error("Failed to connect to Redis: %s", e)
            return False
        except Exception as e:
            logger.error("Unexpected error during connection: %s", e)
            logger.error(traceback.format_exc())
            return False

    def _verify_redis_modules(self) -> bool:
        """Verify required Redis Stack modules are available

        Returns:
            True if all required modules are available
        """
        try:
            info = self.redis_client.info("modules")
            modules_str = str(info)

            required_modules = ["search", "ReJSON"]
            available_modules = []

            for module in required_modules:
                if module.lower() in modules_str.lower():
                    available_modules.append(module)
                    logger.info("✓ Module %s available", module)
                else:
                    logger.error("✗ Module %s NOT available", module)

            if len(available_modules) == len(required_modules):
                logger.info("✓ All required Redis modules verified")
                return True
            else:
                logger.error(
                    "Missing modules: %s",
                    set(required_modules) - set(available_modules),
                )
                return False

        except Exception as e:
            logger.error("Failed to verify Redis modules: %s", e)
            return False

    async def _open_graph(self) -> AutoBotMemoryGraph:
        """The runtime graph; its ``initialize()`` creates the indexes the backend reads."""
        if self._graph is None:
            graph = AutoBotMemoryGraph()
            await graph.initialize()
            self._graph = graph
        return self._graph

    def _index_exists(self, index_name: str) -> bool:
        try:
            self.redis_client.ft(index_name).info()
            return True
        except redis.ResponseError:
            return False

    def create_indexes(self) -> bool:
        """Create the runtime's RediSearch indexes the way the backend does at start

        Returns:
            True if both indexes exist afterwards
        """
        try:
            logger.info("Creating RedisSearch indexes...")
            names = (self.entity_index, self.fulltext_index)
            absent = [name for name in names if not self._index_exists(name)]
            self._runner.run(self._open_graph())
            # Index creation only warns on failure, so look for the result.
            missing = [name for name in names if not self._index_exists(name)]
            if missing:
                logger.error("Indexes not created: %s", missing)
                return False
            # Rollback drops only what this run created.
            self.created_indexes.extend(absent)
            logger.info("✓ All indexes present")
            return True

        except Exception as e:
            logger.error("Failed to create indexes: %s", e)
            logger.error(traceback.format_exc())
            return False

    @held_migration
    def migrate_conversations(self, transcript_dir: Path) -> Dict[str, Any]:
        """Migrate conversation transcripts to entity/relation graph

        Args:
            transcript_dir: Path to conversation transcripts directory

        Returns:
            Migration statistics and results
        """
        try:
            logger.info("Starting conversation migration from %s...", transcript_dir)

            if not transcript_dir.exists():
                logger.error("Transcript directory not found: %s", transcript_dir)
                return {"status": "error", "message": "Directory not found"}

            # Get all transcript files
            transcript_files = list(transcript_dir.glob("*.json"))
            logger.info("Found %s conversation transcripts", len(transcript_files))

            if not transcript_files:
                logger.warning("No transcript files to migrate")
                return {
                    "status": "success",
                    "entities_created": 0,
                    "relations_created": 0,
                }

            # Convert transcripts to entities
            entities = []
            for transcript_path in transcript_files:
                try:
                    entity = self._conversation_to_entity(transcript_path)
                    if entity:
                        entities.append(entity)
                        logger.debug("✓ Converted %s", transcript_path.name)
                except Exception as e:
                    logger.warning("Failed to convert %s: %s", transcript_path.name, e)
                    continue

            logger.info("Converted %s transcripts to entities", len(entities))

            # Extract relations based on shared topics
            relations = self._extract_conversation_relations(entities)
            logger.info("Extracted %s relations between entities", len(relations))

            # Write entities and relations to Redis
            stats = self._write_entities_and_relations(entities, relations)

            logger.info(
                "✓ Migration complete: %s entities, %s relations",
                stats["entities_created"],
                stats["relations_created"],
            )
            return stats

        except Exception as e:
            logger.error("Migration failed: %s", e)
            logger.error(traceback.format_exc())
            return {"status": "error", "message": str(e)}

    def _extract_observations_and_topics(self, messages: list) -> tuple:
        """Extract observations and topics from conversation messages.

        Helper for _conversation_to_entity (Issue #825).

        Returns:
            Tuple of (observations, topics)
        """
        observations = []
        topics = set()

        topic_keywords = [
            "redis",
            "database",
            "frontend",
            "backend",
            "api",
            "vue",
            "python",
            "docker",
            "chromadb",
            "npu",
            "deployment",
            "security",
            "training",
            "knowledge base",
            "autobot",
            "vm",
            "distributed",
            "memory graph",
        ]

        decision_markers = [
            "DECISION:",
            "FIX:",
            "IMPLEMENTED:",
            "RESOLVED:",
            "CONFIGURED:",
        ]

        for msg in messages:
            content = msg.get("assistant", "") or msg.get("user", "")

            if any(marker in content for marker in decision_markers):
                observations.append(content[:200])

            content_lower = content.lower()
            for keyword in topic_keywords:
                if keyword in content_lower:
                    topics.add(keyword.title())

        return observations, topics

    def _create_entity_from_transcript(
        self,
        conv_id: str,
        messages: list,
        observations: list,
        topics: set,
        transcript: dict,
        transcript_path: Path,
    ) -> Dict[str, Any]:
        """Create entity dictionary from transcript data.

        Helper for _conversation_to_entity (Issue #825).
        """
        created_at = transcript.get("created_at", datetime.now().isoformat())
        updated_at = transcript.get("updated_at", created_at)

        try:
            created_ts = int(datetime.fromisoformat(created_at).timestamp() * 1000)
            updated_ts = int(datetime.fromisoformat(updated_at).timestamp() * 1000)
        except Exception:
            created_ts = int(time.time() * 1000)
            updated_ts = created_ts

        return {
            "id": conv_id,
            "type": "CONVERSATION",
            "name": f"Conversation {conv_id[:8]}...",
            "created_at": created_ts,
            "updated_at": updated_ts,
            "observations": observations[:10],
            "metadata": {
                "session_id": conv_id,
                "user_id": "autobot",
                "message_count": len(messages),
                "topics": list(topics),
                "status": "archived",
                "priority": "low",
                "tags": list(topics)[:5],
                "migrated_from": "transcript",
                "original_file": transcript_path.name,
            },
        }

    def _conversation_to_entity(self, transcript_path: Path) -> Optional[Dict[str, Any]]:
        """Convert conversation transcript to memory graph entity

        Args:
            transcript_path: Path to conversation transcript JSON file

        Returns:
            Entity dictionary or None if conversion fails
        """
        try:
            with open(transcript_path, "r", encoding="utf-8") as f:
                transcript = json.load(f)

            conv_id = transcript.get("session_id", transcript_path.stem)
            messages = transcript.get("messages", [])

            observations, topics = self._extract_observations_and_topics(messages)

            entity = self._create_entity_from_transcript(
                conv_id, messages, observations, topics, transcript, transcript_path
            )

            return entity

        except Exception as e:
            logger.error("Failed to convert %s: %s", transcript_path.name, e)
            return None

    def _extract_conversation_relations(self, entities: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Extract relations between conversations based on shared topics

        Args:
            entities: List of entity dictionaries

        Returns:
            List of relation dictionaries
        """
        relations = []

        for entity_a in entities:
            for entity_b in entities:
                if entity_a["id"] == entity_b["id"]:
                    continue

                # Check topic overlap
                topics_a = set(entity_a["metadata"].get("topics", []))
                topics_b = set(entity_b["metadata"].get("topics", []))

                overlap = len(topics_a & topics_b)
                total = max(len(topics_a), len(topics_b))

                # Create relation if >50% overlap
                if overlap > 0 and total > 0 and (overlap / total) > 0.5:
                    strength = overlap / total

                    relations.append(
                        {
                            "from": entity_a["id"],
                            "to": entity_b["id"],
                            # #13452: canonical spelling. This writes the JSON
                            # directly, bypassing create_relation, so nothing
                            # canonicalises it on the way in.
                            "type": "related_to",
                            "created_at": max(entity_a["created_at"], entity_b["created_at"]),
                            "metadata": {
                                "strength": strength,
                                "shared_topics": list(topics_a & topics_b),
                            },
                        }
                    )

        return relations

    def _write_entities_and_relations(
        self, entities: List[Dict[str, Any]], relations: List[Dict[str, Any]]
    ) -> Dict[str, Any]:
        """Write entities and relations through the runtime graph

        Args:
            entities: List of entity dictionaries
            relations: List of relation dictionaries

        Returns:
            Statistics about entities and relations created
        """
        try:
            return self._runner.run(self._seed_graph(entities, relations))
        except Exception as e:
            logger.error("Failed to write entities and relations: %s", e)
            logger.error(traceback.format_exc())
            return {
                "status": "error",
                "message": str(e),
                "entities_created": 0,
                "relations_created": 0,
            }

    async def _seed_graph(self, entities: List[Dict[str, Any]], relations: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Add what the graph does not hold yet; a document already there is never rewritten."""
        graph = await self._open_graph()
        created_entities = 0
        for entity in entities:
            if await graph.get_entity(entity_id=entity["id"], owner=UNSCOPED_ALL_USERS, strict=True):
                continue
            # Transcripts name no account, so they stay out of every user-scoped read (#18825).
            document = {**entity, **owner_fields(OwnerScope.system())}
            await graph._store_entity_in_redis(entity["id"], document)
            created_entities += 1
        created_relations = [await self._seed_relation(graph, rel) for rel in relations].count(True)
        return {
            "status": "success",
            "entities_created": created_entities,
            "relations_created": created_relations,
        }

    async def _seed_relation(self, graph: AutoBotMemoryGraph, rel: Dict[str, Any]) -> bool:
        """Add one relation in both directions; False when it is already there."""
        held = await graph._get_outgoing_relations(rel["from"])
        if any(r.get("to") == rel["to"] and r.get("type") == rel["type"] for r in held):
            return False
        outgoing, incoming = graph._build_relation_objects(
            rel["from"], rel["to"], rel["type"], rel["metadata"]["strength"], rel["metadata"]
        )
        await graph._store_outgoing_relation(rel["from"], outgoing)
        await graph._store_incoming_relation(rel["to"], incoming)
        return True

    def validate_indexes(self) -> Dict[str, Any]:
        """Validate that indexes are created and functional

        Returns:
            Validation results
        """
        try:
            logger.info("Validating indexes...")

            validation_results = {
                "entity_index": False,
                "fulltext_index": False,
                "entity_search": False,
                "details": {},
            }

            # Validate entity index
            try:
                info = self.redis_client.ft(self.entity_index).info()
                validation_results["entity_index"] = True
                validation_results["details"]["entity_index"] = self._parse_index_info(info)
                logger.info("✓ Entity index validated: %s", self.entity_index)
            except redis.ResponseError as e:
                logger.error("✗ Entity index validation failed: %s", e)
                validation_results["details"]["entity_index"] = str(e)

            # Validate full-text index
            try:
                info = self.redis_client.ft(self.fulltext_index).info()
                validation_results["fulltext_index"] = True
                validation_results["details"]["fulltext_index"] = self._parse_index_info(info)
                logger.info("✓ Full-text index validated: %s", self.fulltext_index)
            except redis.ResponseError as e:
                logger.error("✗ Full-text index validation failed: %s", e)
                validation_results["details"]["fulltext_index"] = str(e)

            # Test search functionality (if entities exist)
            try:
                query = Query("*").return_fields("id", "name", "type").paging(0, 1)
                results = self.redis_client.ft(self.entity_index).search(query)
                validation_results["entity_search"] = True
                validation_results["details"]["entity_search"] = f"Search functional, {results.total} documents"
                logger.info("✓ Entity search validated: %s documents indexed", results.total)
            except Exception as e:
                logger.warning("Entity search validation failed (may be no documents yet): %s", e)
                validation_results["details"]["entity_search"] = str(e)

            return validation_results

        except Exception as e:
            logger.error("Index validation failed: %s", e)
            logger.error(traceback.format_exc())
            return {"status": "error", "message": str(e)}

    def _parse_index_info(self, info: List) -> Dict[str, Any]:
        """Parse FT.INFO output into dictionary

        Args:
            info: Raw FT.INFO response

        Returns:
            Parsed index information
        """
        try:
            parsed = {}
            for i in range(0, len(info) - 1, 2):
                key = str(decode_redis_value(info[i]))
                value = info[i + 1]

                value = decode_redis_value(value)

                parsed[key] = value

            return {
                "num_docs": parsed.get("num_docs", 0),
                "num_records": parsed.get("num_records", 0),
                "index_name": parsed.get("index_name", "unknown"),
            }

        except Exception as e:
            logger.warning("Failed to parse index info: %s", e)
            return {"error": str(e)}

    def benchmark_performance(self) -> Dict[str, Any]:
        """Benchmark query performance

        Returns:
            Performance benchmark results
        """
        try:
            logger.info("Running performance benchmarks...")

            benchmarks = {}

            # Benchmark 1: Entity lookup by ID
            if self._count_entities() > 0:
                entity_id = self._get_sample_entity_id()
                if entity_id:
                    start = time.perf_counter()
                    self.redis_client.json().get(f"{ENTITY_KEY_PREFIX}{entity_id}")
                    duration = (time.perf_counter() - start) * 1000
                    benchmarks["entity_lookup_ms"] = round(duration, 3)
                    logger.info("Entity lookup: %sms", benchmarks["entity_lookup_ms"])

            # Benchmark 2: Full-text search
            start = time.perf_counter()
            query = Query("conversation").return_fields("id", "name").paging(0, 10)
            try:
                results = self.redis_client.ft(self.entity_index).search(query)
                duration = (time.perf_counter() - start) * 1000
                benchmarks["fulltext_search_ms"] = round(duration, 3)
                benchmarks["search_results_count"] = results.total
                logger.info(
                    "Full-text search: %sms (%s results)",
                    benchmarks["fulltext_search_ms"],
                    results.total,
                )
            except Exception as e:
                logger.warning("Search benchmark failed: %s", e)
                benchmarks["fulltext_search_ms"] = None

            # Benchmark 3: Count by type
            start = time.perf_counter()
            query = Query("@type:{CONVERSATION}").return_fields("id").paging(0, 0)
            try:
                results = self.redis_client.ft(self.entity_index).search(query)
                duration = (time.perf_counter() - start) * 1000
                benchmarks["count_by_type_ms"] = round(duration, 3)
                logger.info("Count by type: %sms", benchmarks["count_by_type_ms"])
            except Exception as e:
                logger.warning("Count benchmark failed: %s", e)
                benchmarks["count_by_type_ms"] = None

            # Summary
            benchmarks["status"] = "success"
            benchmarks["target_performance_ms"] = 50
            benchmarks["meets_target"] = all(
                v is not None and v < 50 for k, v in benchmarks.items() if k.endswith("_ms")
            )

            if benchmarks["meets_target"]:
                logger.info("✓ All benchmarks meet <50ms target")
            else:
                logger.warning("Some benchmarks exceed 50ms target")

            return benchmarks

        except Exception as e:
            logger.error("Benchmark failed: %s", e)
            logger.error(traceback.format_exc())
            return {"status": "error", "message": str(e)}

    def _count_entities(self) -> int:
        """Count total entities in Redis

        Returns:
            Number of entities
        """
        try:
            count = 0
            for _ in self.redis_client.scan_iter(match=f"{ENTITY_KEY_PREFIX}*"):
                count += 1
            return count
        except Exception:
            return 0

    def _get_sample_entity_id(self) -> Optional[str]:
        """Get a sample entity ID for benchmarking

        Returns:
            Entity ID or None
        """
        try:
            for key in self.redis_client.scan_iter(match=f"{ENTITY_KEY_PREFIX}*", count=1):
                key = decode_redis_value(key)
                return key.replace(ENTITY_KEY_PREFIX, "")
            return None
        except Exception:
            return None

    def rollback(self) -> bool:
        """Rollback changes (drop created indexes)

        Returns:
            True if rollback successful
        """
        try:
            logger.warning("Rolling back changes...")

            for index_name in self.created_indexes:
                try:
                    self.redis_client.ft(index_name).dropindex(delete_documents=False)
                    logger.info("✓ Dropped index: %s", index_name)
                except redis.ResponseError as e:
                    logger.warning("Could not drop index %s: %s", index_name, e)

            logger.info("✓ Rollback complete")
            return True

        except Exception as e:
            logger.error("Rollback failed: %s", e)
            return False

    def cleanup(self):
        """Cleanup Redis connection"""
        try:
            if self._graph:
                self._runner.run(self._graph.close())
            self._runner.close()
            if self.redis_client:
                self.redis_client.close()
                logger.info("Redis connection closed")
        except Exception as e:
            logger.warning("Error during cleanup: %s", e)


def _create_memory_graph_argument_parser() -> argparse.ArgumentParser:
    """Create argument parser for memory graph initialization.

    Helper for main (Issue #825).
    """
    parser = argparse.ArgumentParser(description="Initialize Redis Memory Graph infrastructure for AutoBot")
    parser.add_argument(
        "--migrate",
        action="store_true",
        help="Off (#13840): writes no conversation entry and exits non-zero",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="Validate index creation and functionality",
    )
    parser.add_argument("--benchmark", action="store_true", help="Run performance benchmarks")
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="Drop indexes created in this run; used alone it creates none, so drops none",
    )
    return parser


def _execute_memory_graph_phases(initializer: MemoryGraphInitializer, args) -> bool:
    """Execute the specified phases of memory graph initialization.

    Helper for main (Issue #825).
    """
    if args.validate:
        logger.info("=" * 80)
        logger.info("PHASE 2: Index Validation")
        logger.info("=" * 80)

        validation = initializer.validate_indexes()
        logger.info("\nValidation Results:")
        logger.info(json.dumps(validation, indent=2))

    completed = True
    if args.migrate:
        logger.info("=" * 80)
        logger.info("PHASE 3: Conversation Migration")
        logger.info("=" * 80)

        # #18293: SSOT-config location, the same one the backend reads.
        transcript_dir = legacy_conversation_transcripts_dir()
        migration_stats = initializer.migrate_conversations(transcript_dir)
        if migration_stats["status"] == "held":
            logger.error(migration_stats["message"])
            completed = False
        else:
            logger.info("\nMigration Results:")
            logger.info(json.dumps(migration_stats, indent=2))

    if args.benchmark:
        logger.info("=" * 80)
        logger.info("PHASE 4: Performance Benchmarking")
        logger.info("=" * 80)

        benchmarks = initializer.benchmark_performance()
        logger.info("\nPerformance Benchmarks:")
        logger.info(json.dumps(benchmarks, indent=2))

    return completed


def main():
    """Main execution function"""
    parser = _create_memory_graph_argument_parser()
    args = parser.parse_args()

    initializer = MemoryGraphInitializer()

    try:
        if not initializer.connect():
            logger.error("Failed to connect to Redis, aborting")
            sys.exit(1)

        if args.rollback:
            if initializer.rollback():
                logger.info("✓ Rollback completed successfully")
                sys.exit(0)
            else:
                logger.error("Rollback failed")
                sys.exit(1)

        logger.info("=" * 80)
        logger.info("PHASE 1: Index Creation")
        logger.info("=" * 80)

        if not initializer.create_indexes():
            logger.error("Index creation failed, aborting")
            sys.exit(1)

        if not _execute_memory_graph_phases(initializer, args):
            logger.error("Finished, but a requested step did not run")
            sys.exit(1)

        logger.info("=" * 80)
        logger.info("✓ Memory Graph initialization completed successfully")
        logger.info("=" * 80)

        sys.exit(0)

    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        sys.exit(1)
    except Exception as e:
        logger.error("Initialization failed: %s", e)
        logger.error(traceback.format_exc())
        sys.exit(1)
    finally:
        initializer.cleanup()


if __name__ == "__main__":
    main()
