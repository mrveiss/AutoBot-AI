# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Threat-intelligence provider constants (#23063)."""

from typing import Dict

#: Provider ids as used in the status payload.
VIRUSTOTAL = "virustotal"
URLVOID = "urlvoid"

#: Pages where a user obtains an API key; served to the settings page. The API endpoints themselves stay in
#: ``autobot_shared.network_constants`` (APIVOID_DOMAIN_REPUTATION_URL); move these beside them once that file is split.
VIRUSTOTAL_KEY_URL: str = "https://www.virustotal.com/gui/my-apikey"
URLVOID_KEY_URL: str = "https://www.apivoid.com/pricing/"
KEY_URLS: Dict[str, str] = {VIRUSTOTAL: VIRUSTOTAL_KEY_URL, URLVOID: URLVOID_KEY_URL}
