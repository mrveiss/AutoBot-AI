# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""An absent key with a default is not drift; an absent required key is (#22121)."""

from __future__ import annotations

import logging

import pytest
from pydantic import Field
from pydantic_settings import BaseSettings

from autobot_shared import env_drift_detector as det
from autobot_shared import env_unknown_keys as unknown
from autobot_shared import ssot_config

DETECTOR_LOGGER = "autobot_shared.env_drift_detector"


class _ProbeSettings(BaseSettings):
    needed: str = Field(alias="AUTOBOT_PROBE_NEEDED")
    optional: str = Field(default="fallback", alias="AUTOBOT_PROBE_OPTIONAL")
    nothing: str | None = Field(default=None, alias="AUTOBOT_PROBE_NOTHING")


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """The ``.env`` the real check finds on its own, under a temporary project root."""
    monkeypatch.setattr(det, "project_root", lambda: tmp_path)
    monkeypatch.setattr(det, "resolve_policy", lambda: unknown.POLICY_WARN)
    return tmp_path / ".env"


@pytest.fixture
def probe(monkeypatch):
    monkeypatch.setattr(ssot_config, "DriftProbeSettings", _ProbeSettings, raising=False)
    monkeypatch.setattr(det, "_SETTINGS_CLASS_NAMES", ["DriftProbeSettings"])


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == DETECTOR_LOGGER and r.levelno >= logging.WARNING]


def test_keys_on_their_default_are_counted_and_are_not_drift(env_file, caplog) -> None:
    env_file.write_text("UNRELATED=1\n", encoding="utf-8")
    with caplog.at_level(logging.INFO, logger=DETECTOR_LOGGER):
        report = det.check_env_drift()

    assert report.error is None and not report.has_drift and report.drifted == []
    assert report.ssot_keys and sorted(report.on_default) == report.ssot_keys
    assert f"{len(report.ssot_keys)} on their default" in report.summary()
    assert _warnings(caplog) == []
    assert len([r for r in caplog.records if r.name == DETECTOR_LOGGER]) == 1
    assert det._cli_main([str(env_file)]) == 0


def test_an_absent_required_key_is_a_missing_warning(env_file, probe, caplog) -> None:
    env_file.write_text("UNRELATED=1\n", encoding="utf-8")
    report = det.check_env_drift()

    assert [(d.env_key, d.severity, d.expected_default) for d in report.drifted] == [
        ("AUTOBOT_PROBE_NEEDED", "missing", None)
    ]
    assert report.has_drift and report.missing_keys == ["AUTOBOT_PROBE_NEEDED"]
    assert report.on_default == {"AUTOBOT_PROBE_OPTIONAL": "fallback", "AUTOBOT_PROBE_NOTHING": ""}
    assert any("AUTOBOT_PROBE_NEEDED" in message for message in _warnings(caplog))
    assert det._cli_main([str(env_file)]) == 1


def test_an_unknown_key_is_still_drift(env_file, probe, caplog) -> None:
    env_file.write_text("AUTOBOT_PROBE_NEEDED=x\nAUTOBOT_PROBE_NEEDDED=x\n", encoding="utf-8")
    report = det.check_env_drift()

    assert report.drifted == [] and report.unknown_keys == ["AUTOBOT_PROBE_NEEDDED"]
    assert report.has_drift
    assert any("[UNKNOWN]" in message for message in _warnings(caplog))
    assert det._cli_main([str(env_file)]) == 1


def test_a_retired_key_is_warned_about_when_there_is_no_drift(env_file, caplog) -> None:
    env_file.write_text("AUTOBOT_LLM_ENDPOINT=x\n", encoding="utf-8")
    report = det.check_env_drift()

    assert not report.has_drift
    assert any("[RETIRED]" in message for message in _warnings(caplog))


@pytest.mark.parametrize("content", ["", "# only a comment\n"])
def test_an_env_file_with_no_keys_is_an_error(env_file, caplog, content) -> None:
    env_file.write_text(content, encoding="utf-8")
    report = det.check_env_drift()

    assert "holds no keys" in report.error and not report.on_default
    assert any("holds no keys" in message for message in _warnings(caplog))
    assert det._cli_main([str(env_file)]) == 2
