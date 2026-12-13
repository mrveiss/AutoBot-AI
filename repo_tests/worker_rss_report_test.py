# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Session-level cover for the per-module worker RSS report (#23021).

Each test runs a real child pytest session against a scratch repo, because the section is printed in
``pytest_terminal_summary`` and the xdist merge happens on the controller.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

_REPO_ROOT = repo_root()
_TIMEOUT = 120
_TITLE = "worker memory: top modules by RSS growth"

_CONFTEST = f"""
import sys
sys.path.insert(0, {str(_REPO_ROOT)!r})
pytest_plugins = ["repo_tests.worker_rss_report"]
"""

_HOG = """
_KEEP = []


def test_hog():
    _KEEP.append(bytearray(120 * 1024 * 1024))
    _KEEP[-1][::4096] = b"x" * len(_KEEP[-1][::4096])
"""

_SMALL = """
def test_small():
    assert True
"""

_CRASH = """
import os


def test_crash():
    os._exit(9)
"""


def _scratch(tmp_path: Path, **modules: str) -> Path:
    (tmp_path / "conftest.py").write_text(_CONFTEST, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -p no:randomly\n", encoding="utf-8")
    for name, body in modules.items():
        (tmp_path / f"{name}.py").write_text(textwrap.dedent(body), encoding="utf-8")
    return tmp_path


def _run(cwd: Path, *opts: str, **env: str) -> subprocess.CompletedProcess:
    full_env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", RUNNER_TEMP=str(cwd), **env)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", *opts],
        cwd=str(cwd),
        env=full_env,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )


def _section_lines(out: str) -> list[str]:
    after = out.split(_TITLE, 1)[1]
    return [line for line in after.splitlines() if "\t" in line]


def test_summary_section_prints_worker_module_growth_and_peak(tmp_path):
    result = _run(_scratch(tmp_path, test_hog=_HOG, test_small=_SMALL))
    assert result.returncode == 0, result.stdout
    assert _TITLE in result.stdout
    row = next(line for line in _section_lines(result.stdout) if "test_hog.py" in line)
    worker, module, growth, peak = row.split("\t")
    assert (worker, module) == ("master", "test_hog.py")
    assert growth.startswith("+") and growth.endswith(" MB") and peak.startswith("worker peak ")


def test_rows_are_ordered_by_growth_and_capped_by_the_env_constant(tmp_path):
    scratch = _scratch(tmp_path, test_a_small=_SMALL, test_b_hog=_HOG)
    result = _run(scratch, "-p", "no:xdist", AUTOBOT_WORKER_RSS_TOP_N="1")
    rows = _section_lines(result.stdout)
    assert len(rows) == 1 and "test_b_hog.py" in rows[0], result.stdout
    both = _run(scratch, "-p", "no:xdist", AUTOBOT_WORKER_RSS_TOP_N="5")
    grown = [float(r.split("\t")[2].strip("+ MB")) for r in _section_lines(both.stdout)]
    assert grown == sorted(grown, reverse=True) and len(grown) == 2, both.stdout


def test_xdist_workers_merge_into_one_section(tmp_path):
    pytest.importorskip("xdist")
    scratch = _scratch(tmp_path, test_hog=_HOG, test_small=_SMALL)
    result = _run(scratch, "-n", "2", "-p", "xdist", "--dist", "loadfile")
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert out.count(_TITLE) == 1
    workers = {line.split("\t")[0] for line in _section_lines(out)}
    assert workers and all(w.startswith("gw") for w in workers), out
    assert any("test_hog.py" in line for line in _section_lines(out))


def test_crashed_worker_last_lines_are_printed(tmp_path):
    pytest.importorskip("xdist")
    scratch = _scratch(tmp_path, test_crash=_CRASH)
    result = _run(scratch, "-n", "1", "-p", "xdist", "--max-worker-restart=0")
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "CRASHED, last report lines" in out, out
    assert '"running": "test_crash.py"' in out, out
    assert not list(tmp_path.glob("autobot-worker-rss-*.jsonl"))


def test_repeat_visits_to_one_module_sum_their_growth(monkeypatch):
    from repo_tests import worker_rss_report as rss

    samples = iter([(10.0, 10.0), (15.0, 15.0), (15.0, 15.0), (22.0, 22.0), (22.0, 22.0)])
    current = {}
    monkeypatch.setattr(rss, "_peak_mb", lambda: current["s"][0])
    monkeypatch.setattr(rss, "_current_mb", lambda: current["s"][1])
    monkeypatch.setitem(rss._SAMPLER, "path", None)
    monkeypatch.setitem(rss._SAMPLER, "module", None)
    monkeypatch.setitem(rss._SAMPLER, "start", (0.0, 0.0))
    monkeypatch.setattr(rss, "_MODULE_GROWTH", {})
    # visit a (+5), visit b, visit a again (+7): a must total 12, not 7
    for module in ("a", "b", "a", None):
        current["s"] = next(samples)
        rss._boundary(module)
    assert rss._MODULE_GROWTH["a"][0] == pytest.approx(12.0)


