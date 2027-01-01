# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""The types of the store-authority table: a store, and one persisted concept.

Apart from ``store_authority.py``, which holds the table and re-exports both, so that the table stays under its
size limit.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Tuple


class Store(str, Enum):
    """A place bytes can outlive the process that wrote them."""

    POSTGRES = "postgres"
    REDIS = "redis"
    CHROMADB = "chromadb"
    DISK = "disk"
    #: Process memory that outlives the request but not the process (#17450).
    #: NOT a place bytes survive, and named here precisely so a concept kept
    #: this way can be DECLARED and seen to be inadequate. Before this member
    #: existed the MCP pre-auth lockout could not be written down at all: it is
    #: not one of the durable stores, so `stores_written()` correctly reported
    #: nothing, every entry was correct and every audit passed. An absence
    #: nobody could have corrected is a gap in the type, not in the table.
    #:
    #: A concept declared PROCESS is a finding, not a resting state.
    PROCESS = "process"


@dataclass(frozen=True)
class Concept:
    """One persisted concept, its authoritative store, and its copies."""

    name: str
    system_of_record: Store
    #: Every other store holding the same datum. Each must be rebuildable.
    projections: Tuple[Store, ...]
    #: Repo-relative modules that write this concept to any of its stores.
    write_sites: Tuple[str, ...]
    #: How a projection is reconstructed from the system of record -- a symbol,
    #: a command, or the sentence that makes the rebuild obvious. Rule 2 is only
    #: worth stating if the reconstruction actually exists.
    rebuilt_by: str
    #: Why this authority, and -- when the system of record is Redis -- why the
    #: datum is genuinely ephemeral. Required for a Redis system of record.
    note: str = ""
