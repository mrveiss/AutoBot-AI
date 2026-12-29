# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
A2A Outbound PII Redaction Pipeline

Issue #7355: Mandatory scrubbing step applied to every outbound A2A payload
before any cross-agent HTTP send. Prevents leakage of API keys, PII, and
internal secrets when AutoBot delegates tasks to remote agents.

The detector bank covers the common credential and PII shapes. A policy from ssot_config decides per type:
BLOCK, REDACT, HASH or PASS. A blocked type raises :class:`PIIBlocked`; each finding is audited by type, never
by value. Senders call :func:`scrub_outbound`; web searches :func:`scrub_search_query`, with a policy of its own.

Boundary: this module is one of three that own a secret detector — see
``docs/developer/REDACTION_BOUNDARY.md`` for which redactor owns which shape of
the problem, and add a new detector there rather than starting another (#16688).
"""

import hashlib
import logging
import math
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Tuple

from autobot_shared.jwt_shape import JWT_RE
from autobot_shared.secret_redaction import scan_content_for_credentials

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class PIIAction(str, Enum):
    """What to do when a PII match is found."""

    BLOCK = "block"  # Reject the entire outbound send
    REDACT = "redact"  # Replace with [REDACTED:type]
    HASH = "hash"  # Replace with SHA-256 prefix (non-reversible)
    PASS = "pass"  # nosec B105  # enum value for PII handling policy, not a password


class PIIType(str, Enum):
    EMAIL = "EMAIL"
    PHONE = "PHONE"
    SSN = "SSN"
    CREDIT_CARD = "CREDIT_CARD"
    API_KEY = "API_KEY"  # nosemgrep: autobot-hardcoded-secret-key  # nosemgrep
    JWT = "JWT"
    AWS_ACCESS_KEY = "AWS_ACCESS_KEY"
    IP_ADDRESS = "IP_ADDRESS"
    MAC_ADDRESS = "MAC_ADDRESS"
    INTERNAL_HOSTNAME = "INTERNAL_HOSTNAME"
    CUSTOMER_ID = "CUSTOMER_ID"
    HIGH_ENTROPY_STRING = "HIGH_ENTROPY_STRING"
    BEARER_TOKEN = "BEARER_TOKEN"  # nosec B105  # enum value for PII type, not a credential
    PRIVATE_IP = "PRIVATE_IP"


# Default policy — most sensitive types BLOCK; PII types REDACT.
_DEFAULT_POLICY: Dict[PIIType, PIIAction] = {
    PIIType.EMAIL: PIIAction.REDACT,
    PIIType.PHONE: PIIAction.REDACT,
    PIIType.SSN: PIIAction.BLOCK,
    PIIType.CREDIT_CARD: PIIAction.BLOCK,
    PIIType.API_KEY: PIIAction.BLOCK,
    PIIType.JWT: PIIAction.BLOCK,
    PIIType.AWS_ACCESS_KEY: PIIAction.BLOCK,
    PIIType.IP_ADDRESS: PIIAction.REDACT,
    PIIType.MAC_ADDRESS: PIIAction.REDACT,
    PIIType.INTERNAL_HOSTNAME: PIIAction.REDACT,
    PIIType.CUSTOMER_ID: PIIAction.REDACT,
    PIIType.HIGH_ENTROPY_STRING: PIIAction.HASH,
    PIIType.BEARER_TOKEN: PIIAction.BLOCK,
    PIIType.PRIVATE_IP: PIIAction.REDACT,
}

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class PIIBlocked(Exception):
    """Raised when an outbound A2A message is blocked by the PII pipeline."""

    def __init__(self, blocked_types: List[PIIType], peer_id: str | None = None) -> None:
        self.blocked_types = blocked_types
        self.peer_id = peer_id
        types_str = ", ".join(t.value for t in blocked_types)
        super().__init__(f"A2A outbound blocked: {types_str} detected (peer={peer_id!r})")


# ---------------------------------------------------------------------------
# Result type
# ---------------------------------------------------------------------------


@dataclass
class ScrubResult:
    """Outcome of a single pipeline run."""

    text: str
    blocked: bool = False
    blocked_types: List[PIIType] = field(default_factory=list)
    redaction_count: int = 0
    redacted_types: List[PIIType] = field(default_factory=list)
    hashed_types: List[PIIType] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def _luhn(num: str) -> bool:
    """Return True if the digit string passes the Luhn check."""
    digits = [int(c) for c in num if c.isdigit()]
    total = sum(digits[-1::-2])
    for d in digits[-2::-2]:
        total += sum(divmod(d * 2, 10))
    return total % 10 == 0


def _high_entropy(s: str, threshold: float = 4.2) -> bool:
    """Return True if the Shannon entropy of *s* exceeds *threshold*."""
    if len(s) < 20:
        return False
    freq: Dict[str, int] = {}
    for c in s:
        freq[c] = freq.get(c, 0) + 1
    n = len(s)
    entropy = -sum((cnt / n) * math.log2(cnt / n) for cnt in freq.values())
    return entropy >= threshold


# ---------------------------------------------------------------------------
# Detector registry
# ---------------------------------------------------------------------------

# (PIIType, compiled-regex, optional post-match validator)
_DetectorEntry = Tuple[PIIType, re.Pattern, Callable[[str], bool] | None]


#: Names whose ``name = value`` form is a credential assignment.
_KEY_NAMES = "|".join(
    [
        "api[-_]?key",
        "apikey",
        "api[-_]?secret",
        "access[-_]?token",
        "auth[-_]?token",
        "token",
        "secret",
        "password",
        "passwd",
        "private[-_]?key",
    ]
)


def _build_credential_detectors() -> Tuple[re.Pattern, re.Pattern]:
    """Construct the API-key/generic-credential and PEM-block detectors.

    The generic form covers the common names of a credential assignment (#16642 review), all under the API_KEY
    policy. The PEM header line alone triggers it; the base64 body is not matched (unbounded width, and blocking
    on the header is enough).
    """
    key_prefixes = "|".join(["sk", "pk", "rk", "ak"])
    api_key_re = re.compile(
        rf"(?:"
        rf"\b(?:{key_prefixes})[-_][A-Za-z0-9]{{20,}}\b"
        rf"|(?:{_KEY_NAMES})\s*[=:]\s*['\"]?[A-Za-z0-9\-_/+]{{20,}}['\"]?"
        rf")",
        re.IGNORECASE,
    )
    pem_key_re = re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")
    return api_key_re, pem_key_re


# Email address: the ``email`` group. The last alternative takes a run of name characters that is no address as a
# whole, so the search does not start again inside it (linear time, #23649); such a match has no ``email`` group.
_MAIL_NAME = r"[A-Za-z0-9._%+\-]"
_EMAIL_RE = re.compile(
    rf"(?:(?!\b){_MAIL_NAME})*+(?P<email>\b{_MAIL_NAME}++@[A-Za-z0-9.\-]+\.[A-Za-z]{{2,}}\b)|{_MAIL_NAME}++"
)


def _build_detectors() -> List[_DetectorEntry]:
    """Construct the ordered list of regex + validator pairs."""
    # Bearer token in Authorization header value
    bearer_re = re.compile(
        r"\bBearer\s+[A-Za-z0-9\-._~+/]{20,}\b",
        re.IGNORECASE,
    )

    # AWS Access Key ID (AKIA/ASIA/AROA/AIDA prefixes)
    aws_prefixes = "|".join(["AKIA", "ASIA", "AROA", "AIDA", "ANPA", "ANVA", "APKA"])
    aws_re = re.compile(rf"\b({aws_prefixes})[A-Z0-9]{{16}}\b")

    # API key shapes: sk-..., pk-..., assignment form key = "...", or a PEM
    # private-key block header — see _build_credential_detectors().
    api_key_re, pem_key_re = _build_credential_detectors()

    # SSN (US format — excludes 000, 666, 900–999 first segment)
    ssn_re = re.compile(r"\b(?!000|666|9\d\d)\d{3}[-\s](?!00)\d{2}[-\s](?!0000)\d{4}\b")

    # Credit card (major card brands) + Luhn validation
    cc_re = re.compile(
        r"\b(?:"
        r"4[0-9]{12}(?:[0-9]{3})?"  # Visa
        r"|5[1-5][0-9]{14}"  # Mastercard
        r"|3[47][0-9]{13}"  # Amex
        r"|6(?:011|5[0-9]{2})[0-9]{12}"  # Discover
        r")\b"
    )

    # Phone (E.164 / US national)
    phone_re = re.compile(r"(?<!\d)\+?1?[-.\s]?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\d)")

    # Private IPv4 (RFC1918)
    private_ip_re = re.compile(
        r"\b(?:"
        r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}"
        r"|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
        r"|192\.168\.\d{1,3}\.\d{1,3}"
        r")\b"
    )

    # Public IPv4
    ip_re = re.compile(r"\b(?:[1-9]\d{0,2}\.){3}[1-9]\d{0,2}\b")

    # MAC address
    mac_re = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}\b")

    # Internal hostnames (*.local, *.internal, *.corp, *.lan, *.intranet)
    hostname_re = re.compile(
        r"\b\w[\w\-]{1,61}\w\.(?:local|internal|corp|lan|intranet)\b",
        re.IGNORECASE,
    )

    return [
        (PIIType.JWT, JWT_RE, None),
        (PIIType.BEARER_TOKEN, bearer_re, None),
        (PIIType.AWS_ACCESS_KEY, aws_re, None),
        (PIIType.API_KEY, api_key_re, None),
        (PIIType.API_KEY, pem_key_re, None),
        (PIIType.SSN, ssn_re, None),
        (PIIType.CREDIT_CARD, cc_re, _luhn),
        (PIIType.EMAIL, _EMAIL_RE, None),
        (PIIType.PHONE, phone_re, None),
        (PIIType.PRIVATE_IP, private_ip_re, None),
        (PIIType.IP_ADDRESS, ip_re, None),
        (PIIType.MAC_ADDRESS, mac_re, None),
        (PIIType.INTERNAL_HOSTNAME, hostname_re, None),
    ]


_DETECTORS: List[_DetectorEntry] = _build_detectors()


#: The group that holds the finding, for the patterns whose match is more than the finding.
_FINDING_GROUP: Dict[re.Pattern, str] = {JWT_RE: "jwt", _EMAIL_RE: "email"}


# Customer ID regex loaded from env at startup (optional extension point)
_CUSTOMER_ID_RE: re.Pattern | None = None
_raw_cid = os.environ.get(
    "AUTOBOT_A2A_CUSTOMER_ID_PATTERN", ""
)  # ssot-config-exempt: A2A security module — reads live env, bypasses cache
if _raw_cid:
    try:
        _CUSTOMER_ID_RE = re.compile(_raw_cid)
    except re.error as _e:
        logger.warning("AUTOBOT_A2A_CUSTOMER_ID_PATTERN is invalid regex: %s", _e)

# High-entropy strings checked last (scan is O(n·m) in length)
_ENTROPY_RE = re.compile(r"[A-Za-z0-9+/=]{32,}")

# ---------------------------------------------------------------------------
# Policy loader
# ---------------------------------------------------------------------------


def _load_policy() -> Dict[PIIType, PIIAction]:
    """Load per-type policy overrides from ssot_config."""
    try:
        from autobot_shared.ssot_config import config as _cfg

        overrides = getattr(_cfg, "a2a_pii_policy", {}) or {}
    except Exception:
        overrides = {}

    policy = dict(_DEFAULT_POLICY)
    for k, v in overrides.items():
        try:
            policy[PIIType(k)] = PIIAction(v)
        except ValueError:
            logger.warning("Ignoring unknown a2a_pii_policy entry: %s=%s", k, v)
    return policy


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


class PIIPipeline:
    """
    Runs all 14 detectors over an outbound A2A payload and applies
    per-type policy (BLOCK / REDACT / HASH / PASS).

    Thread-safe: all state is immutable after __init__.
    """

    def __init__(self) -> None:
        self._policy = _load_policy()

    def scrub(
        self,
        text: str,
        peer_id: str | None = None,
        message_id: str | None = None,
    ) -> ScrubResult:
        """
        Apply all PII detectors to *text* and return a ScrubResult.

        Callers MUST check result.blocked before sending. For convenience
        use scrub_outbound() which raises PIIBlocked automatically.

        Args:
            text: Raw outbound message body.
            peer_id: Identifier of the receiving agent (for audit log).
            message_id: Optional task/message ID (for audit correlation).

        Returns:
            ScrubResult with cleaned text and per-type counts.
        """
        result_text = text
        blocked_types: List[PIIType] = []
        redacted_types: List[PIIType] = []
        hashed_types: List[PIIType] = []

        for pii_type, pattern, validator in self._all_detectors():
            action = self._policy.get(pii_type, PIIAction.REDACT)
            if action is PIIAction.PASS:
                continue

            group = _FINDING_GROUP.get(pattern, 0)
            matches = [m for m in pattern.finditer(result_text) if m.group(group) is not None]
            if not matches:
                continue

            hits = [m for m in matches if validator is None or validator(m.group(group))]
            if not hits:
                continue

            if action is PIIAction.BLOCK:
                blocked_types.append(pii_type)
                self._audit(pii_type, action, len(hits), peer_id, message_id)
                continue

            # Substitute from right to left so earlier offsets stay valid
            for m in reversed(hits):
                span = m.group(group)
                if action is PIIAction.REDACT:
                    replacement = f"[REDACTED:{pii_type.value}]"
                    redacted_types.append(pii_type)
                else:  # HASH
                    digest = hashlib.sha256(span.encode()).hexdigest()[:8]
                    replacement = f"[HASH-{digest}]"
                    hashed_types.append(pii_type)
                result_text = result_text[: m.start(group)] + replacement + result_text[m.end(group) :]

            self._audit(pii_type, action, len(hits), peer_id, message_id)

        redaction_count = len(redacted_types) + len(hashed_types)
        return ScrubResult(
            text=result_text,
            blocked=bool(blocked_types),
            blocked_types=blocked_types,
            redaction_count=redaction_count,
            redacted_types=list(set(redacted_types)),
            hashed_types=list(set(hashed_types)),
        )

    def _all_detectors(self) -> List[_DetectorEntry]:
        detectors = list(_DETECTORS)
        if _CUSTOMER_ID_RE is not None:
            detectors.append((PIIType.CUSTOMER_ID, _CUSTOMER_ID_RE, None))
        detectors.append((PIIType.HIGH_ENTROPY_STRING, _ENTROPY_RE, _high_entropy))
        return detectors

    @staticmethod
    def _audit(
        pii_type: PIIType,
        action: PIIAction,
        count: int,
        peer_id: str | None,
        message_id: str | None,
    ) -> None:
        logger.info(
            "a2a.pii_pipeline type=%s action=%s count=%d peer=%s message_id=%s",
            pii_type.value,
            action.value,
            count,
            peer_id,
            message_id,
        )


# ---------------------------------------------------------------------------
# Search queries (#19225)
# ---------------------------------------------------------------------------
# Narrower than the policy above: addresses, host and file names, version numbers and long
# identifiers are the subject of a search and go out unchanged. A masked part is dropped.
_SEARCH_POLICY: Dict[PIIType, PIIAction] = {
    PIIType.EMAIL: PIIAction.REDACT,
    PIIType.PHONE: PIIAction.REDACT,
    PIIType.MAC_ADDRESS: PIIAction.REDACT,
    PIIType.CUSTOMER_ID: PIIAction.REDACT,
    PIIType.SSN: PIIAction.BLOCK,
    PIIType.CREDIT_CARD: PIIAction.BLOCK,
    PIIType.API_KEY: PIIAction.BLOCK,
    PIIType.JWT: PIIAction.BLOCK,
    PIIType.AWS_ACCESS_KEY: PIIAction.BLOCK,
    PIIType.BEARER_TOKEN: PIIAction.BLOCK,
}

#: Key formats the outbound detectors leave to the high-entropy hash, which searches do not use.
_SEARCH_KEY_RE = re.compile(
    r"\b(?:(?:sk|pk|rk|ak)[-_][A-Za-z0-9]{20,}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|sk-(?:ant|proj|svcacct)-[A-Za-z0-9_\-]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_\-]{20,}|hf_[A-Za-z0-9]{30,}|AIza[A-Za-z0-9_\-]{30,})"
)
_SEARCH_ASSIGNMENT_RE = re.compile(
    rf"(?:{_KEY_NAMES}|secret[-_](?:access[-_])?key)\s*[=:]\s*['\"]?(?P<value>[^\s'\"]{{8,}})", re.IGNORECASE
)
#: Anything assigned to a password, however short or plain; "/etc/passwd:" and "$PWD:" are no assignment.
_SEARCH_PASSWORD_RE = re.compile(
    r"(?<![/\\$])(?:password|passwd|(?<![A-Za-z])pwd)(?:\s*(?P<sep>[=:])|\s+is\s)\s*['\"]?(?P<value>[^\s'\"]+)",
    re.IGNORECASE,
)
#: A word after "password:" in an error message or a signature, in place of a password.
_NO_PASSWORD_RE = re.compile(r"yes|no|none|null|true|false|required|str|string", re.IGNORECASE)
#: A whole template stand-in: <password>, {{ pw }}, ${PW}, $(cmd), $PW, $1, $password, %PW%, %s, ***, [optional].
_STAND_IN_RE = re.compile(
    r"(?:<[^<>]{1,60}>|\$?\{{1,2}[^{}]{0,60}\}{1,2}|\$\([^()]{1,60}\)|\[[^\[\]]{0,60}\]|\*+"
    r"|\$(?:[A-Z_][A-Z0-9_]*|\d{1,2}|pass(?:word|wd)?|pwd)|%[A-Z_][A-Z0-9_]*%|%(?:\([a-z_]+\))?s)"
    r"(?=[.,;:)]*(?:[\s'\"]|&\w+=|$))"
)
#: A dotted or CamelCase name, such as an API's class.
_IDENTIFIER_RE = re.compile(r"[a-z]*(?:\.?[A-Z][a-z]{2,})+")
#: An error class after "token:" is what somebody searches for, not the token.
_ERROR_NAME_RE = re.compile(r"[A-Za-z_.]*(?:Error|Exception|Warning)")
#: A URL carrying a password and no user name; with a user name the shared scan finds it.
_PASSWORD_URL_RE = re.compile(r"\b[a-z][a-z0-9+.\-]{0,30}://:[^\s/@?#]+@", re.IGNORECASE)
#: A number with a country code: "+", then the code and 7 to 12 more digits, single separators allowed.
_INTERNATIONAL_PHONE_RE = re.compile(r"(?<![\w+])\+[1-9]\d{0,2}(?:[ .\-]?\d){7,12}(?!\w)")
#: A card number written in groups; the outbound detector reads only the unbroken form.
_SPACED_CARD_RE = re.compile(r"\b(?:\d{4}([ -])\d{4}\1\d{4}\1\d{4}|\d{4}([ -])\d{6}\2\d{5})\b")
#: Rules of ``scan_content_for_credentials`` that are unambiguous whatever surrounds them.
_SHARED_KEY_RULES = frozenset({"known_key_prefix", "basic_auth_url"})


def _clear_phone(match: re.Match) -> bool:
    """A leading ``+``, parentheses, or the same ``-`` / ``.`` in both places; not "404 500 2024"."""
    found = match.group(0).strip()
    return found.startswith("+") or "(" in found or re.search(r"\d{3}([-.])\d{3}\1\d{4}$", found) is not None


def _credential_value(match: re.Match) -> bool:
    """A value with a digit, or of 20 or more characters that is no path and no name."""
    value = match["value"].rstrip(".,;:)")
    if "://" in value or _STAND_IN_RE.match(match.string, match.start("value")):
        return False  # an address with a password in it has its own patterns
    if any(c.isdigit() for c in value):
        return True
    named = "/" in value or _ERROR_NAME_RE.fullmatch(value) or _IDENTIFIER_RE.fullmatch(value)
    return len(value) >= 20 and not named


def _password_value(match: re.Match) -> bool:
    """Whether a password follows: anything after "=", less after ":" or "is", where error messages go on in words."""
    value = match["value"].rstrip(".,;:)")
    if not value or _NO_PASSWORD_RE.fullmatch(value):
        return False
    if _STAND_IN_RE.match(match.string, match.start("value")):
        return False
    digit = any(c.isdigit() for c in value)
    if match["sep"] is None:
        return digit and len(value) >= 6
    last_word = not match.string[match.end() :].strip()
    return match["sep"] == "=" or digit or last_word or any(c in "!@#^&" for c in value)


_SearchDetector = Tuple[PIIType, re.Pattern, Callable[[re.Match], bool] | None]


def _search_detectors() -> List[_SearchDetector]:
    """The outbound detectors in the forms :data:`_SEARCH_POLICY` applies to."""
    shared = {t: p for t, p, _ in _DETECTORS if t is not PIIType.API_KEY}
    detectors: List[_SearchDetector] = [
        (PIIType.JWT, JWT_RE, None),
        (PIIType.BEARER_TOKEN, shared[PIIType.BEARER_TOKEN], None),
        (PIIType.AWS_ACCESS_KEY, shared[PIIType.AWS_ACCESS_KEY], None),
        (PIIType.API_KEY, _build_credential_detectors()[1], None),
        (PIIType.API_KEY, _SEARCH_KEY_RE, None),
        (PIIType.API_KEY, _PASSWORD_URL_RE, None),
        (PIIType.API_KEY, _SEARCH_ASSIGNMENT_RE, _credential_value),
        (PIIType.API_KEY, _SEARCH_PASSWORD_RE, _password_value),
        (PIIType.SSN, shared[PIIType.SSN], lambda m: m[0].count("-") == 2),
        (PIIType.CREDIT_CARD, shared[PIIType.CREDIT_CARD], lambda m: _luhn(m[0])),
        (PIIType.CREDIT_CARD, _SPACED_CARD_RE, lambda m: _luhn(m[0])),
        (PIIType.EMAIL, _EMAIL_RE, lambda m: not m["email"].lower().startswith("git@")),
        (PIIType.PHONE, shared[PIIType.PHONE], _clear_phone),
        (PIIType.PHONE, _INTERNATIONAL_PHONE_RE, None),
        (PIIType.MAC_ADDRESS, shared[PIIType.MAC_ADDRESS], None),
    ]
    if _CUSTOMER_ID_RE is not None:
        detectors.append((PIIType.CUSTOMER_ID, _CUSTOMER_ID_RE, None))
    return detectors


def _merged(spans: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """*spans* in order, overlapping ones made one, so that cutting them leaves no offset stale."""
    merged: List[Tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _search_findings(query: str) -> Dict[PIIType, List[Tuple[int, int]]]:
    """The spans of *query* that :data:`_SEARCH_POLICY` acts on, by type."""
    found: Dict[PIIType, List[Tuple[int, int]]] = {}
    for match in scan_content_for_credentials(query):
        if match.pattern in _SHARED_KEY_RULES:
            found.setdefault(PIIType.API_KEY, []).append((match.start, match.end))
    for pii_type, pattern, keep in _search_detectors():
        group = _FINDING_GROUP.get(pattern, 0)  # a match without it is no finding
        hits = [m for m in pattern.finditer(query) if m.group(group) is not None and (keep is None or keep(m))]
        if hits:
            found.setdefault(pii_type, []).extend(m.span(group) for m in hits)
    return found


def scrub_search_query(query: str) -> str:
    """*query* as a search engine may get it; raises :class:`PIIBlocked` for a type the policy blocks."""
    found = _search_findings(query)
    for pii_type, spans in found.items():  # one audit for each type, however many detectors saw it
        PIIPipeline._audit(pii_type, _SEARCH_POLICY[pii_type], len(_merged(spans)), "web-search", None)
    if blocked := sorted((t for t in found if _SEARCH_POLICY[t] is PIIAction.BLOCK), key=lambda t: t.value):
        raise PIIBlocked(blocked, "web-search")
    if not found:
        return query
    for start, end in reversed(_merged([span for spans in found.values() for span in spans])):
        query = query[:start] + " " + query[end:]
    return " ".join(query.split())


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_pipeline: PIIPipeline | None = None


def get_pii_pipeline() -> PIIPipeline:
    """Return the shared PIIPipeline (created on first call)."""
    global _pipeline
    if _pipeline is None:
        _pipeline = PIIPipeline()
    return _pipeline


def scrub_outbound(
    text: str,
    peer_id: str | None = None,
    message_id: str | None = None,
) -> ScrubResult:
    """
    Scrub an outbound A2A payload; the one entry point, called before any HTTP request is made.

    ``peer_id`` and ``message_id`` are for the audit log. Raises :class:`PIIBlocked` for a BLOCK-policy type.
    """
    result = get_pii_pipeline().scrub(text, peer_id=peer_id, message_id=message_id)
    if result.blocked:
        raise PIIBlocked(result.blocked_types, peer_id=peer_id)
    return result
