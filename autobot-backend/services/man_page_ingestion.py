# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one man-page ingestion path (#22272).

Man pages used to reach the knowledge base through four writers that disagreed on
metadata and on which host a fact belongs to. This is the canonical one: every fact it
writes carries the host that owns the page (``utils.system_context.get_machine_id``) and a
``unique_key`` from ``generate_unique_key``, so the same command on two hosts is two facts
and a re-run on one host overwrites its own. It also records the self-model ``command`` entity the fact
describes (``services/man_page_self_model.py``), so the model's view of that command on that host (absent,
stale) can mark the fact stale (#22299).

Callers: ``index_all_man_pages()`` below (the CLI script and the Celery refresh), and the
``/populate_man_pages`` (curated list), ``/scan_man_pages`` (:func:`get_all_available_commands`) and
``/scan_man_pages_changes`` (:func:`changed_commands`) endpoints.
"""

import asyncio
import os
from functools import partial
from itertools import zip_longest
from typing import Callable, NamedTuple, Optional, Tuple

from autobot_shared.content_digest import content_digest
from autobot_shared.logging_manager import get_logger
from autobot_shared.subprocess_reap import kill_and_reap
from knowledge.document_ingest import chunk_fact_id, chunk_texts, chunks_held
from knowledge.ingest_sanitize import sanitize_fact_content
from knowledge.ingestion_visibility import INGESTED_DOCUMENT_VISIBILITY
from knowledge.judged_write import JudgedFact, only_as_judged, read_judged, serve_stored_row
from services.man_page_self_model import MAN_PAGE_TYPE, host_node_id, link_fields
from utils.system_context import generate_unique_key, get_compatible_os_list, get_system_context

logger = get_logger(__name__)

#: Commands indexed per progress report; man page extraction is subprocess-bound, not memory-bound.
MAN_PAGE_BATCH_SIZE = 50

#: Sections a full index takes by default: user commands, config files, admin commands.
INDEXED_SECTIONS = ("1", "5", "8")
_SECTION_NAMES = {"1": "User Commands", "5": "Configuration Files", "8": "System Administration"}

#: Seconds each ``man`` subprocess may run: the full listing, one description, one page.
MAN_LIST_TIMEOUT_SECONDS = 30
MAN_DESCRIPTION_TIMEOUT_SECONDS = 5
MAN_CONTENT_TIMEOUT_SECONDS = 10

#: Seconds ``man -w`` may run to resolve which section a bare command name belongs to.
MAN_RESOLVE_TIMEOUT_SECONDS = 5

#: ``man``'s exit status when there is no such page (man-db); any other non-zero status is a failed call.
MAN_NOT_FOUND_EXIT = 16

#: Fact metadata: the digest of the text ingestion last wrote, and whether that write is still unfinished.
TEXT_DIGEST = "man_page_text_digest"
TEXT_PENDING = "man_page_text_pending"


async def _communicate(process, timeout: float) -> Tuple[bytes, bytes]:
    """``process.communicate()`` bounded by ``timeout``; the child is killed and reaped on every abnormal exit.

    A timeout and an external cancellation both leave the child running otherwise (a child blocked
    on a full stdout pipe never exits). The exception is re-raised after the cleanup.
    """
    try:
        return await asyncio.wait_for(process.communicate(), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await kill_and_reap(process, bounded=True)
        raise


class BatchOutcome(NamedTuple):
    """What one batch did: pages stored, and pages whose storage failed (not the same as no manual)."""

    indexed: int = 0
    storage_failed: int = 0


def key_section(section: str) -> str:
    """The section a page is keyed and recorded under: its digit (``3pm`` -> ``3``, ``1ssl`` -> ``1``), else itself.

    It is the man directory the page lives in, which is what the facts already stored are keyed by (#22272).
    """
    return section[0] if section[:1].isdigit() else section


def _section_of_path(path: str) -> Optional[str]:
    """The section of a man page's path (``.../man8/x.8.gz`` gives ``"8"``), or None."""
    directory = os.path.basename(os.path.dirname(path))
    return directory[3:] or None if directory.startswith("man") else None


async def resolve_man_section(command: str) -> Optional[str]:
    """The section ``man`` resolves ``command`` to (``man -w`` path ``.../man8/x.8.gz`` gives ``"8"``), or None."""
    process = await asyncio.create_subprocess_exec(
        "man",
        "-w",
        "--",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, _ = await _communicate(process, MAN_RESOLVE_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return None
    if process.returncode != 0:
        return None
    return _section_of_path(stdout.decode().strip().split("\n")[0])


def changed_commands(scan_result: dict) -> list:
    """``(command, section)`` for every added or updated page of a ``scan_for_changes`` result.

    The section is the changed file's own; None (``man`` resolves it) only for a change that names no file.
    """
    changes = scan_result.get("changes", {})
    entries = [*changes.get("added", []), *changes.get("updated", [])]
    return [(e["command"], _section_of_path(e.get("file_path") or "")) for e in entries if e.get("command")]


def held_changes(scan_result: dict, held: list) -> list:
    """The added and updated entries of *scan_result* whose ``(command, section)`` is in *held* (#24106)."""
    changes = scan_result.get("changes", {})
    entries = [*changes.get("added", []), *changes.get("updated", [])]
    kept = set(held)
    return [e for e in entries if (e.get("command"), _section_of_path(e.get("file_path") or "")) in kept]


async def get_all_available_commands(sections=INDEXED_SECTIONS):
    """Every ``(command, section)`` with a man page on this system; ``sections=None`` means all sections."""
    logger.info("Scanning for all available commands with man pages...")

    try:
        # Use man -k . to list ALL man pages (Issue #479: Use async subprocess)
        process = await asyncio.create_subprocess_exec(
            "man",
            "-k",
            ".",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout, stderr = await _communicate(process, MAN_LIST_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.error("Timeout listing man pages")
            return []

        if process.returncode != 0:
            logger.error("Failed to list man pages")
            return []

        # Use decoded stdout
        output_text = stdout.decode()
        result_stdout = output_text

        commands = []
        for line in result_stdout.split("\n"):
            if not line.strip():
                continue

            # Parse format: command (section) - description
            parts = line.split("(")
            if len(parts) < 2:
                continue

            command_name = parts[0].strip()
            section_part = parts[1].split(")")[0]

            if sections is None or section_part in sections:
                commands.append((command_name, section_part))

        # Remove duplicates
        commands = list(set(commands))
        logger.info("Found %s commands to index", len(commands))

        return commands

    except Exception as e:
        logger.error("Error scanning commands: %s", e)
        return []


async def _get_man_page_description(command: str) -> str:
    """
    Get command description from man -k.

    Helper for index_command_batch (#825).

    Args:
        command: Command name

    Returns:
        Description string or empty string
    """
    desc_process = await asyncio.create_subprocess_exec(
        "man",
        "-k",
        "--",
        f"^{command}$",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        desc_stdout, _ = await _communicate(desc_process, MAN_DESCRIPTION_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return ""

    if desc_process.returncode == 0:
        for line in desc_stdout.decode().split("\n"):
            if command in line and "-" in line:
                return line.split("-", 1)[1].strip()

    return ""


def build_man_page_metadata(
    command: str, section: str, system_ctx: dict, unique_key: str, node_id: str | None = None
) -> dict:
    """
    Build metadata dict for man page fact.

    Helper for index_command_batch (#825).

    Args:
        command: Command name
        section: Man section
        system_ctx: System context dict
        unique_key: Unique key for deduplication
        node_id: The SLM node id of the host (links the fact to its self-model ``command`` entity); None when unmanaged

    Returns:
        Metadata dictionary
    """
    return {**_man_page_base_fields(command, section, system_ctx, unique_key), **link_fields(node_id, command)}


def _man_page_base_fields(command: str, section: str, system_ctx: dict, unique_key: str) -> dict:
    """The per-host man page metadata fields, without the self-model link."""
    return {
        "type": MAN_PAGE_TYPE,
        "command": command,
        "section": section,
        "title": f"man {command}({section})",
        "machine_id": system_ctx["machine_id"],
        "machine_ip": system_ctx["machine_ip"],
        "os_name": system_ctx["os_name"],
        "os_version": system_ctx["os_version"],
        "os_type": system_ctx["os_type"],
        "architecture": system_ctx["architecture"],
        "kernel_version": system_ctx["kernel_version"],
        "applies_to_machines": [system_ctx["machine_id"]],
        "applies_to_os": get_compatible_os_list(system_ctx["os_name"]),
        "unique_key": unique_key,
        # The category + machine_id pair is what marks a per-host man page an ingested document (#16693).
        "category": "system/manpages",
        "source": "comprehensive_man_pages",
        "visibility": INGESTED_DOCUMENT_VISIBILITY,
    }


async def _get_man_content(command: str, section: str) -> Optional[str]:
    """
    Get man page content for a command.

    Helper for index_command_batch (#825).

    Args:
        command: Command name
        section: Man section

    Returns:
        Man page content string, empty string when ``man`` has none, None when the call failed or timed out
    """
    env = os.environ.copy()
    env["MANWIDTH"] = "80"

    process = await asyncio.create_subprocess_exec(
        "man",
        "--",
        section,
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )

    try:
        stdout, stderr = await _communicate(process, MAN_CONTENT_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        return None

    if process.returncode != 0:
        return "" if process.returncode == MAN_NOT_FOUND_EXIT else None

    return stdout.decode().strip()


def _format_man_content(command: str, section: str, description: str, man_content: str, system_ctx: dict) -> str:
    """
    Format man page content with system context.

    Helper for index_command_batch (#825).

    Args:
        command: Command name
        section: Man section
        description: Command description
        man_content: Raw man page content
        system_ctx: System context dict

    Returns:
        Formatted content string
    """
    section_name = _SECTION_NAMES.get(key_section(section), "Other")

    return f"""# {command}({section}) - {description}

**Machine:** {system_ctx['machine_id']} ({system_ctx['machine_ip']})
**OS:** {system_ctx['os_name']} {system_ctx['os_version']} ({system_ctx['os_type']})
**Architecture:** {system_ctx['architecture']}
**Section:** {section} ({section_name})

{man_content[:5000]}

---
*Full manual: `man {section} {command}`*
"""


async def store_page_text(kb, content: str, metadata: dict) -> Optional[bool]:
    """Make the knowledge base hold this text of a page (#24106).

    A known ``unique_key`` is answered ``duplicate`` whatever the text says, so a changed page updates its fact,
    unless a person edited it. None: no text written (already held, or the edit is kept); True: stored or
    updated; False: failed, or its vectors are not written. Such a page is offered again.
    """
    text = sanitize_fact_content(content, dict(metadata))[0]
    marks = {TEXT_DIGEST: content_digest(text), TEXT_PENDING: True}
    result = await kb.store_fact(content=content, metadata={**metadata, **marks}) or {}
    if result.get("status") != "duplicate":
        return await _finish_text(kb, result, result.get("fact_id", ""), text)
    fact = await read_judged(kb, result.get("fact_id", ""))
    if fact is None:
        return False
    return await _refresh_page_fact(kb, fact, content, text)


def may_replace_page_text(fact: JudgedFact, text: Optional[str]) -> bool:
    """The one rule for a held man-page fact (#24106): writing *text* over it loses no person's edit.

    True when it already says *text*, or says what ingestion last wrote. A fact stored before the digest may also
    take a new text when no update ever stamped it (an edit does; so do some automatic writers, and those facts
    are kept). A *text* of None drops the fact, which that last case never allows. Metadata that cannot be read
    allows nothing.
    """
    held = fact.metadata
    if held is None:
        return False
    if fact.content == text or held.get(TEXT_DIGEST) == content_digest(fact.content):
        return True
    return text is not None and TEXT_DIGEST not in held and "updated_at" not in held


def _log_kept(fact_id: str) -> None:
    logger.info("Man page fact %s keeps its text: edited since ingestion, or no record of what was", fact_id)


async def _refresh_page_fact(kb, fact: JudgedFact, content: str, text: str) -> Optional[bool]:
    """Bring a held page fact up to *text* (*content* sanitized); a text ingestion did not write is kept."""
    held = fact.metadata or {}
    if not may_replace_page_text(fact, text):
        _log_kept(fact.fact_id)
        return None
    if fact.content != text or held.get(TEXT_PENDING):
        return await _write_page_text(kb, fact, content, text)
    if held.get(TEXT_DIGEST) == content_digest(text):
        return None
    # A fact stored before the digest, with this very text.
    return None if await _record_text(kb, fact.fact_id, text) else False


async def _write_page_text(kb, fact: JudgedFact, content: str, text: str) -> bool:
    """Write the text, marked as pending, over nothing but the fact that was judged; else the page is offered again."""
    marks = {TEXT_DIGEST: content_digest(text), TEXT_PENDING: True}
    with only_as_judged({fact.fact_id: fact.row}):
        updated = await kb.update_fact(fact.fact_id, content=content, metadata=marks, touch=False)
    return await _finish_text(kb, updated, fact.fact_id, text)


async def _finish_text(kb, written: dict, fact_id: str, text: str) -> bool:
    """Clear the pending mark of a text that was *written* with its vectors; without them it stays (#24106)."""
    if written.get("status") != "success" or written.get("search_stale"):
        return False
    return await _record_text(kb, fact_id, text)


async def _record_text(kb, fact_id: str, text: str, pending: bool = False) -> bool:
    """Record *text* as what ingestion wrote, and whether its vectors are still *pending*.

    Only while the fact says it, before and after: a write that came in between has the last word and is served.
    """
    marks = {TEXT_DIGEST: content_digest(text), TEXT_PENDING: pending}
    fact, marked = await read_judged(kb, fact_id), {}
    if fact is not None and fact.content == text and fact.metadata is not None:
        with only_as_judged({fact_id: fact.row}):
            marked = await kb.update_fact(fact_id, metadata=marks, touch=False)
        fact = await read_judged(kb, fact_id)
    if fact is not None and fact.content != text:
        await serve_stored_row(kb, fact_id)
        return False
    return marked.get("status") == "success"


async def store_page_document(kb, content: str, metadata: dict, doc_id: str) -> dict:
    """``add_document`` of a scanned page under the same rule: a document a person edited is kept (#24106).

    ``status`` ``kept``: nothing was written.
    """
    chunks = chunk_texts(content)
    texts = [sanitize_fact_content(chunk, dict(metadata))[0] for chunk in chunks]
    ids = [chunk_fact_id(doc_id, index) for index in range(max(len(texts), await chunks_held(kb, doc_id)))]
    before = {fact_id: await read_judged(kb, fact_id) for fact_id in ids}
    for fact_id, text in zip_longest(ids, texts):
        fact = before[fact_id]
        if fact is not None and not may_replace_page_text(fact, text):
            _log_kept(fact_id)
            return {"status": "kept", "fact_id": fact_id}
    with only_as_judged({fact_id: held and held.row for fact_id, held in before.items()}):
        result = await kb.add_document(content=content, metadata={**metadata, TEXT_PENDING: True}, doc_id=doc_id)
    unfound = bool(result.get("search_stale"))
    finished = [
        await _finish_chunk(kb, before[fact_id], fact_id, chunk, text, unfound)
        for fact_id, chunk, text in zip(ids, chunks, texts)
    ]
    if unfound or not all(finished):
        return {"status": "error", "message": "The page or its vectors are not stored completely"}
    return result


async def _finish_chunk(kb, before: Optional[JudgedFact], fact_id: str, chunk: str, text: str, unfound: bool) -> bool:
    """:func:`_finish_text` for one chunk of a document; one that ``add_document`` did not get to is left alone."""
    now = await read_judged(kb, fact_id)
    if now is None or (now.content != text and before is not None and now.row == before.row):
        return True  # the document's own status says that it is not complete
    held = now.metadata or {}
    if now.content == text and held.get(TEXT_PENDING) and before is not None and before.content == text:
        return await _write_page_text(kb, now, chunk, text)  # an earlier run did not get to its vectors
    if held.get(TEXT_DIGEST) == content_digest(text) and not held.get(TEXT_PENDING):
        return True
    return await _record_text(kb, fact_id, text, pending=unfound)


async def _store_page(
    kb_v2,
    command: str,
    section: str,
    system_ctx: dict,
    node_id: Optional[str] = None,
    on_held: Optional[Callable[[], None]] = None,
) -> Optional[bool]:
    """Store one page. None: nothing to write (no manual, or this text is held); True: stored; False: failed.

    ``on_held`` is called when the knowledge base has this text of the page afterwards.
    """
    man_content = await _get_man_content(command, section)
    if not man_content:
        if on_held and man_content is not None:  # a failed call (None) is tried again
            logger.info("No manual text for %s(%s): seen, offered again only when it changes", command, section)
            on_held()
        return None
    description = await _get_man_page_description(command)
    content = _format_man_content(command, section, description, man_content, system_ctx)
    keyed = key_section(section)
    unique_key = generate_unique_key(system_ctx["machine_id"], system_ctx["os_name"], command, keyed)
    metadata = build_man_page_metadata(command, keyed, system_ctx, unique_key, node_id)
    try:
        stored = await store_page_text(kb_v2, content, metadata)
    except Exception as e:
        logger.warning("Storage failed for %s(%s): %s", command, section, e)
        return False
    if on_held and stored is not False:
        on_held()
    return stored


async def index_command_batch(kb_v2, commands_batch, system_ctx=None, on_held=None) -> BatchOutcome:
    """Index a batch of ``(command, section)`` pairs with OS/machine context.

    A ``None`` section means "whichever section ``man`` resolves for the command"; the resolved
    section is what the fact's key, ``section`` and ``title`` record. ``on_held`` is given each pair, as passed in,
    whose page the knowledge base has afterwards.
    """
    indexed = storage_failed = 0
    if system_ctx is None:
        system_ctx = get_system_context()
    node_id = await host_node_id(system_ctx["machine_ip"])  # one lookup per batch; None leaves the facts unlinked

    for command, section in commands_batch:
        try:
            resolved = section or await resolve_man_section(command)
            note = partial(on_held, (command, section)) if on_held else None
            stored = await _store_page(kb_v2, command, resolved, system_ctx, node_id, note) if resolved else None
        except Exception as e:
            logger.warning("Error indexing %s: %s", command, e)
            continue
        if stored is None:
            continue
        indexed += stored
        storage_failed += not stored

    return BatchOutcome(indexed, storage_failed)


async def index_commands_in_batches(kb_v2, all_commands, system_ctx: dict, on_held=None) -> BatchOutcome:
    """
    Index commands in batches and return how many pages were stored and how many failed to store.

    Raises ``ManPageIndexingError`` when pages had a manual but storage rejected every one of them,
    so a dead knowledge base is a failed run, not a successful run of zero. Partial storage failure
    keeps the successful writes and their count and is logged.

    Args:
        kb_v2: KnowledgeBase instance
        all_commands: List of (command, section-or-None) tuples
        system_ctx: System context dict
        on_held: Called with each pair whose page the knowledge base has afterwards
    """
    batch_size = MAN_PAGE_BATCH_SIZE
    total_indexed = total_failed = 0

    for i in range(0, len(all_commands), batch_size):
        batch = all_commands[i : i + batch_size]
        outcome = await index_command_batch(kb_v2, batch, system_ctx, on_held)
        total_indexed += outcome.indexed
        total_failed += outcome.storage_failed

        progress = min(i + batch_size, len(all_commands))
        logger.info("Progress: %s/%s (%s indexed)", progress, len(all_commands), total_indexed)

    if total_failed:
        logger.warning("Man page storage failed for %d pages (%d stored)", total_failed, total_indexed)
        if not total_indexed:
            raise ManPageIndexingError(f"Knowledge base rejected all {total_failed} man pages")
    return BatchOutcome(total_indexed, total_failed)


class ManPageIndexingError(RuntimeError):
    """The full man-page index could not run: no usable knowledge base, or nothing to index."""


async def _ready_knowledge_base():
    """The initialised knowledge base, or ``ManPageIndexingError``."""
    from knowledge_factory import get_knowledge_base_async  # noqa: PLC0415

    kb = await get_knowledge_base_async()
    if kb is None:
        raise ManPageIndexingError("Knowledge base unavailable: initialization failed or retry cooldown active")
    if not kb.initialized:
        raise ManPageIndexingError("Knowledge Base V2 initialization failed")
    return kb


def _log_system_context(system_ctx: dict) -> None:
    """Log the host the pages are indexed for."""
    logger.info("Machine: %s (%s)", system_ctx["machine_id"], system_ctx["machine_ip"])
    logger.info("OS: %s %s (%s)", system_ctx["os_name"], system_ctx["os_version"], system_ctx["architecture"])
    logger.info("Compatible with: %s", ", ".join(get_compatible_os_list(system_ctx["os_name"])))


async def index_all_man_pages() -> dict:
    """Index every available man page into the knowledge base and return the counts (#22272).

    The one entry for the CLI script and the Celery refresh: callers use this return value,
    never the output of a subprocess. Keys: ``commands_scanned``, ``commands_indexed``,
    ``storage_failed``, ``total_facts``, ``total_vectors``.
    """
    kb = await _ready_knowledge_base()
    try:
        commands = await get_all_available_commands()
        if not commands:
            raise ManPageIndexingError("No commands found")
        system_ctx = get_system_context()
        _log_system_context(system_ctx)
        outcome = await index_commands_in_batches(kb, commands, system_ctx)
        stats = await kb.get_stats()
        return {
            "commands_scanned": len(commands),
            "commands_indexed": outcome.indexed,
            "storage_failed": outcome.storage_failed,
            "total_facts": stats.get("total_facts", 0),
            "total_vectors": stats.get("total_vectors", 0),
        }
    finally:
        # Facts stored before a failure still count; this process's loop would cancel a waiting recompute (#19726).
        await kb._get_keyword_searcher().flush_refresh()
