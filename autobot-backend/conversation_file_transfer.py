# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Where ``ConversationFileManager.transfer_files`` sends a file: the knowledge base or the shared root (#20225).

``shared`` is the file browser's sandbox root (the ``file_manager_root`` data path that ``api/files.py``
serves), reached only through the shared sandbox resolver so a target path cannot leave it.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import Dict, List

import aiofiles

from autobot_shared.generated_file_output import fit_filename
from autobot_shared.scoping import ScopeLevel
from autobot_shared.security.path_validator import resolve_within_sandbox
from knowledge_factory import get_knowledge_base_async
from utils.paths_manager import get_data_path


def shared_root() -> Path:
    """The shared-storage root under the current data root, resolved per call (#22259)."""
    return get_data_path("file_manager_root").resolve()


def _shared_target(info: Dict, target_path: str | None) -> Path:
    """The destination file inside the shared root. An absolute ``target_path`` is refused, not re-rooted."""
    if target_path and PurePosixPath(target_path).is_absolute():
        raise ValueError("target_path must be relative to the shared root")
    name = fit_filename(PurePosixPath(info["original_filename"]).name)
    relative = str(PurePosixPath(target_path or "") / name)
    return resolve_within_sandbox(relative, shared_root())


def _copy_into_place(source: str, target: Path) -> str:
    """Copy ``source`` to ``target`` without ever overwriting it or leaving a partial file there.

    Returns the SHA-256 of the bytes published, which a move compares its source against (#24161).

    The bytes go to a temp file this call creates (exclusive create) beside the target, then ``os.link``
    publishes it: link fails with ``FileExistsError`` if anything, even a symlink, is already at the
    target, so a concurrent transfer can never be overwritten. Only the temp is ever unlinked.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{uuid.uuid4().hex}.transfer"  # not the target's name, which may fill the name limit
    try:
        with open(source, "rb") as src, open(temp, "xb") as dst:
            shutil.copyfileobj(src, dst)
        with open(temp, "rb") as sent:
            digest = hashlib.file_digest(sent, "sha256").hexdigest()
        try:
            os.link(temp, target)
        except FileExistsError:
            raise FileExistsError(f"'{target.relative_to(shared_root())}' already exists in shared storage") from None
    finally:
        temp.unlink(missing_ok=True)
    return digest


async def _to_shared(info: Dict, target_path: str | None) -> Dict[str, str]:
    target = _shared_target(info, target_path)
    sent = await asyncio.to_thread(_copy_into_place, info["file_path"], target)
    path = str(target.relative_to(shared_root()))
    return {"file_id": info["file_id"], "destination": "shared", "path": path, "sent_sha256": sent}


def _decode_and_hash(raw: bytes) -> tuple[str, str]:
    """The text as a text-mode read gives it (newlines), and the SHA-256 of the raw bytes."""
    return io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8").read(), hashlib.sha256(raw).hexdigest()


async def _to_knowledge_base(
    info: Dict, tags: List[str] | None, user_id: str | None, owner_id: str | None
) -> Dict[str, str]:
    """Ingest as a private fact owned by ``owner_id``: the verified transferring principal in the id the KB read side
    compares, never the file's ``uploaded_by`` (a request-body ``agent_name`` for agent files) (#20233)."""
    kb = await get_knowledge_base_async()
    if kb is None:
        raise RuntimeError("Knowledge base is not available")
    try:
        async with aiofiles.open(info["file_path"], "rb") as handle:
            raw = await handle.read()
        text, digest = await asyncio.to_thread(_decode_and_hash, raw)  # up to 50 MiB: not on the loop
    except UnicodeDecodeError:
        raise ValueError("Only text files can be added to the knowledge base")
    if not owner_id:
        raise ValueError("The transferring user has no resolvable owner id; it is not added to the knowledge base")
    metadata = {
        "source": info["original_filename"],
        "tags": tags or [],
        "origin": "conversation_file",
        "session_id": info["session_id"],
        "uploaded_by": user_id,
        # The transferring principal's own, never shared: same shape as knowledge/claude_memory_importer.py (#20233).
        "owner_id": owner_id,
        "visibility": ScopeLevel.PRIVATE.value,
    }
    # Runs inside the transferring principal's caller_write_scope (conversation_file_route_api.transfer_files).
    result = await kb.add_document(text, metadata, info["file_id"])
    if result.get("status") != "success":
        raise RuntimeError(result.get("message") or f"Knowledge base ingest {result.get('status')}")
    return {"file_id": info["file_id"], "destination": "kb", "sent_sha256": digest}


async def transfer_one(
    info: Dict,
    destination: str,
    target_path: str | None,
    tags: List[str] | None,
    user_id: str | None,
    owner_id: str | None = None,
) -> Dict[str, str]:
    """Copy one conversation file to ``destination`` ("kb" or "shared"); raises on any failure.

    The entry carries ``sent_sha256``, the hash of the bytes sent; the caller takes it out before answering.
    """
    if destination == "shared":
        return await _to_shared(info, target_path)
    if destination == "kb":
        return await _to_knowledge_base(info, tags, user_id, owner_id)
    raise ValueError(f"Unknown destination '{destination}'")
