# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A documentation index whose set-up failed is opened again in the background (#22373).

The retry only attaches to the collection that exists: it creates, rebuilds and deletes nothing. That stays
with ``DocIndexerService.initialize()`` as the indexing paths call it.
"""

import asyncio
import functools
from time import monotonic
from typing import Any, Tuple

from autobot_shared.embedding_provenance import EmbeddingMismatchError
from autobot_shared.env_utils import env_float_clamped
from autobot_shared.single_flight import SingleFlight

REOPEN_COOLDOWN_SECONDS = env_float_clamped("AUTOBOT_DOC_INDEX_REOPEN_COOLDOWN_SECONDS", 60.0, 1.0, 3600.0)

_reopening: SingleFlight[Any, bool] = SingleFlight()


def retry_open_later(indexer: Any) -> None:
    """Start one set-up retry of *indexer*, at most once per cooldown. Nobody waits for it."""
    if monotonic() < getattr(indexer, "_reopen_after", 0.0):
        return
    indexer._reopen_after = monotonic() + REOPEN_COOLDOWN_SECONDS
    _reopening.start(indexer, functools.partial(indexer.initialize, create=False))


def stored_space(indexer: Any) -> Tuple[int | None, str]:
    """(dimension, model) of the existing docs collection; the dimension is None when there is nothing to compare."""
    stored = indexer._read_collection_provenance(indexer.COLLECTION_NAME)
    if stored is not None:
        return stored.dim, stored.model_name
    return indexer._peek_collection_dim(indexer.COLLECTION_NAME), "(legacy/unknown)"


async def attach_collection(indexer: Any, model_name: str, embed_dim: Any) -> Any:
    """The docs collection as it is; None when there is none, an error when *model_name* cannot search it."""
    return await asyncio.to_thread(_attach, indexer, model_name, embed_dim)


def _attach(indexer: Any, model_name: str, embed_dim: Any) -> Any:
    name = indexer.COLLECTION_NAME
    if name not in {collection.name for collection in indexer._client.list_collections()}:
        return None
    old_dim, old_model = stored_space(indexer)
    if old_dim is not None and embed_dim is not None and old_dim != embed_dim:
        raise EmbeddingMismatchError(
            f"collection '{name}' was built with model '{old_model}' (dim {old_dim}), "
            f"the active model '{model_name}' produces dim {embed_dim}"
        )
    return indexer._client.get_collection(name)
