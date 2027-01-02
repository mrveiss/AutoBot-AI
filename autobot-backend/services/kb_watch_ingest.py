# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/services/kb_watch_ingest.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Knowledge Base ingest for the watch-folder service.

Split out of ``kb_folder_watcher.py`` so the ingest can be exercised without
constructing an observer, and so the watcher keeps room under MAX_LINES.

The Knowledge Base write API is ``KnowledgeBase.add_document(content, metadata)``.
There is no ``add_fact`` method on it, and there never was: the watcher called
one for months. #13551 removed a missing ``await`` in front of
``get_knowledge_base()``, which turned ``AttributeError: 'coroutine' object has
no attribute 'add_fact'`` into ``AttributeError: 'KnowledgeBase' object has no
attribute 'add_fact'`` -- the same exception naming the same attribute, so no log
line distinguished the fixed code from the broken code and ingestion still never
landed a single file (#17022).
"""

import asyncio
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Tuple

from autobot_shared.logging_manager import get_logger
from autobot_shared.secret_redaction import redact_content
from autobot_shared.security.safe_open import ContainmentError, open_under_root
from knowledge.fact_delete import FACT_NOT_FOUND
from knowledge.source_copies import WATCH_SOURCE
from knowledge.upload_content import extract_file_content, has_usable_content, validate_file_upload
from knowledge.write_scope import internal_write_scope
from security.protected_paths import is_protected_path

if TYPE_CHECKING:  # WatchFolderConfig lives in the watcher, which imports this module.
    from services.kb_folder_watcher import WatchFolderConfig

logger = get_logger(__name__)

# A write whose content is now in the store. "duplicate" is a fact the Knowledge
# Base already holds under a returned id, which is a landed ingest and not an error:
# re-reading a watched file must not be reported as a failure.
STORED_STATUSES = ("success", "duplicate")


def build_watch_metadata(folder_id: str, config: "WatchFolderConfig", file_path: Path) -> Dict[str, Any]:
    """Metadata for one watched file.

    ``add_document`` takes only ``content``, ``metadata`` and ``doc_id``, so
    category and tags are metadata keys rather than parameters -- which is where
    the rest of the Knowledge Base reads them from (``knowledge/tags.py``,
    ``knowledge/search.py``).
    """
    return {
        "source": WATCH_SOURCE,
        "category": config.category,
        "tags": list(config.tags) + [f"watch_folder:{folder_id}"],
        "folder_id": folder_id,
        "filename": file_path.name,
        "file_path": str(file_path),
        "collection": config.collection,
    }


def _read_below(root: str, file_path: Path) -> bytes:
    """The file's bytes, opened below the watched folder: a link that leads out of it is refused (#24407).

    A file in a protected place (the data directory, ``.env*``, ``.git``) is refused wherever the watched
    folder is: in it, above it or below it. The size and the name pass the upload gate before anything is read.
    """
    fd, parts = open_under_root(root, file_path.relative_to(root).parts)
    with os.fdopen(fd, "rb") as handle:
        if is_protected_path(Path(os.path.realpath(root), *parts)):
            raise ContainmentError("the file is in a protected place")
        validate_file_upload(file_path.name, os.fstat(handle.fileno()).st_size)
        return handle.read()


async def read_watched_text(root: str, file_path: Path) -> Tuple[str, Dict[str, Any]]:
    """The text of one watched file as an upload would store it (extracted, sanitised, credentials masked),
    and its page metadata.

    The text is empty when the file holds none. A scan, which has pages but no text layer, is refused instead.
    """
    from knowledge.query_sanitizer import sanitize_document
    from knowledge.upload_pages import clean_upload_text
    from knowledge.upload_rejections import UploadRejectionCode, extract_within_deadline, no_text_rejection

    raw = await asyncio.to_thread(_read_below, root, file_path)
    content, extracted = await extract_within_deadline(extract_file_content, file_path.name, raw)
    if not has_usable_content(content, extracted):
        rejection = no_text_rejection(extracted)
        if rejection.detail_code == UploadRejectionCode.NO_TEXT_LAYER:
            raise rejection  # not empty: keep what was stored from the version that could be read
        return "", {}
    return await asyncio.to_thread(
        clean_upload_text,
        content,
        extracted,
        lambda text: redact_content(sanitize_document(text, source="watch_folder").sanitized_text),
    )


def watched_document_id(folder_id: str, file_path: Path) -> str:
    """The id a watched file's text is stored under for the first time."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"watch-folder:{folder_id}:{file_path}"))


#: How many collections one page of `list_collections` returns while resolving. The
#: resolver pages to completion rather than trusting one call -- `list_collections`
#: defaults to 100 and a watched folder naming the 101st collection must not be told
#: it does not exist (#17533, and the same shape as #17713).
_COLLECTION_PAGE = 100

#: Safety bounds, not tuning knobs -- deliberately plain constants rather than
#: env-backed, because nothing should want to configure them.
#:
#: The page cap answers a store that never sets `has_more` false. The name cap
#: keeps a refusal readable: the message named EVERY collection, so on a store
#: with hundreds it became unreadable and was truncated by whatever logged it.
_MAX_COLLECTION_PAGES = 100
_NAMES_IN_REFUSAL = 20


def _name_hint(seen: "list[str]") -> str:
    """The collections that DO exist, bounded, with the omission counted.

    A refusal an operator cannot act on is only marginally better than a silent
    drop -- so the names are listed. Saying how many were omitted rather than
    stopping silently keeps the count honest.
    """
    names = sorted({n for n in seen if n})
    if not names:
        return "no collections exist"
    shown = names[:_NAMES_IN_REFUSAL]
    suffix = "" if len(names) == len(shown) else f" (+{len(names) - len(shown)} more)"
    return "collections that exist: " + ", ".join(shown) + suffix


async def resolve_collection_id(name: str) -> Dict[str, Any]:
    """Resolve a collection NAME to the UUID the store is keyed by (#17533).

    Collections are keyed by a UUID minted at creation (`knowledge/collections.py`),
    while `WatchFolderConfig.collection` is user-authored text. Nothing joined the two,
    so a watched folder never reached the collection it named.

    **This refuses; it never creates.** Owner ruling, 2026-09-28: an unknown name is an
    error the operator sees, not a new collection. A typo in a config string would
    otherwise mint a durable collection and ingest into it, with nothing to mark it as
    unintended -- and creating stored data as a side effect of a name lookup is not a
    decision this path gets to make. Create-on-first-use remains available later as a
    deliberate, gated feature.

    Returns a status that separates four outcomes an empty result cannot:

    ``resolved``    exactly one collection carries this name; ``collection_id`` is it
    ``ambiguous``   more than one does, so the config does not say which
    ``not_found``   the listing was read in full and none carries this name
    ``error``       the listing could not be read, or the match carries no id

    ``ambiguous`` follows the same owner ruling as ``not_found`` (2026-09-28: an
    unknown name is an operator-visible error, not a guess). ``create_collection``
    does not enforce name uniqueness, so two collections may share one -- and a
    name matching two is a question this resolver cannot answer. Picking one
    would ingest a watched folder into a collection the operator did not choose,
    reproducibly, with nothing downstream able to tell.

    The ``not_found`` message names the collections that DO exist, bounded and
    with the omission counted, because a refusal an operator cannot act on is
    only marginally better than a silent drop.
    """
    from knowledge import get_knowledge_base

    wanted = (name or "").strip()
    if not wanted:
        return {"status": "error", "message": "watch folder has no collection configured"}

    kb = await get_knowledge_base()
    seen: list[str] = []
    matches: list[str] = []
    offset = 0
    for _page_number in range(_MAX_COLLECTION_PAGES):
        page = await kb.list_collections(limit=_COLLECTION_PAGE, offset=offset)
        if not page.get("success"):
            return {
                "status": "error",
                "message": f"could not list collections: {page.get('message', 'no message')}",
            }
        for collection in page.get("collections") or []:
            found_name = (collection.get("name") or "").strip()
            seen.append(found_name)
            if found_name == wanted:
                # Collected, not returned. `create_collection` does not check name
                # uniqueness, so two collections may carry one name -- and the
                # previous version returned on the FIRST match, which meant it
                # could not detect a duplicate at all. It picked one of two
                # silently, reproducibly, and ingested a watched folder into
                # whichever the sort happened to put first.
                matches.append(collection.get("id") or "")
        if not page.get("has_more"):
            break
        offset += _COLLECTION_PAGE
    else:
        # Reached only if `has_more` never went false. `list_collections` computes
        # it as `offset + limit < total_count`, so against this store the loop
        # terminates -- this is insurance against a store that lies, not a live
        # bug, and it refuses rather than reporting a partial scan as not_found.
        return {
            "status": "error",
            "message": f"collection listing did not terminate after {_MAX_COLLECTION_PAGES} pages",
        }

    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "message": (
                f"{len(matches)} collections are named {wanted!r}; the watch folder does not say which. "
                "Rename them or configure the collection id."
            ),
        }
    if matches:
        if not matches[0]:
            # A resolution with no id is not a resolution: the caller writes it
            # into `metadata["collection"]`, so a None here stores the document
            # with no collection and reports success -- the exact failure this
            # function exists to end, one branch over.
            return {
                "status": "error",
                "message": f"collection {wanted!r} exists but carries no id; cannot route to it",
            }
        return {"status": "resolved", "collection_id": matches[0]}

    return {"status": "not_found", "message": f"no collection is named {wanted!r}; {_name_hint(seen)}"}


