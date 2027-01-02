# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""``redact_source_literals``: a credential's quoted literal in quoted source is masked (#20491)."""

from __future__ import annotations

import pytest

from autobot_shared.secret_redaction import redact_source_literals

VALUE = "v" + "7q" * 4


@pytest.mark.parametrize(
    "template",
    [
        'SECRET_KEY = "{}"',
        "PWD = '{}'",
        'DB_PASS = "{}"',
        'self.db_password: str = "{}"',
        '{{"apiKey": "{}"}}',
        'os.environ["DB_PASS"] = "{}"',
        'connect(host="db", password="{}")',
        'SECRET_KEY = ("{}")',
        'SECRET_KEY = "{}',
        'client_secret: "{}"',
    ],
)
def test_a_literal_given_to_a_credential_name_is_masked(template):
    masked = redact_source_literals(template.format(VALUE))

    assert VALUE not in masked
    assert masked != template.format("")


@pytest.mark.parametrize(
    "line",
    [
        'CACHE_KEY_PREFIX = "{}"',
        'AUTHOR = "{}"',
        'KEYBOARD_LAYOUT = "{}"',
        "token=response.token_{}",
        'if password == "{}":',
        'greeting = "{}"',
    ],
)
def test_other_names_and_unquoted_values_stay(line):
    assert redact_source_literals(line.format(VALUE)) == line.format(VALUE)
