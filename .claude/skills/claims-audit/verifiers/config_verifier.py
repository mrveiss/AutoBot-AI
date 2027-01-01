# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Config file verifier for claims-audit system."""

import re
from datetime import datetime, timezone
from typing import Optional

from .base import (
    BaseVerifier,
    VerificationConfidence,
    VerificationResult,
    VerificationStatus,
    search_tracked,
)


class ConfigVerifier(BaseVerifier):
    """Verifies configuration-related claims."""

    CONFIG_FILES = [
        "docker-compose.yml",
        "docker-compose.yaml",
        ".env.example",
        "config.yml",
        "config.yaml",
        "settings.py",
        "config.py",
        "*.ini",
        "*.conf",
    ]

    #: An intervening qualifier is the normal way to write these -- "4 uvicorn
    #: workers", "2 gunicorn processes". Requiring the noun to follow the
    #: number immediately made can_verify say False, so ConfigVerifier never
    #: saw the claim at all and it fell through to MANUAL (#14986).
    _COUNTED = r"(workers?|ports?|processes?|threads?)"

    CONFIG_PATTERNS = [
        rf"\d+\s+(?:[a-z]+\s+){{0,2}}{_COUNTED}",  # Numeric config values
        r"(workers|port|timeout|limit|size)[=:\s]+\d+",
        r"(redis|postgres|database|db).*port",
        r"(enable|disable|use).*\b(redis|celery|docker)",
    ]

    def can_verify(self, claim: dict) -> bool:
        """Check if claim mentions configuration values."""
        text = claim.get("claim", "").lower()
        return any(re.search(pattern, text, re.IGNORECASE) for pattern in self.CONFIG_PATTERNS)

    def verify(self, claim: dict) -> VerificationResult:
        """Verify config claim by searching configuration files."""
        text = claim.get("claim", "")

        # Extract config value from claim
        config_info = self._extract_config_value(text)
        if not config_info:
            return VerificationResult(
                status=VerificationStatus.MANUAL,
                confidence=VerificationConfidence.LOW,
                notes="Could not extract config value from claim",
                last_verified=datetime.now(timezone.utc),
            )

        key, value = config_info

        # Search for config value in config files
        search_results = self._search_config(key, value)

        if search_results:
            # Found config
            return VerificationResult(
                status=VerificationStatus.WIRED,
                confidence=VerificationConfidence.HIGH,
                evidence_path=search_results.get("file"),
                evidence_content=search_results.get("match"),
                method=f"git grep '{key}' in config files",
                notes=f"Config {key}={value} found",
                last_verified=datetime.now(timezone.utc),
            )
        else:
            # Config not found
            return VerificationResult(
                status=VerificationStatus.BROKEN,
                confidence=VerificationConfidence.MEDIUM,
                method=f"git grep '{key}' in config files",
                notes=f"Config {key}={value} not found",
                last_verified=datetime.now(timezone.utc),
            )

    def _extract_config_value(self, text: str) -> Optional[tuple[str, str]]:
        """Extract config key and value from claim text."""
        # Pattern: "X workers", "4 uvicorn workers", etc. -- number first.
        number_pattern = rf"(\d+)\s+(?:[a-z]+\s+){{0,2}}{self._COUNTED}"
        match = re.search(number_pattern, text, re.IGNORECASE)
        if match:
            value = match.group(1)
            key = match.group(2).rstrip("s").lower()  # Remove plural
            return (key, value)

        # Pattern: "port 8100", "timeout 30" -- the same fact with the noun
        # first, which is the commoner phrasing and returned None until #14986,
        # sending every claim written that way to MANUAL.
        named_pattern = rf"\b(?:{self._COUNTED}|(timeouts?|limits?))\s+(\d+)"
        match = re.search(named_pattern, text, re.IGNORECASE)
        if match:
            key = (match.group(1) or match.group(2)).rstrip("s").lower()
            return (key, match.group(3))

        # Pattern: "key=value" or "key: value"
        kv_pattern = r"(\w+)[=:]\s*(\S+)"
        match = re.search(kv_pattern, text)
        if match:
            return (match.group(1), match.group(2))

        # Pattern: service names (redis, postgres, etc.)
        service_pattern = r"\b(redis|postgres|postgresql|mysql|celery|docker|nginx)\b"
        match = re.search(service_pattern, text, re.IGNORECASE)
        if match:
            # Lowercased: the key is used to grep config files, which spell
            # service names in lower case whatever the prose does.
            service = match.group(1).lower()
            return (service, service)

        return None

    def _search_config(self, key: str, value: str) -> Optional[dict]:
        """The first line in a tracked configuration file that holds the key, and the value as a whole word."""
        whole_value = re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)
        pathspecs = [f":(glob)**/{name}" for name in self.CONFIG_FILES]
        for file, line, content in search_tracked(self.repo_root, key, pathspecs, ignore_case=True):
            if whole_value.search(content):
                return {"file": f"{file}:{line}", "match": content[:200]}
        return None
