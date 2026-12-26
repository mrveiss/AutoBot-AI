# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a client was shown masked never replaces the value behind the mask (#18207, #23716)."""

from typing import Any, Dict, Tuple
from urllib.parse import quote

from autobot_shared.pass_through import PassThroughError
from autobot_shared.secret_redaction import LEGACY_PLACEHOLDERS, REDACTED_PLACEHOLDER, redact_nested

_PLACEHOLDERS = frozenset({REDACTED_PLACEHOLDER}) | LEGACY_PLACEHOLDERS
#: The mask as it can sit inside a string: as it is, or percent-encoded in a URL query.
_MARKS = (*_PLACEHOLDERS, quote(REDACTED_PLACEHOLDER, safe=""))
_ABSENT = object()


class MaskedValueError(PassThroughError, ValueError):
    """A save refused because a value still holds a redaction mask. The message names the key, never the value."""

    def __init__(self, path: Tuple[str, ...]) -> None:
        super().__init__(
            f"'{'.'.join(path)}' still holds the mask it was shown with, so nothing was saved. "
            "Enter the whole value, or leave it as it was shown."
        )


def is_placeholder(value: Any) -> bool:
    return isinstance(value, str) and value in _PLACEHOLDERS


def _echoes_live_read(value: Any, live_value: Any, name: str) -> bool:
    """True when ``value`` is exactly what a GET showed for ``live_value`` (scrubbed, not a real edit) (#18207)."""
    return isinstance(value, str) and live_value is not _ABSENT and value == redact_nested(live_value, name=name)


def _restore_value(value: Any, live_value: Any, name: str = "") -> Any:
    """Restore one value: containers recurse, a string echoing the scrubbed live read keeps the live value."""
    if isinstance(value, dict):
        return keep_live_secrets(value, live_value if isinstance(live_value, dict) else {})
    if isinstance(value, list):
        live_items = live_value if isinstance(live_value, list) else []
        return [_restore_value(v, live_items[i] if i < len(live_items) else _ABSENT, name) for i, v in enumerate(value)]
    return live_value if _echoes_live_read(value, live_value, name) else value


def keep_live_secrets(snapshot: Dict[str, Any], live: Dict[str, Any]) -> Dict[str, Any]:
    """Return *snapshot* with every echoed read of a live value replaced by the live value.

    A placeholder, or any string equal to ``redact_nested`` of the live value at that path (URL userinfo
    stripped, inline secret masked), is what GET showed, so the stored value stays (#18207, #18478).
    Recurses into dicts and lists. A placeholder with no live counterpart is dropped from a dict, never
    written (#18478).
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
        for index, value in enumerate(values):
            held = live[index] if isinstance(live, list) and index < len(live) else None
            refuse_masked(value, held, (*path, str(index)))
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
