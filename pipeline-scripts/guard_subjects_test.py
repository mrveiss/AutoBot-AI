# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Tests for the guard-subject declaration parser, the walker ban and the path resolver (#22586)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard_subjects as gs  # noqa: E402
import guard_subjects_report as report  # noqa: E402

ALL = frozenset(gs.SUBJECT_ROOTS)


def _write(root: Path, name: str, text: str) -> str:
    path = root / "repo_tests" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text


class TestParser:
    def test_no_declaration_is_global(self):
        assert gs.parse_subjects("x = 1\n") is None

    def test_a_tuple_and_a_list_declare(self):
        assert gs.parse_subjects('SUBJECTS = ("frontend", "slm")\n') == ("frontend", "slm")
        assert gs.parse_subjects('SUBJECTS = ["backend"]\n') == ("backend",)

    @pytest.mark.parametrize(
        "source",
        [
            "SUBJECTS = ()\n",
            'SUBJECTS = ("nope",)\n',
            'SUBJECTS = ("slm", "slm")\n',
            "SUBJECTS = some_call()\n",
            'SUBJECTS = ("slm",)\nSUBJECTS = ("backend",)\n',
            "SUBJECTS = (1,)\n",
        ],
    )
    def test_a_malformed_declaration_is_an_error(self, source):
        with pytest.raises(gs.SubjectError):
            gs.parse_subjects(source)


class TestWalkerBan:
    @pytest.mark.parametrize(
        "body",
        [
            "list(ROOT.rglob('*.py'))",
            "os.walk(root)",
            "subprocess.run(['git', 'ls-files'])",
            "repo_root().iterdir()",
            "p.glob('**/*.vue')",
            "os.scandir(base)",
            "os.listdir(base)",
            "subprocess.run(['git', '-C', d, 'grep', 'x'])",
            "subprocess.run('git grep x', shell=True)",
            "p.glob(pattern)",
        ],
    )
    def test_each_walk_shape_is_detected(self, body):
        assert gs.walks_repo(f"def t():\n    {body}\n")

    def test_a_literal_glob_without_a_double_star_is_not_a_walk(self):
        assert not gs.walks_repo("def t():\n    p.glob('*.vue')\n")

    @pytest.mark.parametrize(
        "source",
        [
            "import ast\nfor n in ast.walk(tree):\n    pass\n",
            "import ast as _ast\nfor n in _ast.walk(tree):\n    pass\n",
            "from ast import walk\nfor n in walk(tree):\n    pass\n",
            "from ast import walk as w\nfor n in w(tree):\n    pass\n",
        ],
    )
    def test_ast_walk_is_not_a_filesystem_walk(self, source):
        assert not gs.walks_repo(source)

    @pytest.mark.parametrize(
        "source",
        [
            "import os\nfor r in os.walk(top):\n    pass\n",
            "from os import walk\nfor r in walk(top):\n    pass\n",
            "import ast\nfor r in unknown.walk(top):\n    pass\n",
            "from pathlib import Path\nfor r in Path(top).walk():\n    pass\n",
            "for n in ast.walk(tree):\n    pass\n",
            "import os\nfrom ast import walk\nwalk = os.walk\nfor r in walk(top):\n    pass\n",
            "from os import walk\nfrom ast import walk\nfor r in walk(top):\n    pass\n",
            "from pathlib import Path\nast = Path(root)\nfor r in ast.walk():\n    pass\n",
            "import ast as _ast\n_ast = Path(root)\nfor r in _ast.walk():\n    pass\n",
            "import ast\nmatch x:\n    case Path() as ast:\n        ast.walk()\n",
        ],
    )
    def test_a_filesystem_or_unresolvable_walk_is_a_walk(self, source):
        assert gs.walks_repo(source)

    def test_a_docstring_naming_a_walk_is_not_a_walk(self):
        assert not gs.walks_repo('"""uses rglob and ls-files"""\n')

    def test_a_walker_cannot_declare(self, tmp_path):
        source = _write(
            tmp_path, "w_test.py", 'SUBJECTS = ("frontend",)\nX = "autobot-frontend/src"\nlist(R.rglob("*"))\n'
        )
        assert any("walks" in p for p in gs.declaration_problems(tmp_path, source))

    def test_a_walking_helper_taints_the_importer(self, tmp_path):
        _write(tmp_path, "_h.py", "def f(r):\n    return list(r.rglob('*'))\n")
        source = _write(
            tmp_path, "m_test.py", 'from repo_tests import _h\nSUBJECTS = ("frontend",)\nX = "autobot-frontend/src"\n'
        )
        assert any("helper repo_tests._h walks" in p for p in gs.declaration_problems(tmp_path, source))


