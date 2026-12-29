# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Canonical build/deploy-artifact vocabulary (single source of truth).

The set of "generated artifacts that are never part of the git source tree"
was previously hard-coded in several places that drifted apart: the rsync
`--exclude` lists in ``api/code_sync.py`` (4× inline) and the walk-prune sets in
``services/drift_checker.py``. They disagreed — e.g. ``*.egg-info`` was skipped
by the drift report (#11440) but still deleted-and-resynced by rsync — which is
exactly the class of bug #11440 fixed for one path only.

Both consumers now derive from this module so they stay in lockstep (#11459):

* ``drift_checker`` prunes ``ARTIFACT_DIRS`` (exact dir names) and
  ``ARTIFACT_DIR_SUFFIXES`` (variable-prefixed dirs like ``<pkg>.egg-info``)
  from its file-tree walk.
* ``code_sync`` feeds :func:`rsync_artifact_excludes` into the rsync
  ``--exclude`` chokepoint so every deploy sync ignores the same artifacts.
"""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path, PurePosixPath

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT

# Exact directory names that are always build/deploy artifacts — never synced,
# never drift-reported. VCS, Python/JS build caches, virtualenvs, bundler output.
ARTIFACT_DIRS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".git",
        "venv",
        ".venv",
        "node_modules",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)

# Directory-name SUFFIXES — variable-prefixed artifact dirs that an exact-name
# match can't catch. ``<pkg>.egg-info`` is created by ``pip install`` in the
# deployed dir; its contents (SOURCES.txt, requires.txt, top_level.txt,
# dependency_links.txt) are deployment-generated and absent from the git source,
# so they read as permanent false drift when not skipped (#11440).
ARTIFACT_DIR_SUFFIXES: tuple[str, ...] = (".egg-info",)

# File glob patterns that are always artifacts (compiled bytecode, logs).
ARTIFACT_FILE_GLOBS: tuple[str, ...] = ("*.pyc", "*.log")


# ---------------------------------------------------------------------------
# Host-generated state (#14231)
# ---------------------------------------------------------------------------
# Artifacts above are *generated from the source tree*. These are different:
# they exist only in the deployment, are never tracked in git, and a
# delete-style sync removes them because the source has nothing to match.
#
# The list grew one incident at a time -- `.env`/`data` (#9970), `logs`
# (#13851), and then four more (#14231) surfaced by a refused resync on a live
# node. Each fix protected the single path that had just been reported. The
# rule they were all instances of: **a path that exists only on the host and
# holds state the node cannot regenerate must survive every sync.**
#
# Anchored (`/`-prefixed) entries match at the transfer root only. This matters:
# a bare `config` would also exclude `autobot-slm-frontend/src/config/`, which
# is tracked source, and suppressing it would read as permanent drift -- the
# #11440 failure mode, arriving from the opposite direction.
# #16310: services/sync_deletions.py's own marker filename, defined here --
# the dependency-free base module -- rather than in sync_deletions.py, so
# HOST_STATE_EXCLUDES and sync_deletions.DELETION_MARKER derive from ONE
# literal. #14231's own lesson, repeated: a delete-style sync that does not
# exclude a marker file wipes it before the next run can read it
# (roles/slm_manager/tasks/main.yml's `delete: true` sync did exactly this).
SYNC_DELETIONS_MARKER = ".autobot_sync_deletions_commit"

# #16310: every marker on a live host today was written in the ORIGINAL,
# unversioned format -- a bare commit SHA -- because it predates this
# version tag. Some of those were written by a bootstrap that ran while
# `code_source` was still a shallow clone, before sync_deletions.py's
# shallow-clone guard existed, so their "bootstrap" enumerated almost
# nothing and the marker still got written: the target is stuck in
# diff-only mode from a baseline missing years of real deletions.
#
# `ansible/roles/_shared/tasks/sync_deletions.yml` writes the marker as
# ``f"{SYNC_DELETIONS_MARKER_VERSION}\n{commit}\n"`` and, when slurping it
# back, treats any marker whose first line is NOT this exact token --
# including the old bare-SHA shape -- as legacy: previous_commit reads as
# unknown, forcing exactly one bootstrap re-run (now against a full-depth
# clone, since ensure_full_history runs first) before the marker is
# rewritten in the versioned format. Bump this string, not the marker
# filename, the next time a marker's meaning changes incompatibly.
SYNC_DELETIONS_MARKER_VERSION = "16310-v2"

# #16717: the SLM frontend's staged-release layout (#15610), defined here
# (imported by slm_frontend_build.py, which WRITES it) so a forced resync
# can never delete a live bundle for want of an exclude.
SLM_FRONTEND_BUILD_PREFIX = "dist-"
SLM_FRONTEND_CURRENT_LINK = "current"
SLM_FRONTEND_PREVIOUS_LINK = "previous"
SLM_FRONTEND_LEGACY_DIR = "dist"
SLM_FRONTEND_LEGACY_PREVIOUS_DIR = "dist.previous"
# #22819: the per-frontend-root lock every staged publish holds from build to legacy removal. Not a `dist-*`
# bundle, so the prune never matches it, and never named by the legacy-dist removal. The shell and Ansible
# mirrors spell the same name; repo_tests/slm_frontend_publish_contract.py reads it from here.
SLM_FRONTEND_PUBLISH_LOCK = ".publish.lock"
# #15648: where the installed systemd units live. The legacy-`dist` removal refuses while one still names
# `<root>/dist/index.html`, and role_delivery_probe reads its units from the same place -- one declaration.
SYSTEMD_UNIT_DIR = Path(os.getenv("SLM_SYSTEMD_UNIT_DIR", "/etc/systemd/system"))
# #15889: the shell half of the staged frontend publish, relative to the repo root. A frontend role's
# post-sync command runs it from the node's code source (`staged_frontend_publish`), and api/roles.py
# classifies that command as a build by this file name.
STAGED_PUBLISH_HELPER = "autobot-infrastructure/autobot-slm-frontend/templates/build-publish-slm-frontend.sh"


# Where a node's components are installed; the post-sync commands are built under it.
NODE_BASE_DIR = os.environ.get("AUTOBOT_BASE_DIR", FLEET_INSTALL_ROOT)


def optional_media_install(base_dir: str) -> str:
    """The backend's media libraries, as a command of their own so they never gate an update (#23661).

    ``timeout`` ends pip on the node itself: closing the connection could leave it changing the venv.
    The rewritten manifest lies in the backend's own directory: a fixed name in /tmp can be taken by another account.
    """
    from services.post_sync_timeouts import OPTIONAL_POST_SYNC_TIMEOUT_S  # here: this module is also loaded alone

    filtered = "filtered-requirements-media.txt"
    return (
        f"cd {base_dir}/autobot-backend && "
        f"bash {base_dir}/code_source/scripts/build-filtered-requirements.sh requirements-media.txt "
        f"{base_dir}/code_source > {filtered} && "
        f"timeout -k 30 {OPTIONAL_POST_SYNC_TIMEOUT_S} venv/bin/pip install -r {filtered}"
    )


# Role name -> the optional step run as its own post-sync action: a failure is recorded and shown,
# and neither aborts the plan nor fails the sync (#23661). Each takes the node's base directory.
OPTIONAL_POST_SYNC = {"backend": optional_media_install}


def staged_frontend_publish(base_dir: str, workdir: str, build_script: str = "") -> str:
    """The post-sync command of a frontend role: build and publish through the one staged helper (#15889).

    A bare ``npm run build`` writes vite's default ``dist/`` -- a directory nothing serves, since nginx
    serves ``current`` (#15610) -- so the sync exited 0 and the served bundle stayed old, and the next
    such build recreated the legacy ``dist/`` the staged publish removes (#15648). Runs the shell
    publisher from the node's code source, as ``_filtered_pip_install`` runs
    ``build-filtered-requirements.sh``. ``build_script`` is the helper's ``SLM_FRONTEND_BUILD_SCRIPT``
    override; empty keeps the SLM frontend's own ``build:slm``.
    """
    env = f"SLM_FRONTEND_BUILD_SCRIPT={build_script} " if build_script else ""
    return f"cd {base_dir}/{workdir} && npm install && {env}bash {base_dir}/code_source/{STAGED_PUBLISH_HELPER}"


_STAGED_RELEASE_PATHS = frozenset(
    {
        f"{SLM_FRONTEND_BUILD_PREFIX}*",
        SLM_FRONTEND_CURRENT_LINK,
        SLM_FRONTEND_PREVIOUS_LINK,
        SLM_FRONTEND_LEGACY_DIR,
        SLM_FRONTEND_LEGACY_PREVIOUS_DIR,
        SLM_FRONTEND_PUBLISH_LOCK,
    }
)

# #19443: the ONE declaration of host-generated top-level paths per component --
# paths a deploy or the running host PRODUCES and source never has, so the
# delete-style resolve must never list them as deletions and the drift walk must
# never count them. Consulted by ``is_host_generated`` / ``host_generated_paths``
# (drift_checker, full_tree_drift, the rsync chokepoint). A new generated path
# is added HERE, next to its producer, and nowhere else. Patterns are fnmatch
# globs against the top-level name. A path retired from source is NOT listed.
HOST_GENERATED_PATHS: dict[str, frozenset[str]] = {
    # produced by services/slm_frontend_build.py (staged build-then-swap, #15610; #16717)
    "autobot-slm-frontend": _STAGED_RELEASE_PATHS,
    # produced by roles/frontend/tasks/main.yml, the same staged swap (#15603)
    "autobot-frontend": _STAGED_RELEASE_PATHS,
    "autobot-backend": frozenset(
        {
            # rendered by roles/backend/tasks/main.yml (#9084), read by startup_validation.py
            ".validation_vars",
            # written by roles/backend/tasks/main.yml via scripts/build-filtered-requirements.sh (#11134),
            # plus its GPU variants (-gpu, -gpu-torch, -gpu-faiss; #17243)
            "filtered-requirements*.txt",
        }
    ),
    # written by roles/ai-stack/tasks/main.yml through the same script (#17242)
    "autobot-ai-stack": frozenset({"filtered-requirements-ai.txt"}),
}


def host_generated_paths(component: str) -> frozenset[str]:
    """Host-generated top-level path patterns of *component* (#19443)."""
    return HOST_GENERATED_PATHS.get(component, frozenset())


def is_host_generated(component: str, rel_path: str) -> bool:
    """True when *rel_path*'s top-level name is host-generated for *component* (#19443)."""
    top = rel_path.split("/", 1)[0]
    return any(fnmatch.fnmatchcase(top, pattern) for pattern in host_generated_paths(component))


#: Tracked files a host keeps its own copy of (#23815): no sync delivers them. Paths from the repo root.
HOST_KEPT_FILES: tuple[str, ...] = ("autobot-backend/config/config.yaml",)


def host_kept_entries(component: str) -> frozenset[str]:
    """``HOST_KEPT_FILES`` of *component*, relative to its tree."""
    prefix = f"{component}/"
    return frozenset(path[len(prefix) :] for path in HOST_KEPT_FILES if path.startswith(prefix))


def rsync_host_kept_excludes(source_path: str) -> list[str]:
    """``HOST_KEPT_FILES`` under *source_path*, anchored at the root of an rsync of it."""
    tree = PurePosixPath(source_path)  # "./dir/" and "dir/" are one tree
    root = tree if source_path.endswith("/") else tree.parent  # "dir/" sends its contents, "dir" the directory
    kept = [PurePosixPath(path) for path in HOST_KEPT_FILES]
    return [f"/{path.relative_to(root)}" for path in kept if path.is_relative_to(tree)]


HOST_STATE_EXCLUDES: tuple[str, ...] = (
    ".env",  # systemd EnvironmentFile (#2824, #9970) -- service will not start without it
    ".env.*",  # .env.production and siblings; the exact `.env` pattern never matched them
    "data",  # per-service runtime state (#9970)
    "logs",  # audit trail; a dry run once listed logs/audit/*.jsonl among 55 deletions (#13851)
    "/config/",  # host-rendered service config
    "/.deployed_commit",  # what the self-update skip-check reads (#12202)
    f"/{SYNC_DELETIONS_MARKER}",  # sync_deletions.py's own marker (#16310)
    "/ansible/enroll.yml",  # the node's rendered enrolment play
)

# Tracked source files that a HOST_STATE_EXCLUDES pattern would otherwise catch.
# rsync applies the FIRST matching rule, so these must be emitted as `--include`
# ahead of the excludes. Deriving the exclude family from a glob is what makes
# this necessary -- `.env.*` is right for host state and wrong for the one
# `.env.example` the backend tracks. A guard test asserts this list covers every
# such file, so adding `.env.template` tomorrow fails loudly instead of silently
# going undeployed.
HOST_STATE_REINCLUDES: tuple[str, ...] = ("/.env.example",)


def rsync_host_state_args() -> list[str]:
    """rsync args protecting host-generated state, re-includes first.

    Returns `--include` args ahead of `--exclude` args because rsync stops at
    the first matching rule; the order is the mechanism, not a preference.
    """
    return [
        *(f"--include={pattern}" for pattern in HOST_STATE_REINCLUDES),
        *(f"--exclude={pattern}" for pattern in HOST_STATE_EXCLUDES),
    ]


# #19503: -a copies source modes, so a loose source mode would reach every node.
RSYNC_NEVER_WORLD_WRITABLE = "--chmod=o-w"
RSYNC_ARCHIVE_ARGS = ("-avz", RSYNC_NEVER_WORLD_WRITABLE)


def rsync_artifact_excludes(source_path: str | None = None) -> list[str]:
    """rsync ``--exclude`` patterns covering every build/deploy artifact.

    Directories by name, variable-prefixed dirs by ``*<suffix>`` glob, and file
    globs — the full artifact vocabulary as rsync patterns. Sorted for stable,
    reviewable ``--exclude`` ordering. With the *source_path* of a role sync, the
    ``HOST_KEPT_FILES`` under it are added: that sync has no other protection for them.
    """
    kept = [] if source_path is None else rsync_host_kept_excludes(source_path)
    return [
        *kept,
        *sorted(ARTIFACT_DIRS),
        *(f"*{suffix}" for suffix in ARTIFACT_DIR_SUFFIXES),
        *ARTIFACT_FILE_GLOBS,
    ]
