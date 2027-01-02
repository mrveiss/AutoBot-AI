# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Knowledge-graph bucket-section AUTOBOT_* environment variable registrations (#20945), plus the Chroma
write-lease ones (#20992), the category quarantine index rebuild one (#21957) and the category stale-id
sweep ones (#22223), the paged-read / IVFPQ-build ones (#23426), the documentation orphan ones (#24433)
and the documentation index batch and retry ones (#24626, #24613).

Sibling of ``env_registry_knowledge`` (which sat at the 600-line ceiling), imported by
``env_registry`` itself like every split module, so registration happens whenever it loads.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_GRAPH_SECTION_SAMPLE_LIMIT",
        type=int,
        default=25,
        description="Records sampled per knowledge-graph section; the response reports total vs returned.",
        component="knowledge",
        range=(1, 500),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_GRAPH_PREVIEW_CHARS",
        type=int,
        default=160,
        description="Characters of a bucket record shown as its knowledge-graph node name.",
        component="knowledge",
        range=(20, 1000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_GRAPH_MAX_OFFSET",
        type=int,
        default=100000,
        description="Upper bound of the knowledge-graph offset parameter (facts and bucket records to skip).",
        component="knowledge",
        range=(0, 10000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_GRAPH_SCAN_LIMIT",
        type=int,
        default=5000,
        description="Records scanned per fact listing or bucket collection to count and page what the caller may see.",
        component="knowledge",
        range=(100, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_GRAPH_RAW_SCAN_BUDGET",
        type=int,
        default=50000,
        description=(
            "Raw records one bucket collection read may scan per request to find readable ones; "
            "past it the section reports the budget exhausted."
        ),
        component="knowledge",
        range=(100, 10000000),
    )
)

# Chroma per-collection write lease (#20992); readers: autobot_shared/coordination/collection_lease.py.
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_WRITE_LEASE_TTL_S",
        type=int,
        default=60,
        description=(
            "How long a Chroma collection's write lease survives without a renew. The holder renews at a "
            "third of it while its write runs, so this bounds how long a crashed writer keeps the collection "
            "from an approved empty-collection delete; it does not limit a write's duration."
        ),
        component="knowledge",
        range=(10, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_DELETE_LEASE_TTL_S",
        type=int,
        default=60,
        description=(
            "How long the exclusive lease taken by the approved empty-collection delete survives without a "
            "renew. The delete re-checks the lease between the count and the delete and does nothing if it "
            "lapsed, so a lower value only makes a slow delete give up sooner."
        ),
        component="knowledge",
        range=(10, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_WRITE_LEASE_WAIT_S",
        type=int,
        default=30,
        description=(
            "Seconds a Chroma write waits for a running collection delete before it raises. A delete holds "
            "the collection for one count and one delete, so the wait is normally milliseconds; a write is "
            "never dropped silently, it lands or raises."
        ),
        component="knowledge",
        range=(1, 600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_LEASE_POLL_MS",
        type=int,
        default=50,
        description=(
            "Milliseconds between a waiting Chroma writer's attempts to take the collection's write lease "
            "while a delete holds it."
        ),
        component="knowledge",
        range=(5, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_LEASE_RENEW_RETRY_S",
        type=int,
        default=5,
        description=(
            "Seconds before a Chroma write lease's renew is retried after the lease registry was unreachable "
            "(never longer than the normal renew interval)."
        ),
        component="knowledge",
        range=(1, 60),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_CATEGORY_INDEX_REBUILD_BATCH",
        type=int,
        default=500,
        description=(
            "Categorised facts whose metadata is read per pipeline round trip while the category "
            "quarantine index is rebuilt (knowledge/category_quarantine.py, #21957)."
        ),
        component="knowledge",
        range=(1, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KB_CATEGORY_INDEX_CONVERGE_PASSES",
        type=int,
        default=5,
        description=(
            "Most write-then-re-read passes one category quarantine index decision may take to agree "
            "with the fact's stored metadata before an ERROR is logged "
            "(knowledge/category_quarantine.py, #21990)."
        ),
        component="knowledge",
        range=(1, 50),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CATEGORY_STALE_IDS_PER_PROPOSAL",
        type=int,
        default=200,
        description=(
            "Stale category-membership ids carried by one cleanup proposal; a larger sweep is split "
            "across proposals (services/category_stale_ids_proposals.py, #22223)."
        ),
        component="knowledge",
        range=(1, 5000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CATEGORY_STALE_SWEEP_BATCH",
        type=int,
        default=500,
        description=(
            "Category-membership ids checked against the durable fact store per query during the "
            "stale-id sweep (knowledge/category_stale_ids.py, #22223)."
        ),
        component="knowledge",
        range=(1, 10000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_METADATA_PAGE_SIZE",
        type=int,
        default=5000,
        description=(
            "Rows per page when a full-collection read asks only for ids or metadata "
            "(utils/chroma_paging.py, #23426). No read is ever issued without a limit."
        ),
        component="knowledge",
        range=(1, 100000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_CHROMA_EMBEDDING_PAGE_SIZE",
        type=int,
        default=1000,
        description=(
            "Rows per page when a full-collection read asks for embeddings (utils/chroma_paging.py, #23426). "
            "Smaller than the metadata page because each row carries a whole vector."
        ),
        component="knowledge",
        range=(1, 50000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IVFPQ_TRAIN_SAMPLE",
        type=int,
        default=100000,
        description=(
            "Most vectors the IVFPQ build trains on (utils/faiss_ivfpq_builder.py, #23426). "
            "The build reads them from pages and never holds the whole collection."
        ),
        component="knowledge",
        range=(1000, 5000000),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IVFPQ_COUNT_TOLERANCE_PCT",
        type=int,
        default=5,
        description=(
            "How far, in percent of the live collection size, a persisted IVFPQ index may differ from it "
            "(utils/faiss_ivfpq_builder.py, #23426). Outside it, or with an ids sidecar that does not match the "
            "index, the index is rebuilt."
        ),
        component="knowledge",
        range=(0, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IVFPQ_BUILD_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Attempts the startup IVFPQ build task makes when the search engine build fails "
            "(initialization/ivfpq_warmup.py, #23426). Each failure is logged; after the last one it is raised."
        ),
        component="knowledge",
        range=(1, 10),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_IVFPQ_BUILD_BACKOFF_S",
        type=int,
        default=30,
        description=(
            "Seconds before the second startup IVFPQ build attempt; it doubles on each further attempt "
            "(initialization/ivfpq_warmup.py, #23426)."
        ),
        component="knowledge",
        range=(1, 3600),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SEMANTIC_CACHE_CLEAR_BATCH",
        type=int,
        default=500,
        description=(
            "ChromaDB ids deleted per call when the semantic query cache is cleared "
            "(services/semantic_query_cache.py, #23426)."
        ),
        component="knowledge",
        range=(1, 10000),
    )
)


register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SOURCE_GRAPH_PURGE_TIMEOUT_SECONDS",
        type=float,
        default=20.0,
        description=(
            "Seconds the code-graph purge of a deleted code source may take before it is abandoned and the "
            "removal is proposed for approval instead."
        ),
        component="backend",
    )
)


register_env_var(
    EnvVarSpec(
        name="AUTOBOT_SOURCE_CLEANUP_DRAIN_TIMEOUT_SECONDS",
        type=float,
        default=5.0,
        description=(
            "Seconds shutdown waits for the cleanup of deleted code sources that is still running. It runs after "
            "uvicorn's graceful wait and shares what the unit's stop timeout leaves with every other shutdown step."
        ),
        component="backend",
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KNOWLEDGE_ORPHAN_MAX_SHARE",
        type=float,
        default=0.25,
        description="Orphaned share of documentation entries above which the nightly clean-up removes none (#24433).",
        component="knowledge",
        range=(0.0, 1.0),
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_KNOWLEDGE_ORPHAN_ALWAYS_REMOVE_FILES",
        type=int,
        default=3,
        description="Orphaned files up to this count are removed whatever their share of the index (#24433).",
        component="knowledge",
        range=(0, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOC_INDEX_BATCH_SIZE",
        type=int,
        default=32,
        description=(
            "Pieces of one document the documentation indexer embeds in one model request and stores in "
            "one vector-store call (services/knowledge/doc_index_batches.py, #24626)."
        ),
        component="knowledge",
        range=(1, 512),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOC_INDEX_RUN_ATTEMPTS",
        type=int,
        default=10,
        description=(
            "Times the startup documentation index run is started for one backend start before it is given up; "
            "the workers share the count (services/knowledge/doc_index_lease.py, #24613)."
        ),
        component="knowledge",
        range=(1, 100),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOC_INDEX_RETRY_PAUSE_S",
        type=float,
        default=60.0,
        description=(
            "Seconds between a documentation index run that ended early and the next attempt, and between "
            "the looks of the other workers at it (#24613)."
        ),
        component="knowledge",
        range=(1.0, 3600.0),
    )
)

register_env_var(
    EnvVarSpec(
        name="AUTOBOT_DOC_INDEX_STATE_TTL_S",
        type=int,
        default=604800,
        description=("Seconds the state of a backend start's documentation index run is kept in Redis (#24613)."),
        component="knowledge",
        range=(3600, 2592000),
    )
)
