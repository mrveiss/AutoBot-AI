# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The pre-push scan-root record matches every live ``roots=`` declaration (#18808).

A parse of ``declare(`` calls resolved 31 of 90 ``roots=`` sites -- constants, imports and
comprehensions were silently unselected (#19312 review). The record is now computed from the
registry (repo_tests/_reach_roots.py); this pins it, both ways.
"""

from __future__ import annotations

from repo_tests._paths import repo_root
from repo_tests._reach_roots import expected_record
from repo_tests._reach_roots_record import REACH_ROOTS


def test_the_record_matches_every_live_roots_declaration():
    expected = expected_record()
    assert REACH_ROOTS == expected, (
        "repo_tests/_reach_roots_record*.py is out of date. Regenerate it:\n"
        "    python -m repo_tests._reach_roots\n"
        f"missing or changed: {sorted(k for k in expected if REACH_ROOTS.get(k) != expected[k])}; "
        f"stale: {sorted(set(REACH_ROOTS) - set(expected))}"
    )


def test_a_roots_constant_resolves_where_the_call_parse_did_not():
    """Control: `ai_line_single_policy_18430` writes `roots=_ROOTS`, the shape the parse missed."""
    assert "repo_tests/ai_line_single_policy_18430_test.py" in expected_record()


def test_the_hook_reads_the_record_back_exactly():
    """The hook parses the record as data (prepush_selection.declared_roots); a formatter
    rewrapping the file must not change what that parse recovers."""
    from tools.lint.prepush_selection import read_declared_roots  # noqa: PLC0415

    assert read_declared_roots(repo_root()) == REACH_ROOTS


def _size_ceiling() -> int:
    """``MAX_LINES`` read from the size hook itself, so the pin follows the real ceiling."""
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "check_python_file_size", repo_root() / "scripts" / "check_python_file_size.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.MAX_LINES


def test_every_record_file_stays_under_the_size_cap_22983():
    """The record outgrew one file (599 of 600 lines): each shard and the aggregate must fit."""
    from repo_tests._reach_roots import SHARD_GLOB  # noqa: PLC0415

    directory = repo_root() / "repo_tests"
    files = [*sorted(directory.glob(SHARD_GLOB)), directory / "_reach_roots_record.py"]
    assert len(files) >= 2, "the record is sharded: at least one shard plus the aggregate"
    for path in files:
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= _size_ceiling(), f"{path.name}: {lines} lines; raise the shard count, not the cap"


def test_the_shards_add_up_to_what_the_generator_produces_22983():
    from repo_tests._reach_roots import SHARD_GLOB, expected_record, shard  # noqa: PLC0415

    expected = expected_record()
    directory = repo_root() / "repo_tests"
    on_disk = len(list(directory.glob(SHARD_GLOB)))
    assert on_disk == len(shard(expected)), "stale or missing shard: python -m repo_tests._reach_roots"
    merged: dict = {}
    for part in shard(expected):
        assert not set(part) & set(merged), "a key sits in two shards"
        merged.update(part)
    assert merged == expected
    assert REACH_ROOTS == expected
    assert list(REACH_ROOTS) == sorted(REACH_ROOTS), "the aggregate keeps the generator's key order"


def test_a_growing_record_gets_another_shard_not_a_longer_one_22983():
    from repo_tests._reach_roots import SHARD_LINE_BUDGET, shard  # noqa: PLC0415

    big = {f"repo_tests/t{n:05d}_test.py": ("autobot-backend",) for n in range(SHARD_LINE_BUDGET * 3)}
    parts = shard(big)
    assert len(parts) >= 3
    assert all(len(part) <= SHARD_LINE_BUDGET for part in parts)
    assert {k for part in parts for k in part} == set(big)


def test_a_non_digit_suffixed_file_is_not_a_shard_22983(tmp_path, monkeypatch):
    """``_reach_roots_record_notes.py`` matches the glob but is not a shard: the generator must
    not unlink it and the hook must not merge it."""
    from repo_tests import _reach_roots  # noqa: PLC0415

    from tools.lint.prepush_selection import read_declared_roots  # noqa: PLC0415

    monkeypatch.setattr(_reach_roots, "_RECORD_DIR", tmp_path)
    monkeypatch.setattr(_reach_roots, "RECORD", tmp_path / "_reach_roots_record.py")
    stray = tmp_path / "_reach_roots_record_x.py"
    stray.write_text("REACH_ROOTS = {'stray_test.py': ('nowhere',)}\n", encoding="utf-8")
    stale = tmp_path / "_reach_roots_record_7.py"
    stale.write_text("REACH_ROOTS = {}\n", encoding="utf-8")

    _reach_roots.write_record({"a_test.py": ("autobot-backend",)})

    assert stray.exists()
    assert not stale.exists()
    (tmp_path / "repo_tests").mkdir()
    for f in tmp_path.glob("_reach_roots_record_*.py"):
        f.rename(tmp_path / "repo_tests" / f.name)
    assert read_declared_roots(tmp_path) == {"a_test.py": ("autobot-backend",)}
