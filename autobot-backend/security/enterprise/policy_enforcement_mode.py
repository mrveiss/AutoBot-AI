# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a security policy does with a violation, kept apart from the access control modes (#14882)."""

from enum import Enum


class PolicyEnforcementMode(Enum):
    """What one security policy does with a violation.

    Every mode records and logs the violation; they differ in what the caller is told. ``MONITOR`` is the posture
    that ``services.feature_flags.EnforcementMode`` calls ``LOG_ONLY``. ``WARN`` has no counterpart there, so the
    two stay separate and neither converts to the other (#14882).
    """

    ENFORCE = "enforce"  # Not allowed, and listed under "violations"
    WARN = "warn"  # Allowed, and listed under "warnings"
    MONITOR = "monitor"  # Allowed, and the caller is told nothing
    DISABLED = "disabled"  # As MONITOR; a policy that is not ACTIVE is not checked at all

    def __eq__(self, other: object) -> bool:
        """Refuse a string or another enum: it could only ever be unequal, and unequal reads as "not enforced"."""
        if isinstance(other, PolicyEnforcementMode):
            return self is other
        if isinstance(other, (str, Enum)):
            raise TypeError(f"{self} cannot be compared with {other!r}; convert it with PolicyEnforcementMode(...)")
        return NotImplemented

    __hash__ = Enum.__hash__
