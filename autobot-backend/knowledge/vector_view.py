# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A look at a collection's vector space: a flat map of a capped sample, and one row's neighbours (#17570).

Read only. Every row passes the read rule of the explicit knowledge read APIs (``filter_for_caller``) before it
is placed on the map or named as a neighbour, so a row the caller may not read does not shape the coordinates
either; a research-quarantined fact is left out for everyone, administrators included. Nothing is cached: the
sample is capped, and a kept map would have to be kept per reader.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

from autobot_shared.env_utils import env_int
from knowledge.quarantine import not_quarantined, without_quarantine
from knowledge.search_filters import filter_for_caller

#: The most rows one map is computed from.
PROJECTION_SAMPLE_CAP: int = env_int("AUTOBOT_KB_PROJECTION_SAMPLE_CAP", 500)
#: Fewer vectors than this have no shape to show.
MIN_PROJECTION_POINTS = 3
#: Evenly spread windows a larger collection is sampled from, so the map is not only its oldest rows.
_SAMPLE_WINDOWS = 10
#: Rows asked of the store per wanted neighbour, as some of them may be withheld.
_NEIGHBOUR_OVERFETCH = 4
_PREVIEW_CHARS = 200
_SEED = 17570
_TSNE_MAX_PERPLEXITY = 30.0


def _column(found: Dict[str, Any], key: str, size: int) -> list:
    """The store's *key* column; it may be absent, or a numpy array, which has no truth value."""
    values = found.get(key)
    return [None] * size if values is None else list(values)


def _rows(found: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The answer of a ``get``, one dict per row."""
    ids = list(found.get("ids") or [])
    columns = {key: _column(found, key, len(ids)) for key in ("metadatas", "documents", "embeddings", "distances")}
    return [
        {
            "id": row_id,
            "metadata": columns["metadatas"][i] or {},
            "document": columns["documents"][i],
            "embedding": columns["embeddings"][i],
            "distance": columns["distances"][i],
        }
        for i, row_id in enumerate(ids)
    ]


async def _readable(rows: List[Dict[str, Any]], kb: Any, current_user: Dict[str, Any]) -> List[Dict[str, Any]]:
    """*rows* the caller may read, research-quarantined ones left out first."""
    return await filter_for_caller([row for row in rows if not_quarantined(row)], kb, current_user)


def _shown(row: Dict[str, Any]) -> Dict[str, Any]:
    """What a caller is told about a row: its id, the start of its text and its plain metadata values."""
    plain = {k: v for k, v in row["metadata"].items() if isinstance(v, (str, int, float, bool))}
    return {"id": row["id"], "preview": (row["document"] or "")[:_PREVIEW_CHARS], "metadata": plain}


async def _sample(collection: Any, total: int, cap: int) -> List[Dict[str, Any]]:
    """At most *cap* rows: all of a small collection, else windows spread evenly over a large one."""
    include = ["embeddings", "metadatas", "documents"]
    if total <= cap:
        return _rows(await collection.get(limit=cap, include=include))
    windows = min(_SAMPLE_WINDOWS, cap)
    rows: List[Dict[str, Any]] = []
    for window in range(windows):
        found = await collection.get(limit=cap // windows, offset=window * total // windows, include=include)
        rows.extend(_rows(found))
    return rows


def _project(vectors: list, method: str) -> List[List[float]]:
    """Two coordinates per vector. CPU work: run it in a thread."""
    import numpy as np  # noqa: PLC0415 -- the numeric stack is loaded only when a map is asked for
    from sklearn.decomposition import PCA  # noqa: PLC0415
    from sklearn.manifold import TSNE  # noqa: PLC0415

    matrix = np.asarray(vectors, dtype="float64")
    if not np.ptp(matrix, axis=0).any():  # all the same: no direction to draw along, and t-SNE divides by the spread
        return [[0.0, 0.0] for _ in vectors]
    if method == "tsne":
        perplexity = min(_TSNE_MAX_PERPLEXITY, (len(matrix) - 1) / 3)
        model = TSNE(n_components=2, perplexity=perplexity, init="pca", random_state=_SEED)
    else:
        model = PCA(n_components=2, svd_solver="full")
    return model.fit_transform(matrix).tolist()


async def map_collection(collection: Any, method: str, kb: Any, current_user: Dict[str, Any]) -> Dict[str, Any]:
    """The map of *collection* as *current_user* may see it, with the sample size and the cap."""
    total = await collection.count()
    cap = max(PROJECTION_SAMPLE_CAP, MIN_PROJECTION_POINTS)
    rows = await _readable(await _sample(collection, total, cap), kb, current_user)
    rows = [row for row in rows if row["embedding"] is not None]
    points: List[Dict[str, Any]] = []
    if len(rows) >= MIN_PROJECTION_POINTS:
        coords = await asyncio.to_thread(_project, [row["embedding"] for row in rows], method)
        points = [{**_shown(row), "x": x, "y": y} for row, (x, y) in zip(rows, coords)]
    return {
        "method": method,
        "points": points,
        "sample_size": len(rows),
        "sample_cap": cap,
        "total": total,
        "min_points": MIN_PROJECTION_POINTS,
    }


async def _query_around(collection: Any, seed: Dict[str, Any], k: int) -> Tuple[Dict[str, Any], ...]:
    """The store's nearest rows to *seed*, itself left out."""
    found = await collection.query(
        query_embeddings=[[float(value) for value in seed["embedding"]]],
        n_results=k * _NEIGHBOUR_OVERFETCH + 1,
        where=without_quarantine(),
        include=["documents", "metadatas", "distances"],
    )
    flat = {key: (found.get(key) or [[]])[0] for key in ("ids", "documents", "metadatas", "distances")}
    return tuple(row for row in _rows(flat) if row["id"] != seed["id"])


async def nearest_rows(
    collection: Any, row_id: str, k: int, kb: Any, current_user: Dict[str, Any]
) -> Optional[List[Dict[str, Any]]]:
    """The *k* nearest readable rows, closest first; None when *row_id* is absent or not the caller's to read."""
    found = _rows(await collection.get(ids=[row_id], include=["embeddings", "metadatas"]))
    if not found or found[0]["embedding"] is None:
        return None
    seed = found[0]
    readable = await _readable([seed, *await _query_around(collection, seed, k)], kb, current_user)
    if not any(row is seed for row in readable):
        return None
    nearest = sorted((row for row in readable if row is not seed), key=lambda row: row["distance"])[:k]
    return [{**_shown(row), "distance": row["distance"]} for row in nearest]
