# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The knowledge MCP add route's answer for ``add_document``'s result dict (#18122)."""

from typing import Any, Dict

from type_defs.common import Metadata

#: Why nothing new was stored, by status; any status not named here is a plain failure. The stored
#: result's own ``message`` is not passed on, and a duplicate's id is not: it may be another user's fact.
_NOT_STORED = {"duplicate": "Document is already stored", "timeout": "Document addition timed out"}


def add_answer(result: Dict[str, Any]) -> Metadata:
    """Success only for a stored document; a one-chunk result names it ``fact_id``, not ``document_id``."""
    status = result.get("status")
    if status not in ("success", "partial"):
        return {"success": False, "error": _NOT_STORED.get(status, "Document could not be added")}
    message = "Document added successfully"
    if status == "partial":
        message = "Document partly added: %s of %s chunks" % (result["chunks_stored"], result["chunks_total"])
    return {"success": True, "document_id": result.get("document_id") or result.get("fact_id"), "message": message}
