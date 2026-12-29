# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Mesh re-embed consumer lease registration (#20535).

A sibling of ``env_registry_knowledge.py``, which had no room left under the 600-line ceiling.
"""

from __future__ import annotations

from autobot_shared.env_registry_core import EnvVarSpec, register_env_var

#: The ONE default for ``AUTOBOT_MESH_REEMBED_INTERVAL_S`` (#21102): seconds between drain passes.
REEMBED_INTERVAL_DEFAULT_S = 30

#: What the consumer accepts of each setting; it clamps to these (#21781). An interval, a batch or a lease of 0 would
#: stop the drain for good.
REEMBED_INTERVAL_BOUNDS_S = (1, 3600)
REEMBED_BATCH_BOUNDS = (1, 10000)
REEMBED_MAX_ATTEMPTS_BOUNDS = (1, 20)

#: How many drain intervals the leader lease lives when ``AUTOBOT_MESH_REEMBED_LEASE_TTL_MS`` is unset.
REEMBED_LEASE_INTERVALS = 4
#: And the fewest it lives when it is set: with less, it could end before the holder comes to refresh it (#21781).
REEMBED_LEASE_MIN_INTERVALS = 2


def reembed_lease_ttl_default_ms(interval_s: int) -> int:
    """The ONE rule for the unset lease TTL (#21102): ``REEMBED_LEASE_INTERVALS`` drain intervals, in ms.

    The registry entry below and ``reembed_consumer.LEASE_TTL_MS`` both call it, so a changed interval
    moves the consumer's effective default and the registry default cannot name a different one.
    """
    return interval_s * REEMBED_LEASE_INTERVALS * 1000


def reembed_lease_ttl_min_ms(interval_s: int) -> int:
    """The shortest lifetime the consumer gives its lease at this interval, in ms."""
    return interval_s * REEMBED_LEASE_MIN_INTERVALS * 1000


#: Up to the lifetime that follows from the longest interval, so that the default is always within the bounds.
REEMBED_LEASE_TTL_BOUNDS_MS = (1000, reembed_lease_ttl_default_ms(REEMBED_INTERVAL_BOUNDS_S[1]))


register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MESH_REEMBED_LEASE_TTL_MS",
        type=int,
        default=reembed_lease_ttl_default_ms(REEMBED_INTERVAL_DEFAULT_S),
        description=(
            "Lifetime of the mesh re-embed leader lease; must exceed the drain interval plus the time one "
            "item takes, since the drain refreshes it per item. Unset: four drain intervals; never less than two."
        ),
        component="mesh",
        range=REEMBED_LEASE_TTL_BOUNDS_MS,
    )
)

# --- mesh re-embed consumer (#20535) ---
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MESH_REEMBED_ENABLED",
        type=bool,
        default=True,
        description=(
            "Run the consumer that drains mesh:reembed_queue into the document re-index "
            "queue. Turning it off lets the queue grow unread "
            "(services/mesh_brain/reembed_consumer.py)."
        ),
        component="mesh",
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MESH_REEMBED_INTERVAL_S",
        type=int,
        default=REEMBED_INTERVAL_DEFAULT_S,
        description="Seconds between drain passes of mesh:reembed_queue by the lease-holding worker.",
        component="mesh",
        range=REEMBED_INTERVAL_BOUNDS_S,
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MESH_REEMBED_BATCH",
        type=int,
        default=100,
        description="Maximum items taken from mesh:reembed_queue in one drain pass.",
        component="mesh",
        range=REEMBED_BATCH_BOUNDS,
    )
)
register_env_var(
    EnvVarSpec(
        name="AUTOBOT_MESH_REEMBED_MAX_ATTEMPTS",
        type=int,
        default=3,
        description=(
            "Attempts per mesh:reembed_queue item before it is moved to the mesh:reembed_dead dead-letter list."
        ),
        component="mesh",
        range=REEMBED_MAX_ATTEMPTS_BOUNDS,
    )
)
