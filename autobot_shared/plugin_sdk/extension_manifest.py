# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
ExtensionManifest dataclass (GH#7369).

Deliberately minimal — no service or framework imports so this module can
be imported without triggering the full extensions package initialization.
"""

from dataclasses import dataclass


@dataclass
class ExtensionManifest:
    """Manifest metadata for a hook middleware (an ``Extension`` class), derived from class-level attributes.

    Not the "extension" package level of ``docs/architecture/PLATFORM_MODEL.md``; the stored ``kind``
    predates that meaning (#23840).

    Satisfies ManifestContract structurally; no Pydantic dependency.
    """

    name: str
    version: str
    description: str
    kind: str = "extension"
