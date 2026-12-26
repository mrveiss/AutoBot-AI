# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The chat-data isolation fixture and the data-tree session guard (#22259)."""

import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from autobot_shared.isolated_git import git, isolated_git_env, make_repo
from autobot_shared.paths import scrubbed_git_env
from testkit import data_tree_isolation as dti

_ROOT = Path(dti.__file__).resolve().parent.parent.parent


def _chat_base():
    return importlib.import_module("chat_history.base")


@pytest.mark.parametrize("cwd", [_ROOT, _ROOT / "autobot-backend"])
def test_paths_under_tmp_path_whatever_the_cwd(monkeypatch, tmp_path, cwd):
    monkeypatch.chdir(cwd)
    mgr = _chat_base().ChatHistoryBase(history_file=None, use_redis=False)
    assert Path(mgr._get_chats_directory()) == tmp_path / "chats"
    assert Path(mgr.history_file) == tmp_path / "data" / "chat_history.json"
    assert Path(mgr.history_file).parent.is_dir()


def test_a_store_imported_after_the_fixture_ran_is_isolated(monkeypatch, tmp_path):
    """The fixture patches the sources, so a module first imported inside the test is covered too."""
    import chat_history

    monkeypatch.setattr(chat_history, "base", chat_history.base)  # restores the package attribute
    monkeypatch.delitem(sys.modules, "chat_history.base")
    fresh = importlib.import_module("chat_history.base")
    assert sys.modules["chat_history.base"] is fresh  # executed now, after the fixture
    assert Path(fresh.ChatHistoryBase(use_redis=False)._get_chats_directory()) == tmp_path / "chats"


def test_terminal_logger_relative_dir_goes_under_tmp_path(tmp_path):
    from autobot_logging.terminal_logger import TerminalLogger

    assert TerminalLogger().data_dir == tmp_path / "data" / "chats"
    assert TerminalLogger(data_dir="other/dir").data_dir == tmp_path / "other" / "dir"


def test_terminal_logger_absolute_dir_is_left_alone(tmp_path):
    from autobot_logging.terminal_logger import TerminalLogger

    target = tmp_path / "elsewhere"
    assert TerminalLogger(data_dir=str(target)).data_dir == target


def test_override_replaces_only_the_chat_paths():
    def original(self, key, default=None):
        return {"data": {"keep": 1, "chats_directory": "x"}, "other": 7}.get(key, default)

    get = dti._overriding_get(original, {"chats_directory": "c"})
    assert get(None, "data") == {"keep": 1, "chats_directory": "c"}
    assert get(None, "other") == 7
    assert get(None, "missing", "dflt") == "dflt"


def test_override_without_a_data_section_still_overrides():
    get = dti._overriding_get(lambda self, key, default=None: default, {"chats_directory": "c"})
    assert get(None, "data", None) == {"chats_directory": "c"}


def test_pytest_output_paths_returns_the_resolved_junitxml_path(tmp_path):
    cfg = SimpleNamespace(option=SimpleNamespace(xmlpath="out/r.xml"), invocation_params=SimpleNamespace(dir=tmp_path))
    assert dti.pytest_output_paths(cfg) == frozenset({(tmp_path / "out" / "r.xml").resolve()})
    cfg.option.xmlpath = None
    assert dti.pytest_output_paths(cfg) == frozenset()


def test_pytest_output_paths_covers_directories_created_for_junitxml_under_a_tree(tmp_path):
    tree = tmp_path / "data"
    cfg = SimpleNamespace(
        option=SimpleNamespace(xmlpath="data/reports/run.xml"), invocation_params=SimpleNamespace(dir=tmp_path)
    )
    found = dti.pytest_output_paths(cfg, trees=(tree,))
    assert found == frozenset({(tree / "reports" / "run.xml").resolve(), (tree / "reports").resolve()})


