# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one email normaliser folds case and compatibility forms (#18395)."""

import pytest

from autobot_shared.user_management.email_normalization import normalize_email


@pytest.mark.parametrize(
    "raw",
    [
        "bob@corp.com",
        "Bob@Corp.COM",
        "  bob@corp.com\n",
        "Ｂｏｂ@corp.com",  # fullwidth letters, a compatibility form of the ASCII ones
        "bob@corp.com　",  # ideographic space: NFKC makes it a space, strip removes it
    ],
)
def test_every_spelling_of_one_address_normalises_to_the_same_string(raw):
    assert normalize_email(raw) == "bob@corp.com"


def test_casefold_goes_beyond_lower():
    assert normalize_email("Straße@corp.com") == "strasse@corp.com"
