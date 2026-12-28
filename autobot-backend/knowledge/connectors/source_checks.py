# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a sync checks about one source, beside fetching and storing it."""

from __future__ import annotations

from typing import Any, Dict

from knowledge.connectors.models import ContentResult, SyncResult


class SourceSkipped(Exception):
    """A source that may not be read now: not ingested, not failed, and tried again by a later sync (#23845)."""


class SourceChecks:
    """Mixed into ``AbstractConnector``."""

    logger: Any

    def output_schema(self) -> Dict[str, Any]:
        raise NotImplementedError

    def _note_skipped(self, skip: SourceSkipped, result: SyncResult) -> None:
        self.logger.warning("Skipped %s", skip)
        result.skipped += 1
        result.sources_done += 1

    def _validate_metadata(self, content: ContentResult, result: SyncResult) -> None:
        """Validate content.metadata against output_schema() if one is declared.

        Issue #8147: Soft validation — logs a warning and appends to
        result.errors but does NOT abort ingestion.
        """
        schema = self.output_schema()
        if not schema:
            return

        required = schema.get("required", [])
        props = schema.get("properties", {})

        missing = [k for k in required if k not in content.metadata]
        if missing:
            msg = "source_id=%s: metadata missing required fields %s" % (content.source_id, missing)
            self.logger.warning("Output schema violation: %s", msg)
            result.errors.append(msg)

        for key, prop_schema in props.items():
            if key not in content.metadata:
                continue
            expected_type = prop_schema.get("type")
            if expected_type is None:
                continue
            _TYPE_MAP: Dict[str, type] = {
                "string": str,
                "integer": int,
                "number": (int, float),
                "boolean": bool,
                "array": list,
                "object": dict,
            }
            py_type = _TYPE_MAP.get(expected_type)
            if py_type and not isinstance(content.metadata[key], py_type):
                msg = "source_id=%s: metadata field '%s' expected %s, got %s" % (
                    content.source_id,
                    key,
                    expected_type,
                    type(content.metadata[key]).__name__,
                )
                self.logger.warning("Output schema type mismatch: %s", msg)
                result.errors.append(msg)
