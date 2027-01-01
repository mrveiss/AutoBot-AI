# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
The record of one docker task workspace and its stored form (GH#10544).

``services.docker_task_workspace`` keeps one per workspace in Redis.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class WorkspaceInfo:
    """Metadata for a live task workspace."""

    task_id: str
    container_id: str
    volume_name: str
    image: str
    created_at: float
    last_active: float
    checkpoint_tags: list[str] = field(default_factory=list)


def serialize_info(info: WorkspaceInfo) -> str:
    d = {
        "task_id": info.task_id,
        "container_id": info.container_id,
        "volume_name": info.volume_name,
        "image": info.image,
        "created_at": info.created_at,
        "last_active": info.last_active,
        "checkpoint_tags": info.checkpoint_tags,
    }
    return json.dumps(d)


def deserialize_info(raw: bytes | str) -> WorkspaceInfo:
    d = json.loads(raw)
    return WorkspaceInfo(
        task_id=d["task_id"],
        container_id=d["container_id"],
        volume_name=d["volume_name"],
        image=d["image"],
        created_at=float(d["created_at"]),
        last_active=float(d["last_active"]),
        checkpoint_tags=d.get("checkpoint_tags", []),
    )
