# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""`_resolve_env_path` must resolve to a FILE, never a directory (#12782).

The fallback branch used to return the base directory, because the `/ ".env"`
join had been absorbed into a trailing comment:

    fallback = Path(
        os.environ.get("AUTOBOT_BASE_DIR", "/opt/autobot")
    )  # ssot-config-exempt: bootstrap before config available / ".env"
    return fallback

`parse_env_file` then hit `IsADirectoryError`, swallowed it into an empty dict
(it raises `EnvFileUnreadable` since #19749), and every SSOT key was reported missing. A live
host showed "194 drifted, (194 SSOT keys, 0 .env keys)" while its `.env` held
93 keys — the drift report was an artefact, not a measurement.
"""

import pathlib

import pytest

from autobot_shared import env_drift_detector as det


def test_explicit_path_is_used_verbatim(tmp_path):
    target = tmp_path / ".env"
    target.write_text("A=1\n", encoding="utf-8")

    assert det._resolve_env_path(str(target)) == target.resolve()


def test_resolved_path_is_always_an_env_file(monkeypatch, tmp_path):
    """The invariant that actually matters: never hand a directory to the parser."""
    monkeypatch.setenv("AUTOBOT_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "exists", lambda self: False)

    resolved = det._resolve_env_path(None)

    assert resolved.name == ".env", f"resolved to {resolved}, which is not a .env file"


def test_fallback_appends_env_to_the_base_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTOBOT_BASE_DIR", str(tmp_path))
    monkeypatch.setattr(pathlib.Path, "exists", lambda self: False)

    assert det._resolve_env_path(None) == tmp_path / ".env"


@pytest.mark.parametrize("kind", ["directory", "not_utf8"])
def test_an_unreadable_env_is_an_error_not_a_drift_report(tmp_path, monkeypatch, kind):
    """#19749: read as empty, an unreadable file produced a plausible "194 keys drifted" report."""
    env = tmp_path / ".env"
    if kind == "directory":
        env.mkdir()
    else:
        env.write_bytes(b"AUTOBOT_X=\xff\n")
    monkeypatch.setattr(det, "_collect_ssot_field_defaults", lambda: {"AUTOBOT_X": "1"})

    report = det.check_env_drift(str(env))

    assert "cannot be read" in report.error
    assert not report.has_drift and report.drifted == [] and report.env_keys == []


def test_parser_reads_a_real_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text('# c\nA=1\nB="two"\nC=3 # trailing\n\n', encoding="utf-8")

    assert det.parse_env_file(env) == {"A": "1", "B": "two", "C": "3"}
