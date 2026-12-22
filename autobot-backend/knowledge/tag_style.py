# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tag styling (color, icon, description) for the knowledge base (Issue #410).

Split out of ``knowledge/tags.py`` (#22577) so that module stays under its size ceiling. The mixin is a base of
``TagsMixin``, so the styling methods stay reachable on the knowledge base.
"""

import asyncio
from typing import Any, Dict

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


class TagStyleMixin:
    """Per-tag style records stored beside the tag index."""

    # =========================================================================
    # TAG STYLING OPERATIONS (Issue #410)
    # =========================================================================

    # Default tag colors for auto-assignment
    _DEFAULT_TAG_COLORS = [
        "#3B82F6",  # Blue
        "#10B981",  # Green
        "#F59E0B",  # Amber
        "#EF4444",  # Red
        "#8B5CF6",  # Purple
        "#EC4899",  # Pink
        "#06B6D4",  # Cyan
        "#F97316",  # Orange
    ]

    def _build_style_data(self, color: str | None, icon: str | None, description: str | None) -> Dict[str, str]:
        """Build style data dict from optional params (Issue #398: extracted)."""
        style_data = {}
        if color is not None:
            style_data["color"] = color
        if icon is not None:
            style_data["icon"] = icon
        if description is not None:
            style_data["description"] = description
        return style_data

    async def update_tag_style(
        self,
        tag: str,
        color: str | None = None,
        icon: str | None = None,
        description: str | None = None,
    ) -> Dict[str, Any]:
        """Update tag styling (Issue #398: refactored)."""
        try:
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            tag_key = f"tag:{tag}"
            exists = await asyncio.to_thread(self.redis_client.exists, tag_key)
            if not exists:
                return {"success": False, "message": f"Tag '{tag}' not found"}

            style_data = self._build_style_data(color, icon, description)
            if not style_data:
                return {"success": False, "message": "No style updates provided"}

            style_key = f"tag_style:{tag}"
            await asyncio.to_thread(self.redis_client.hset, style_key, mapping=style_data)

            updated_style = await self.get_tag_style(tag)
            logger.info("Updated tag '%s' style: %s", tag, style_data)

            return {
                "success": True,
                "tag": tag,
                "style": updated_style.get("style", {}),
                "message": "Tag style updated successfully",
            }

        except Exception as e:
            logger.error("Failed to update tag '%s' style: %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def get_tag_style(self, tag: str) -> Dict[str, Any]:
        """
        Get tag styling information.

        Issue #410: Tag styling - colors and visual customization.

        Args:
            tag: Tag name

        Returns:
            Dict with tag style (color, icon, description)
        """
        try:
            # Normalize tag
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            style_key = f"tag_style:{tag}"
            style_data = await asyncio.to_thread(self.redis_client.hgetall, style_key)

            # Decode bytes if needed
            style = {}
            for key, value in style_data.items():
                key_str = key.decode("utf-8") if isinstance(key, bytes) else key
                value_str = value.decode("utf-8") if isinstance(value, bytes) else value
                style[key_str] = value_str

            # If no style exists, assign default color based on tag hash
            if not style.get("color"):
                # Deterministic color assignment based on tag name
                color_index = hash(tag) % len(self._DEFAULT_TAG_COLORS)
                style["color"] = self._DEFAULT_TAG_COLORS[color_index]

            return {
                "success": True,
                "tag": tag,
                "style": style,
            }

        except Exception as e:
            logger.error("Failed to get tag '%s' style: %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def get_tag_with_style(self, tag: str) -> Dict[str, Any]:
        """
        Get complete tag information including style and usage.

        Issue #410: Combines tag info and style for complete view.

        Args:
            tag: Tag name

        Returns:
            Dict with tag name, fact_count, and style
        """
        try:
            # Get tag info (fact count)
            tag_info = await self.get_tag_info(tag)
            if not tag_info.get("success"):
                return tag_info

            # Get tag style
            style_info = await self.get_tag_style(tag)

            return {
                "success": True,
                "tag": tag,
                "fact_count": tag_info.get("fact_count", 0),
                "style": style_info.get("style", {}),
            }

        except Exception as e:
            logger.error("Failed to get tag '%s' with style: %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}

    async def delete_tag_style(self, tag: str) -> Dict[str, Any]:
        """
        Delete tag styling (reset to defaults).

        Issue #410: Remove custom styling for a tag.

        Args:
            tag: Tag name

        Returns:
            Dict with success status
        """
        try:
            tag = tag.lower().strip()
            if not tag:
                return {"success": False, "message": "Tag cannot be empty"}

            style_key = f"tag_style:{tag}"
            deleted = await asyncio.to_thread(self.redis_client.delete, style_key)

            return {
                "success": True,
                "tag": tag,
                "deleted": deleted > 0,
                "message": ("Tag style reset to defaults" if deleted else "No custom style existed"),
            }

        except Exception as e:
            logger.error("Failed to delete tag '%s' style: %s", tag, e)
            return {"success": False, "message": "Tag operation failed"}
