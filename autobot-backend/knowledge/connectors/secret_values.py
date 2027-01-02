# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Mask what a connector's own settings hold wherever it turns up in a text (#24336).

The pattern redactors know the shapes of credentials; these values are known exactly. Masked are:

* a value under a setting whose name says credential, by whole words (``keywords``, ``author``, ``project_key`` and
  ``max_tokens`` are not such names);
* any other text in ``source_config``, which is what the connector process is given, that has the shape of a secret
  (an address, a token). Words, numbers, dates and times, and fields that hold no secret (``type``, ``token_uri``,
  ``project_key``, ``keywords``), are left as they are, so that the text stays readable.

Each is also masked as URL, JSON and Python escapes write it, with the user and password of an address on their own,
and line by line when it has several lines.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterator, Mapping, Tuple
from urllib.parse import quote, urlsplit

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, MatchPolicy, is_credential_entry, is_quantity_field
from autobot_shared.secret_redaction_vocabulary import name_tokens

_NAMED_LENGTH = 4
_OTHER_LENGTH = 8
#: Last words that name a credential beside those of the PRECISE policy.
_MORE_SECRET_WORDS = frozenset(
    ("pwd", "jwt", "cookie", "cookies", "auth", "authorization", "bearer", "apikey", "apikeys", "privatekey")
)
#: ``<word>_key`` names an identifier here, not a secret.
_PLAIN_KEY_WORDS = frozenset(
    ("project", "primary", "sort", "partition", "issue", "space", "state", "cursor", "foreign", "object", "order")
)
#: Fields that hold no secret: what kind a credential document is or where it leads, and ordinary search settings.
_HARMLESS_FIELDS = frozenset(
    (
        "type",
        "token_type",
        "auth_type",
        "auth_method",
        "auth_uri",
        "token_uri",
        "auth_provider_x509_cert_url",
        "client_x509_cert_url",
        "universe_domain",
        "project_id",
        "project_key",
        "keywords",
        "author",
        "seed_urls",
    )
)
_DATE_OR_TIME = re.compile(r"\d{4}-\d{2}-\d{2}([T ][\d:.+\-]*Z?)?")


def _names_a_secret(key: str, value: Any) -> bool:
    """Whether *value*, stored under *key*, is a credential. A number under a quantity name is a count."""
    words = name_tokens(key)
    name = "_".join(words)
    if not words or (words[-1] in ("key", "keys") and set(words[:-1]) & _PLAIN_KEY_WORDS):
        return False
    if is_quantity_field(name) and type(value) in (int, float):
        return False
    return words[-1] in _MORE_SECRET_WORDS or is_credential_entry(name, value, MatchPolicy.PRECISE)


def _leaves(node: Any, named: bool, field: str = "") -> Iterator[Tuple[str, bool, str]]:
    """Every text and number under *node*: whether a credential-named key leads to it, and its own field."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield from _leaves(value, named or _names_a_secret(str(key), value), str(key).lower())
    elif isinstance(node, (list, tuple)):
        for value in node:
            yield from _leaves(value, named, field)
    elif isinstance(node, (str, int)) and not isinstance(node, bool):
        yield str(node), named, field


def _long_enough(value: str, named: bool) -> bool:
    if named:
        return len(value) >= _NAMED_LENGTH
    if _DATE_OR_TIME.fullmatch(value):
        return False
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
        for value, named, field in _leaves({key: node}, False):
            if field in _HARMLESS_FIELDS:
                values.update(_userinfo(value))
                continue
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
