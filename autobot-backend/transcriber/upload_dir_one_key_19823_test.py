# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19823: uploads are written where the path guard allows, from one key."""

from __future__ import annotations

from pathlib import Path

import pytest

from transcriber import orchestrator, upload_security


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: "")
    return tmp_path / "data"


def test_the_default_is_under_the_transcriber_data_dir(data_dir: Path) -> None:
    assert upload_security.get_upload_base_dir() == (data_dir / "uploads").resolve()


def test_the_configured_key_wins(data_dir: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(upload_security, "_configured_upload_dir", lambda: str(tmp_path / "elsewhere"))
    assert upload_security.get_upload_base_dir() == (tmp_path / "elsewhere").resolve()


def test_a_fixture_written_to_the_upload_dir_passes_the_guard(data_dir: Path) -> None:
    fixture = upload_security.get_upload_base_dir() / "clip.wav"
    fixture.write_bytes(b"RIFF")
    orchestrator._validate_file_path(str(fixture))


def test_contrast_a_file_outside_it_is_refused(data_dir: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    with pytest.raises(ValueError):
        orchestrator._validate_file_path(str(outside))


def test_the_startup_sets_the_upload_dir_from_the_one_resolver() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "transcriber" / "store_startup.py").read_text(encoding="utf-8")  # moved out of lifespan
    assert "app.state.transcriber_upload_dir = str(upload_dir)" in source
    assert "upload_dir = get_upload_base_dir()" in source


@pytest.fixture
def scratch_config(tmp_path: Path, monkeypatch):
    """Point the SSOT at a base_dir and a data dir that are different trees (#23511)."""
    monkeypatch.delenv("TRANSCRIBER_DATA_DIR", raising=False)
    monkeypatch.delenv("AUTOBOT_TRANSCRIBER_DB_PATH", raising=False)
    monkeypatch.setattr(upload_security.config.path, "base_dir", str(tmp_path / "code"))
    monkeypatch.setattr(upload_security.config.path, "data_dir", str(tmp_path / "state"))
    return tmp_path


def test_the_default_lies_under_the_data_dir_never_under_base_dir(scratch_config: Path) -> None:
    assert upload_security.transcriber_data_dir() == (scratch_config / "state" / "transcriber").resolve()
    assert not upload_security.transcriber_data_dir().is_relative_to(scratch_config / "code")


def test_the_env_override_keeps_winning_over_the_data_dir(scratch_config: Path, monkeypatch) -> None:
    monkeypatch.setenv("TRANSCRIBER_DATA_DIR", str(scratch_config / "elsewhere"))
    assert upload_security.transcriber_data_dir() == (scratch_config / "elsewhere").resolve()


def test_an_unmoved_legacy_store_is_named_and_never_moved(scratch_config: Path, caplog) -> None:
    legacy = scratch_config / "code" / "data" / "transcriber"
    legacy.mkdir(parents=True)
    (legacy / upload_security.TRANSCRIBER_DB_NAME).write_bytes(b"x")
    with caplog.at_level("WARNING"):
        db_path = upload_security.transcriber_db_path()
    assert str(legacy.resolve()) in caplog.text and str(db_path.parent) in caplog.text
    assert (legacy / upload_security.TRANSCRIBER_DB_NAME).read_bytes() == b"x"
    assert not db_path.exists()