async def ingest_watched_file(
    folder_id: str,
    config: "WatchFolderConfig",
    file_path: Path,
    content: str,
    pages: "Dict[str, Any] | None" = None,
) -> Dict[str, Any]:
    """Land one watched file's text in the Knowledge Base, returning its result dict."""
    from knowledge import get_knowledge_base

    # get_knowledge_base is a coroutine function: un-awaited it yields a coroutine
    # whose every attribute access raises AttributeError (#13551).
    resolved = await resolve_collection_id(config.collection)
    if resolved["status"] != "resolved":
        # #17533: refuse rather than store into a collection that does not exist. The
        # result shape matches `add_document`'s so `ingest_stored` reads it correctly --
        # a rejection here must look like a rejection, not like a write that happened.
        return {
            "status": "rejected",
            "message": f"collection routing failed: {resolved['message']}",
            "collection_status": resolved["status"],
        }

    kb = await get_knowledge_base()
    metadata = {**build_watch_metadata(folder_id, config, file_path), **(pages or {})}
    # The store is keyed by id; the name is kept beside it so a human reading a stored
    # document still sees what the folder was configured with (#17533).
    metadata["collection_name"] = metadata["collection"]
    metadata["collection"] = resolved["collection_id"]
    # Named, so a changed file replaces its text and an identical file elsewhere keeps its own (#24057). What was
    # stored before files had names is found by its path and taken over.
    new_id = watched_document_id(folder_id, file_path)
    doc_id = await kb.document_of_watched_file(folder_id, str(file_path), new_id)
    with internal_write_scope():
        return await kb.add_document(content, metadata, doc_id=doc_id)


