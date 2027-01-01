# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mask what a connector's own settings hold wherever it turns up in a text (#24336).

The pattern redactors know the shapes of credentials; these values are known exactly. Masked are:

* a value under a credential-named setting, from 4 characters;
* any other text in ``source_config``, which is what the connector process is given, from 8 characters, when it has
  a letter and something that is not a letter (an address, a token). Words, numbers and dates are left as they are,
  so that the text stays readable: a secret of that shape under a setting not named as one is not caught here.

Each is also masked as URL, JSON and Python escapes write it, with the user and password of an address on their own,
and line by line when it has several lines.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Iterator, Mapping, Tuple
from urllib.parse import quote, urlsplit

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, MatchPolicy, is_credential_field

_NAMED_LENGTH = 4
_OTHER_LENGTH = 8


def _leaves(node: Any, named: bool) -> Iterator[Tuple[str, bool]]:
    """Every text and number under *node*, with whether a credential-named key leads to it."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield from _leaves(value, named or is_credential_field(str(key), MatchPolicy.BROAD))
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _leaves(value, named)
    elif isinstance(node, (str, int)) and not isinstance(node, bool):
        yield str(node), named


def _long_enough(value: str, named: bool) -> bool:
    if named:
        return len(value) >= _NAMED_LENGTH
    return len(value) >= _OTHER_LENGTH and any(c.isalpha() for c in value) and not value.isalpha()


def _userinfo(value: str) -> list[str]:
    """The user and password inside an address, which a message may name without the rest of it."""
    if "://" not in value:
        return []
    try:
        parts = urlsplit(value)
    except ValueError:
        return []
    return [part for part in (parts.username, parts.password) if part and len(part) >= _NAMED_LENGTH]


def _forms(config: Mapping[str, Any]) -> list[str]:
    """Every string to mask, longest first, so that a part never breaks up the whole."""
    values: set[str] = set()
    for key, node in config.items():
        if key == "state_key":  # a Redis key name, not a credential (#22629)
            continue
        given_to_the_process = key == "source_config"
        for value, named in _leaves({key: node}, False):
            if not (_long_enough(value, named) and (named or given_to_the_process)):
                continue
            values.add(value)
            values.update(_userinfo(value))
            values.update(line.strip() for line in value.splitlines() if len(line.strip()) >= _OTHER_LENGTH)
    forms = set()
    for value in values:
        forms.update((value, quote(value, safe=""), json.dumps(value)[1:-1], repr(value)[1:-1]))
    return sorted(forms, key=len, reverse=True)


def known_value_mask(config: Mapping[str, Any]) -> Callable[[str], str]:
    """A function that masks the values *config* holds in a text."""
    forms = _forms(config)

    def mask(text: str) -> str:
        for form in forms:
            text = text.replace(form, REDACTED_PLACEHOLDER)
        return text

    return mask
