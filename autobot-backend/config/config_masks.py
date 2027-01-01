# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a client was shown masked never replaces the value behind the mask (#18207, #23716)."""

from collections import Counter
from typing import Any, Dict, Tuple
from urllib.parse import quote

from autobot_shared.pass_through import PassThroughError
from autobot_shared.secret_redaction import LEGACY_PLACEHOLDERS, REDACTED_PLACEHOLDER, redact_nested

_PLACEHOLDERS = frozenset({REDACTED_PLACEHOLDER}) | LEGACY_PLACEHOLDERS
#: The mask as it can sit inside a string: as it is, or percent-encoded in a URL query.
_MARKS = (*_PLACEHOLDERS, quote(REDACTED_PLACEHOLDER, safe=""))
_ABSENT = object()
#: What says which list item is which. A list position does not: removing or reordering moves it (#23716).
_IDENTITY_KEYS = ("id", "name")
#: Where a list item's hidden value is sent. Another one means another item, or a value sent somewhere new (#23716).
_DESTINATION_KEYS = ("url", "base_url", "endpoint", "host", "port")


class MaskedValueError(PassThroughError, ValueError):
    """A save refused because a value still holds a redaction mask. The message names the key, never the value."""

    def __init__(self, path: Tuple[str, ...]) -> None:
        super().__init__(
            f"'{'.'.join(path)}' still holds the mask it was shown with, so nothing was saved. "
            "Enter the whole value, leave it as it was shown, or reload the page."
        )


def is_placeholder(value: Any) -> bool:
    return isinstance(value, str) and value in _PLACEHOLDERS


def _echoes_live_read(value: Any, live_value: Any, name: str) -> bool:
    """True when ``value`` is exactly what a GET showed for ``live_value`` (scrubbed, not a real edit) (#18207)."""
    return isinstance(value, str) and live_value is not _ABSENT and value == redact_nested(live_value, name=name)


def _identity(item: Any) -> Any:
    """``(key, value)`` naming a dict item, or None when it has neither an ``id`` nor a ``name``."""
    if not isinstance(item, dict):
        return None
    return next(((k, item[k]) for k in _IDENTITY_KEYS if isinstance(item.get(k), (str, int)) and item[k] != ""), None)


def _holds_mask(value: Any) -> bool:
    """True when a string anywhere in *value* holds a mask."""
    if isinstance(value, (dict, list)):
        return any(_holds_mask(inner) for inner in (value.values() if isinstance(value, dict) else value))
    return isinstance(value, str) and any(mark in value for mark in _MARKS)


def _same_destination(item: Dict[str, Any], live: Dict[str, Any]) -> bool:
    """True when *item* names the destination *live* does, as stored or as a read showed it."""
    return all(
        item.get(key) == live.get(key) or _echoes_live_read(item.get(key), live.get(key), key)
        for key in _DESTINATION_KEYS
    )


def _frozen(value: Any) -> Any:
    """A hashable stand-in for *value*, equal for equal values."""
    if isinstance(value, dict):
        return (dict, frozenset((key, _frozen(inner)) for key, inner in value.items()))
    if isinstance(value, list):
        return (list, tuple(map(_frozen, value)))
    try:
        hash(value)
    except TypeError:
        return (type(value), repr(value))
    return value


class _LiveItems:
    """The live items of one list, indexed once, so matching a list is linear in its length (#23716)."""

    def __init__(self, items: list, live_items: list, shown_items: list) -> None:
        self._submitted = Counter(identity for identity in map(_identity, items) if identity is not None)
        self._named: Dict[Any, list] = {}
        self._alike: Dict[Any, Any] = {}
        for live, shown in zip(live_items, shown_items):
            identity = _identity(live)
            if identity is not None:
                self._named.setdefault(identity, []).append(live)
            for key in {_frozen(live), _frozen(shown)}:
                if self._alike.setdefault(key, live) != live:
                    self._alike[key] = _ABSENT  # two different items read alike: no safe match

    def counterpart(self, item: Any) -> Any:
        """The live item that *item* stands for, or ``_ABSENT``. Never chosen by position.

        By ``id`` or ``name`` when that names one item on each side; an item that still holds a mask must also
        name the same destination, or renaming one item to another's name would take its hidden value. Otherwise
        the live item that is *item*, or that a read showed as *item*; two different ones shown alike give no
        safe match.
        """
        identity = _identity(item)
        if identity is not None and self._submitted[identity] == 1:
            named = self._named.get(identity, [])
            if not named or (len(named) == 1 and _holds_mask(item) and not _same_destination(item, named[0])):
                return _ABSENT
            if len(named) == 1:
                return named[0]
        return self._alike.get(_frozen(item), _ABSENT)


