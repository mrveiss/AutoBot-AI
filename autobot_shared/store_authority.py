# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which store is authoritative for each persisted concept (#15663).

AutoBot keeps the same datum in Redis, Postgres and ChromaDB, and until this
table existed nothing said which copy wins when they disagree. That is not a
theoretical race: #12733 watched ``facts/by_category`` go 43 -> 0 while 22
ChromaDB vectors survived, because Redis was the only durable home a fact had
and no rule said it shouldn't be.

Three rules, and this module is where they are stated:

1. **Every persisted concept names its system of record.** One store is durable
   and authoritative; :attr:`Concept.system_of_record` is that store.
2. **Every other copy is a rebuildable projection.** If a copy cannot be
   reconstructed from the system of record it is not a cache, it is a second
   original -- which is the defect. :attr:`Concept.rebuilt_by` names the code
   that does the reconstructing, so the claim is checkable rather than asserted.
3. **Derived status is computed, never stored beside the data.** A flag written
   next to a datum to describe another store's contents drifts the moment the
   two disagree; ask the other store instead.

The table lives in code rather than in ``docs/`` so it is reachable *from the
copy site*: a module that persists a concept calls :func:`system_of_record` at
import time, which fails loudly on a name this table does not know.
``repo_tests/store_authority_test.py`` holds the other direction -- a module
that durably writes to two stores without a declaration is a finding.

A Redis system of record is legal, and some of the entries below are exactly
that. What is not legal is an *unstated* one: :attr:`Concept.note` must say why
the datum is genuinely ephemeral, and the guard enforces that it is non-empty.

Where things live: ``Store`` and ``Concept`` in ``store_authority_types``; the entries in
``store_authority_durable`` and ``store_authority_volatile``. All three names stay importable here.
"""

from __future__ import annotations

from pathlib import Path

from autobot_shared.store_authority_durable import DURABLE_CONCEPTS
from autobot_shared.store_authority_types import Concept, Store
from autobot_shared.store_authority_volatile import VOLATILE_CONCEPTS

__all__ = ["STORE_AUTHORITY", "Concept", "Store", "legacy_conversation_transcripts_dir", "system_of_record"]

#: Keyed by concept name.
STORE_AUTHORITY: dict[str, Concept] = {**DURABLE_CONCEPTS, **VOLATILE_CONCEPTS}


def legacy_conversation_transcripts_dir() -> Path:
    """The ONE resolution of the legacy transcript directory, absolute (#18293).

    Read from SSOT config: ``config.path.legacy_transcripts_dir``
    (``AUTOBOT_LEGACY_TRANSCRIPTS_DIR``), relative to ``base_dir`` unless absolute.
    The default, ``data/conversation_transcripts`` under ``base_dir``, is where the
    retired writer put the files: it resolved that path against its working
    directory, and on an Ansible install ``AUTOBOT_BASE_DIR`` IS the backend's code
    and working directory. It is not ``data_dir``/``PATH.DATA_DIR``, where readers
    used to look and nothing was ever written. No working-directory dependence: a
    script run from anywhere resolves the same directory as the service.
    ``repo_tests/conversation_turn_single_store_18293_test.py`` fails a write under it.
    """
    from autobot_shared.ssot_config import config

    return config.path.resolve(config.path.legacy_transcripts_dir).resolve()


def system_of_record(concept: str) -> Concept:
    """The declared authority for *concept*, for a module that persists it.

    Called at module level by a write site so the declaration sits beside the
    code that writes the copy::

        SYSTEM_OF_RECORD = system_of_record("knowledge_facts")

    Raises:
        KeyError: the concept is not declared. A new persisted concept must be
            added to :data:`STORE_AUTHORITY` before it can be written, which is
            the whole point -- an undeclared concept is one nothing can check.
    """
    try:
        return STORE_AUTHORITY[concept]
    except KeyError:
        raise KeyError(
            f"{concept!r} has no declared system of record. Add it to "
            "autobot_shared/store_authority_durable.py or _volatile.py, naming the store that is durable and "
            "authoritative for it, and how every other copy is rebuilt from that store (#15663)."
        ) from None
