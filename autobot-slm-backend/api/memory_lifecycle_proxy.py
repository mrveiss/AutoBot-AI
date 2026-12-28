# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""SLM aggregator for the node's memory lifecycle view (#12632, umbrella #12630).

SLM is the control plane and `autobot-backend` is the managed node: the lifecycle
*data* lives on the node (#12631), the operator *surface* belongs here. This is the
aggregating tier between them.

Fleet-aware in shape, single-node in fact. The payload nests per node rather than
returning the node's body verbatim, so adding a second node is a loop here instead
of a breaking change to every consumer.

Degrades rather than failing. A node that cannot be reached yields empty sections
with `degraded: true`, never a 5xx — a monitoring surface that errors tells an
operator less than one that says which part it could not read.
"""

from __future__ import annotations

import math
from enum import Enum
from typing import Annotated, Any, List, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from autobot_shared import node_proxy
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_constants import QueryDefaults
from services.auth import get_current_user
from services.main_backend_client import MainBackendUnavailable, backend_url, call_main_backend  # #20760

logger = get_logger(__name__)

router = APIRouter(prefix="/memory", tags=["memory-lifecycle"])


class NodeReadFailure(str, Enum):
    """Why a node's lifecycle could not be read (#14888). The page has a text for each: an operator acts differently.

    The transport causes are the shared node client's. ``HTTP_STATUS`` is any answer but 200; which one is data and
    is in ``http_status``: 401 means the node refused the key or the signature, 404 means it predates #12631.
    """

    UNREACHABLE = node_proxy.REASON_UNREACHABLE
    TIMEOUT = node_proxy.REASON_TIMEOUT
    URL_NOT_CONFIGURED = node_proxy.REASON_URL_NOT_CONFIGURED
    KEY_NOT_CONFIGURED = node_proxy.REASON_KEY_NOT_CONFIGURED
    SIGNING_KEY_MISSING = node_proxy.REASON_SIGNING_KEY_MISSING
    HTTP_STATUS = "node_status"
    BAD_PAYLOAD = "node_bad_payload"


def _finite_or_none(value: Any) -> Optional[float]:
    """A stored usage figure as a number; one that is none, or no finite one, must not hide every other fact."""
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _text_or_none(value: Any) -> Optional[str]:
    return None if value is None else str(value)


_Figure = Annotated[Optional[float], BeforeValidator(_finite_or_none)]
_Text = Annotated[Optional[str], BeforeValidator(_text_or_none)]


class _Answer(BaseModel):
    """What the page gets has every field, defaults included, and the published contract says so."""

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)


class LifecycleFactUsage(_Answer):
    """How much one fact is used; never its text."""

    fact_id: _Text = None
    quality_score: _Figure = None
    access_count: _Figure = None
    last_accessed: _Text = None
    effective_score: _Figure = None


class LifecyclePruneCandidate(_Answer):
    """A fact the next prune would delete, and the values that make it one."""

    fact_id: _Text = None
    reasons: List[str] = Field(default_factory=list)


class LifecycleReinforcement(_Answer):
    hot: List[LifecycleFactUsage] = Field(default_factory=list)
    cold: List[LifecycleFactUsage] = Field(default_factory=list)
    # How many facts the two lists were chosen from, and whether the node stopped there although it may hold more.
    facts_read: _Figure = None
    scan_limit_reached: Optional[bool] = None


class LifecycleDecayConfig(_Answer):
    """The decay settings as the node resolved them.

    ``epoch_set`` false means pruning is off altogether, ``only_reports`` true that a run deletes nothing.
    """

    epoch_set: Optional[bool] = None
    only_reports: Optional[bool] = None
    quality_floor: _Figure = None
    max_age_days: _Figure = None
    max_per_run: _Figure = None
    scan_limit: _Figure = None


class LifecycleDecay(_Answer):
    last_run: _Text = None
    last_run_unavailable: bool = False
    config: LifecycleDecayConfig = Field(default_factory=LifecycleDecayConfig)
    prune_preview: List[LifecyclePruneCandidate] = Field(default_factory=list)
    # How many facts qualify; the preview may hold fewer. None: the node could not tell.
    prune_candidates: _Figure = None


class NodeMemoryLifecycle(_Answer):
    """One node. Every section is there on a node that could not be read, too, so nobody asks whether a key exists."""

    node: str
    degraded: bool = False
    error: Optional[NodeReadFailure] = None
    http_status: Optional[int] = None
    reinforcement: LifecycleReinforcement = Field(default_factory=LifecycleReinforcement)
    decay: LifecycleDecay = Field(default_factory=LifecycleDecay)


class MemoryLifecycleResponse(_Answer):
    nodes: List[NodeMemoryLifecycle]
    degraded: bool


def _unread(node: str, cause: NodeReadFailure, http_status: Optional[int] = None) -> NodeMemoryLifecycle:
    """A node we could not read, shaped like one we could."""
    return NodeMemoryLifecycle(node=node, degraded=True, error=cause, http_status=http_status)


# The ceiling is MAX_SEARCH_LIMIT, not KNOWLEDGE_DEFAULT_LIMIT which the linter
# suggests: both are 100 today, but one is a maximum and the other a default, and
# a ceiling that silently tracks a default drifts the moment the default moves.
@router.get("/lifecycle", response_model=MemoryLifecycleResponse)
async def get_memory_lifecycle(
    limit: int = Query(QueryDefaults.DEFAULT_TOP_K * 2, ge=1, le=QueryDefaults.MAX_SEARCH_LIMIT),
    _user: Any = Depends(get_current_user),
) -> MemoryLifecycleResponse:
    """Aggregate the fleet's memory lifecycle views. Never raises to the client."""
    node = await _fetch_node(backend_url(), limit)

    # `degraded` composes. The node reports its own partial reads (#12631), and a
    # proxy that only reported transport failures would show a node whose decay
    # section is broken as perfectly healthy.
    return MemoryLifecycleResponse(nodes=[node], degraded=node.degraded)


async def _fetch_node(base_url: str, limit: int) -> NodeMemoryLifecycle:
    """One node's lifecycle payload, or an unreachable placeholder.

    The call is the one SLM->backend client's (#20760): a missing key or URL is a configuration
    fault and a transport failure is the shared classification, reported as the placeholder's reason.
    """
    try:
        response = await call_main_backend("GET", "memory/lifecycle", params={"limit": limit}, service="Memory")
    except MainBackendUnavailable as unavailable:
        logger.warning("memory lifecycle: %s", unavailable.reason)
        return _unread(base_url, NodeReadFailure(unavailable.reason))

    if response.status_code != 200:
        logger.warning("memory lifecycle: node returned %s", response.status_code)
        return _unread(base_url, NodeReadFailure.HTTP_STATUS, response.status_code)

    try:
        body = response.json()
    except ValueError:
        logger.warning("memory lifecycle: node returned a non-JSON body")
        return _unread(base_url, NodeReadFailure.BAD_PAYLOAD)
    return _node_from(base_url, body)


_DECAY_FIGURES = ("quality_floor", "max_age_days", "max_per_run", "scan_limit")


def _has_gap(body: dict) -> bool:
    """Whether a part is missing that every node sends, or a figure that decides about pruning is none.

    Such a part becomes an empty list or no value below, and the page must not take that for an answer.
    """
    used, decay = body.get("reinforcement") or {}, body.get("decay") or {}
    config = decay.get("config") or {}
    if not {"hot", "cold"} <= used.keys() or not {"last_run", "config", "prune_preview"} <= decay.keys():
        return True
    figures = [decay.get("prune_candidates"), *(config.get(name) for name in _DECAY_FIGURES)]
    if not {"epoch_set", *_DECAY_FIGURES} <= config.keys():
        return True
    return any(value is not None and _finite_or_none(value) is None for value in figures)


def _node_from(base_url: str, body: Any) -> NodeMemoryLifecycle:
    """The node's own answer. Which node it is, and that it could be read, is this side's to say."""
    sections = {"reinforcement", "decay"} & set(body) if isinstance(body, dict) else set()
    if not sections:
        logger.warning("memory lifecycle: node returned JSON without a lifecycle section")
        return _unread(base_url, NodeReadFailure.BAD_PAYLOAD)
    ours = {"node": base_url, "error": None, "http_status": None}
    try:
        node = NodeMemoryLifecycle.model_validate({**body, **ours})
    except ValidationError as invalid:
        logger.warning("memory lifecycle: node returned %s fields of another shape", invalid.error_count())
        return _unread(base_url, NodeReadFailure.BAD_PAYLOAD)
    node.degraded = node.degraded or _has_gap(body)  # what is missing is unknown, not empty
    return node
