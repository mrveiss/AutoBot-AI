# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A new revision holds no credential at any depth, and rollback still works with masked ones (#23909)."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from services.config_revision_service import ConfigRevisionService, compute_diff, redact_secrets
from services.config_rollback import apply_snapshot
from services.config_stale_saves_23716_test import _NEW, _OLD, _file, _stored, manager  # noqa: F401

_PLANTED = "-".join(["pw", "23909"])


@pytest.mark.parametrize(
    "nested",
    [
        {"nodes": [{"password": _PLANTED}]},  # a dict in a list
        {"llm": [{"api_key": _PLANTED}], "n": 1},  # a list in a dict
        {"a": {"b": {"c": {"token": _PLANTED}}}},  # three levels deep
    ],
)
@pytest.mark.asyncio
async def test_a_new_revision_holds_no_nested_credential(nested):
    session = MagicMock(commit=AsyncMock(), refresh=AsyncMock())

    revision = await ConfigRevisionService(session).create_revision(
        "system", "settings", nested, nested, "api", "admin"
    )

    assert _PLANTED not in str(revision.before_config) + str(revision.after_config)


def test_a_credential_only_change_lists_no_changed_key():
    before, after = redact_secrets(_file(_OLD)), redact_secrets(_file(_NEW))

    assert compute_diff(before, after) == []
    assert compute_diff(before, redact_secrets({"backend": {**_file(_NEW)["backend"], "timeout": 9}})) == ["backend"]


@pytest.mark.parametrize("has_before", [True, False])
def test_rollback_of_a_masked_revision_keeps_the_credential_in_use(manager, tmp_path, has_before):  # noqa: F811
    before = redact_secrets(_file(_NEW))
    after = redact_secrets({"backend": {**_file(_NEW)["backend"], "timeout": 9}})

    apply_snapshot("system", "settings", after, before if has_before else None)

    assert _stored(tmp_path)["backend"]["timeout"] == 9
    assert _stored(tmp_path)["backend"]["llm"]["cloud"]["api_key"] == _OLD


def test_an_old_row_with_an_unmasked_nested_value_still_rolls_back(manager, tmp_path):  # noqa: F811
    apply_snapshot("system", "settings", _file(_NEW), _file(_OLD))

    assert _stored(tmp_path)["backend"]["llm"]["cloud"]["api_key"] == _NEW
