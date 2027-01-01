# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may edit a card: the creator clause (#15764).

The owner's rule is the creator, their manager and their manager's manager. Only the first clause is here; the walk
over managers is #15765.
"""

from __future__ import annotations

import uuid
from typing import Optional


def is_creator(created_by_user_id: Optional[uuid.UUID], actor_user_id: Optional[uuid.UUID]) -> bool:
    """Whether the signed-in user made the card. A card with no recorded creator is nobody's.

    A NULL creator must deny, never match: ``not created_by or created_by == actor`` has the same shape and gives
    every caller authorship of every card made before creators were recorded (#15764).
    """
    return created_by_user_id is not None and actor_user_id is not None and created_by_user_id == actor_user_id