def test_overriding_get_nested_overrides_only_the_chat_keys():
    def original(self, path, default=None):
        return {"data.other": 5}.get(path, default)

    get = dti._overriding_get_nested(original, {"chat_history_file": "h", "chats_directory": "c"})
    assert get(None, "data.chat_history_file") == "h"
    assert get(None, "data.chats_directory") == "c"
    assert get(None, "data.other") == 5
    assert get(None, "misc.chats_directory", "dflt") == "dflt"


def test_overriding_get_nested_takes_the_keys_as_a_sequence():
    """``ConfigManager.get_nested`` does since #23759; a chat path asked for that way is isolated too."""
    get = dti._overriding_get_nested(lambda self, path, default=None: (path, default), {"chats_directory": "c"})
    assert get(None, ("data", "chats_directory")) == "c"
    assert get(None, ("environments", "eu.staging"), 1) == (("environments", "eu.staging"), 1)


def test_runtime_data_dir_returns_default_unless_redirected(monkeypatch, tmp_path):
    from autobot_shared import runtime_data_paths as rdp

    monkeypatch.setattr(rdp, "REDIRECT", None)
    assert rdp.runtime_data_dir(Path("data")) == Path("data")
    monkeypatch.setattr(rdp, "REDIRECT", tmp_path)
    assert rdp.runtime_data_dir(Path("data")) == tmp_path


def test_snapshot_reports_new_and_changed_files(tmp_path):
    tree = tmp_path / "data"
    tree.mkdir()
    (tree / "s-alice_chat.json").write_text("{}", encoding="utf-8")
    before = dti.snapshot_data_trees((tree,))
    (tree / "s-alice_chat.json").write_text('{"stale": true}', encoding="utf-8")
    (tree / "sub").mkdir()
    (tree / "sub" / "new.json").write_text("{}", encoding="utf-8")
    after = dti.snapshot_data_trees((tree,))
    findings = dti.diff_states({"fs": before, "git": frozenset()}, {"fs": after, "git": frozenset()})
    assert findings == [
        f"new: {tree / 'sub'}",
        f"new: {tree / 'sub' / 'new.json'}",
        f"changed: {tree / 's-alice_chat.json'}",
    ]


def test_missing_tree_is_empty(tmp_path):
    assert dti.snapshot_data_trees((tmp_path / "absent",)) == {}


def test_git_unavailable_is_a_finding():
    state = {"fs": {}, "git": None}
    assert any("git status unavailable" in f for f in dti.diff_states(state, state))


def test_new_untracked_entry_is_a_finding():
    findings = dti.diff_states({"fs": {}, "git": frozenset()}, {"fs": {}, "git": frozenset({"?? a.txt"})})
    assert findings == ["git status: ?? a.txt"]


def test_modified_tracked_entry_is_a_finding():
    before = {"fs": {}, "git": frozenset({" M a.py"})}
    after = {"fs": {}, "git": frozenset({" M a.py", " M b.py", "MM c.py"})}
    assert dti.diff_states(before, after) == ["git status:  M b.py", "git status: MM c.py"]  # sorted


