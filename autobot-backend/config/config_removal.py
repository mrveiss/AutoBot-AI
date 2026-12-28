# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Removing a key from the stored config is explicit, and never removes a stored credential (#23908, #17038).

What counts as a credential is judged by ``autobot_shared.secret_redaction`` under its ``PRECISE`` policy, narrower
than what a read masks, plus the vocabulary's one-word compounds (``apiKey``). A boolean is never one, and neither
is a URL that carries none.
"""

from collections import Counter
from copy import deepcopy
from typing import Any, Dict, Iterable, Iterator, List, Tuple

from autobot_shared.pass_through import PassThroughError
from autobot_shared.secret_redaction import MatchPolicy, is_credential_entry, redact_nested
from autobot_shared.secret_redaction_vocabulary import FILE_COMPOUND_NOUNS
from config.config_masks import _identity as item_identity
from config.loader import deep_merge

KeyPath = Tuple[str, ...]


class ConfigRemovalRefused(PassThroughError, ValueError):
    """A save refused over what it would remove. The message names keys, never a value."""


def parse_key_paths(dotted: Iterable[str]) -> List[KeyPath]:
    """Each dotted key path as its keys; an empty key is refused."""
    paths = [tuple(path.split(".")) for path in dotted]
    if any("" in path for path in paths):
        raise ConfigRemovalRefused("A key path to remove is dot-separated key names, none of them empty.")
    return paths


def has_path(config: Any, path: KeyPath) -> bool:
    """Whether *config* holds a key at *path*."""
    for key in path:
        if not isinstance(config, dict) or key not in config:
            return False
        config = config[key]
    return True


def drop_config_path(config: Dict[str, Any], path: KeyPath) -> None:
    """Remove the key at *path* from *config* when it is there."""
    node = config
    for key in path[:-1]:
        node = node.get(key) if isinstance(node, dict) else None
    if isinstance(node, dict):
        node.pop(path[-1], None)


def refuse_unknown_paths(stored: Dict[str, Any], paths: Iterable[KeyPath]) -> None:
    """Raise when a path to remove names no stored key: a typing mistake must not look like a removal."""
    unknown = sorted(".".join(path) for path in paths if not has_path(stored, path))
    if unknown:
        named = ", ".join(f"'{path}'" for path in unknown)
        raise ConfigRemovalRefused(f"The config file stores no key at {named}, so nothing was saved.")


def _names_credential(name: str, value: Any) -> bool:
    compound = name.lower().endswith(FILE_COMPOUND_NOUNS)
    return compound or is_credential_entry(name, value, MatchPolicy.PRECISE, exempt_counts=True)


def _is_credential(name: str, value: Any, secret: bool) -> bool:
    """Whether the leaf *value* stored under *name* is a set credential."""
    if value is None or value == "" or isinstance(value, bool):
        return False
    if isinstance(value, str) and "://" in value:  # a URL: only what it carries counts
        return redact_nested(value, MatchPolicy.PRECISE, name=name) != value
    return secret or _names_credential(name, value) or redact_nested(value, MatchPolicy.PRECISE, name=name) != value


def is_secret_setting(path: KeyPath, *values: Any) -> bool:
    """Whether the setting at *path* holds a credential in any of *values*, so none of them may be shown.

    A setting whose key names a credential is one whatever it holds; a URL only when it carries one.
    """
    named = any(_names_credential(key, values[0] if values else None) for key in path)
    for value in values:
        url = isinstance(value, str) and "://" in value
        if (named and not url and not isinstance(value, bool)) or _is_credential(path[-1], value, False):
            return True
    return False


def _item_path(path: KeyPath, item: Any) -> KeyPath:
    """*path* extended by which list item this is, where the item says (``id`` or ``name``)."""
    identity = item_identity(item)
    return path if identity is None else (*path, f"{identity[0]}={identity[1]}")


def _credentials(node: Any, name: str, path: KeyPath, secret: bool) -> Iterator[KeyPath]:
    """The key path of every set credential under *node*; *secret* when a key above already names one."""
    if isinstance(node, dict):
        for key, value in node.items():
            named = secret or _names_credential(str(key), value)
            yield from _credentials(value, str(key), (*path, str(key)), named)
    elif isinstance(node, list):
        for item in node:
            yield from _credentials(item, name, _item_path(path, item), secret)
    elif _is_credential(name, node, secret):
        yield path


def refuse_credential_loss(before: Dict[str, Any], after: Dict[str, Any], section: str = "") -> None:
    """Raise when *after* holds fewer credentials at some key than *before*: removed, emptied or replaced over.

    A credential replaced by another one at the same key is not a removal. A list item is its ``id`` or ``name``.
    """
    lost = Counter(_credentials(before, section, (), False)) - Counter(_credentials(after, section, (), False))
    if lost:
        prefix = (section,) if section else ()
        named = ", ".join(sorted(f"'{'.'.join((*prefix, *path))}'" for path in lost))
        raise ConfigRemovalRefused(
            f"This would remove the stored credential at {named}. A stored credential is only removed after a "
            "person approves it, so nothing was saved."
        )


def _dropped(before: Dict[str, Any], after: Dict[str, Any], path: KeyPath) -> Iterator[KeyPath]:
    """The path of every mapping with keys in *before* that *after* holds as something else."""
    for key, value in before.items():
        if not isinstance(value, dict) or not value or key not in after:
            continue
        here = (*path, str(key))
        if isinstance(after[key], dict):
            yield from _dropped(value, after[key], here)
        else:
            yield here


def refuse_dropped_mappings(before: Dict[str, Any], after: Dict[str, Any], section: str = "") -> None:
    """Raise when *after* puts ``null`` or a single value where *before* holds keys: they would go unasked (#23908).

    A key removed by name is absent from *after*, so it is not refused here.
    """
    prefix = (section,) if section else ()
    dropped = sorted(".".join(path) for path in _dropped(before, after, prefix))
    if dropped:
        named = ", ".join(f"'{path}'" for path in dropped)
        raise ConfigRemovalRefused(
            f"This would drop the settings stored under {named}, so nothing was saved. "
            "Keys are only removed by name, with 'remove' on the backend settings."
        )


def state_after_save(before: Any, submitted: Dict[str, Any], remove: Iterable[KeyPath] = ()) -> Dict[str, Any]:
    """What a merged save of *submitted* leaves of *before*: the revision must not read a left-out key as removed."""
    after = deep_merge(deepcopy(before or {}), submitted)
    for path in remove:
        drop_config_path(after, path)
    return after
