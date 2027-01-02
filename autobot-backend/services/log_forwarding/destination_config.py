# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What one log destination is, and how its settings are read and shown (#24415)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

from autobot_shared.secret_redaction import REDACTED_PLACEHOLDER, redact_url_userinfo
from autobot_shared.ssot_constants import ProtocolDefaults

#: Lowest first; a destination's ``min_level`` drops everything before it.
LOG_LEVELS = ("Debug", "Information", "Warning", "Error", "Fatal")

_LEVEL_ALIASES = {
    "trace": "Debug",
    "verbose": "Debug",
    "debug": "Debug",
    "info": "Information",
    "information": "Information",
    "warn": "Warning",
    "warning": "Warning",
    "err": "Error",
    "error": "Error",
    "critical": "Fatal",
    "fatal": "Fatal",
}


def normalize_level(value: object) -> str:
    """``value`` as one of :data:`LOG_LEVELS`; an unknown spelling is ``Information``."""
    return _LEVEL_ALIASES.get(str(value).strip().lower(), "Information")


#: The names that mean ``Fatal``, as whole words ("non-critical" is none).
_FATAL_WORDS = re.compile(
    r"(?<![\w-])(?:%s)(?![\w-])" % "|".join(name for name, level in _LEVEL_ALIASES.items() if level == "Fatal"),
    re.IGNORECASE,
)


#: A level name in capitals, bare or in brackets, as a log line's prefix holds it.
_WRITTEN_LEVEL = re.compile(
    r"\[?(%s)(?![\w-])\]?(?::(?:[\w.]{1,64}:)?)?[ \t]{0,16}" % "|".join(name.upper() for name in _LEVEL_ALIASES)
)
#: One other part of a log line's prefix. Each is bounded, so a long line costs no more than its length.
_PREFIX_PART = re.compile(
    r"(?:(?:\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2})?"
    r"|\d{1,2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2}|\d{2}:\d{2}:\d{2})"
    r"(?:[.,]\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"  # a time
    r"|\[[^\[\]]{0,64}\]"  # something in brackets
    r"|\d{1,10}:[XCSM](?= )|[*#](?= )"  # Redis: process and role, then its mark
    r"|[\w.-]{1,64}(?= {1,8}[-|] )"  # a logger's or container's name ahead of a separator
    r"|[-|](?=[ \t]|$))[ \t]{0,16}"
)


def read_log_prefix(line: str) -> Tuple[str, str]:
    """(the level name written in the line's prefix, "" when none; what follows the prefix)."""
    level, at = "", 0
    while True:
        if not level and (found := _WRITTEN_LEVEL.match(line, at)):
            level = found.group(1)
        elif not (found := _PREFIX_PART.match(line, at)):
            return level, line[at:]
        at = found.end()


def level_in_text(line: str) -> str:
    """The level of a plain text line: the one its prefix names, else by the words in it."""
    if written := read_log_prefix(line)[0]:
        return _LEVEL_ALIASES[written.lower()]
    if _FATAL_WORDS.search(line):
        return "Fatal"
    upper = line.upper()
    if any(word in upper for word in ("ERROR", "EXCEPTION", "FATAL", "FAILED")):
        return "Error"
    if "WARN" in upper:
        return "Warning"
    return "Debug" if "DEBUG" in upper else "Information"


def level_rank(level: object) -> int:
    """Position of ``level`` in :data:`LOG_LEVELS`."""
    return LOG_LEVELS.index(normalize_level(level))


class DestinationType(str, Enum):
    """Supported log forwarding destinations."""

    SEQ = "seq"
    ELASTICSEARCH = "elasticsearch"
    LOKI = "loki"
    SYSLOG = "syslog"
    WEBHOOK = "webhook"
    FILE = "file"


class DestinationScope(str, Enum):
    """Scope for log forwarding destination configuration."""

    GLOBAL = "global"  # Applies to all hosts
    PER_HOST = "per_host"  # Applies only to specific hosts


class SyslogProtocol(str, Enum):
    """Syslog transport protocol."""

    UDP = "udp"
    TCP = ProtocolDefaults.TCP
    TCP_TLS = "tcp_tls"  # TCP with SSL/TLS


def _read_choice(values: Dict[str, Any], key: str, default: Enum, stand_in: Enum, rejected: Dict[str, Any]) -> Enum:
    """``values[key]`` as a member of the default's kind.

    An unknown value is kept in ``rejected`` and ``stand_in`` takes its place: the destination is not used.
    """
    if key not in values:
        return default
    try:
        return type(default)(values[key])
    except ValueError:
        rejected[key] = values[key]
        return stand_in


def _shown_query(query: str) -> str:
    parts = (part.partition("=") for part in query.split("&"))
    return "&".join(f"{name}={REDACTED_PLACEHOLDER}" if sep else REDACTED_PLACEHOLDER for name, sep, _ in parts)


