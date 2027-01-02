# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Watchdog event handling for KB watch folders (#17546, #17547).

Split out of ``kb_folder_watcher.py`` when that file crossed the 600-line ceiling
adding delete and move handling. The seam is real rather than arbitrary: everything
here runs on the watchdog Observer thread and decides *whether* an event is worth
dispatching, while the service it hands to owns the event loop and the ingestion.

``WatchFolderConfig`` is imported only for typing -- this module reads attributes off
the config it is given and never constructs one, so importing it at runtime would
make the split a circular import for no benefit.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Dict, List, Tuple

from watchdog.events import FileSystemEvent, FileSystemEventHandler

from autobot_shared.logging_manager import get_logger
from utils.document_extractors import DocumentExtractor
from utils.file_types import TEXT_FILE_EXTENSIONS

if TYPE_CHECKING:
    from services.kb_folder_watcher import KBFolderWatcherService, WatchFolderConfig

logger = get_logger(__name__)

# What the document extractor ingests: its own document formats plus the members
# of the canonical text set it can read (DocumentExtractor.SUPPORTED_FORMATS).
# Spreadsheets/presentations stay out: the watcher's per-folder file_types gate
# has never offered them. NOT file_server's set (a plain-text reader).
_EXTRACTOR_TEXT_SUFFIXES = frozenset(
    suffix for group in ("text", "json", "html") for suffix in DocumentExtractor.SUPPORTED_FORMATS[group]
)
SUPPORTED_EXTENSIONS = frozenset(
    DocumentExtractor.SUPPORTED_FORMATS["pdf"] + DocumentExtractor.SUPPORTED_FORMATS["docx"] + [".markdown"]
) | (TEXT_FILE_EXTENSIONS & _EXTRACTOR_TEXT_SUFFIXES)


def take_quiet(
    pending: Dict[Path, Tuple[str, float]], now: float, window: float
) -> Tuple[List[Tuple[Path, str]], float]:
    """Take out of *pending* the files nothing has happened to for *window* seconds (#24407).

    *pending* holds each file's latest change and when it was seen, so a later event replaces an earlier one and
    starts the wait again: a save by rename, or a file still being written, is read once, as it was left.
    Returns those changes and, when there is none yet, how long until the first file is due.
    """
    due = [(path, change) for path, (change, seen) in pending.items() if now - seen >= window]
    for path, _change in due:
        del pending[path]
    wait = 0.0 if due else min(seen + window - now for _change, seen in pending.values())
    return due, wait


class KBFolderChangeHandler(FileSystemEventHandler):
    """Handles file system events for watched KB folders."""

    def __init__(self, watcher: "KBFolderWatcherService", config: WatchFolderConfig) -> None:
        self.watcher = watcher
        self.config = config

    def on_created(self, event: FileSystemEvent) -> None:
        """Handle file creation events."""
        if event.is_directory:
            return
        self._handle_change(event.src_path, "created")

    def on_modified(self, event: FileSystemEvent) -> None:
        """Handle file modification events."""
        if event.is_directory:
            return
        # #17547: this used to require `event.src_path in self._last_event_time`,
        # described as "files we're tracking". That set is written only by
        # `_handle_change`, which `on_modified` reached only AFTER passing this
        # gate -- so a modification could never add its own file, and `on_created`
        # was the only thing that ever could. A file that predates this process
        # therefore never got an entry and every edit to it was dropped for ever,
        # on this process and on every later one, since each starts with an empty
        # dict. "Files we are tracking" was standing in for "files the KB has
        # ingested", and those sets were never the same.
        #
        # Nothing replaces the gate: the service waits for a file to be quiet
        # (`take_quiet`), which covers the burst it plausibly guarded against.
        self._handle_change(event.src_path, "modified")

    def on_deleted(self, event: FileSystemEvent) -> None:
        """Handle file deletion events (#17546)."""
        if event.is_directory:
            return
        self._handle_change(event.src_path, "deleted")

    def on_moved(self, event: FileSystemEvent) -> None:
        """Handle a rename or move (#17546).

        Watchdog reports one event carrying both paths. It is dispatched as a
        delete of the old path and a create of the new one rather than a single
        "moved": the KB addresses a document by its `file_path` metadata, so a
        rename is exactly those two operations to everything downstream.

        The destination may be outside the watched folder, in which case the
        create half is filtered by `_handle_change`'s extension and file-type
        checks -- the delete still lands, which is the correct outcome.
        """
        if event.is_directory:
            return
        self._handle_change(event.src_path, "deleted")
        dest = getattr(event, "dest_path", None)
        if dest:
            self._handle_change(dest, "created")

    def _loggable(self, path: Path) -> str:
        """The event path relative to the watched root, for the drop logs.

        `path.name` alone cannot tell two files called `notes.txt` in different
        subfolders apart, which is exactly what a reader of a DROPPED line needs
        to know. The absolute path would put the host's filesystem layout into
        the log, which the project forbids, so only the part that varies inside
        the watched folder is kept. A path outside the root (a symlink target,
        say) has no meaningful relative form, so it degrades to the basename
        rather than leaking the root it actually sits under.
        """
        try:
            return str(path.relative_to(self.config.path))
        except ValueError:
            return path.name

    def _handle_change(self, file_path: str, change_type: str) -> None:
        """Hand one file change to the service, which waits for the file to be quiet.

        #17547 AC3: every ``return`` below drops a watch-folder event, and until
        this module logged, all of them were indistinguishable from "watchdog
        delivered no event at all". A user whose file silently fails to ingest had
        nothing to read. Each site now names the folder, the path, the change type
        and the reason, so the causes are told apart in the log rather than
        guessed at.

        Levels follow ``kb_folder_watcher.py``, which this module was split out of:
        a routine, expected drop is ``debug`` (the watcher logs per-file progress at
        ``info`` and only genuine trouble above it), while a hand-off that failed is
        ``warning`` -- #15636 was exactly that failure running silently.
        """
        path = Path(file_path)
        folder_id = self.config.folder_id

        # Check if file extension is supported
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            logger.debug(
                "Watch folder %s: ignoring %s of %s -- extension %r is not one the KB ingests (%s)",
                folder_id,
                change_type,
                self._loggable(path),
                path.suffix.lower(),
                ", ".join(sorted(SUPPORTED_EXTENSIONS)),
            )
            return

        # Check if file type is enabled for this folder
        file_ext = path.suffix.lower().lstrip(".")
        if file_ext not in self.config.file_types:
            logger.debug(
                "Watch folder %s: ignoring %s of %s -- file type %r is not enabled for this folder " "(enabled: %s)",
                folder_id,
                change_type,
                self._loggable(path),
                file_ext,
                ", ".join(sorted(self.config.file_types)) or "none",
            )
            return

        # #15636: this runs on the watchdog Observer thread, which has no running
        # event loop, so ``asyncio.create_task`` raised RuntimeError on every
        # event and nothing was ever queued. Every event is handed over: one dropped
        # here could be the file's last (#24407).
        if self.watcher.dispatch_change(folder_id, path, change_type) is None:
            logger.warning(
                "Watch folder %s: DROPPED %s of %s -- the cross-thread hand-off to the service "
                "loop scheduled nothing, so this change will not be ingested (#15636).",
                folder_id,
                change_type,
                self._loggable(path),
            )