def ingest_stored(result: Dict[str, Any]) -> bool:
    """Whether a write result means the content is now in the Knowledge Base.

    ``add_document`` reports a rejection in its return value instead of raising, so
    a caller that never reads the result counts attempts rather than ingests.
    """
    return result.get("status") in STORED_STATUSES


#: What :func:`_delete_one` answers for a fact whose row is no longer the one that was judged.
_CHANGED = "changed"


async def _delete_one(kb: Any, fact_id: str, checked: Dict[str, Any]) -> "str | None":
    """Delete one fact if its row is still *checked*: None when gone, ``_CHANGED`` when kept, else the failure.

    ``delete_fact_if_unchanged`` reports failure by ``status="error"`` rather than raising, and a failed
    vector delete keeps the row (#21261) -- so only ``success`` or an already-absent fact
    counts as removed; anything else is logged and returned for the caller to report.
    """
    try:
        result = await kb.delete_fact_if_unchanged(fact_id, checked)
    except Exception as exc:  # noqa: BLE001 - one failure must not strand the rest
        logger.error("watched-file removal: delete_fact raised for %s: %s", fact_id, exc)
        return f"{type(exc).__name__}: {exc}"
    status = (result or {}).get("status")
    message = (result or {}).get("message")
    if status == "success" or message == FACT_NOT_FOUND:
        return None
    if status == _CHANGED:
        return _CHANGED
    logger.error("watched-file removal: delete_fact failed for %s: %s", fact_id, message or status)
    return f"delete_fact returned {status}: {message}"


async def _delete_document(kb: Any, parts: "list[Tuple[str, Dict[str, Any]]]") -> "Tuple[int, int, list[str]]":
    """Delete one document's facts: ``(removed, kept, failures)``.

    A part that changed since it was judged keeps itself and every part not yet deleted.
    """
    removed, failures = 0, []
    for position, (fact_id, checked) in enumerate(parts):
        failure = await _delete_one(kb, fact_id, checked)
        if failure == _CHANGED:
            return removed, len(parts) - position, failures
        if failure is None:
            removed += 1
        else:
            failures.append(f"{fact_id}: {failure}")
    return removed, 0, failures


async def remove_watched_file(folder_id: str, file_path: Path) -> Dict[str, Any]:
    """Remove what the watch folder stored from *file_path* (#17546, #24407).

    All of it, however many chunks, and only it: a document a person has taken over stays.

    The result's ``status``:

    ``removed``     the documents were deleted (``removed`` counts the facts)
    ``partly_removed``  a part changed during the deletes: some of its document is gone, ``kept`` facts stay
    ``not_found``   nothing is stored from this file
    ``kept``        what is stored from it belongs to a person by now
    ``error``       the lookup or a delete failed
    """
    from knowledge import get_knowledge_base

    try:
        kb = await get_knowledge_base()
        documents, kept = await kb.watched_file_facts(folder_id, str(file_path))
    except Exception as exc:  # noqa: BLE001 - reported to the caller, which records it
        logger.error("watched-file removal: lookup failed for %s: %s", file_path.name, exc, exc_info=True)
        return {"status": "error", "message": f"lookup failed: {type(exc).__name__}: {exc}", "removed": 0}

    removed = 0
    failures = []
    partly = False
    for parts in documents:
        gone, stayed, failed = await _delete_document(kb, parts)
        removed, kept, failures = removed + gone, kept + stayed, failures + failed
        partly = partly or bool(gone and stayed)

    if partly:
        logger.warning("%s was removed only in part: %d fact(s) removed, %d kept", file_path.name, removed, kept)
    elif kept:
        logger.info("%d fact(s) stored from %s are a person's or changed, and stay", kept, file_path.name)
    if failures:
        total = sum(len(parts) for parts in documents)
        return {
            "status": "error",
            "message": f"removed {removed} of {total}; failed: {'; '.join(failures)}",
            "removed": removed,
        }
    if partly:
        return {"status": "partly_removed", "removed": removed, "kept": kept}
    if removed:
        return {"status": "removed", "removed": removed}
    return {"status": "kept" if kept else "not_found", "removed": 0}
