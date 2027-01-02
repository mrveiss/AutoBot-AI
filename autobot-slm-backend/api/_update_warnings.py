# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The steps a playbook run left undone without failing, carried into what the panel reads (#23756).

Split from ``api/code_sync.py``, which is at its size ceiling.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from models.schemas_code_sync import NodeSyncResponse

if TYPE_CHECKING:  # pragma: no cover - typing only
    from api.code_sync import UpdateAllStage


def _warnings_in(result: dict[str, Any]) -> list[str]:
    """The redacted warnings in a playbook result's output."""
    from services.update_report import output_warnings  # lazy: the test suite stubs parts of ``services``

    return output_warnings(result.get("output") or "")


def playbook_node_response(result: dict[str, Any], node_id: str) -> NodeSyncResponse:
    """The answer of a single-node sync that waited for its playbook."""
    output = result["output"]
    return NodeSyncResponse(
        success=result["success"],
        message=output if result["success"] else f"Playbook failed: {output}",
        node_id=node_id,
        warnings=_warnings_in(result),
    )


def note_stage_warnings(stage: "UpdateAllStage", result: dict[str, Any]) -> None:
    """Keep on *stage* what a run inside it left undone; these runs are not in the self-update log."""
    stage.warnings.extend(_warnings_in(result))
