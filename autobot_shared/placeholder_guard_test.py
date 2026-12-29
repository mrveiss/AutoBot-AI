# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#20886 AC 8: a placeholder config value fails once, naming every offender."""

from pathlib import Path

import pytest
from pydantic import AliasChoices, BaseModel, Field

from autobot_shared import ssot_config
from autobot_shared.placeholder_guard import (
    PlaceholderConfigError,
    enforce_no_placeholders,
    find_placeholder_settings,
    find_placeholders,
)


def test_placeholder_values_are_found_and_named_together() -> None:
    env = {"AUTOBOT_REDIS_HOST": "YOUR_REDIS_IP", "AUTOBOT_BACKEND_HOST": "YOUR_BACKEND_IP", "OK": "10.0.0.1"}
    with pytest.raises(PlaceholderConfigError) as exc:
        enforce_no_placeholders(env)
    assert "AUTOBOT_REDIS_HOST" in str(exc.value) and "AUTOBOT_BACKEND_HOST" in str(exc.value)
    assert "YOUR_REDIS_IP" not in str(exc.value) and "YOUR_BACKEND_IP" not in str(exc.value), "values are not echoed"
    assert "OK" not in find_placeholders(env)


def test_unrelated_variables_do_not_block_startup() -> None:
    env = {"SOME_TOOL_TOKEN": "YOUR_TOKEN", "AUTOBOT_REDIS_HOST": "redis.internal"}
    assert find_placeholders(env) == {}
    enforce_no_placeholders(env)


@pytest.mark.parametrize(
    "value",
    ["redis.internal", "10.0.0.1", "", "prefix_YOUR_REDIS_IP", "YOUR_redis_ip"],
    ids=["host", "ip", "empty", "prefixed", "lowercase"],
)
def test_real_values_pass(value: str) -> None:
    enforce_no_placeholders({"AUTOBOT_REDIS_HOST": value})


def _settings_from(tmp_path: Path, text: str) -> ssot_config.VMConfig:
    """The host settings read from a `.env` file, as from another project root; the environment has none of it."""
    env_file = tmp_path / ".env"
    env_file.write_text(text, encoding="utf-8")
    return ssot_config.VMConfig(_env_file=env_file)  # type: ignore[call-arg]


def test_a_placeholder_that_only_the_settings_hold_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#21146: the value of a `.env` file is not in the environment, which was all that was read."""
    monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
    held = ssot_config.AutoBotConfig(vm=_settings_from(tmp_path, "AUTOBOT_REDIS_HOST=YOUR_REDIS_IP\n"))
    monkeypatch.setattr(ssot_config, "get_config", lambda: held)

    assert "AUTOBOT_REDIS_HOST" not in find_placeholders()
    assert find_placeholder_settings(held)["AUTOBOT_REDIS_HOST"] == "YOUR_REDIS_IP"
    with pytest.raises(PlaceholderConfigError, match="AUTOBOT_REDIS_HOST"):
        enforce_no_placeholders()


def test_a_placeholder_for_a_number_is_named_with_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings cannot load with a port that is no number, so the environment's findings come before them."""
    monkeypatch.setattr(ssot_config, "get_config", ssot_config.AutoBotConfig)
    monkeypatch.setenv("AUTOBOT_REDIS_PORT", "YOUR_REDIS_PORT")
    monkeypatch.setenv("AUTOBOT_REDIS_HOST", "YOUR_REDIS_IP")
    with pytest.raises(PlaceholderConfigError, match="AUTOBOT_REDIS_HOST, AUTOBOT_REDIS_PORT"):
        enforce_no_placeholders()


def test_a_setting_that_is_filled_in_does_not_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTOBOT_REDIS_HOST", raising=False)
    held = _settings_from(tmp_path, "AUTOBOT_REDIS_HOST=redis.internal\n")
    assert held.redis == "redis.internal"
    assert "AUTOBOT_REDIS_HOST" not in find_placeholder_settings(held)


class _Named(BaseModel):
    """The three ways in which a field of the settings gets its name, and a name that is not AutoBot's."""

    plain: str = Field(default="YOUR_HOST", alias="AUTOBOT_ONE")
    read_as: str = Field(default="YOUR_HOST", validation_alias="AUTOBOT_TWO")
    one_of: str = Field(default="YOUR_HOST", validation_alias=AliasChoices("AUTOBOT_THREE", "THREE"))
    of_a_tool: str = Field(default="YOUR_HOST", alias="SOME_TOOL_HOST")


def test_each_of_our_settings_is_named_as_a_person_sets_it_and_no_other_is_judged() -> None:
    assert set(find_placeholder_settings(_Named())) == {"AUTOBOT_ONE", "AUTOBOT_TWO", "AUTOBOT_THREE"}


def test_startup_enforcement_fails_on_a_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backend's startup gate runs the check before anything connects."""
    from startup_validator import enforce_system_requirements

    monkeypatch.setattr(ssot_config, "get_config", ssot_config.AutoBotConfig)  # not kept for the tests that follow
    monkeypatch.setenv("AUTOBOT_REDIS_HOST", "YOUR_REDIS_IP")
    with pytest.raises(PlaceholderConfigError, match="AUTOBOT_REDIS_HOST"):
        enforce_system_requirements()