def test_git_status_entries_outside_a_repo_is_none(monkeypatch, tmp_path):
    """GIT_CEILING_DIRECTORIES stops git's upward search at ``tmp_path``, whatever encloses the temp dir."""
    ceiling = {**scrubbed_git_env(), "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)}
    monkeypatch.setattr(dti, "scrubbed_git_env", lambda: ceiling)
    assert dti.git_status_entries(tmp_path) is None


def test_git_status_entries_reports_untracked_and_modified(tmp_path):
    make_repo(tmp_path)
    (tmp_path / "t.txt").write_text("1", encoding="utf-8")
    git(tmp_path, "add", "t.txt")
    git(tmp_path, "commit", "-qm", "i")
    (tmp_path / "t.txt").write_text("2", encoding="utf-8")
    (tmp_path / "x.txt").write_text("x", encoding="utf-8")
    assert dti.git_status_entries(tmp_path) == {" M t.txt", "?? x.txt"}


def test_git_status_entries_unquotes_spaces_non_ascii_and_renames(tmp_path):
    make_repo(tmp_path)
    (tmp_path / "old.txt").write_text("1", encoding="utf-8")
    git(tmp_path, "add", "old.txt")
    git(tmp_path, "commit", "-qm", "i")
    git(tmp_path, "mv", "old.txt", "new name.txt")
    (tmp_path / "report dir").mkdir()
    (tmp_path / "report dir" / "junit \u00e9.xml").write_text("x", encoding="utf-8")
    assert dti.git_status_entries(tmp_path) == {"R  new name.txt", "?? report dir/junit \u00e9.xml"}
    ignored = frozenset({(tmp_path / "report dir" / "junit \u00e9.xml").resolve()})
    assert dti.git_status_entries(tmp_path, ignored) == {"R  new name.txt"}


def test_workers_are_not_the_controller():
    assert dti._is_controller(object()) is True
    assert dti._is_controller(SimpleNamespace(workerinput={})) is False


def _fake_config(stash, **extra):
    """The slice of ``pytest.Config`` the guard reads: stash, ``option.xmlpath``, ``invocation_params.dir``."""
    return SimpleNamespace(
        stash=stash, option=SimpleNamespace(xmlpath=None), invocation_params=SimpleNamespace(dir="."), **extra
    )


def _session(before=None):
    stash = pytest.Stash()
    if before is not None:
        stash[dti._SNAPSHOT_KEY] = before
    pm = SimpleNamespace(get_plugin=lambda name: None)
    return SimpleNamespace(config=_fake_config(stash, pluginmanager=pm), exitstatus=pytest.ExitCode.OK)


def _finish(monkeypatch, session, after):
    monkeypatch.setattr(dti, "capture_state", lambda *a, **k: after)
    dti._DataTreeGuard().pytest_sessionfinish(session, 0)
    return session.exitstatus


_CLEAN = {"fs": {"/d": ("d",)}, "git": frozenset()}


def test_finish_passes_on_an_unchanged_state(monkeypatch):
    assert _finish(monkeypatch, _session(_CLEAN), _CLEAN) == pytest.ExitCode.OK


def test_finish_fails_on_a_leaked_file(monkeypatch, capsys):
    after = {"fs": {**_CLEAN["fs"], "/d/leak.json": ("f", 1, 2)}, "git": frozenset()}
    assert _finish(monkeypatch, _session(_CLEAN), after) == pytest.ExitCode.TESTS_FAILED
    assert "new: /d/leak.json" in capsys.readouterr().err


def test_finish_fails_on_a_rewritten_file(monkeypatch, capsys):
    before = {"fs": {"/d/s-alice_chat.json": ("f", 1, 2)}, "git": frozenset()}
    after = {"fs": {"/d/s-alice_chat.json": ("f", 9, 40)}, "git": frozenset()}
    assert _finish(monkeypatch, _session(before), after) == pytest.ExitCode.TESTS_FAILED
    assert "changed: /d/s-alice_chat.json" in capsys.readouterr().err


def test_finish_fails_loudly_without_a_start_snapshot(monkeypatch, capsys):
    assert _finish(monkeypatch, _session(None), _CLEAN) == pytest.ExitCode.TESTS_FAILED
    assert "no start-of-session snapshot" in capsys.readouterr().err


def _plugin_manager(plugins):
    """A pluginmanager that, like pytest's, remembers names and rejects a repeated one."""

    def register(plugin, name):
        if name in plugins:
            raise ValueError(f"Plugin name already registered: {name}")
        plugins[name] = plugin

    return SimpleNamespace(register=register, get_plugin=plugins.get)


def test_register_twice_on_one_config_registers_each_plugin_once(monkeypatch):
    monkeypatch.setattr(dti, "capture_state", lambda *a, **k: _CLEAN)
    plugins = {}
    controller = _fake_config(pytest.Stash(), pluginmanager=_plugin_manager(plugins))
    dti.register_data_tree_guard(controller)
    first = dict(plugins)
    dti.register_data_tree_guard(controller)
    assert sorted(plugins) == ["data-tree-attribution", "data-tree-guard"]
    assert plugins == first


def test_register_gives_workers_only_the_attribution_and_the_controller_both(monkeypatch):
    monkeypatch.setattr(dti, "capture_state", lambda *a, **k: _CLEAN)
    plugins = {}
    pm = _plugin_manager(plugins)
    worker = _fake_config(pytest.Stash(), workerinput={}, pluginmanager=pm)
    dti.register_data_tree_guard(worker)
    assert list(plugins) == ["data-tree-attribution"]
    assert list(plugins) == ["data-tree-attribution"]
    plugins.clear()  # the controller is a separate process: its own pluginmanager
    controller = _fake_config(pytest.Stash(), pluginmanager=pm)
    dti.register_data_tree_guard(controller)
    assert controller.stash[dti._SNAPSHOT_KEY] == _CLEAN
    assert isinstance(plugins["data-tree-guard"], dti._DataTreeGuard)


def _attribution(monkeypatch, listings, workeroutput=None):
    """An attribution whose successive tree listings are ``listings`` (the first is the start of session)."""
    queue = iter(listings)
    monkeypatch.setattr(dti, "_list_paths", lambda *a, **k: frozenset(next(queue)))
    config = SimpleNamespace(**({"workeroutput": workeroutput} if workeroutput is not None else {}))
    return dti._Attribution(config)


def test_attribution_names_the_first_test_after_which_a_path_appeared(monkeypatch):
    attr = _attribution(monkeypatch, [{"/d"}, {"/d"}, {"/d", "/d/a.db"}, {"/d", "/d/a.db", "/d/b"}])
    attr._scan("t::one")
    attr._scan("t::two")
    attr._scan("t::three")
    assert attr.first_seen == {"/d/a.db": "t::two", "/d/b": "t::three"}


_GONE = "mtime unavailable: path no longer exists"


def test_annotate_findings_only_decorates_new_and_changed_paths():
    out = dti.annotate_findings(
        ["new: /d/a.db", "new: /d/x", "changed: /d/a.db", "git status: ?? /d/a"], {"/d/a.db": "t::two"}
    )
    assert out == [f"new: /d/a.db (first seen after t::two; {_GONE})", f"new: /d/x ({_GONE})",
                   f"changed: /d/a.db ({_GONE})", "git status: ?? /d/a"]  # fmt: skip


def test_window_labels_read_as_windows_not_tests():
    out = dti.annotate_findings(["new: /a", "new: /b"], {"/a": "<collection>", "/b": "<session end>"})
    assert out == [f"new: /a (appeared before the first test; {_GONE})",
                   f"new: /b (appeared after the last scanned test, or in a crashed worker; {_GONE})"]  # fmt: skip


def _stamped(tmp_path, mtime_ns):
    path = tmp_path / "leak.pem"
    path.write_text("x", encoding="utf-8")
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return str(path)


def test_the_window_holding_the_mtime_is_named_across_workers(tmp_path):
    windows = [["t::a", "gw0", 100_000_000_000, 200_000_000_000], ["t::b", "gw1", 150_000_000_000, 250_000_000_000]]
    path = _stamped(tmp_path, 160_000_000_000)
    note = dti.windows_mod.describe_writer(path, windows)
    assert "written during t::a [gw0], t::b [gw1]" in note


def test_a_write_in_no_window_is_reported_as_outside_with_the_last_test_to_end(tmp_path):
    windows = [["t::a", "gw0", 100_000_000_000, 200_000_000_000], ["t::b", "gw1", 100_000_000_000, 210_000_000_000]]
    note = dti.windows_mod.describe_writer(_stamped(tmp_path, 300_000_000_000), windows)
    assert "outside any test window" in note and "t::b [gw1] ended 90.000s earlier" in note


def test_a_window_is_recorded_per_test_with_the_worker_id():
    windows: list = []
    dti.windows_mod.record_window(
        windows, "t::a", dti.windows_mod.worker_id(SimpleNamespace(workerinput={"workerid": "gw3"})), 1
    )
    assert windows[0][:3] == ["t::a", "gw3", 1] and windows[0][3] >= 1
    assert dti.windows_mod.worker_id(SimpleNamespace()) == "main"


def test_a_worker_ships_its_map_and_windows_and_the_controller_merges_them(monkeypatch):
    out: dict = {}
    worker = _attribution(monkeypatch, [set(), {"/d/a"}], workeroutput=out)
    worker.windows.append(["t::a", "gw0", 1, 2])
    worker.pytest_sessionfinish(None, 0)
    assert out["data_tree_first_seen"] == {"/d/a": "<session end>"}
    controller = _attribution(monkeypatch, [set()])
    controller.pytest_testnodedown(SimpleNamespace(workeroutput=out), None)
    assert controller.first_seen == {"/d/a": "<session end>"}
    assert controller.windows == [["t::a", "gw0", 1, 2]]


_INNER_CONFTEST = """
import functools, os
from pathlib import Path
from testkit import data_tree_isolation as dti

def pytest_configure(config):
    tree = Path(os.environ["INNER_TREE"])
    dti.capture_state = functools.partial(dti.capture_state, (tree,), tree.parent)
    real = dti._list_paths
    dti._list_paths = lambda trees=(tree,): real(trees)
    dti.register_data_tree_guard(config)
"""


def _inner_run(tmp_path, body, *extra_args):
    """Run a real inner pytest (own rootdir, own conftest) that registers the guard; return the process."""
    tree = tmp_path / "work" / "data"
    tree.mkdir(parents=True)
    paths = f"{_ROOT / 'autobot-backend'}:{_ROOT}"
    env = {**isolated_git_env(), "INNER_TREE": str(tree), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": paths}
    env.pop("PYTEST_ADDOPTS", None)  # the child runs only its explicit arguments, not the outer run's selection
    make_repo(tree.parent)
    (tree.parent / "conftest.py").write_text(_INNER_CONFTEST, encoding="utf-8")
    (tree.parent / "test_inner.py").write_text(body, encoding="utf-8")
    return subprocess.run(  # nosec B603 -- fixed argv, throwaway project in tmp_path
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(tree.parent), *extra_args],
        cwd=tree.parent, env=env, capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip


def test_pytest_dispatches_the_guard_and_fails_the_session_on_a_leak(tmp_path):
    leak = "import os\n\ndef test_leaks():\n    open(os.environ['INNER_TREE'] + '/leak.json', 'w').write('{}')\n"
    done = _inner_run(tmp_path, leak)
    assert "1 passed" in done.stdout  # the test itself passes; only the guard can fail the run
    assert done.returncode != 0
    assert "tests changed the repo" in done.stderr and "leak.json" in done.stderr


def test_leak_is_attributed_to_the_test_without_xdist(tmp_path):
    """Covers the runtime_teardown wiring and that the xdist-only hook registers with xdist disabled."""
    leak = "import os\n\ndef test_leaks():\n    open(os.environ['INNER_TREE'] + '/leak.json', 'w').write('{}')\n"
    done = _inner_run(tmp_path, leak, "-p", "no:xdist")
    assert "PluginValidationError" not in done.stderr
    assert "leak.json" in done.stderr and "first seen after test_inner.py::test_leaks;" in done.stderr
    assert "written during test_inner.py::test_leaks [main]" in done.stderr


def test_pytest_dispatches_the_guard_and_a_clean_run_exits_zero(tmp_path):
    done = _inner_run(tmp_path, "def test_clean():\n    assert True\n")
    assert done.returncode == 0, done.stderr
