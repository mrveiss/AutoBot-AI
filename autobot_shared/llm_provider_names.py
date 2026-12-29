# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Model provider names, and the refusal that may be shown to the person who chose one (#23844).

It imports nothing of the project, so the settings, which are read while the rest is half loaded, can use it.
"""

from __future__ import annotations

import re

#: Old names a setting may still hold, and the registered name each one now means.
_RENAMED = {"nous_portal": "nous"}

#: What a message or a log line may repeat of a name the caller sent; anything else is not echoed.
_ECHOABLE = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def current_provider_name(name: str | None) -> str | None:
    """*name* as the provider is registered today; any other name, and None, unchanged."""
    return _RENAMED.get(name, name) if name else name


def former_provider_name(name: str | None) -> str | None:
    """The old name of *name*, or None when it was never renamed."""
    return next((old for old, new in _RENAMED.items() if new == name), None)


def shown_name(name: str) -> str:
    """*name* when it is safe to repeat, else words for it."""
    return name if _ECHOABLE.fullmatch(name) else "the named provider"


class ProviderRefusal(str):
    """Why no provider was given: our own fixed text and a filtered name, so the person may read it."""


class ProviderRefused(RuntimeError):
    """A call that cannot raise text raises this; its one argument is the :class:`ProviderRefusal`."""


def shown_refusal(error: object) -> str | None:
    """The refusal in *error*, an error text or an exception, when it is one; None for anything else."""
    if isinstance(error, ProviderRefused):
        error = error.args[0]
    return str(error) if isinstance(error, ProviderRefusal) else None