class TestDeclarationAcceptance:
    def test_a_frontend_only_reader_is_accepted(self, tmp_path):
        source = _write(tmp_path, "ok_test.py", 'SUBJECTS = ("frontend",)\nP = root / "autobot-frontend" / "src"\n')
        assert gs.declaration_problems(tmp_path, source) == []

    def test_naming_another_subject_is_rejected(self, tmp_path):
        source = _write(
            tmp_path, "m_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\nB = "autobot-backend/x"\n'
        )
        assert any("backend" in p for p in gs.declaration_problems(tmp_path, source))

    def test_declaring_a_tree_it_never_names_is_rejected(self, tmp_path):
        source = _write(tmp_path, "m_test.py", 'SUBJECTS = ("slm",)\nA = "x"\n')
        assert any("never names" in p for p in gs.declaration_problems(tmp_path, source))

    def test_a_helper_naming_another_subject_is_rejected(self, tmp_path):
        _write(tmp_path, "_h.py", 'T = "autobot-slm-backend/x"\n')
        source = _write(
            tmp_path, "m_test.py", 'from repo_tests._h import T\nSUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\n'
        )
        assert any("slm" in p for p in gs.declaration_problems(tmp_path, source))

    def test_a_generator_constant_naming_backend_is_seen_22805(self, tmp_path):
        """A path-loaded generator whose constant names a backend file makes a frontend-only tag dishonest (#22805)."""
        gen = tmp_path / "autobot-infrastructure" / "shared" / "scripts" / "gen_x.py"
        gen.parent.mkdir(parents=True)
        gen.write_text('SCHEMA = "autobot-backend/api/schema.py"\ndef f():\n    return "autobot-slm-backend/y"\n')
        source = _write(
            tmp_path,
            "m_test.py",
            'SUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\nG = load(root / "gen_x.py")\n',
        )
        problems = gs.declaration_problems(tmp_path, source)
        assert any("backend" in p and "does not declare" in p for p in problems)
        assert not any("slm" in p for p in problems), "only module-level constants count, not every literal"

    def test_an_autobot_shared_constant_naming_backend_is_seen_22805(self, tmp_path):
        mod = tmp_path / "autobot_shared" / "paths_x.py"
        mod.parent.mkdir(parents=True)
        mod.write_text('ROOT = "autobot-backend/config"\n')
        text = 'SUBJECTS = ("frontend",)\nA = "autobot-frontend"\nfrom autobot_shared.paths_x import ROOT\n'
        source = _write(tmp_path, "m_test.py", text)
        assert any("backend" in p and "does not declare" in p for p in gs.declaration_problems(tmp_path, source))

    def test_an_imported_backend_module_names_backend_by_location_22805(self, tmp_path):
        mod = tmp_path / "autobot-backend" / "api" / "files.py"
        mod.parent.mkdir(parents=True)
        mod.write_text("router = 1\n")
        source = _write(
            tmp_path, "m_test.py", 'SUBJECTS = ("backend",)\nA = "autobot-backend"\nfrom api.files import router\n'
        )
        assert gs.declaration_problems(tmp_path, source) == []
        source = _write(
            tmp_path, "n_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-frontend"\nfrom api.files import r\n'
        )
        assert any("backend" in p for p in gs.declaration_problems(tmp_path, source))

    def test_a_package_init_constant_naming_backend_is_seen_22805(self, tmp_path):
        init = tmp_path / "tools" / "pkgx" / "__init__.py"
        init.parent.mkdir(parents=True)
        init.write_text('ROOT = "autobot-backend/config"\n')
        text = 'SUBJECTS = ("frontend",)\nA = "autobot-frontend"\nfrom tools.pkgx import ROOT\n'
        source = _write(tmp_path, "m_test.py", text)
        assert any("backend" in p and "does not declare" in p for p in gs.declaration_problems(tmp_path, source))

    def test_an_absolute_path_literal_outside_the_repo_is_not_followed_22805(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        outside = tmp_path / "outside_x.py"
        outside.write_text('ROOT = "autobot-backend/config"\n')
        head = 'SUBJECTS = ("frontend",)\nA = "autobot-frontend"\n'
        text = head + f'G = load("{outside}")\nH = load("../outside_x.py")\n'
        source = _write(repo, "m_test.py", text)
        assert gs.script_closure(repo, [source]) == {}
        assert gs.declaration_problems(repo, source) == []

    def test_a_repo_root_named_with_percent_escape_still_follows_files_22805(self, tmp_path):
        repo = tmp_path / "a%41b"
        gen = repo / "autobot-infrastructure" / "shared" / "scripts" / "gen_x.py"
        gen.parent.mkdir(parents=True)
        gen.write_text('SCHEMA = "autobot-backend/api/schema.py"\n', encoding="utf-8")
        head = 'SUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\n'
        source = _write(repo, "m_test.py", head + 'G = load(root / "gen_x.py")\n')
        assert gs.script_closure(repo, [source]) != {}
        assert any("backend" in p and "does not declare" in p for p in gs.declaration_problems(repo, source))

    def test_an_undeclared_module_has_no_problems(self, tmp_path):
        source = _write(tmp_path, "g_test.py", "list(R.rglob('*'))\n")
        assert gs.declaration_problems(tmp_path, source) == []


class TestResolver:
    def test_the_backend_and_slm_roots_are_the_preboard_roots(self):
        from preboard_guard_lane import OWN_TEST_ROOTS, SLM_ROOT

        assert gs.SUBJECT_ROOTS["backend"] == tuple(OWN_TEST_ROOTS)
        assert gs.SUBJECT_ROOTS["slm"] == (SLM_ROOT,)

    @pytest.mark.parametrize(
        ("paths", "expected"),
        [
            (["autobot-frontend/src/a.vue"], {"frontend"}),
            (["autobot-slm-frontend/src/a.ts"], {"frontend"}),
            (["autobot-backend/api/x.py"], {"backend"}),
            (["autobot-tts-worker/x.py"], {"backend"}),
            (["autobot-slm-backend/api/x.py"], {"slm"}),
            (["autobot-backend/a.py", "autobot-slm-backend/b.py"], {"backend", "slm"}),
            (["libs/autobot-ui/src/x.ts"], {"backend", "frontend"}),
        ],
    )
    def test_a_claimed_change_selects_its_subjects(self, paths, expected):
        assert gs.resolve_guard_subjects(paths) == (frozenset(expected), False)

    @pytest.mark.parametrize(
        "paths",
        [
            [],
            ["autobot_shared/x.py"],
            [".github/workflows/ci.yml"],
            ["pytest.ini"],
            ["repo_tests/x_test.py"],
            ["autobot-frontend/package.json"],
            ["autobot-backend/requirements.txt"],
            ["autobot-slm-backend/ansible/roles/a.yml"],
            ["unheard-of/file.txt"],
            ["autobot-frontend/src/a.vue", "unheard-of/file.txt"],
        ],
    )
    def test_anything_unclaimed_selects_everything(self, paths):
        assert gs.resolve_guard_subjects(paths) == (ALL, True)

    def test_a_prefix_lookalike_is_not_claimed(self):
        assert gs.subjects_for_path("autobot-backend-extra/x.py") == frozenset()

    def test_module_runs(self):
        assert gs.module_runs(None, frozenset())
        assert gs.module_runs(("frontend",), frozenset({"frontend"}))
        assert not gs.module_runs(("frontend",), frozenset({"backend"}))


class TestReport:
    def _repo(self, root: Path) -> None:
        _write(root, "fe_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\n')
        _write(root, "plain_test.py", "x = 1\n")
        (root / ".test_durations").write_text(json.dumps({"repo_tests/fe_test.py::t": 2.5}), encoding="utf-8")

    def test_a_plan_without_a_base_runs_everything_and_skips_nothing(self, tmp_path):
        self._repo(tmp_path)
        plan = report.guard_subject_plan(tmp_path, "", "", "")
        assert plan["everything"] and plan["would_skip"] == [] and plan["declared_modules"] == 1

    def test_a_backend_only_change_would_skip_the_frontend_module(self, tmp_path, monkeypatch):
        self._repo(tmp_path)
        monkeypatch.setattr(report, "pr_changed_paths_for_subjects", lambda *_: ["autobot-backend/x.py"])
        plan = report.guard_subject_plan(tmp_path, "b", "h", "")
        assert plan["would_skip"] == ["repo_tests/fe_test.py"] and plan["would_skip_seconds"] == 2.5
        assert plan["everything"] is False
        assert "| 2.5 / 2.5 |" in report.guard_plan_summary(plan)

    def test_without_a_durations_file_the_seconds_are_unknown_not_zero(self, tmp_path, monkeypatch):
        """#22743: the file comes from a cache this job does not restore; a cold read must not print 0.0 / 0.0."""
        self._repo(tmp_path)
        (tmp_path / ".test_durations").unlink()
        monkeypatch.setattr(report, "pr_changed_paths_for_subjects", lambda *_: ["autobot-backend/x.py"])
        plan = report.guard_subject_plan(tmp_path, "b", "h", "")
        assert plan["would_skip"] == ["repo_tests/fe_test.py"], "the skip decision must not depend on durations"
        assert plan["would_skip_seconds"] is None and plan["total_guard_seconds"] is None
        summary = report.guard_plan_summary(plan)
        assert "unknown (.test_durations not restored in this job)" in summary and "0.0 / 0.0" not in summary

    def test_an_empty_durations_file_is_unknown_too(self, tmp_path):
        """A file that records no timings is no measurement either: unknown, not 0.0."""
        self._repo(tmp_path)
        (tmp_path / ".test_durations").write_text("{}", encoding="utf-8")
        plan = report.guard_subject_plan(tmp_path, "", "", "")
        assert plan["would_skip_seconds"] is None and plan["total_guard_seconds"] is None

    def test_the_full_label_skips_nothing(self, tmp_path, monkeypatch):
        self._repo(tmp_path)
        monkeypatch.setattr(report, "pr_changed_paths_for_subjects", lambda *_: ["autobot-backend/x.py"])
        assert report.guard_subject_plan(tmp_path, "b", "h", "ci:full")["would_skip"] == []

    def test_a_rejected_declaration_is_reported_not_skipped(self, tmp_path, monkeypatch):
        _write(tmp_path, "bad_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-backend/x"\n')
        monkeypatch.setattr(report, "pr_changed_paths_for_subjects", lambda *_: ["autobot-backend/x.py"])
        plan = report.guard_subject_plan(tmp_path, "b", "h", "")
        assert "repo_tests/bad_test.py" in plan["rejected_declarations"] and plan["would_skip"] == []

    def test_a_nested_and_a_test_prefixed_module_are_swept_and_guarded(self, tmp_path):
        _write(tmp_path, "sub/deep_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-backend/x"\n')
        _write(tmp_path, "test_lead.py", "x = 1\n")
        names = [p.relative_to(tmp_path).as_posix() for p in gs.guard_modules(tmp_path)]
        assert names == ["repo_tests/sub/deep_test.py", "repo_tests/test_lead.py"]
        assert "repo_tests/sub/deep_test.py" in report.guard_subject_plan(tmp_path, "", "", "")["rejected_declarations"]


class TestFrontendOnly:
    """#22584 phase 2: a frontend-only pull request runs only the frontend-subject guards."""

    def _repo(self, root: Path) -> None:
        _write(root, "fe_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-frontend/src"\n')
        _write(root, "be_test.py", 'SUBJECTS = ("backend",)\nA = "autobot-backend"\n')
        _write(root, "plain_test.py", "x = 1\n")
        _write(root, "bad_test.py", 'SUBJECTS = ("frontend",)\nA = "autobot-backend/x"\n')

    def _plan(self, tmp_path, monkeypatch, paths, labels=""):
        self._repo(tmp_path)
        monkeypatch.setattr(report, "pr_changed_paths_for_subjects", lambda *_: paths)
        return report.guard_subject_plan(tmp_path, "b", "h", labels)

    def test_all_frontend_paths_are_frontend_only(self, tmp_path, monkeypatch):
        paths = ["autobot-frontend/src/a.vue", "autobot-slm-frontend/src/b.ts", "autobot-frontend/src/c.ts"]
        assert report.is_frontend_only(self._plan(tmp_path, monkeypatch, paths), "main")

    def test_a_kit_path_is_not_frontend_only_because_libs_is_also_a_backend_root(self, tmp_path, monkeypatch):
        plan = self._plan(tmp_path, monkeypatch, ["autobot-frontend/src/a.vue", "libs/autobot-ui/c.ts"])
        assert plan["selected_subjects"] == ["backend", "frontend"]
        assert not report.is_frontend_only(plan, "main")

    def test_the_frontend_selection_keeps_frontend_and_untagged_guards(self, tmp_path):
        self._repo(tmp_path)
        assert report.modules_for_subject(tmp_path, "frontend") == [
            "repo_tests/bad_test.py",  # a rejected declaration is untagged: it runs (fail closed)
            "repo_tests/fe_test.py",
            "repo_tests/plain_test.py",  # untagged = global: it always runs
        ]

    def test_a_backend_tagged_guard_is_left_out(self, tmp_path):
        self._repo(tmp_path)
        assert "repo_tests/be_test.py" not in report.modules_for_subject(tmp_path, "frontend")

    @pytest.mark.parametrize(
        "paths",
        [
            ["autobot-frontend/src/a.vue", "autobot-backend/x.py"],
            ["autobot-backend/x.py"],
            ["autobot-frontend/src/a.vue", ".github/workflows/ci.yml"],
            ["autobot-frontend/package.json"],
            ["autobot-frontend/vite.config.ts"],
            [],
        ],
    )
    def test_mixed_backend_unclaimed_or_empty_changes_run_the_full_suite(self, tmp_path, monkeypatch, paths):
        assert not report.is_frontend_only(self._plan(tmp_path, monkeypatch, paths), "main")

    def test_the_full_label_forces_the_full_suite(self, tmp_path, monkeypatch):
        plan = self._plan(tmp_path, monkeypatch, ["autobot-frontend/src/a.vue"], labels="ci:full")
        assert not report.is_frontend_only(plan, "main")

    def test_a_run_without_a_base_is_never_frontend_only(self, tmp_path):
        self._repo(tmp_path)
        assert not report.is_frontend_only(report.guard_subject_plan(tmp_path, "", "", ""), "main")

    @pytest.mark.parametrize("base_ref", ["release", ""])
    def test_a_base_other_than_main_runs_the_full_suite(self, tmp_path, monkeypatch, base_ref):
        plan = self._plan(tmp_path, monkeypatch, ["autobot-frontend/src/a.vue"])
        assert not report.is_frontend_only(plan, base_ref)

    def test_the_github_output_names_the_verdict(self, tmp_path, monkeypatch):
        out = tmp_path / "out"
        report.write_frontend_only_output(str(out), True)
        report.write_frontend_only_output(str(out), False)
        assert out.read_text(encoding="utf-8").splitlines() == ["frontend_only=true", "frontend_only=false"]
