# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Changes to destinations: what a caller sent, merged over what is saved (#24415)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Dict, Optional

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER
from services.log_forwarding.catalogue import destination_type_catalogue
from services.log_forwarding.destination_config import (
    DestinationConfig,
    DestinationScope,
    SyslogProtocol,
    masked_destination_url,
)

#: Fields an update may set to null (the catalogue's, less the ones with a default); for any other, null
#: leaves the stored value.
_NOT_CLEARABLE = frozenset({"index", "syslog_protocol", "ssl_verify"})
_CLEARABLE = (
    frozenset(field for kind in destination_type_catalogue() for field in kind["requires"] + kind["optional"])
    - _NOT_CLEARABLE
)
_SECRETS = ("api_key", "password")

_MASKED_URL = "the address still holds the mask it was shown with: enter the whole address, or leave it as it was"
_MASK_AS_VALUE = "a new destination needs the real key or password, not the mask"
_UNKNOWN_CHOICE = "Invalid scope or syslog protocol"


def parsed_destination(raw: Any) -> Optional[DestinationConfig]:
    """The saved entry ``raw``, or None when this version cannot read it."""
    try:
        return DestinationConfig.from_dict(raw)
    except (TypeError, ValueError, AttributeError):
        return None


def _refuse_mask_in_url(url: Optional[str]) -> None:
    if url and REDACTED_PLACEHOLDER in url:
        raise ValueError(_MASKED_URL)


def new_destination(raw: Dict[str, Any]) -> DestinationConfig:
    """A destination from a request to create one; raises ``ValueError`` with a text safe to answer with."""
    _refuse_mask_in_url(raw.get("url"))
    if any(raw.get(name) == REDACTED_PLACEHOLDER for name in _SECRETS):
        raise ValueError(_MASK_AS_VALUE)
    try:
        made = DestinationConfig.from_dict(raw)
    except ValueError:
        raise ValueError(f"Invalid destination type: {raw.get('type')}") from None
    if made.rejected:
        raise ValueError(_UNKNOWN_CHOICE)
    return made


def merged_destination(existing: DestinationConfig, update: Dict[str, Any]) -> DestinationConfig:
    """``update`` over ``existing``; name and type are kept.

    A key, password or address sent back as it was shown keeps the stored one.
    """
    changes = {k: v for k, v in update.items() if v is not None or k in _CLEARABLE}
    for name in _SECRETS:
        if changes.get(name) == REDACTED_PLACEHOLDER:
            del changes[name]
    if existing.url and changes.get("url") == masked_destination_url(existing.url):
        del changes["url"]
    _refuse_mask_in_url(changes.get("url"))
    try:
        if "scope" in changes:
            changes["scope"] = DestinationScope(changes["scope"])
        if "syslog_protocol" in changes:
            changes["syslog_protocol"] = SyslogProtocol(changes["syslog_protocol"])
    except ValueError:
        raise ValueError(_UNKNOWN_CHOICE) from None
    rejected = {key: value for key, value in existing.rejected.items() if key not in changes}
    return replace(existing, **{**changes, "name": existing.name, "type": existing.type, "rejected": rejected})
