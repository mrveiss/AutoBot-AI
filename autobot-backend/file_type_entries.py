# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the file type registry holds for one name, and how declarations become entries (#23845).

An entry claims extensions and media types whether it can be read or not. A closed one (broken, not loadable,
declared twice, removed with its plugin) keeps its claims, so its files are refused; it gives a claim up only to
a usable type that declares the same one.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Mapping

from autobot_shared.file_types_contract import FileType, file_type_refusal, is_media_type
from autobot_shared.logging_manager import get_logger
from autobot_shared.plugin_sdk.connection_points import PointDeclaration
from autobot_shared.plugin_sdk.hooks import is_package_running

logger = get_logger(__name__)

Claims = tuple[tuple[str, ...], tuple[str, ...]]


@dataclass(frozen=True)
class FileTypeEntry:
    """What is known about one type name. *refusal* is set when it cannot be used at all."""

    name: str
    extensions: tuple[str, ...]
    media_types: tuple[str, ...]
    file_type: FileType | None
    owner: str | None = None
    refusal: str | None = None

    def reason(self, disabled: frozenset[str]) -> str | None:
        """Why the type cannot be read now, or None."""
        if self.refusal:
            return f"The {self.name} file type is not available: {self.refusal}."
        if self.name in disabled:
            return f"The {self.name} file type is disabled by the administrator."
        if self.owner and not is_package_running(self.owner):
            return f"The plugin that reads {self.name} files is not enabled."
        return None

    def claims(self) -> list[str]:
        return [f"the name {self.name}", *self.extensions, *self.media_types]

    def closed(self, why: str) -> FileTypeEntry:
        return replace(self, file_type=None, owner=None, refusal=why)


def usable_entry(file_type: FileType, owner: str | None = None) -> FileTypeEntry:
    return FileTypeEntry(file_type.name, file_type.extensions, file_type.media_types, file_type, owner=owner)


def _valid_claims(extensions: Any, media_types: Any) -> Claims:
    """What of a possibly broken declaration can be kept as claims."""
    listed = extensions if isinstance(extensions, (tuple, list)) else ()
    media = media_types if isinstance(media_types, (tuple, list)) else ()
    return (
        tuple(e for e in listed if isinstance(e, str) and e.startswith(".")),
        tuple(m for m in media if is_media_type(m)),
    )


def _held_claims(held: list[str]) -> Claims:
    """The extensions and media types of one ``holds`` value."""
    return _valid_claims(held, held)


def declared_entries(declaration: PointDeclaration, value: Any) -> list[FileTypeEntry]:
    """One entry per type the declaration holds; a broken one does not take the others down."""
    held = {name: _held_claims(claims) for name, claims in declaration.holds.items()}
    if declaration.why:
        return [FileTypeEntry(name, *claims, None, refusal=declaration.why) for name, claims in held.items()]
    entries = []
    for item in value if isinstance(value, tuple) else ():
        name = getattr(item, "name", None)
        if not isinstance(name, str) or name not in held:
            logger.error("File type %r of %s is not in its holds; ignored", name, declaration.package)
            continue
        extensions, media = held.pop(name)
        why = file_type_refusal(item)
        if why is None and sorted(item.extensions) != sorted(extensions):
            why = "has other extensions than its plugin.json says"
        if why:
            own = _valid_claims(getattr(item, "extensions", ()), getattr(item, "media_types", ()))
            claims = (tuple(dict.fromkeys(extensions + own[0])), tuple(dict.fromkeys(media + own[1])))
            why = f"its declaration in {declaration.package} {why}"
            entries.append(FileTypeEntry(name, *claims, None, refusal=why))
        else:
            entries.append(usable_entry(item))
    missing = f"its package {declaration.package} declares it and does not provide it"
    return entries + [FileTypeEntry(name, *claims, None, refusal=missing) for name, claims in held.items()]


def with_known_claims(entries: list[FileTypeEntry], known: Mapping[str, Claims]) -> list[FileTypeEntry]:
    """Closed entries claim all the base ever knew of them, and a known name nothing declares is added closed."""
    completed = []
    for entry in entries:
        if entry.refusal and entry.name in known:
            extensions, media = known[entry.name]
            entry = replace(
                entry,
                extensions=tuple(dict.fromkeys(entry.extensions + extensions)),
                media_types=tuple(dict.fromkeys(entry.media_types + media)),
            )
        completed.append(entry)
    present = {entry.name for entry in entries}
    why = "no installed package provides it"
    return completed + [
        FileTypeEntry(name, *claims, None, refusal=why) for name, claims in known.items() if name not in present
    ]


def settle_entries(entries: list[FileTypeEntry]) -> list[FileTypeEntry]:
    """Usable entries first. Two of them claiming one thing close both; a closed one yields to a usable one."""
    taken = Counter(claim for entry in entries if not entry.refusal for claim in set(entry.claims()))
    usable, closed = [], []
    for entry in entries:
        twice = None if entry.refusal else next((c for c in entry.claims() if taken[c] > 1), None)
        if entry.refusal:
            closed.append(entry)
        elif twice:
            closed.append(entry.closed(f"two packages declare {twice}"))
        else:
            usable.append(entry)
    held = {claim for entry in usable for claim in entry.claims()}
    kept = []
    for entry in closed:
        extensions = tuple(e for e in entry.extensions if e not in held)
        media = tuple(m for m in entry.media_types if m not in held)
        if extensions or media or f"the name {entry.name}" not in held:
            kept.append(replace(entry, extensions=extensions, media_types=media))
    return usable + kept