def _child_constants(**env: str) -> list[str]:
    code = "from repo_tests import worker_rss_report as r; print(r.WORKER_RSS_TOP_N, r.WORKER_RSS_CRASH_TAIL)"
    full = dict(os.environ, PYTHONPATH=str(_REPO_ROOT), **env)
    out = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(_REPO_ROOT),
        env=full,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.split()


def test_blank_and_garbage_env_values_give_the_defaults():
    assert _child_constants(AUTOBOT_WORKER_RSS_TOP_N="", AUTOBOT_WORKER_RSS_CRASH_TAIL="abc") == ["15", "3"]
    assert _child_constants(AUTOBOT_WORKER_RSS_TOP_N="9999", AUTOBOT_WORKER_RSS_CRASH_TAIL="-4") == ["200", "0"]


def test_unwritable_crash_file_still_publishes_workeroutput_rows(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from repo_tests import worker_rss_report as rss

    monkeypatch.setitem(rss._SAMPLER, "path", tmp_path)  # a directory: open(..., "a") raises OSError
    monkeypatch.setitem(rss._SAMPLER, "module", "m.py")
    monkeypatch.setitem(rss._SAMPLER, "start", (0.0, 0.0))
    monkeypatch.setattr(rss, "_MODULE_GROWTH", {})
    config = SimpleNamespace(workeroutput={})
    rss.pytest_sessionfinish(SimpleNamespace(config=config), 0)
    assert config.workeroutput[rss._OUTPUT_KEY]["top"][0][0] == "m.py"


class _Reporter:
    def __init__(self):
        self.lines: list[str] = []

    def section(self, title, **_kw):
        self.lines.append(title)

    def write_line(self, text, **_kw):
        self.lines.append(text)


def test_controller_with_no_worker_rows_prints_crash_tail_but_no_master_row(monkeypatch):
    from repo_tests import worker_rss_report as rss

    monkeypatch.setitem(rss._SAMPLER, "controller", True)
    monkeypatch.setattr(rss, "_MERGED_ROWS", [])
    monkeypatch.setattr(rss, "_MODULE_GROWTH", {"ctl.py": (50.0, 99.0)})
    monkeypatch.setattr(rss, "_CRASHED", {"gw0": ['{"running": "test_crash.py"}']})
    reporter = _Reporter()
    rss.pytest_terminal_summary(reporter, 1)
    text = "\n".join(reporter.lines)
    assert "gw0: CRASHED" in text and "test_crash.py" in text
    assert "master" not in text and "ctl.py" not in text


def test_the_plugin_logs_through_stdlib_not_the_backend_logging_manager():
    """#23021: ``logging_manager`` binds backend ``config``/``services``; the plugin must stay clear of it."""
    from repo_tests import worker_rss_report as rss

    assert isinstance(rss.logger, logging.Logger)
    assert "get_logger" not in vars(rss)


class _Cfg:
    def __init__(self, **opts):
        self.opts = opts

    def getoption(self, name, default=None):
        return self.opts.get(name, default)


def test_dist_load_without_tx_is_not_a_controller():
    from repo_tests import worker_rss_report as rss

    assert rss._is_xdist_controller(_Cfg(dist="load", tx=[]), {}) is False


def test_dist_load_with_tx_is_a_controller():
    from repo_tests import worker_rss_report as rss

    assert rss._is_xdist_controller(_Cfg(dist="load", tx=["popen"]), {}) is True


def test_a_worker_is_not_a_controller():
    from repo_tests import worker_rss_report as rss

    assert rss._is_xdist_controller(_Cfg(dist="load", tx=["popen"]), {"workerid": "gw0"}) is False


def test_crash_tail_zero_returns_nothing_and_one_returns_the_last_line(monkeypatch, tmp_path):
    from repo_tests import worker_rss_report as rss

    path = tmp_path / "crash.jsonl"
    path.write_text("a\nb\nc\n", encoding="utf-8")
    monkeypatch.setattr(rss, "WORKER_RSS_CRASH_TAIL", 0)
    assert rss._crash_tail_lines(path) == []
    monkeypatch.setattr(rss, "WORKER_RSS_CRASH_TAIL", 1)
    assert rss._crash_tail_lines(path) == ["c"]
