# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one place that knows each file type (#23845).

Upload, the connectors, folder watching and extraction ask here. A type gets in by one of two ways: a package
inside the backend declares it in its ``plugin.json`` (read in every process), or a plugin calls
:meth:`FileTypeRegistry.register` from ``initialize()`` (only in the process that runs the plugin manager).

A type that is disabled, broken or claimed twice stays known and is refused with the reason, so its files are
never read as something else.
"""

from __future__ import annotations

import threading
from typing import Mapping

from autobot_shared.file_types_contract import TEXT_CATEGORIES, FileType, file_type_refusal
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_attribution import current_plugin, record_reversal, require_capability
from autobot_shared.plugin_sdk.connection_points import ConnectionPoints
from autobot_shared.plugin_sdk.hooks import refresh_plugin_activity
from autobot_shared.plugin_sdk.point_catalog import KNOWLEDGE_FILE_TYPE
from autobot_shared.ssot_config import config
from file_type_claims import KNOWN_FILE_TYPES
from file_type_entries import (
    Claims,
    FileTypeEntry,
    declared_entries,
    settle_entries,
    usable_entry,
    with_known_claims,
)
from module_connections import connections

logger = get_logger(__name__)

_PLUGIN_ONLY_IN_API = "Types added by a plugin are read only by the API server."


class FileTypeUnavailable(ValueError):
    """No reader may be used for this file; the message says why and is safe to show."""


def disabled_names() -> frozenset[str]:
    """The type names the administrator turned off."""
    raw = config.misc.disabled_file_types
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


class FileTypeRegistry:
    """File types by name, extension and media type.

    The rule every reading path relies on: a type that was ever claimed is read by its reader or refused with a
    reason. :meth:`unavailable_reason` is the question to ask before reading a file any other way.
    """

    def __init__(self, packages: ConnectionPoints, known: Mapping[str, Claims] = KNOWN_FILE_TYPES) -> None:
        self._packages = packages
        self._known = dict(known)
        self._entries: list[FileTypeEntry] | None = None
        self._lock = threading.RLock()

    async def refresh(self) -> None:
        """Take in plugins enabled or disabled by another worker, before answering for a file."""
        await refresh_plugin_activity()

    def _load(self) -> list[FileTypeEntry]:
        with self._lock:
            if self._entries is None:
                declared = self._packages.declarations(KNOWLEDGE_FILE_TYPE)
                entries = [entry for pair in declared for entry in declared_entries(*pair)]
                self._entries = settle_entries(with_known_claims(entries, self._known))
                for entry in self._entries:
                    if entry.refusal:
                        logger.error("File type %s stays closed: %s", entry.name, entry.refusal)
            return self._entries

    def register(self, file_type: FileType) -> None:
        """Add a type from code; ``ValueError`` when it is unusable or a usable type already claims it."""
        why = file_type_refusal(file_type)
        if why:
            raise ValueError(f"File type refused: it {why}")
        require_capability("kb:write", f"register the file type {file_type.name}")
        owner = current_plugin()
        entry = usable_entry(file_type, owner=owner)
        with self._lock:
            held = {claim for existing in self._load() if not existing.refusal for claim in existing.claims()}
            twice = next((claim for claim in entry.claims() if claim in held), None)
            if twice:
                raise ValueError(f"File type {file_type.name} refused: {twice} is already declared")
            self._entries = settle_entries([*self._load(), entry])
        if owner:
            record_reversal(owner, self._remove_owner)

    def _remove_owner(self, owner: str) -> None:
        """An unloaded plugin's types stay claimed and are refused."""
        gone = "the plugin that added it was removed"
        with self._lock:
            self._entries = settle_entries([e.closed(gone) if e.owner == owner else e for e in self._load()])

    def claimed(self, extension: str) -> FileTypeEntry | None:
        """The type that claims *extension*, usable or not."""
        extension = extension.lower()
        return next((entry for entry in self._load() if extension in entry.extensions), None)

    def claim_for(self, extension: str = "", media_type: str = "") -> FileTypeEntry | None:
        """The type a file's extension names, else the one its media type names."""
        entry = self.claimed(extension) if extension else None
        wanted = (media_type or "").split(";")[0].strip().lower()
        return entry or next((e for e in self._load() if wanted in e.media_types), None)

    def unavailable_reason(self, extension: str = "", media_type: str = "") -> str | None:
        """Why a file of this extension or media type may not be read, or None.

        None also when nothing claims it: the caller then does what it does with any other file.
        """
        entry = self.claim_for(extension, media_type)
        return entry.reason(disabled_names()) if entry else None

    def _usable(self, entry: FileTypeEntry | None, what: str) -> FileType:
        if entry is None:
            raise FileTypeUnavailable(f"No file type reader for {what} in this process. {_PLUGIN_ONLY_IN_API}")
        reason = entry.reason(disabled_names())
        if reason or entry.file_type is None:
            raise FileTypeUnavailable(reason)
        return entry.file_type

    def require(self, extension: str) -> FileType:
        """The type that reads *extension*; raises ``FileTypeUnavailable``."""
        return self._usable(self.claimed(extension), f"'{extension.lower()}'")

    def require_named(self, name: str) -> FileType:
        """The type called *name*; raises ``FileTypeUnavailable``."""
        entry = next((entry for entry in self._load() if entry.name == name), None)
        return self._usable(entry, f"the type '{name}'")

    def for_content(self, detected: str, extension: str, media_type: str) -> FileType:
        """The reader for bytes that sniffed as *detected*; ``"text"`` means they did not say.

        Content outranks the name. Unnamed, unclaimed content is read by the ``text`` type, which is then
        refused like any other when it is not available.
        """
        if detected != "text":
            return self.require_named(detected)
        entry = self.claim_for(extension, media_type)
        return self._usable(entry, "these bytes") if entry else self.require_named("text")

    def _usable_entry_for(self, extension: str) -> FileTypeEntry | None:
        entry = self.claimed(extension)
        return entry if entry and entry.file_type and not entry.reason(disabled_names()) else None

    def added_type(self, extension: str) -> FileType | None:
        """The usable type for *extension* that is not one of the base's own, or None."""
        entry = self._usable_entry_for(extension)
        return entry.file_type if entry and entry.name not in self._known else None

    def document_type(self, extension: str) -> FileType | None:
        """The usable type for *extension* whose bytes are not text, or None."""
        entry = self._usable_entry_for(extension)
        return entry.file_type if entry and entry.file_type.category not in TEXT_CATEGORIES else None

    def types(self) -> list[FileType]:
        """The types that can be read now."""
        disabled = disabled_names()
        return [e.file_type for e in self._load() if e.file_type and not e.reason(disabled)]

    def upload_extensions(self) -> frozenset[str]:
        """What a user may upload now."""
        return frozenset(extension for file_type in self.types() for extension in file_type.upload_extensions)

    def document_media_types(self) -> dict[str, str]:
        """``{extension: media type}`` of every claimed type the base does not decode itself, usable or not."""
        return {
            extension: (entry.media_types[0] if entry.media_types else "")
            for entry in self._load()
            if not (entry.file_type and entry.file_type.category in TEXT_CATEGORIES)
            for extension in entry.extensions
        }

    def media_type_of(self, extension: str) -> str | None:
        """The type's media type, when *extension* is the type's first one; None for any other."""
        entry = self.claimed(extension)
        if entry and entry.media_types and entry.extensions[0] == extension.lower():
            return entry.media_types[0]
        return None

    def blocks_text_read(self, extension: str) -> bool:
        """Whether a plain-text reader has to leave this file alone."""
        entry = self.claimed(extension)
        if entry is None:
            return False
        if entry.file_type is None or entry.reason(disabled_names()):
            return True
        return entry.file_type.category not in TEXT_CATEGORIES

    def refusals(self) -> dict[str, str]:
        """``{what: why}`` for every broken type and every disabled name that is no type."""
        entries = self._load()
        refused = {entry.name: entry.refusal for entry in entries if entry.refusal}
        for name in sorted(disabled_names() - {entry.name for entry in entries}):
            refused[name] = "AUTOBOT_DISABLED_FILE_TYPES names it, and it is no file type"
        return refused

    def report_configuration(self) -> None:
        """Log, at startup, what the settings and packages ask for and cannot have."""
        for name, why in self.refusals().items():
            logger.error("File type %s: %s", name, why)


file_types = FileTypeRegistry(connections)
