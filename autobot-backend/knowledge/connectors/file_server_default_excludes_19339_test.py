# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""FileServerConnector default excludes: canonical skip dirs and minified files (#19339)."""

from pathlib import Path

import pytest

from knowledge.connectors.file_server import FileServerConnector
from knowledge.connectors.models import ConnectorConfig


def _connector(base: Path, **extra) -> FileServerConnector:
    config = {"base_path": str(base), "include_patterns": ["*.py", "*.js"], **extra}
    return FileServerConnector(
        ConnectorConfig(connector_id="fs-19339", connector_type="file_server", name="fs", config=config)
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in (
        "keep.py",
        "pkg/app.py",
        "node_modules/dep.js",
        "pkg/dist/bundle.js",
        ".worktrees/wt/copy.py",
        "web/app.min.js",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x = 1\n", encoding="utf-8")
    return tmp_path


def _scanned_rel(connector: FileServerConnector, base: Path) -> set[str]:
    """What the connector's own scan returns, relative to *base* -- not a re-implementation of it."""
    return {str(Path(source.path).relative_to(base)) for source in connector._scan_files_sync()}


def test_default_excludes_skip_canonical_dirs_and_minified_files(tree: Path) -> None:
    assert _scanned_rel(_connector(tree), tree) == {"keep.py", "pkg/app.py"}


def test_an_explicit_exclude_list_replaces_the_defaults(tree: Path) -> None:
    got = _scanned_rel(_connector(tree, exclude_patterns=["pkg/*"]), tree)
    assert "node_modules/dep.js" in got and "web/app.min.js" in got and "pkg/app.py" not in got


def test_default_discovery_covers_the_canonical_text_extensions(tmp_path: Path) -> None:
    """With no include_patterns, every TEXT_FILE_EXTENSIONS file is discovered, not a 6-suffix subset."""
    from utils.file_types import TEXT_FILE_EXTENSIONS

    for name in ("guide.rst", "conf.yaml", "view.tsx", "notes.md"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    config = ConnectorConfig(
        connector_id="fs-19339", connector_type="file_server", name="fs", config={"base_path": str(tmp_path)}
    )
    got = _scanned_rel(FileServerConnector(config), tmp_path)
    assert {".rst", ".yaml", ".tsx"} <= TEXT_FILE_EXTENSIONS
    assert got == {"guide.rst", "conf.yaml", "view.tsx", "notes.md"}


def test_a_secret_named_file_is_never_discovered(tmp_path: Path) -> None:
    """Default discovery reads every text suffix, so secret-shaped names are excluded by name (#19339)."""
    planted = ("credentials.json", "secrets.toml", "conf/.env.local", "service-account-key.json", "key.json")
    for name in (*planted, "notes.md", "tokenizer.py", "key-concepts.md"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    config = ConnectorConfig(
        connector_id="fs-19339", connector_type="file_server", name="fs", config={"base_path": str(tmp_path)}
    )
    assert _scanned_rel(FileServerConnector(config), tmp_path) == {"notes.md", "tokenizer.py", "key-concepts.md"}
    explicit = _connector(tmp_path, include_patterns=["*"], exclude_patterns=[])
    assert "credentials.json" not in _scanned_rel(explicit, tmp_path)  # an explicit list does not lift it


def test_default_discovery_matches_suffix_case_insensitively_but_explicit_patterns_do_not(tmp_path: Path) -> None:
    """Defaults use the reader's lowercase-suffix rule; explicit include_patterns stay case-sensitive (#19915)."""
    (tmp_path / "guide.RST").write_text("x\n", encoding="utf-8")
    (tmp_path / "README.MD").write_text("x\n", encoding="utf-8")
    default = ConnectorConfig(
        connector_id="fs-19915", connector_type="file_server", name="fs", config={"base_path": str(tmp_path)}
    )
    assert _scanned_rel(FileServerConnector(default), tmp_path) == {"guide.RST", "README.MD"}
    assert _scanned_rel(_connector(tmp_path, include_patterns=["*.rst"]), tmp_path) == set()


def _saved(base: Path, *, top: dict | None = None, **config) -> FileServerConnector:
    """A connector whose patterns arrive the way the API stores them: top-level and/or in ``config`` (#22442)."""
    cfg = ConnectorConfig(
        connector_id="fs-22442",
        connector_type="file_server",
        name="fs",
        config={"base_path": str(base), **config},
        **(top or {}),
    )
    return FileServerConnector(cfg)


def test_top_level_saved_patterns_are_applied(tree: Path) -> None:
    got = _scanned_rel(_saved(tree, top={"include_patterns": ["keep.*"]}), tree)
    assert got == {"keep.py"}


def test_top_level_wins_over_config_patterns(tree: Path) -> None:
    connector = _saved(tree, top={"include_patterns": ["keep.*"]}, include_patterns=["pkg/*"])
    assert _scanned_rel(connector, tree) == {"keep.py"}


def test_config_patterns_are_still_honoured_when_top_level_is_empty(tree: Path) -> None:
    connector = _saved(tree, top={"include_patterns": []}, include_patterns=["pkg/*"])
    assert _scanned_rel(connector, tree) == {"pkg/app.py"}


@pytest.mark.parametrize("unset", [[], ["", "  "], [" "]])
def test_an_empty_or_blank_top_level_list_means_the_defaults(tmp_path: Path, unset) -> None:
    """An empty GUI field reaches the connector as a top-level list: it is "unset", never an override (#22442)."""
    (tmp_path / "guide.rst").write_text("x\n", encoding="utf-8")
    (tmp_path / "image.png").write_text("x\n", encoding="utf-8")
    connector = _saved(tmp_path, top={"include_patterns": unset, "exclude_patterns": unset})
    assert _scanned_rel(connector, tmp_path) == {"guide.rst"}


def test_a_config_include_list_that_is_empty_includes_every_file(tmp_path: Path) -> None:
    """config.config include_patterns=[] keeps its raw meaning: all files (a .png is indexed)."""
    (tmp_path / "image.png").write_text("x\n", encoding="utf-8")
    (tmp_path / "guide.rst").write_text("x\n", encoding="utf-8")
    got = _scanned_rel(_saved(tmp_path, include_patterns=[]), tmp_path)
    assert got == {"image.png", "guide.rst"}


def test_a_blank_entry_next_to_a_real_pattern_is_dropped(tree: Path) -> None:
    got = _scanned_rel(_saved(tree, include_patterns=["", "keep.*", "  "]), tree)
    assert got == {"keep.py"}


@pytest.mark.parametrize("everything", ["**", "*"])
def test_a_double_star_pattern_includes_every_file(tmp_path: Path, everything: str) -> None:
    for rel in ("a.png", "deep/er/b.bin", "c.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="utf-8")
    got = _scanned_rel(_saved(tmp_path, include_patterns=[everything]), tmp_path)
    assert got == {"a.png", "deep/er/b.bin", "c.md"}


def test_exclude_semantics_for_empty_lists(tree: Path) -> None:
    """A top-level [] keeps the defaults; a config.config [] excludes nothing (no SKIP_DIRS, no *.min.*)."""
    defaults = {"keep.py", "pkg/app.py"}
    assert _scanned_rel(_saved(tree, top={"exclude_patterns": []}), tree) == defaults
    everything = _scanned_rel(_saved(tree, exclude_patterns=[], include_patterns=["*"]), tree)
    assert {"node_modules/dep.js", "web/app.min.js", ".worktrees/wt/copy.py"} <= everything


def test_a_saved_top_level_exclude_list_replaces_the_defaults(tree: Path) -> None:
    got = _scanned_rel(_saved(tree, top={"exclude_patterns": ["pkg/*"]}), tree)
    assert "node_modules/dep.js" in got and "web/app.min.js" in got and "pkg/app.py" not in got
