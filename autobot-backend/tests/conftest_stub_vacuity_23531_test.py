# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A test must not assert over the results of an unconfigured conftest MagicMock stub (#23531).

``autobot-backend/conftest.py`` installs stand-in modules into ``sys.modules`` for the whole session.
``from llm_shared.adapters.registry import AdapterRegistry`` then binds a ``MagicMock``, and an assertion over
mock results (``all(r is first)`` over one ``return_value``) passes without running any real code.

The rule and its limits live in :mod:`testkit.stub_vacuity` (analysis) and :mod:`testkit.stub_table` (the stub
table). Short form: a stub symbol is flagged only when the file CALLS it (itself, or via a same-file helper it is
passed to), the result feeds an ``assert``, and some same-file route to that assert has no configuration of it that
applies (a function nothing in the file calls is its own route; another test's does not count). Importing a mock
name, ``isinstance`` and passing it as a collaborator are not defects. No allowlist: fix an offender by loading the real
module privately (``llm_shared/cache_xxhash_bytes_test.py``) or by scoping the stub.

Determinism: the stub table comes from a fresh interpreter that imports only ``conftest``, so the verdict is the
state conftest produces and does not depend on test collection order.
"""

from __future__ import annotations

import sys
import tempfile
import textwrap
from itertools import islice
from pathlib import Path

import pytest

from autobot_shared.logging_manager import get_logger
from testkit.module_stubs import make_pkg_stub
from testkit.stub_table import is_mock_symbol, load_tables
from testkit.stub_vacuity import find_vacuous_usage, stub_symbols_named

logger = get_logger(__name__)

_BACKEND = Path(__file__).resolve().parents[1]
_SKIP_DIRS = frozenset({".venv", "node_modules", "__pycache__", ".git", "site-packages"})
_MIN_FILES_SCANNED = 2000
_MIN_FILES_RESOLVING_A_STUB = 10
_KNOWN_STUBS = ("llm_shared.adapters.registry", "llm_shared.cache")


_TABLES: dict[tuple[Path, ...], dict] = {}


def _load(scopes: list[tuple[Path, ...]]) -> None:
    """Build the tables not cached yet, all from one interpreter (``testkit.stub_table``)."""
    missing = [s for s in scopes if s not in _TABLES]
    if missing:
        with tempfile.TemporaryDirectory(prefix="stub_table_23531_") as scratch:
            _TABLES.update(load_tables(_BACKEND, Path(scratch), missing))


def _table(scope: tuple[Path, ...]) -> dict:
    """The stand-in table for tests under *scope* (the directory conftests above them). The first miss builds every
    scope the tree has, so the minutes-long conftest import is paid once per run."""
    if scope not in _TABLES:
        _load(sorted({scope, *(_scope(p) for p in _test_files())}, key=str))
    return _TABLES[scope]


def _scope(path: Path) -> tuple[Path, ...]:
    """Directory ``conftest.py`` files pytest runs for a test at *path*, shallowest first (the root one excluded)."""
    dirs = [d for d in path.parents if d != _BACKEND and _BACKEND in d.parents]
    return tuple(c for c in (d / "conftest.py" for d in reversed(dirs)) if c.is_file())


def _offenders(path: Path) -> list[tuple[int, str, str]]:
    """Hits for *path* under the table of its own scope: a directory conftest may add a stand-in the root one has
    not, or real-load one it stubbed, so the root table alone says nothing about such a file."""
    return find_vacuous_usage(path.read_text(encoding="utf-8"), _table(_scope(path)))


def _test_files() -> list[Path]:
    paths = set(_BACKEND.rglob("test_*.py")) | set(_BACKEND.rglob("*_test.py"))
    return sorted(p for p in paths if not _SKIP_DIRS & set(p.relative_to(_BACKEND).parts))


def _entry(mock_attrs=(), own_attrs=(), catch_all=False, real_dir=None, delegated_real=()) -> dict:
    return {
        "all_mock": False,
        "mock_attrs": list(mock_attrs),
        "own_attrs": list({*own_attrs, *mock_attrs}),
        "catch_all": catch_all,
        "real_dir": real_dir,
        "delegated_real": list(delegated_real),
    }


@pytest.fixture
def fake_table(tmp_path: Path) -> dict:
    (tmp_path / "present.py").write_text("", encoding="utf-8")
    return {
        "stubpkg.reg": _entry(mock_attrs=["Registry"], own_attrs=["real_value"]),
        "stubpkg.catch": _entry(own_attrs=["real_value"], catch_all=True),
        "stubpkg.fronted": _entry(catch_all=True, real_dir=str(tmp_path)),
        "stubpkg.whole": {**_entry(), "all_mock": True},
    }


def _hits(source: str, table: dict) -> list[tuple[int, str, str]]:
    return find_vacuous_usage(source, table)


# --- FIRE controls: each is the defect, and the rule must say so ------------------------------------

_RACE = """
import threading
from stubpkg.reg import Registry

class TestX:
    @staticmethod
    def _race(factory, reset):
        reset()
        results = []

        def construct():
            results.append(factory())

        threads = [threading.Thread(target=construct) for _ in range(10)]
        for t in threads:
            t.start()
        assert all(r is results[0] for r in results)

    def test_concurrent_new(self):
        self._race(Registry, Registry.reset)
"""


def test_fire_helper_race_shape(fake_table) -> None:
    """The ``test_adapter_registry_concurrent_new`` shape: ``X()`` in threads, ``assert all(r is first)``."""
    assert [h[1:] for h in _hits(_RACE, fake_table)] == [("stubpkg.reg", "Registry")]


def test_fire_direct_call_feeding_assert(fake_table) -> None:
    direct = "def test_x():\n    from stubpkg.reg import Registry\n    r = Registry()\n    assert r.load() == 3\n"
    inline = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
    loop = "from stubpkg.reg import Registry\n\ndef test_x():\n    for r in [Registry()]:\n        assert r\n"
    assert _hits(direct, fake_table) == [(4, "stubpkg.reg", "Registry")]
    assert _hits(inline, fake_table) == [(4, "stubpkg.reg", "Registry")]
    assert [h[1:] for h in _hits(loop, fake_table)] == [("stubpkg.reg", "Registry")]


def test_fire_catch_all_and_whole_module_mock(fake_table) -> None:
    catch = "from stubpkg.catch import Anything\n\ndef test_x():\n    assert Anything().x\n"
    whole = "from stubpkg.whole import Thing\n\ndef test_x():\n    assert Thing().x\n"
    assert [h[1:] for h in _hits(catch, fake_table)] == [("stubpkg.catch", "Anything")]
    assert [h[1:] for h in _hits(whole, fake_table)] == [("stubpkg.whole", "Thing")]


def test_fire_attribute_chains(fake_table) -> None:
    aliased = "import stubpkg.reg as reg\n\ndef test_x():\n    assert reg.Registry().ok\n"
    unaliased = "import stubpkg.reg\n\ndef test_x():\n    assert stubpkg.reg.Registry().ok\n"
    from_pkg = "from stubpkg import reg\n\ndef test_x():\n    assert reg.Registry().ok\n"
    for source in (aliased, unaliased, from_pkg):
        assert [h[1:] for h in _hits(source, fake_table)] == [("stubpkg.reg", "Registry")], source


def test_fire_real_dir_stub_flags_only_missing_submodules(fake_table) -> None:
    missing = "from stubpkg.fronted import absent\n\ndef test_x():\n    assert absent().x\n"
    present = "from stubpkg.fronted import present\n\ndef test_x():\n    assert present().x\n"
    assert [h[1:] for h in _hits(missing, fake_table)] == [("stubpkg.fronted", "absent")]
    assert _hits(present, fake_table) == []


def test_fire_reading_a_mocks_return_value_is_not_configuring_it(fake_table) -> None:
    head = "from stubpkg.reg import Registry\n\ndef test_x():\n"
    for body in (
        "    assert Registry() is Registry.return_value\n",
        "    s = Registry.side_effect\n    assert Registry()\n",
    ):
        assert [h[1:] for h in _hits(head + body, fake_table)] == [("stubpkg.reg", "Registry")], body
    assert _hits(head + "    Registry.configure_mock(x=1)\n    assert Registry().x\n", fake_table) == []


def test_fire_a_mock_read_as_a_replacement_value_is_still_flagged(fake_table) -> None:
    head = "from stubpkg.reg import Registry\n\ndef test_x(monkeypatch, other):\n"
    tail = "\n    assert Registry().ok\n"
    for call in (
        "monkeypatch.setattr(other, 'value', Registry.return_value)",
        "monkeypatch.setattr('other.value', Registry.return_value)",
        "monkeypatch.setattr(f'{other}.value', Registry.return_value)",
        "patch(other, Registry.return_value)",
        "patch.object(other, 'value', Registry.return_value)",
        "patch.multiple(other, name=Registry.return_value)",
    ):
        assert [h[1:] for h in _hits(head + "    " + call + tail, fake_table)] == [("stubpkg.reg", "Registry")], call
    swapped = head + "    with patch.dict('sys.modules', {'stubpkg.reg': other}):\n        pass" + tail
    assert _hits(swapped, fake_table) == []


def test_fire_stub_present_only_under_a_directory_conftest(fake_table, monkeypatch, tmp_path: Path) -> None:
    """The root table is empty here: only the file's own scope knows the stand-in."""
    path = tmp_path / "scoped_test.py"
    path.write_text("from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n", encoding="utf-8")
    scope = (tmp_path / "conftest.py",)
    monkeypatch.setattr(sys.modules[__name__], "_scope", lambda p: scope)
    monkeypatch.setattr(sys.modules[__name__], "_table", lambda s: fake_table if s == scope else {})
    assert [h[1:] for h in _offenders(path)] == [("stubpkg.reg", "Registry")]


# --- PASS controls: the same imports, not the defect ------------------------------------------------


def test_pass_configured_mock(fake_table) -> None:
    head = "from stubpkg.reg import Registry\nfrom unittest.mock import patch\n\n"
    sources = [
        head + "def test_x():\n    Registry.return_value = 1\n    assert Registry() == 1\n",
        head + "def test_x():\n    Registry.load.side_effect = KeyError\n    assert Registry().load\n",
        head + "def test_x():\n    Registry.attr = 1\n    assert Registry().attr\n",
        head + "@patch('stubpkg.reg.Registry')\ndef test_x(m):\n    assert Registry()\n",
        head + "def test_x(monkeypatch):\n    monkeypatch.setattr(Registry, 'load', id)\n    assert Registry().x\n",
        head + "def test_x():\n    with patch.object(Registry, 'load'):\n        assert Registry().load()\n",
    ]
    for source in sources:
        assert _hits(source, fake_table) == [], source


def test_pass_isinstance_annotation_and_collaborator(fake_table) -> None:
    head = "from stubpkg.reg import Registry\n\n"
    sources = [
        head + "def test_x(obj):\n    assert isinstance(obj, Registry)\n",
        head + "def test_x(obj: Registry) -> None:\n    assert obj\n",
        head + "def test_x():\n    svc = Service(Registry)\n    assert svc.ready\n",
        head + "def consume(cls):\n    return 1\n\ndef test_x():\n    assert consume(Registry) == 1\n",
        head + "def test_x():\n    r = Registry()\n    r.go()\n    r.go.assert_called_once()\n",
    ]
    for source in sources:
        assert _hits(source, fake_table) == [], source


def test_pass_mock_is_a_collaborator_of_real_code(fake_table) -> None:
    head = "from stubpkg.reg import Registry\n\n"
    wrapped = head + "def test_x():\n    svc = Service(Registry())\n    assert svc.ready\n"
    kwarg = head + "def test_x():\n    svc = Service(reg=Registry())\n    assert svc.run() == 1\n"
    direct = head + "def test_x():\n    assert Registry().x\n"
    assert _hits(wrapped, fake_table) == []
    assert _hits(kwarg, fake_table) == []
    assert [h[1:] for h in _hits(direct, fake_table)] == [("stubpkg.reg", "Registry")]


def test_pass_local_pop_and_real_reimport_after_top_level_mock_import(fake_table) -> None:
    source = (
        "from stubpkg.reg import Registry\n\n"
        "def test_x():\n    import sys\n    sys.modules.pop('stubpkg.reg', None)\n"
        "    from stubpkg.reg import Registry\n    assert Registry().ok\n"
    )
    assert _hits(source, fake_table) == []


def test_pass_import_in_another_function_does_not_exempt(fake_table) -> None:
    source = (
        "from stubpkg.reg import Registry\n\n"
        "def test_a():\n    import sys\n    sys.modules.pop('stubpkg.reg', None)\n"
        "    from stubpkg.reg import Registry\n    assert Registry().ok\n\n"
        "def test_b():\n    assert Registry().ok\n"
    )
    assert _hits(source, fake_table) == [(10, "stubpkg.reg", "Registry")]


def test_delegating_catch_all_is_real_for_names_the_delegate_has() -> None:
    table = {"stubpkg.client": _entry(own_attrs=["get_redis_client"], catch_all=True, delegated_real=["Manager"])}
    assert not is_mock_symbol(table, "stubpkg.client", "Manager")
    assert is_mock_symbol(table, "stubpkg.client", "NotInTheRealModule")
    assert not is_mock_symbol(table, "stubpkg.client", "get_redis_client")


def test_pass_submodule_path_named_by_an_import_statement(fake_table) -> None:
    """``from pkg.sub import X`` loads ``pkg.sub`` through the import system (the stand-in's ``__path__``), so ``sub``
    is a module, not the catch-all's mock; ``from pkg import sub`` and ``pkg.sub`` by attribute are still mocks."""
    body = "\n\ndef test_x():\n    assert Thing().ok\n"
    loaded = "from stubpkg.catch.thing import Thing" + body
    attr = "from stubpkg.catch import thing as Thing" + body
    assert _hits(loaded, fake_table) == []
    assert [h[1:] for h in _hits(attr, fake_table)] == [("stubpkg.catch", "thing")]


def test_pass_real_symbols_and_unrelated_modules(fake_table) -> None:
    real = "from stubpkg.reg import real_value\n\ndef test_x():\n    assert real_value()\n"
    other = "from os.path import join\n\ndef test_x():\n    assert join('a', 'b')\n"
    assert _hits(real, fake_table) == []
    assert _hits(other, fake_table) == []


def test_pass_displacement_is_per_module(fake_table) -> None:
    body = "def test_x():\n    assert Registry().ok\n"
    popped = "import sys\nsys.modules.pop('stubpkg.reg', None)\nfrom stubpkg.reg import Registry\n" + body
    deleted = "import sys\ndel sys.modules['stubpkg.reg']\nfrom stubpkg.reg import Registry\n" + body
    via_tuple = "import sys\n_N = ('x', 'stubpkg.reg')\nfor n in _N:\n    sys.modules.pop(n, None)\n"
    other = "import sys\nsys.modules.pop('some.other', None)\nfrom stubpkg.reg import Registry\n" + body
    saved = (
        "import sys\n_NAMES = ('stubpkg.reg',)\n_SAVED: dict = {n: sys.modules[n] for n in _NAMES if n in sys.modules}\n"
        "for _n in _SAVED:\n    sys.modules.pop(_n, None)\nfrom stubpkg.reg import Registry\n" + body
    )
    assert _hits(saved, fake_table) == []
    assert _hits(popped, fake_table) == []
    assert _hits(deleted, fake_table) == []
    assert _hits(via_tuple + "from stubpkg.reg import Registry\n" + body, fake_table) == []
    assert [h[1:] for h in _hits(other, fake_table)] == [("stubpkg.reg", "Registry")]


# --- scope: names, helpers, bindings and pops are judged where they are used (#23622 review) ----------


def test_pass_import_in_an_unrelated_function_does_not_bind_a_parameter(fake_table) -> None:
    helper = "def _unused():\n    from stubpkg.reg import Registry\n\n"
    assert _hits(helper + "def test_x(Registry):\n    assert Registry().ok\n", fake_table) == []
    shadow = "from stubpkg.reg import Registry\n\ndef test_x(Registry):\n    assert Registry().ok\n"
    assert _hits(shadow, fake_table) == []


def test_fire_taint_chain_longer_than_ten_names(fake_table) -> None:
    links = [f"            n{i} = n{i - 1}" for i in range(14, 0, -1)]
    source = "\n".join(
        ["from stubpkg.reg import Registry", "", "def test_x():", "    for _ in range(20):", "        if _:"]
        + links
        + ["        n0 = Registry()", "    assert n14", ""]
    )
    assert [h[1:] for h in _hits(source, fake_table)] == [("stubpkg.reg", "Registry")]


def test_fire_helper_is_looked_up_on_the_calling_class(fake_table) -> None:
    source = (
        "from stubpkg.reg import Registry\n\n"
        "class TestA:\n    def _check(self, factory, other):\n        assert factory()\n\n"
        "    def test_a(self):\n        self._check(Registry, 1)\n\n"
        "class TestB:\n    def _check(self, other, factory):\n        assert factory()\n"
    )
    assert _hits(source, fake_table) == [(8, "stubpkg.reg", "Registry")]


def test_fire_displacement_follows_the_alias_that_feeds_the_assert(fake_table) -> None:
    source = (
        "import sys\nfrom stubpkg.reg import Registry as Old\nsys.modules.pop('stubpkg.reg', None)\n"
        "from stubpkg.reg import Registry as New\n\n"
        "def test_old():\n    assert Old().ok\n\ndef test_new():\n    assert New().ok\n"
    )
    assert _hits(source, fake_table) == [(7, "stubpkg.reg", "Registry")]


def test_displacement_needs_a_pop_that_runs(fake_table) -> None:
    pop = "    sys.modules.pop('stubpkg.reg', None)\n"
    helper = "import sys\n\ndef _drop():\n" + pop
    tail = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
    assert [h[1:] for h in _hits(helper + tail, fake_table)] == [("stubpkg.reg", "Registry")]
    assert _hits(helper + "_drop()\n" + tail, fake_table) == []
    fixture = "import sys\nimport pytest\n\n@pytest.fixture(autouse=True)\ndef _fresh():\n" + pop
    local = "def test_x():\n    from stubpkg.reg import Registry\n    assert Registry().ok\n"
    assert _hits(fixture + local, fake_table) == []
    assert [h[1:] for h in _hits(fixture.replace("(autouse=True)", "") + local, fake_table)] == [
        ("stubpkg.reg", "Registry")
    ]


def test_a_class_hook_or_fixture_serves_only_its_own_class(fake_table) -> None:
    pop = "        sys.modules.pop('stubpkg.reg', None)\n\n"
    local = "        from stubpkg.reg import Registry\n        assert Registry().ok\n"
    outside = "def test_x():\n    from stubpkg.reg import Registry\n    assert Registry().ok\n"
    hook = "    def setup_method(self):\n"
    fixture = "    @pytest.fixture(autouse=True)\n    def _fresh(self):\n"
    for setup in (hook, fixture):
        head = "import sys\nimport pytest\n\nclass TestA:\n" + setup + pop
        assert _hits(head + "    def test_a(self):\n" + local, fake_table) == [], setup
        assert _hits(head + "class TestB(TestA):\n    def test_b(self):\n" + local, fake_table) == [], setup
        assert [h[1:] for h in _hits(head + outside, fake_table)] == [("stubpkg.reg", "Registry")], setup


def test_a_subclass_hook_serves_an_import_in_an_uncollected_base(fake_table) -> None:
    base = (
        "import sys\n\nclass Base:\n    def test_a(self):\n"
        "        from stubpkg.reg import Registry\n        assert Registry().ok\n\n"
    )
    hook = "class TestB(Base):\n    def setup_method(self):\n        sys.modules.pop('stubpkg.reg', None)\n"
    assert _hits(base + hook, fake_table) == []
    assert [h[1:] for h in _hits(base + "class TestB(Base):\n    pass\n", fake_table)] == [("stubpkg.reg", "Registry")]


def test_a_class_hook_serves_a_module_helper_its_class_calls(fake_table) -> None:
    helper = "import sys\n\ndef _load():\n    from stubpkg.reg import Registry\n    assert Registry().ok\n\n"
    hook = "class TestB:\n    def setup_method(self):\n        sys.modules.pop('stubpkg.reg', None)\n\n"
    assert _hits(helper + hook + "    def test_b(self):\n        _load()\n", fake_table) == []
    uncalled = helper + hook + "    def test_b(self):\n        pass\n\ndef test_x():\n    _load()\n"
    assert [h[1:] for h in _hits(uncalled, fake_table)] == [("stubpkg.reg", "Registry")]


def test_a_hook_must_serve_every_class_and_caller_that_reaches_the_import(fake_table) -> None:
    local = "    from stubpkg.reg import Registry\n    assert Registry().ok\n"
    base = "import sys\n\nclass Base:\n    def test_a(self):\n" + textwrap.indent(local, "    ") + "\n"
    helper = "import sys\n\ndef _load():\n" + local + "\n"
    hook = "    def setup_method(self):\n        sys.modules.pop('stubpkg.reg', None)\n\n"
    call = "    def test_b(self):\n        _load()\n\n"
    hooked_b, hooked_c = "class TestB(Base):\n" + hook, "class TestC(Base):\n" + hook
    mixed = (
        base + hooked_b + "class TestC(Base):\n    pass\n",
        helper + "class TestB:\n" + hook + call + "def test_x():\n    _load()\n",
        helper + "class TestB:\n" + hook + call + "class TestC:\n" + call,
    )
    for source in mixed:
        assert [h[1:] for h in _hits(source, fake_table)] == [("stubpkg.reg", "Registry")], source
    for source in (
        base + hooked_b + hooked_c,
        helper + "class TestB:\n" + hook + call + "class TestC:\n" + hook + call,
    ):
        assert _hits(source, fake_table) == [], source


def test_a_fixture_requested_indirectly_runs(fake_table) -> None:
    head = "import sys\nimport pytest\n\n@pytest.fixture\ndef _fresh():\n"
    fixture = head + "    sys.modules.pop('stubpkg.reg', None)\n\n"
    test = "def test_x():\n    from stubpkg.reg import Registry\n    assert Registry().ok\n"
    chained = "@pytest.fixture\ndef _env(_fresh):\n    pass\n\n"
    requested = (
        "@pytest.mark.usefixtures('_fresh')\n" + test,
        "pytestmark = [pytest.mark.usefixtures('_fresh')]\n\n" + test,
        chained + test.replace("test_x()", "test_x(_env)"),
    )
    for source in requested:
        assert _hits(fixture + source, fake_table) == [], source
    for source in ("@pytest.mark.usefixtures('_other')\n" + test, chained + test):
        assert [h[1:] for h in _hits(fixture + source, fake_table)] == [("stubpkg.reg", "Registry")], source


def test_a_popping_helper_is_not_called_by_a_namesake_attribute(fake_table) -> None:
    helper = "import sys\n\ndef reset():\n    sys.modules.pop('stubpkg.reg', None)\n\n"
    tail = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
    assert [h[1:] for h in _hits(helper + "some_mock.reset()\n" + tail, fake_table)] == [("stubpkg.reg", "Registry")]
    assert _hits(helper + "reset()\n" + tail, fake_table) == []


def test_a_popped_name_resolves_only_in_its_own_scope(fake_table) -> None:
    head = "import sys\n\n"
    tail = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
    loop = "for n in ('some.other',):\n    sys.modules.pop(n, None)\n"
    comp = "[sys.modules.pop(n, None) for n in ('some.other',)]\n"
    unrelated = (
        "def _unused():\n    for n in ('stubpkg.reg',):\n        pass\n\n" + loop,
        "class Names:\n    n = ('stubpkg.reg',)\n    for n in n:\n        pass\n\n" + loop,
        "for n in ('stubpkg.reg',):\n    pass\n" + comp,
    )
    for source in unrelated:
        assert [h[1:] for h in _hits(head + source + tail, fake_table)] == [("stubpkg.reg", "Registry")], source
    assert _hits(head + comp.replace("some.other", "stubpkg.reg") + tail, fake_table) == []


def test_a_popping_method_is_called_only_through_its_class(fake_table) -> None:
    head = "import sys\n\nclass Cache:\n    def reset(self):\n        sys.modules.pop('stubpkg.reg', None)\n\n"
    tail = "from stubpkg.reg import Registry\n\ndef test_x():\n    assert Registry().ok\n"
    unknown = ("some_mock.reset()\n", "def _unused():\n    obj = Cache()\n\nobj.reset()\n")
    for call in unknown:
        assert [h[1:] for h in _hits(head + call + tail, fake_table)] == [("stubpkg.reg", "Registry")], call
    for call in ("Cache.reset()\n", "Cache().reset()\n", "obj = Cache()\nobj.reset()\n"):
        assert _hits(head + call + tail, fake_table) == [], call


def test_a_self_call_reaches_a_helper_only_a_subclass_supplies(fake_table) -> None:
    imported = "from stubpkg.reg import Registry\n\n"
    head = imported + "class Base:\n    def test_a(self):\n        self._check(Registry)\n\n"
    helper = "    def _check(self, factory):\n        assert factory()\n"
    assert _hits(head + "class TestB(Base):\n" + helper, fake_table) == [(5, "stubpkg.reg", "Registry")]
    assert _hits(head + "class TestB:\n" + helper, fake_table) == []


def test_a_local_assignment_does_not_configure_the_outer_import(fake_table) -> None:
    head = "from stubpkg.reg import Registry\n\ndef test_a():\n"
    tail = "\ndef test_b():\n    assert Registry().ok\n"
    local = head + "    Registry = object\n" + tail
    assert _hits(local, fake_table) == [(7, "stubpkg.reg", "Registry")]
    rebind = "    global Registry\n    Registry = object\n"
    assert _hits(head + rebind + tail, fake_table) == [(8, "stubpkg.reg", "Registry")]
    assert _hits(head.replace("test_a", "setup_module") + rebind + tail, fake_table) == []


# --- the stub table itself ---------------------------------------------------------------------------


def test_stub_table_is_not_vacuous() -> None:
    table = _table(())
    assert table, "conftest produced no stand-in modules: the guard would pass vacuously"
    for name in _KNOWN_STUBS:
        assert name in table, f"known conftest stub {name} missing from the stub table"
    assert any(e["catch_all"] for e in table.values()), "no make_pkg_stub catch-all stub in the table"
    assert is_mock_symbol(table, "llm_shared.adapters.registry", "AdapterRegistry")


def test_pkg_stub_exposes_its_real_dir(tmp_path: Path) -> None:
    """The guard reads ``__stub_real_dir__`` to decide a catch-all statically, so make_pkg_stub must set it."""
    name = "_stub_vacuity_probe_23531"
    try:
        assert vars(make_pkg_stub(name))["__stub_real_dir__"] is None
        assert vars(make_pkg_stub(name, real_dir=tmp_path))["__stub_real_dir__"] == str(tmp_path)
    finally:
        sys.modules.pop(name, None)


# --- the guard ---------------------------------------------------------------------------------------


def test_no_test_file_asserts_over_a_conftest_mock() -> None:
    """Fails for every test file that calls a conftest MagicMock stand-in and asserts over the result."""
    files = _test_files()
    assert len(files) > _MIN_FILES_SCANNED, f"scanned only {len(files)} files: the guard would pass vacuously"
    offenders = []
    for path in files:
        for line, module, symbol in _offenders(path):
            offenders.append(f"{path.relative_to(_BACKEND)}:{line} asserts over {module}.{symbol} (MagicMock)")
    logger.info("scanned %d test files, %d offenders", len(files), len(offenders))
    detail = "\n".join(offenders)
    named = (p for p in files if stub_symbols_named(p.read_text(encoding="utf-8"), _table(())))
    resolving = len(list(islice(named, _MIN_FILES_RESOLVING_A_STUB)))  # the floor is all that is asked
    assert resolving >= _MIN_FILES_RESOLVING_A_STUB, f"only {resolving} files resolve a stub symbol: scan is blind"
    assert not offenders, f"tests assert over conftest MagicMock stand-ins, so they prove nothing:\n{detail}"
