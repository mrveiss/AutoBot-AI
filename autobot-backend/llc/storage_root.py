# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one root every LLC artefact path must resolve inside (#17302).

Defined here rather than in `services/attachment_service.py` because it is no
longer only the attachment writer's concern: `kb/artifact_ingestor.py` needs the
same root to decide whether a work product's `storage_path` is somewhere this
service put it, and a second copy of the env var and its default is how the two
drift apart.

This function reads the env var at call time, and `kb/artifact_ingestor.py`
calls it that way -- which is why a test can set `LLC_STORAGE_PATH` with
`monkeypatch.setenv` and have the ingestor honour it.

`services/attachment_service.py` does NOT get that: it still binds
`_LOCAL_STORAGE_PATH` once at import, exactly as it did before this module
existed, and its tests patch that module attribute directly rather than the
env var. So the freshness is a property of *this function*, not of every
consumer -- stated explicitly because the first version of this docstring
claimed it for "a test or a deployment" generally, which is true for one
caller and false for the other.

The two would only disagree if `LLC_STORAGE_PATH` changed after
`attachment_service` was imported; nothing does that today, and the honest
description is a latent inconsistency rather than a live bug.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from autobot_shared.env_utils import env_int_clamped, env_str
from autobot_shared.security.path_validator import validate_path

#: Env var naming the local storage root. Unprefixed and pre-existing; kept as
#: the single spelling rather than introduced here.
LLC_STORAGE_PATH_ENV = "LLC_STORAGE_PATH"


def llc_local_storage_root() -> Path:
    """The configured LLC local-storage root, or the per-user default."""
    configured = os.getenv(LLC_STORAGE_PATH_ENV)
    if configured:
        return Path(configured)
    return Path.home() / ".autobot" / "llc" / "attachments"


def is_store_internal(name: str) -> bool:
    """True for a dot-prefixed top-level entry (staging, the volume marker): not stored content."""
    return name.startswith(".")


def confined_company_dir(root: Path, company_id: object) -> Path:
    """The resolved ``<root>/<company_id>``, refused if it resolves outside the resolved *root* (#18846).

    The one home of the shared-root boundary for read and write paths: a company dir symlinked outside
    the root would otherwise become the allowed root `validate_path` checks against.

    Raises:
        ValueError: *company_id* is not a UUID, or the company dir resolves outside the root.
    """
    real_root = root.resolve()
    company_dir = (real_root / str(uuid.UUID(str(company_id)))).resolve()
    if not company_dir.is_relative_to(real_root):
        raise ValueError("company storage directory resolves outside the shared storage root")
    return company_dir


def company_confined_path(raw: str, company_id: object, root: Path) -> Path:
    """*raw* resolved strictly inside ``<root>/<company_id>/``, else ValueError (#17416).

    A stored `storage_path` is turned into a filesystem path only through this
    function. Containment to the shared root is not enough: every company's files
    live under it, so a path into another company's tree passes a root-only check.
    `validate_path` realpaths both sides (so `..` and symlink escapes resolve before
    the check); the company directory itself is refused because it is not a file.
    Absolute stored paths are legitimate (the writer stores the absolute path), so
    they are accepted only when they resolve inside the company directory.

    Raises:
        ValueError: *company_id* is not a UUID, or the path is outside the company tree.
    """
    company_dir = confined_company_dir(root, company_id)
    target = validate_path(raw, allowed_roots=(str(company_dir),))
    if target == company_dir:
        raise ValueError("storage path is the company directory, not a file")
    return target


#: How old a file in the staging directory must be before the sweep looks at it (#19756).
#: A staged file is either an upload mid-flight or an upload whose publish step did not
#: run, so the window has to outlast the slowest upload; it is a floor, not a schedule.
LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS = env_int_clamped(
    "AUTOBOT_LLC_ATTACHMENT_STAGING_MAX_AGE_SECONDS", 3600, min_v=300
)

#: Seconds between runs of the attachment file sweep (#19756).
LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS = env_int_clamped("AUTOBOT_LLC_ATTACHMENT_SWEEP_INTERVAL_SECONDS", 300, min_v=30)

#: Failed removals an outbox entry may accumulate before it is marked stuck and skipped (#19756).
LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS = env_int_clamped("AUTOBOT_LLC_ATTACHMENT_REMOVAL_MAX_ATTEMPTS", 10, min_v=1)

#: Seconds an outbox entry waits after a failed attempt before it is retried (#19756).
LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS = env_int_clamped("AUTOBOT_LLC_ATTACHMENT_REMOVAL_RETRY_SECONDS", 300, min_v=30)

#: Names the storage this node owns, stamped on every outbox row (#19756). Empty means derive it
#: from host and root path; set the SAME value on every node that mounts one shared volume.
LLC_ATTACHMENT_ROOT_ID_OVERRIDE = env_str("AUTOBOT_LLC_ATTACHMENT_ROOT_ID", "")

#: File in the attachment root holding the storage id of the volume mounted there (#20226).
#: Draining an owed removal requires it to match, so a detached volume (its mountpoint a bare
#: directory) cannot make every file look "already gone". Written by the outbox on the first drain
#: that sees a root with content and no marker (existing volumes included); never on an empty root.
LLC_ATTACHMENT_VOLUME_MARKER = ".autobot-storage-id"

#: Orphan files named in one proposal; the full count is always reported (#20160).
LLC_ATTACHMENT_ORPHAN_LISTED_MAX = env_int_clamped("AUTOBOT_LLC_ATTACHMENT_ORPHAN_LISTED_MAX", 200, min_v=1)

#: Days a rejected orphan proposal keeps suppressing a new one for the same file set (#20160).
LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS = env_int_clamped("AUTOBOT_LLC_ATTACHMENT_ORPHAN_REJECTION_DAYS", 30, min_v=1)

#: Most files one orphan scan examines, so a beat tick has bounded work (#20160).
LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES = env_int_clamped(
    "AUTOBOT_LLC_ATTACHMENT_ORPHAN_SCAN_MAX_FILES",
    200000,
    min_v=1,
)
