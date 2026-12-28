# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Temporary inventories that load the real group_vars (#14286, #19202).

Ansible resolves ``group_vars/`` relative to the inventory SOURCE directory. An inventory
written beside no ``group_vars`` sibling loads none of ``inventory/group_vars/*.yml``: no
``autobot.base_dir``, no ``role_*_active`` facts. Every caller that hands
``execute_playbook`` its own inventory writes it here, so one helper carries the link, and
so do the two services that run ``deploy.yml`` against one host by themselves (#15348).
"""

import json
import os
import shutil
import tempfile
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

# Per-user Ansible local tmp (#10006): a fixed shared path
# (/tmp/ansible_local_tmp) is created mode 0700 by whichever user runs
# ansible first, locking out every other user (operator debugging as
# themselves vs the SLM's autobot-user playbook executor). Under systemd
# PrivateTmp=true /tmp is namespaced anyway; the uid suffix protects runs outside systemd (dev, manual uvicorn).
ANSIBLE_LOCAL_TMP = f"/tmp/ansible_local_tmp_{os.getuid()}"  # nosec B108


class GroupVarsMissing(RuntimeError):
    """The shared settings are not beside the inventory, so Ansible must not start."""


def link_group_vars(inventory_path: Path, ansible_dir: Path) -> None:
    """Expose the static group_vars beside a dynamic inventory (#11781).

    Ansible resolves ``group_vars/`` relative to the inventory SOURCE
    directory. A dynamic inventory is written to a uid-scoped /tmp dir,
    so none of ``inventory/group_vars/*.yml`` (24 vars in all.yml alone,
    e.g. ``slm_manager_node_id``) loaded — playbooks referencing them hit
    "undefined variable" (the self-update pre-flight "Notify SLM of new
    commit" task failed exactly this way). Symlink the real group_vars dir
    next to the temp inventory so dynamic runs get the same vars as static
    ones. Best-effort: a link failure must not block the deploy.

    Module-level rather than a method because there are two inventory
    builders and only one was calling it (#14286): the wizard path wrote a
    bare inventory with no group_vars sibling, so ``role_redis_active`` and
    everything derived from it — ``chromadb_service_owner`` among them —
    fell back to role defaults and a single-role redeploy could reassign a
    unit it does not own.

    Args:
        inventory_path: the written inventory file; the link is made beside it.
        ansible_dir: repo ansible directory holding ``inventory/group_vars``.
    """
    src = (ansible_dir / "inventory" / "group_vars").absolute()  # a relative target resolves beside the link
    if not src.is_dir():
        return
    link = inventory_path.parent / "group_vars"
    try:
        if link.is_symlink() or link.exists():
            if link.is_symlink() and link.resolve() == src.resolve():
                return
            link.unlink()
        link.symlink_to(src, target_is_directory=True)
    except OSError as exc:
        logger.warning("Could not link group_vars for dynamic inventory: %s", exc)


def write_linked_inventory(content: str, prefix: str, ansible_dir: Path) -> Path:
    """Write *content* to a fresh inventory file with ``group_vars`` linked beside it.

    The file goes into the uid-scoped ansible tmp dir, never the code tree: the symlink
    placed next to it must neither dirty the checkout nor land in a world-writable
    directory shared with other users. The caller removes the file when the run ends.

    Args:
        content: the inventory YAML text.
        prefix: file-name prefix naming the caller, e.g. ``"decommission_inv_"``.
        ansible_dir: the ansible directory holding ``inventory/group_vars``.

    Returns:
        Path to the written inventory.

    Raises:
        RuntimeError: group_vars could not be linked; the inventory file is removed first.
    """
    tmp_dir = Path(ANSIBLE_LOCAL_TMP)
    tmp_dir.mkdir(mode=0o700, exist_ok=True)
    fd, name = tempfile.mkstemp(suffix=".yml", prefix=prefix, dir=str(tmp_dir))
    path = Path(name)
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(content)
        link_group_vars(path, ansible_dir)
        require_group_vars(path, ansible_dir)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def require_group_vars(inventory: Path, ansible_dir: Path) -> None:
    """Raise unless *inventory*'s ``group_vars`` sibling is the real directory, with ``all.yml`` in it.

    ``link_group_vars`` is best-effort and returns silently when the source is absent or the
    symlink fails; Ansible would then run without ``autobot.base_dir`` and the role facts.

    Raises:
        GroupVarsMissing: the caller removes its inventory and starts nothing.
    """
    expected = ansible_dir / "inventory" / "group_vars"
    linked = inventory.parent / "group_vars"
    if not ((linked / "all.yml").is_file() and linked.resolve() == expected.resolve()):
        raise GroupVarsMissing(
            f"group_vars for {inventory.name} did not resolve to {expected}; refusing to run Ansible without them"
        )


def _write_single_host_inventory(host: str, hostvars: dict[str, Any], groups: Iterable[str], ansible_dir: Path) -> Path:
    """Write an inventory naming only *host* into a directory of its own, with ``group_vars`` linked."""
    root = Path(ANSIBLE_LOCAL_TMP)
    root.mkdir(mode=0o700, exist_ok=True)
    run_dir = Path(tempfile.mkdtemp(prefix="single_host_", dir=str(root)))
    inventory = run_dir / "inventory.yml"
    try:
        # A JSON document is YAML, and quotes whatever the address holds.
        children = {group: {"hosts": {host: {}}} for group in sorted(groups)}
        document = {"all": {"hosts": {host: hostvars}, "children": children}}
        inventory.write_text(json.dumps(document), encoding="utf-8")
        link_group_vars(inventory, ansible_dir)
        require_group_vars(inventory, ansible_dir)
    except BaseException:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    return inventory


@asynccontextmanager
async def single_host_inventory(
    host: str, hostvars: dict[str, Any], groups: Iterable[str], ansible_dir: Path
) -> AsyncIterator[Path]:
    """An inventory naming only *host*, with the real ``group_vars`` beside it, for one run (#15348).

    The directory belongs to this run alone. ``write_linked_inventory`` shares one link between all
    its files, and the caller here runs from ``settings.ansible_dir`` while the executor runs from
    code_source: sharing the link would re-point it under a play that is still reading it.

    Written on the event loop, not in a thread: it is one small file and a link, and a cancellation while a
    thread writes them would leave the directory behind.

    Raises:
        RuntimeError: group_vars could not be linked; nothing is left behind.
    """
    inventory = _write_single_host_inventory(host, hostvars, groups, ansible_dir)
    try:
        yield inventory
    finally:
        # rmtree removes the link itself and never follows it into the ansible tree.
        shutil.rmtree(inventory.parent, ignore_errors=True)
