# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Test for apply_memory_optimizations's markdown report (#15585 sweep finding).

``_generate_markdown_report`` built its header and per-optimization sections
from triple-double-quoted strings containing ``{}`` placeholders with no
``f`` prefix, so ``**Date:**``, ``**Total Optimizations:**`` and each
optimization's title/description rendered their placeholder syntax literally
instead of the real values. This asserts the rendered report contains real
values from the fixture data and no leftover ``{identifier`` placeholder
shape.
"""

import builtins
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

# Lives here, not beside the script it tests -- see microservice_architecture_evaluator_test.py
# in this same directory for the ci.yml path-list reasoning (#14563, #14518).
_SCRIPTS_ROOT = Path(__file__).resolve().parents[1] / "scripts"
if str(_SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_ROOT))

import owned_database_optimization  # noqa: E402
from apply_memory_optimizations import MemoryOptimizationApplier  # noqa: E402

from autobot_shared.ssot_config import config  # noqa: E402

#: The real lookup, taken before the fixture below replaces it.
_ASK_THE_OWNER = owned_database_optimization._live_databases

_LEFTOVER_PLACEHOLDER_RE = re.compile(r"\{[A-Za-z_]")


@pytest.fixture(autouse=True)
def _owners_open_under_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The conversation database's owner opens it under this test's data folder."""
    live = {(tmp_path / "data" / "conversation_files.db").resolve()}
    monkeypatch.setattr(owned_database_optimization, "_live_databases", lambda: live)


def test_the_live_database_is_the_one_the_backend_opens():
    configured = config.data_db or owned_database_optimization.live_data_dir() / "conversation_files.db"

    assert _ASK_THE_OWNER() == {Path(configured).resolve()}


def test_markdown_report_renders_real_values_not_placeholders(tmp_path: Path):
    applier = MemoryOptimizationApplier(project_root=tmp_path)
    report_data = {
        "timestamp": "2026-01-01T00:00:00",
        "summary": {"total_optimizations": 2},
        "optimizations_applied": [
            {
                "type": "log_analysis",
                "description": "Reviewed logging verbosity across all services.",
            }
        ],
        "recommendations": ["Enable log rotation for autobot_backend.log."],
    }

    markdown = applier._generate_markdown_report(report_data)

    assert not _LEFTOVER_PLACEHOLDER_RE.search(markdown), (
        "Report contains an un-substituted {identifier} placeholder -- "
        "a triple-quoted string is missing its f prefix"
    )
    assert "**Date:** 2026-01-01T00:00:00" in markdown
    assert "**Total Optimizations:** 2" in markdown
    assert "### Log Analysis" in markdown
    assert "**Description:** Reviewed logging verbosity across all services." in markdown
    assert "Enable log rotation for autobot_backend.log." in markdown


# ---------------------------------------------------------------------------
# What is opened, the safety copy, and failure (#23791)
# ---------------------------------------------------------------------------

_BIG = 6 * 1024 * 1024  # over the script's 5 MB threshold


def _database(path: Path, journal_mode: str = "WAL") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"PRAGMA journal_mode = {journal_mode}")
        conn.execute("CREATE TABLE t (name TEXT, filler BLOB)")
        conn.execute("INSERT INTO t VALUES ('first', zeroblob(?))", (_BIG,))
        conn.commit()
    return path