def masked_destination_url(url: str) -> str:
    """``url`` as an answer may show it: no user name, password, query value or fragment.

    Any of them can be a token, whatever its name, so none is judged by name.
    """
    full = url if "://" in url else f"//{url}"
    try:
        raw = urlsplit(full)
        raw.port  # a "/" inside a password ends the host early, and this then usually raises
        if "@" in raw.path + raw.query + raw.fragment:  # and when it does not, the rest of it is in here
            return REDACTED_PLACEHOLDER
        parts = urlsplit(redact_url_userinfo(full, mask_username=True))
    except ValueError:
        return REDACTED_PLACEHOLDER
    query = _shown_query(parts.query) if parts.query else ""
    fragment = REDACTED_PLACEHOLDER if parts.fragment else ""
    shown = urlunsplit(parts._replace(query=query, fragment=fragment))
    return shown if "://" in url else shown.removeprefix("//")


@dataclass
class DestinationConfig:
    """Configuration for a log destination."""

    name: str
    type: DestinationType
    enabled: bool = True
    url: Optional[str] = None
    api_key: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    index: Optional[str] = "autobot-logs"  # For Elasticsearch
    file_path: Optional[str] = None  # For file destination
    min_level: str = "Information"
    batch_size: int = 10
    batch_timeout: float = 5.0
    retry_count: int = 3
    retry_delay: float = 1.0
    # Scope configuration (global vs per-host)
    scope: DestinationScope = DestinationScope.GLOBAL
    target_hosts: List[str] = field(default_factory=list)  # For per_host scope
    # Syslog-specific options
    syslog_protocol: SyslogProtocol = SyslogProtocol.UDP
    ssl_verify: bool = True  # Verify SSL certificates for TCP_TLS
    ssl_ca_cert: Optional[str] = None  # Path to CA certificate
    ssl_client_cert: Optional[str] = None  # Path to client certificate (mutual TLS)
    ssl_client_key: Optional[str] = None  # Path to client key (mutual TLS)
    #: Saved values this version does not know, by field. They are saved back as they are.
    rejected: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DestinationConfig":
        """Create config from dictionary; an absent or null field takes its default."""
        known = {f.name for f in fields(cls)} - {"rejected"}
        values = {key: value for key, value in data.items() if key in known and value is not None}
        values.setdefault("name", "unnamed")
        values["type"] = DestinationType(values.get("type", "seq"))
        rejected: Dict[str, Any] = {}
        values["scope"] = _read_choice(values, "scope", DestinationScope.GLOBAL, DestinationScope.PER_HOST, rejected)
        values["syslog_protocol"] = _read_choice(
            values, "syslog_protocol", SyslogProtocol.UDP, SyslogProtocol.TCP_TLS, rejected
        )
        return cls(**values, rejected=rejected)

    def to_dict(self) -> Dict[str, Any]:
        """Every setting, credentials included: for the saved file only."""
        return {**self._settings(), **self.rejected}

    def _settings(self) -> Dict[str, Any]:
        data = asdict(self)
        del data["rejected"]
        data.update(type=self.type.value, scope=self.scope.value, syslog_protocol=self.syslog_protocol.value)
        return data

    def to_dict_sanitized(self) -> Dict[str, Any]:
        """The settings as an API answer may show them: no stored credential, not even a part of one.

        A saved value this version does not know is None, never the value that takes its place.
        """
        data = {**self._settings(), **dict.fromkeys(self.rejected)}
        for name in ("api_key", "password"):
            if data.get(name):
                data[name] = REDACTED_PLACEHOLDER
        if data.get("url"):
            data["url"] = masked_destination_url(data["url"])
        return data

    @property
    def has_address(self) -> bool:
        """True when this destination says where to send: a file for a file destination, else a URL."""
        return bool(self.file_path if self.type == DestinationType.FILE else self.url)

    @property
    def problem(self) -> Optional[str]:
        """Why this destination cannot be used, in words safe to show; None when it can."""
        if not self.rejected:
            return None
        return f"the saved {' and '.join(sorted(self.rejected))} is not known, so nothing is sent"

    def usable_on(self, hostname: str) -> bool:
        """True when lines of the host ``hostname`` are sent to this destination."""
        return self.enabled and self.has_address and not self.problem and self.applies_to_host(hostname)

    def applies_to_host(self, hostname: str) -> bool:
        """Check if this destination applies to the given host."""
        if self.scope == DestinationScope.GLOBAL:
            return True
        for target in self.target_hosts:
            if target in ("*", hostname):
                return True
            # Simple wildcard matching (e.g., "vm-*" matches "vm-frontend")
            if target.endswith("*") and hostname.startswith(target[:-1]):
                return True
            if target.startswith("*") and hostname.endswith(target[1:]):
                return True
        return False
