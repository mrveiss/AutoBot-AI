# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ONE parser for a stored main-backend vault copy id (#17858).

Stdlib-only on purpose: ``user_management.services.vault_client`` re-exports it, and the test suites that
stub that client (or load it by path, with ``user_management`` and ``autobot_shared`` stubbed) load THIS file
by path to get the real parser. It therefore must not import ``autobot_shared``, aiohttp or anything else
from the project; the logger is the stdlib one for the same reason. It sits beside ``config.py`` at the
backend root, which every importer of the vault client already resolves, so the import needs no package
path that those stubs replace.

Never log the raw stored value.
"""

from __future__ import annotations

import logging
import uuid

logger = logging.getLogger(__name__)


def copy_id_or_none(raw: object, *, label: str) -> uuid.UUID | None:
    """The main-backend copy id a stored vault reference names, or None when it names no copy.

    The ONE parser for a stored backend-copy id: empty is no copy, and a malformed value cannot reference
    one, so it is treated as none. The warning carries *label* (what the id belongs to) and never the value.
    """
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        logger.warning("vault-client: malformed backend copy id, treated as no copy (%s)", label)
        return None
