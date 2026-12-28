# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""``_refresh_content_hash``, the dedup-key refresh on a content update, split out of ``facts.py`` (#1375, #22384)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from autobot_shared.content_digest import fact_dedup_key

if TYPE_CHECKING:
    import redis


class FactContentHashMixin:
    """Keeps the ``content_hash:<key>`` dedup mapping in step with a fact's content."""

    redis_client: "redis.Redis"

    async def _refresh_content_hash(self, fact_id: str, old_content: str, new_content: str) -> None:
        """Refresh content_hash dedup key when content changes. Issue #1375.

        #17030: old_content is the fact's *currently stored* content, which is
        REDACTED for any fact that ever held a credential -- the key that was
        actually set when the fact was created hashed the raw, pre-redaction
        submission instead, so old_hash below can miss it and leave the true
        old key orphaned. Raw old content is never retained anywhere to
        recompute the real key from; see that issue for why this needs a
        design decision rather than a fix here.
        """
        if old_content:
            old_hash = fact_dedup_key(old_content)
            await asyncio.to_thread(self.redis_client.delete, "content_hash:%s" % old_hash)
        new_hash = fact_dedup_key(new_content)
        await asyncio.to_thread(self.redis_client.set, "content_hash:%s" % new_hash, fact_id)
