# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The ONE parser for a stored main-backend vault copy id (#17858).

Stdlib-only and logger-free on purpose: ``user_management.services.vault_client`` wraps it with its own
logger, and the test suites that stub that client (or load it by path, with ``user_management`` and
``autobot_shared`` stubbed) load THIS file by path to get the real parser. It therefore must not import
``autobot_shared``, aiohttp or anything else from the project. It sits beside ``config.py`` at the
backend root, which every importer of the vault client already resolves, so the import needs no package
path that those stubs replace.

Never log the raw stored value.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable


def parse_copy_id(raw: object, *, label: str, warn: Callable[[str], None] | None = None) -> uuid.UUID | None:
    """The main-backend copy id a stored vault reference names, or None when it names no copy.

    The ONE parser for a stored backend-copy id: empty is no copy, and a malformed value cannot reference
    one, so it is treated as none. *warn* receives a message carrying *label* (what the id belongs to)
    and never the raw value.
    """
    if not raw:
        return None
    try:
        return uuid.UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        if warn is not None:
            warn(f"vault-client: malformed backend copy id, treated as no copy ({label})")
        return None
