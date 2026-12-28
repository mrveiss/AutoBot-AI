# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Scope cases of the #23531 guard from the #23622 review: which class, helper or binding a name means, and which
classes and functions the runner really reaches. Each rule has a fire control and a pass control."""

from __future__ import annotations

import textwrap

from testkit.stub_vacuity import find_vacuous_usage

_TABLE = {
    "stubpkg.reg": {
        "all_mock": False,
        "mock_attrs": ["Registry"],
        "own_attrs": ["Registry"],
        "catch_all": False,
        "real_dir": None,
        "delegated_real": [],
    }
}
_HEAD = "import sys\nimport pytest\n\n"
_POP = "sys.modules.pop('stubpkg.reg', None)\n"
_TOP = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
_LOCAL = "from stubpkg.reg import Registry\nassert Registry().ok\n"


def _def(header: str, body: str) -> str:
    return f"{header}:\n{textwrap.indent(body, '    ')}\n"


def _flagged(source: str) -> bool:
    found = find_vacuous_usage(_HEAD + source, _TABLE)
    assert {hit[1:] for hit in found} <= {("stubpkg.reg", "Registry")}
    return bool(found)


_HOOK = _def("def setup_method(self)", _POP)
_TEST_A = _def("def test_a(self)", _LOCAL)
_CACHE = _def("class Cache", _def("def reset(self)", _POP))


def test_a_base_name_means_the_class_visible_where_the_subclass_is_defined() -> None:
    hooked, plain = _def("class Base", _HOOK), _def("class Base", "pass")
    test = _def("class TestA(Base)", _TEST_A)
    assert _flagged(plain + _def("class _Holder", hooked) + test)
    assert not _flagged(hooked + _def("class _Holder", plain) + test)
    nested = _def("def _factory()", plain + _def("class TestZ(Base)", "pass"))
    assert not _flagged(_def("class Base", _TEST_A) + _def("class TestB(Base)", _HOOK) + nested)


def test_a_comprehension_or_lambda_name_shadows_the_outer_one() -> None:
    head = _CACHE + "obj = Cache()\n"
    for shadowing in ("[obj.reset() for obj in mocks]\n", "(lambda obj: obj.reset())(mock)\n"):
        assert _flagged(head + shadowing + _TOP), shadowing
    assert not _flagged(head + "[obj.reset() for _ in mocks]\n" + _TOP)
    drop = _def("def _drop()", _POP)
    assert _flagged(drop + "[_drop() for _drop in mocks]\n" + _TOP)
    assert not _flagged(drop + "[_drop() for _ in mocks]\n" + _TOP)


def test_an_uncalled_helper_the_runner_never_reaches_adds_no_host() -> None:
    load = _def("def _load()", _LOCAL)
    hooked = _def("class TestB", _HOOK + _def("def test_b(self)", "_load()"))
    assert not _flagged(load + hooked + _def("def _unused()", "_load()"))
    assert _flagged(load + hooked + _def("def test_x()", "_load()"))


def test_an_override_does_not_run_the_inherited_import() -> None:
    base = _def("class Base", _TEST_A) + _def("class TestB(Base)", _HOOK)
    override = _def("def test_a(self)", "pass")
    assert not _flagged(base + _def("class TestC(Base)", override))
    assert _flagged(base + _def("class TestC(Base)", "pass"))
    through_super = _def("def test_a(self)", "super().test_a()")
    assert _flagged(base + _def("class TestC(Base)", through_super))


def test_a_mark_on_the_subclass_requests_the_fixture_for_an_inherited_import() -> None:
    fixture = "@pytest.fixture\n" + _def("def _fresh()", _POP)
    base = fixture + _def("class Base", _TEST_A)
    mark = "@pytest.mark.usefixtures('_fresh')\n"
    assert not _flagged(base + mark + _def("class TestB(Base)", "pass"))
    assert _flagged(base + _def("class TestB(Base)", "pass") + mark + _def("class TestC", "pass"))


def test_a_setup_hook_nested_in_a_function_never_runs() -> None:
    test = _def("def test_x()", _LOCAL)
    hook = _def("def setup_function()", _POP)
    assert _flagged(_def("def _factory()", hook) + test)
    assert not _flagged(hook + test)


def test_a_function_local_import_def_or_class_shadows_the_outer_name() -> None:
    for binding in ("from other import Cache", "def Cache():\n    pass", "class Cache:\n    pass"):
        assert _flagged(_CACHE + _def("def _drop()", binding + "\nCache.reset()") + "_drop()\n" + _TOP), binding
    assert not _flagged(_CACHE + _def("def _drop()", "Cache.reset()") + "_drop()\n" + _TOP)
    head = "from stubpkg.reg import Registry\n\n"
    body = "assert Registry().ok\n"
    assert not _flagged(head + _def("def test_x()", "from real.mod import Registry\n" + body))
    assert _flagged(head + _def("def test_x()", body))


def test_a_self_attribute_holding_a_same_file_instance_reaches_its_methods() -> None:
    racer = _def("class Racer", _def("def race(self, factory)", "assert factory()"))
    run = _def("def test_a(self)", "self.racer.race(Registry)")
    for value, expected in (("Racer()", True), ("mock", False)):
        setup = _def("def setup_method(self)", f"self.racer = {value}")
        source = "from stubpkg.reg import Registry\n" + racer + _def("class TestA", setup + run)
        assert _flagged(source) is expected, value
    for value, expected in (("Cache()", False), ("mock", True)):
        setup = _def("def setup_method(self)", f"self.cache = {value}\nself.cache.reset()")
        assert _flagged(_CACHE + _def("class TestA", setup + _TEST_A)) is expected, value


def test_super_reaches_the_popping_method_of_a_base() -> None:
    base = _def("class Base", _def("def drop(self)", _POP))
    for call, expected in (("super().drop()", False), ("other.drop()", True)):
        hook = _def("def setup_method(self)", call)
        assert _flagged(base + _def("class TestB(Base)", hook + _TEST_A)) is expected, call


_IMPORT = "from stubpkg.reg import Registry\nfrom unittest.mock import patch\n\n"
_CHECK = "assert Registry().ok\n"
_SCRIPT = "Registry.return_value = 1\n"


def test_a_configuration_in_another_test_does_not_exempt() -> None:
    forms = ("patch.object(Registry, 'load').start()\n", "monkeypatch.setattr(Registry, 'load', id)\n", _SCRIPT)
    for form in forms:
        other = _def("def test_other(monkeypatch)", form)
        assert _flagged(_IMPORT + other + _def("def test_x()", _CHECK)), form
        assert not _flagged(_IMPORT + _def("def test_x(monkeypatch)", form + _CHECK)), form


def test_a_fixture_or_setup_configuration_exempts_only_the_tests_it_runs_for() -> None:
    test = _def("def test_x()", _CHECK)
    fixture = "@pytest.fixture\n" + _def("def _scripted()", _SCRIPT)
    assert _flagged(_IMPORT + fixture + test)
    assert not _flagged(_IMPORT + fixture + _def("def test_x(_scripted)", _CHECK))
    assert not _flagged(_IMPORT + fixture + "@pytest.mark.usefixtures('_scripted')\n" + test)
    assert not _flagged(_IMPORT + fixture.replace("fixture", "fixture(autouse=True)") + test)
    assert not _flagged(_IMPORT + _def("def setup_module()", _SCRIPT) + test)
    method = _def("def test_a(self)", _CHECK)
    scripted = _def("class TestA", _def("def setup_method(self)", _SCRIPT) + method)
    assert not _flagged(_IMPORT + scripted)
    assert _flagged(_IMPORT + scripted + _def("class TestB", method))
    patched = "@patch.object(Registry, 'load')\n" + _def("class TestA", method)
    assert not _flagged(_IMPORT + patched)
    assert _flagged(_IMPORT + patched + _def("class TestB", method))


def test_a_helper_needs_a_configuration_from_every_test_that_reaches_it() -> None:
    helpers = _def("def _script()", _SCRIPT) + _def("def _check()", _CHECK)
    scripted = _def("def test_a()", "_script()\n_check()")
    assert not _flagged(_IMPORT + helpers + scripted)
    assert _flagged(_IMPORT + helpers + scripted + _def("def test_b()", "_check()"))


def test_setup_function_runs_only_for_module_level_tests() -> None:
    pop, script = _def("def setup_function()", _POP), _def("def setup_function()", _SCRIPT)
    in_class = _def("class TestA", _TEST_A)
    assert _flagged(pop + in_class)
    assert not _flagged(pop + _def("def test_x()", _LOCAL))
    assert _flagged(_IMPORT + script + _def("class TestA", _def("def test_a(self)", _CHECK)))
    assert not _flagged(_IMPORT + script + _def("def test_x()", _CHECK))


_FIXTURE = "@pytest.fixture\n"
_METHOD = _def("def test_a(self)", _CHECK)


def test_an_overridden_hook_or_template_helper_does_not_serve_the_override() -> None:
    script, template = _def("def setup_method(self)", _SCRIPT), _def("def setup_method(self)", "self._arrange()")
    cases = (
        (script, "setup_method"),
        (template + _def("def _arrange(self)", _SCRIPT), "_arrange"),
    )
    for body, name in cases:
        base = _IMPORT + _def("class TestA", body + _METHOD)
        for override, expected in (("pass", True), (f"super().{name}()", False)):
            child = _def("class TestB(TestA)", _def(f"def {name}(self)", override))
            assert _flagged(base + child) is expected, (name, override)
    base = _def("class TestA", _HOOK + _TEST_A)
    for override, expected in (("pass", True), ("super().setup_method()", False)):
        child = _def("class TestB(TestA)", _def("def setup_method(self)", override))
        assert _flagged(base + child) is expected, override


def test_a_class_fixture_shadows_the_module_fixture_of_its_name() -> None:
    module = _IMPORT + _FIXTURE + _def("def _scripted()", _SCRIPT)
    test = _def("def test_a(self, _scripted)", _CHECK)
    for params, expected in (("self", True), ("self, _scripted", False)):
        override = _FIXTURE + _def(f"def _scripted({params})", "pass")
        assert _flagged(module + _def("class TestA", override + test)) is expected, params


def test_a_unittest_hook_runs_only_on_a_test_case() -> None:
    body = _def("def setUp(self)", _SCRIPT) + _METHOD
    assert _flagged(_IMPORT + _def("class TestA", body))
    assert not _flagged(_IMPORT + _def("class TestA(unittest.TestCase)", body))
    assert _flagged(_IMPORT + _def("class TestA", _def("def setup(self)", _SCRIPT) + _METHOD))


def test_a_decorator_configures_only_the_test_it_is_on() -> None:
    patched = "@patch.object(Registry, 'load')\n"
    bare = _def("def test_x()", _CHECK)
    assert _flagged(_IMPORT + patched + _def("def test_other(m)", "pass") + bare)
    assert not _flagged(_IMPORT + patched + _def("def test_x(m)", _CHECK))


def test_a_chained_fixture_and_a_class_pytestmark_configure_only_their_tests() -> None:
    fixture = _IMPORT + _FIXTURE + _def("def _scripted()", _SCRIPT)
    chained = fixture + _FIXTURE + _def("def _outer(_scripted)", "pass")
    assert not _flagged(chained + _def("def test_x(_outer)", _CHECK))
    assert _flagged(chained + _def("def test_x()", _CHECK))
    marked = _def("class TestA", "pytestmark = [pytest.mark.usefixtures('_scripted')]\n" + _METHOD)
    assert not _flagged(fixture + marked)
    assert _flagged(fixture + marked + _def("class TestB", _METHOD))


def test_a_global_in_a_nested_scope_does_not_unbind_the_enclosing_import() -> None:
    local, check = "from stubpkg.reg import Registry\n", "assert Registry().ok\n"
    for header in ("def unrelated()", "class Unrelated"):
        nested = _def(header, "global Registry")
        assert _flagged(_def("def test_x()", local + nested + check)), header
        real = _def("def test_x()", "from real.mod import Registry\n" + nested + check)
        assert not _flagged(local + real), header
    load = _def("def load()", "nonlocal Registry\n" + local)
    assert _flagged(_def("def test_x(Registry)", load + "load()\n" + check))


def test_a_class_name_means_the_definition_above_the_line_that_names_it() -> None:
    hooked, plain = _def("class Base", _HOOK), _def("class Base", "pass")
    test = _def("class TestA(Base)", _TEST_A)
    assert _flagged(plain + test + hooked)
    assert not _flagged(hooked + test + plain)
    racer = _def("class Racer", _def("def race(self, factory)", "assert factory()"))
    run = _def("def test_x()", "Racer().race(Registry)")
    assert _flagged("from stubpkg.reg import Registry\n" + run + racer)


def test_a_function_reads_the_last_definition_of_a_class_outside_it() -> None:
    passing = _def("class Racer", _def("def race(self, factory)", "pass"))
    asserting = _def("class Racer", _def("def race(self, factory)", "assert factory()"))
    imported = "from stubpkg.reg import Registry\n"
    run = _def("def test_x()", "Racer().race(Registry)")
    assert _flagged(imported + passing + run + asserting)
    assert not _flagged(imported + asserting + run + passing)


def test_a_nonlocal_lands_in_the_nearest_function_that_binds_the_name() -> None:
    load = _def("def load()", "nonlocal Registry\nfrom stubpkg.reg import Registry\n") + "load()\n"
    check = "mid()\nassert Registry().ok\n"
    assert _flagged(_def("def test_x(Registry)", _def("def mid()", load) + check))
    assert not _flagged(_def("def test_x(Registry)", _def("def mid()", "Registry = None\n" + load) + check))


def test_a_global_reads_past_the_local_of_an_enclosing_function() -> None:
    stub, real = "from stubpkg.reg import Registry\n", "from real.mod import Registry\n"
    inner = _def("def inner()", "global Registry\nassert Registry().ok\n") + "inner()\n"
    assert _flagged(stub + _def("def test_x()", real + inner))
    assert not _flagged(real + _def("def test_x()", stub + inner))
