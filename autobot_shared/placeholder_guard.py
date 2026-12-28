# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fail once, at startup, when a config value is still an unfilled template placeholder (#20886).

`.env.example` ships values such as `YOUR_REDIS_IP`. Left unreplaced they reach each client as a
hostname, and every client then fails on its own with "Name or service not known". One check names
every offender in one error instead. It reads the environment and the settings as they are in effect: a
value from a `.env` file reaches the settings without ever being in the environment (#21146).
"""

import os
import re
from typing import Any, Iterator, Mapping

from pydantic import AliasChoices, BaseModel
from pydantic.fields import FieldInfo

_PLACEHOLDER = re.compile(r"^YOUR_[A-Z0-9_]+$")
# Only AutoBot's own settings: an unrelated variable set to a `YOUR_*` value must not block startup.
SETTING_PREFIX = "AUTOBOT_"


class PlaceholderConfigError(RuntimeError):
    """One or more settings still hold an unfilled `YOUR_*` template value."""


def find_placeholders(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return {name: value} for every AutoBot setting whose whole value is a `YOUR_*` placeholder."""
    env = os.environ if environ is None else environ
    return {k: v for k, v in sorted(env.items()) if k.startswith(SETTING_PREFIX) and _PLACEHOLDER.match(v.strip())}


def _setting_name(name: str, field: FieldInfo) -> str:
    """What a person writes to set *field*; of several names the first, which is AutoBot's own."""
    alias = field.validation_alias or field.alias
    if isinstance(alias, AliasChoices):
        alias = next((choice for choice in alias.choices if isinstance(choice, str)), None)
    return alias if isinstance(alias, str) else name


def _named_values(settings: BaseModel) -> Iterator[tuple[str, Any]]:
    """(the name a person sets, its value) for every field of *settings* and of the groups inside it."""
    for name, field in type(settings).model_fields.items():
        value = getattr(settings, name, None)
        if isinstance(value, BaseModel):
            yield from _named_values(value)
        else:
            yield _setting_name(name, field), value


def find_placeholder_settings(settings: BaseModel) -> dict[str, str]:
    """The same for the settings in effect, wherever each value came from."""
    return find_placeholders({name: value for name, value in _named_values(settings) if isinstance(value, str)})


def enforce_no_placeholders(environ: Mapping[str, str] | None = None) -> None:
    """Raise one clear error naming (never echoing the value of) every setting that holds a placeholder.

    Without *environ*: of this process, its environment first. The settings in effect are read only when that is
    clean: a placeholder for a number, such as a port, stops them from loading before anything could be named.
    """
    found = find_placeholders(environ)
    if environ is None and not found:
        from autobot_shared.ssot_config import get_config  # noqa: PLC0415 -- the pure checks need no settings

        found = find_placeholder_settings(get_config())
    if found:
        raise PlaceholderConfigError(_message(sorted(found)))


def _message(names: list[str]) -> str:
    """Names only: a real secret that happens to match the pattern must not reach the error or the log."""
    return (
        f"Unfilled placeholder in configuration: {', '.join(names)}. Replace each with the real value "
        "(see .env.example) before starting."
    )