def _restore_list(values: list, live_value: Any, name: str) -> list:
    """A list sent back as shown is the live list; otherwise each item is restored from its own counterpart.

    An item with no counterpart is left as sent, mask and all, so the save or rollback is refused.
    """
    live_items = live_value if isinstance(live_value, list) else []
    shown_items = redact_nested(live_items, name=name)
    if live_items and values == shown_items:
        return live_items
    if not isinstance(shown_items, list):  # masked whole, so no item was shown
        shown_items = live_items
    index = _LiveItems(values, live_items, shown_items)
    held = [(item, index.counterpart(item)) for item in values]
    return [item if live is _ABSENT else _restore_value(item, live, name) for item, live in held]


def _restore_value(value: Any, live_value: Any, name: str = "") -> Any:
    """Restore one value: containers recurse, a string echoing the scrubbed live read keeps the live value."""
    if isinstance(value, dict):
        return keep_live_secrets(value, live_value if isinstance(live_value, dict) else {})
    if isinstance(value, list):
        return _restore_list(value, live_value, name)
    return live_value if _echoes_live_read(value, live_value, name) else value


def keep_live_secrets(snapshot: Dict[str, Any], live: Dict[str, Any]) -> Dict[str, Any]:
    """Return *snapshot* with every echoed read of a live value replaced by the live value.

    A placeholder, or any string equal to ``redact_nested`` of the live value at that path (URL userinfo
    stripped, inline secret masked), is what GET showed, so the stored value stays (#18207, #18478).
    Recurses into dicts and lists. A placeholder with no live counterpart is dropped from a dict, never
    written (#18478). List items are matched by ``id`` or ``name``, never by position (#23716).
    """
    live = live if isinstance(live, dict) else {}
    restored: Dict[str, Any] = {}
    for key, value in snapshot.items():
        if is_placeholder(value):
            if key in live:
                restored[key] = live[key]
        else:
            restored[key] = _restore_value(value, live.get(key, _ABSENT), str(key))
    return restored


def refuse_masked(values: Any, live: Any, path: Tuple[str, ...] = ()) -> None:
    """Raise for a string in *values* that holds a mask and is not what *live* holds at that place."""
    if isinstance(values, dict):
        for key, value in values.items():
            refuse_masked(value, live.get(key) if isinstance(live, dict) else None, (*path, str(key)))
    elif isinstance(values, list):
        live_items = live if isinstance(live, list) else []
        matches = _LiveItems(values, live_items, live_items)  # restored values: compared as stored
        for index, value in enumerate(values):
            if not _holds_mask(value):
                continue
            held = matches.counterpart(value)
            refuse_masked(value, None if held is _ABSENT else held, (*path, str(index)))
    elif isinstance(values, str) and values != live and any(mark in values for mark in _MARKS):
        raise MaskedValueError(path)


def _refuse_dropped(submitted: Any, restored: Any, path: Tuple[str, ...] = ()) -> None:
    """Raise for a placeholder with nothing behind it, which restoring left out of *restored*."""
    if isinstance(submitted, dict):
        for key, value in submitted.items():
            if key not in restored:
                raise MaskedValueError((*path, str(key)))
            _refuse_dropped(value, restored[key], (*path, str(key)))
    elif isinstance(submitted, list):
        for index, (value, kept) in enumerate(zip(submitted, restored)):
            _refuse_dropped(value, kept, (*path, str(index)))


def restore_masks(submitted: Dict[str, Any], view: Dict[str, Any]) -> Dict[str, Any]:
    """*submitted* with every echoed mask put back to what *view* holds; refused if any mask is left.

    *view* must be read fresh under the file lock, or an echoed mask restores a value another worker replaced.
    """
    restored = keep_live_secrets(submitted, view)
    _refuse_dropped(submitted, restored)
    refuse_masked(restored, view)
    return restored