def _names(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [row[0] for row in conn.execute("SELECT name FROM t ORDER BY name")]


def _journal_mode(path: Path) -> str:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA journal_mode").fetchone()[0]


def test_the_secrets_store_and_chromadb_files_are_never_opened(tmp_path: Path):
    data = tmp_path / "data"
    kept = [_database(data / "secrets.db"), _database(data / "chromadb" / "chroma.sqlite3")]
    for name in ("secrets.json", "chromadb/segment/index.json"):
        kept.append(data / name)
        kept[-1].parent.mkdir(parents=True, exist_ok=True)
        kept[-1].write_text('"' + "x" * _BIG + '"', encoding="utf-8")
    (data / "conversation_files.db").symlink_to(data / "secrets.db")
    before = [path.read_bytes() for path in kept]
    real_open, real_connect, opened = builtins.open, sqlite3.connect, []

    def spy_open(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    def spy_connect(database, *args, **kwargs):
        opened.append(str(database))
        return real_connect(database, *args, **kwargs)

    with patch("builtins.open", spy_open), patch("sqlite3.connect", spy_connect):
        MemoryOptimizationApplier(project_root=tmp_path).optimize_large_data_files()

    assert opened == []
    assert [path.read_bytes() for path in kept] == before


def _count(path: Path, query: str) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(query).fetchone()[0]


def test_an_owned_database_is_optimized_and_no_copy_is_left(tmp_path: Path):
    db = _database(tmp_path / "data" / "conversation_files.db")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO t VALUES ('dropped', zeroblob(?))", (_BIG,))
        conn.commit()
        conn.execute("DELETE FROM t WHERE name = 'dropped'")
        conn.commit()
    statistics = "SELECT count(*) FROM sqlite_master WHERE name = 'sqlite_stat1'"
    assert _count(db, "PRAGMA freelist_count") > 0 and _count(db, statistics) == 0

    MemoryOptimizationApplier(project_root=tmp_path).optimize_large_data_files()

    assert _count(db, "PRAGMA freelist_count") == 0 and _count(db, statistics) == 1
    assert _journal_mode(db) == "wal"
    assert _names(db) == ["first"]
    assert not list(db.parent.glob("*.backup"))


def _spoil_then_fail(conn: sqlite3.Connection) -> None:
    """Stand in for the pragma step: change the database for good, then fail."""
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("DELETE FROM t")
    conn.commit()
    raise sqlite3.OperationalError("disk I/O error")


def _run_failing(project_root: Path) -> None:
    """Run the applier's data step with its last statement set failing."""
    with patch("autobot_shared.sqlite_connection.apply_sqlite_pragmas", _spoil_then_fail):
        with patch.object(owned_database_optimization, "apply_sqlite_pragmas", _spoil_then_fail):
            MemoryOptimizationApplier(project_root=project_root).optimize_large_data_files()


def test_the_safety_copy_holds_rows_that_are_not_checkpointed(tmp_path: Path):
    db = _database(tmp_path / "source" / "conversation_files.db", "WAL")
    left = tmp_path / "data" / "conversation_files.db"
    left.parent.mkdir()
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute("INSERT INTO t VALUES ('second', x'00')")
        writer.commit()
        # The row is in the -wal file only: take the pair while the writer still holds it.
        for suffix in ("", "-wal"):
            shutil.copy2(f"{db}{suffix}", f"{left}{suffix}")

    _run_failing(tmp_path)

    (copy,) = left.parent.glob("*.backup")
    assert _names(copy) == ["first", "second"]


def test_a_failure_restores_the_original_and_names_the_copy(tmp_path: Path, caplog):
    db = _database(tmp_path / "data" / "conversation_files.db")

    _run_failing(tmp_path)

    (copy,) = db.parent.glob("*.backup")
    assert str(copy) in caplog.text and "restored" in caplog.text
    assert _names(db) == ["first"]
    assert _journal_mode(db) == "wal"


def test_a_database_in_use_is_left_unchanged(tmp_path: Path):
    db = _database(tmp_path / "data" / "conversation_files.db")
    before = db.read_bytes()
    real_connect = sqlite3.connect
    with closing(real_connect(db)) as holder:
        holder.execute("BEGIN EXCLUSIVE")
        with patch("sqlite3.connect", lambda database, **kwargs: real_connect(database, timeout=0, **kwargs)):
            with pytest.raises(owned_database_optimization.DatabaseOptimizationError, match="not changed"):
                owned_database_optimization.optimize_owned_database(db)

    assert db.read_bytes() == before


def test_a_database_an_idle_connection_has_open_is_left_unchanged(tmp_path: Path):
    db = _database(tmp_path / "data" / "conversation_files.db")
    real_connect = sqlite3.connect
    with closing(real_connect(db)) as idle:
        idle.execute("SELECT count(*) FROM t").fetchall()
        with patch("sqlite3.connect", lambda database, **kwargs: real_connect(database, timeout=0, **kwargs)):
            with pytest.raises(owned_database_optimization.DatabaseOptimizationError, match="not changed"):
                owned_database_optimization.optimize_owned_database(db)

    assert not list(db.parent.glob("*.backup"))


def test_a_database_that_is_not_in_wal_mode_is_left_unchanged(tmp_path: Path):
    db = _database(tmp_path / "data" / "conversation_files.db", "DELETE")
    before = db.read_bytes()

    with pytest.raises(owned_database_optimization.DatabaseOptimizationError, match="not in WAL mode"):
        owned_database_optimization.optimize_owned_database(db)

    assert db.read_bytes() == before


@pytest.mark.parametrize("failing_check, message", [(1, "safety copy failed"), (2, "restored")])
def test_a_failed_integrity_check_keeps_the_copy(tmp_path: Path, failing_check: int, message: str):
    db = _database(tmp_path / "data" / "conversation_files.db")
    answers = [True, True]
    answers[failing_check - 1] = False

    with patch.object(owned_database_optimization, "_is_intact", side_effect=answers):
        with pytest.raises(owned_database_optimization.DatabaseOptimizationError, match=message):
            owned_database_optimization.optimize_owned_database(db)

    assert len(list(db.parent.glob("*.backup"))) == 1
    assert _names(db) == ["first"]


def test_a_copy_left_by_an_earlier_run_is_reported_and_kept(tmp_path: Path, caplog):
    db = _database(tmp_path / "data" / "conversation_files.db")
    left = db.with_name(f"{db.name}.backup")
    left.write_bytes(b"earlier")

    owned_database_optimization.optimize_owned_database(db)

    assert str(left) in caplog.text
    assert left.read_bytes() == b"earlier"


def test_a_copy_that_cannot_be_removed_is_reported_as_the_same_error(tmp_path: Path):
    db = _database(tmp_path / "data" / "conversation_files.db")

    with patch.object(Path, "unlink", side_effect=PermissionError("denied")):
        with pytest.raises(owned_database_optimization.DatabaseOptimizationError, match="was optimized"):
            owned_database_optimization.optimize_owned_database(db)


@pytest.mark.parametrize("place", ["data/transcriber.db", "data/old/conversation_files.db"])
def test_a_database_that_is_not_where_its_owner_opens_it_is_left_unchanged(tmp_path: Path, place: str):
    db = _database(tmp_path / place)
    before = db.read_bytes()

    MemoryOptimizationApplier(project_root=tmp_path).optimize_large_data_files()

    assert not owned_database_optimization.may_change(db)
    assert db.read_bytes() == before


def test_a_link_that_leads_out_of_the_data_folder_is_not_read(tmp_path: Path):
    outside = tmp_path / "elsewhere" / "notes.json"
    outside.parent.mkdir()
    outside.write_text("{}", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "notes.json").symlink_to(outside)

    assert not owned_database_optimization.may_read(tmp_path / "data" / "notes.json", tmp_path / "data")


def test_by_default_it_scans_the_folder_the_backend_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert MemoryOptimizationApplier(project_root=tmp_path).data_dir == tmp_path / "data"

    monkeypatch.setattr("autobot_shared.runtime_data_paths.REDIRECT", None)

    root = owned_database_optimization.repo_root_bootstrap.REPO_ROOT
    assert MemoryOptimizationApplier().data_dir == root / "autobot-backend" / "data"
