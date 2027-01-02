# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A module-scope ``sys.modules`` write must be undone somewhere (#15800).

``sys.modules["x"] = stub`` at module scope runs at IMPORT time and outlives the
module that wrote it. Whether that is a defect depends on the stub. #15796 was
the dangerous end: the stub's ``check_admin_permission`` returned ``True`` for
everything, so a later test importing ``auth_middleware`` got an allow-all
authentication gate — **and a test written to prove the gate rejects a non-admin
passed, because the gate had been replaced by one that approves everything.**

WHY THE COUNT HERE IS NOT THE COUNT IN THE ISSUE
------------------------------------------------
#15800 reports 60 sites in 34 files, located by grep and — its own honesty note
says so — never audited. Measured by AST against the module-scope boundary:

    all module-scope writes   228 sites in 89 files
    no restoration anywhere    55 sites in 36 files   <- this baseline
    some restoration          173 sites in 53 files

The 55 lands near the issue's 60 by a different route, which is the only reason
either number is worth anything. The 228 does not contradict it: most writes ARE
undone somewhere, and a guard frozen on the raw population would have
grandfathered 173 sites that are already fine.

**Indentation is not scope**, and that is where a text-based count goes wrong. In
``autobot-backend/conftest.py`` a column-0 grep finds 8 writes; there are 23. The
other 15 sit inside module-level ``if`` and ``try`` blocks — indented, and still
executed at import. This module descends through blocks and stops at ``def`` and
``class``, which is the actual import-time boundary.

WHAT THIS CANNOT SEE
--------------------
* **Restoration is detected per FILE, not per key.** A module that restores one
  stub and leaks another reads as restored. That fails toward false negatives —
  the unsafe direction — and is the honest limit of a syntactic check.
* **Whether a stub is dangerous is not judged.** An allow-all auth gate and an
  inert namespace stub are the same to this guard. It asks whether the
  substitution is undone, not what it does.
* **The grandfathered 36 are an inventory, not 36 defects.** None has been
  audited. The list exists to stop the population growing, not to assert that
  everything in it is wrong.
"""

from __future__ import annotations

import ast
import functools
import re
import sys
from pathlib import Path

from tools.lint import _parse_cache as parse_cache

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from repo_tests._paths import repo_root  # noqa: E402
from repo_tests._ratchet_base import added_entries, base_table, keys_added_over_base  # noqa: E402

from tools.lint._scan_helpers import tracked_paths  # noqa: E402

#: Bound to files EXAMINED. A `git ls-files` returning nothing would otherwise
#: pass this module having parsed zero files -- the same green a clean tree gives.
#: Measured 2026-09-10: `git ls-files '*.py'` = 5635. The previous 3000 was
#: 47% below its own population -- it caught total collapse and tolerated the
#: loss of two files in five, which is the shape #16147 is about.
#:
#: RE-MEASURED 2026-09-11: `git ls-files '*.py'` = 5654, of which 5654 parse
#: cleanly -- 19 more than the day before. #16147 AC2 (option A): pin the
#: floor to the exact measured count rather than the 400-file growth
#: allowance this replaces, since slack here is the same blind spot #16147
#: was filed for. A legitimate removal now needs a same-PR floor lowering.
MIN_FILES_PARSED = 5654

_RESTORES = re.compile(
    r"del\s+sys\.modules"
    r"|sys\.modules\.pop"
    r"|monkeypatch\.setitem"
    r"|_ORIGINAL_MODULES"
    r"|restore_modules"
    r"|sys\.modules\.update\("
)

_THIS_FILE = "repo_tests/sys_modules_module_scope_restoration_test.py"

#: Files with a module-scope `sys.modules` write and no restoration anywhere in
#: them. Frozen so a NEW one fails. Shrinks only, and a shrink must be recorded.
#: Never grows (`test_the_grandfathered_list_never_grows`), including when the detector widens:
#: `sys.modules.update(..)` is both a write and a restore, so it is judged by `_RESTORES`, not flagged.
GRANDFATHERED = frozenset(
    {
        "autobot-backend/chat_workflow/cot_events_test.py",
        "autobot-backend/chat_workflow/graph_inject_warning_test.py",
        "autobot-backend/chat_workflow/tool_loop_detection_test.py",
        "autobot-backend/constants/network_constants.py",
        "autobot-backend/knowledge_sync_incremental_test.py",
        "autobot-backend/llc/tests/test_autobot_agent_adapter.py",
        "autobot-backend/onboarding/doctor_test.py",
        "autobot-backend/services/knowledge/test_contradiction_detector.py",
        "autobot-backend/services/knowledge/test_doc_indexer.py",
        "autobot-backend/services/knowledge/test_doc_indexer_dim_mismatch.py",
        "autobot-backend/tests/agents/test_json_formatter_agent.py",
        "autobot-backend/tests/agents/test_memory_hooks.py",
        "autobot-backend/tests/llm_interface_pkg/test_provider_metadata.py",
        "autobot-backend/tests/test_system_health_registry.py",
        "autobot-slm-backend/services/jwks_verifier_test.py",
        "autobot-slm-backend/services/reconciler_check_node_health_test.py",
        "autobot-slm-backend/tests/api/conftest.py",
        "autobot-slm-backend/tests/services/test_deploy_artifacts_lockstep.py",
        "autobot-slm-backend/tests/services/test_llm_secrets.py",
        "autobot-slm-backend/tests/services/test_oidc_token_cache.py",
        "autobot-slm-backend/tests/services/test_rs256_denylist.py",
        "autobot-slm-backend/tests/services/test_sso_vault_client.py",
        "autobot-slm-backend/tests/services/test_step_up_auth.py",
        "autobot-slm-backend/tests/test_api_request_counter.py",
        "autobot-slm-backend/tests/test_prometheus_registry_endpoint.py",
        "plugins/core-plugins/video-generation-plugin/tools/providers_test.py",
        "tools/lint/check_no_llm_response_dict_access_test.py",
        "tools/lint/check_no_orphan_refs_test.py",
        "tools/lint/check_no_root_clutter_test.py",
        "tools/lint/check_no_src_mock_path_test.py",
    }
)


def _module_scope_statements(statements, refs=None, skip_restored=True):
    """Every statement executed at import: descends `if`/`try`/`for`/`with`, stops at `def`/`class`.

    A `with patch.dict(sys.modules, ..)` body is not descended: the block restores the mapping on exit,
    so nothing written inside it outlives the import. ``skip_restored=False`` descends it anyway,
    for writes that `patch.dict` does not undo (module attributes).
    """
    for stmt in statements:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield stmt
        if skip_restored and _restores_sys_modules_on_exit(stmt, refs):
            continue
        for field in ("body", "orelse", "finalbody"):
            yield from _module_scope_statements(getattr(stmt, field, []), refs, skip_restored)
        for handler in getattr(stmt, "handlers", []):
            yield from _module_scope_statements(handler.body, refs, skip_restored)


def _restores_sys_modules_on_exit(stmt: ast.stmt, refs=None) -> bool:
    """True for `with patch.dict(sys.modules, ..):` - the whole mapping is restored when the block exits."""
    if not isinstance(stmt, (ast.With, ast.AsyncWith)):
        return False
    return any(
        isinstance(item.context_expr, ast.Call)
        and _is_patch_dict(item.context_expr)
        and bool(item.context_expr.args)
        and _is_sys_modules(item.context_expr.args[0], refs)
        for item in stmt.items
    )


_SYS_NAMES = frozenset({"sys", "_sys"})  # `import sys` and the `import sys as _sys` alias the repo uses


def _sys_refs(tree: ast.Module) -> tuple[frozenset[str], frozenset[str]]:
    """(names that denote the `sys` module, bare names bound to `sys.modules`) as imported in this module.

    `import sys as system` makes `system.modules` the real mapping; `from sys import modules as m` binds it
    to a bare name. `foo.modules` on an unrelated object matches neither. The unaliased `sys`/`_sys` stay.
    """
    mods, bare = set(_SYS_NAMES), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update((a.asname or a.name) for a in node.names if a.name == "sys")
        elif isinstance(node, ast.ImportFrom) and node.module == "sys" and not node.level:
            bare.update((a.asname or a.name) for a in node.names if a.name == "modules")
    return frozenset(mods), frozenset(bare)


def _is_sys_modules(node: ast.AST, refs=None) -> bool:
    """`sys.modules` through any imported alias, or the string "sys.modules" that `patch.dict` also accepts."""
    mods, bare = refs or (_SYS_NAMES, frozenset())
    if isinstance(node, ast.Attribute):
        return node.attr == "modules" and isinstance(node.value, ast.Name) and node.value.id in mods
    if isinstance(node, ast.Name):
        return node.id in bare
    return isinstance(node, ast.Constant) and node.value == "sys.modules"


def _writes_sys_modules(call: ast.Call, refs=None) -> bool:
    """`X.setitem(sys.modules, ..)`, `sys.modules.update(..)` or `patch.dict(sys.modules, ..)`."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "update":
        return _is_sys_modules(func.value, refs)
    first_is_modules = bool(call.args) and _is_sys_modules(call.args[0], refs)
    if func.attr == "setitem":
        return first_is_modules
    return _is_patch_dict(call) and first_is_modules


def _is_patch_dict(call: ast.Call) -> bool:
    """`patch.dict(..)`: constructing it patches nothing; a `with` block or `.start()` activates it."""
    func = call.func
    if not (isinstance(func, ast.Attribute) and func.attr == "dict"):
        return False
    patcher = func.value.attr if isinstance(func.value, ast.Attribute) else getattr(func.value, "id", "")
    return patcher == "patch"


def module_scope_sys_modules_writes(tree: ast.Module) -> list[int]:
    """Line numbers of `sys.modules[...] = ...` reachable at import time."""
    found: list[int] = []
    refs = _sys_refs(tree)
    for stmt in _module_scope_statements(tree.body, refs):
        if isinstance(stmt, ast.Assign):
            found.extend(
                stmt.lineno
                for target in stmt.targets
                if isinstance(target, ast.Subscript) and _is_sys_modules(target.value, refs)
            )
    return found


def _module_scope_call_writes(tree: ast.Module) -> list[tuple[int, bool]]:
    """(line, is_update) of each module-scope CALL that writes `sys.modules` (#18181).

    The Assign matcher cannot see these: `pytest.MonkeyPatch().setitem(sys.modules, ..)` hid two
    onboarding files from this guard. The call may be a bare statement or the value of an executed
    assignment (`_p = patch.dict(sys.modules, ..).start()` activates the patch
    just the same). A `with patch.dict(..)` restores
    on exit, still inside the import, so it never outlives the module. `patch.dict(..).start()` has
    no such exit and is flagged.
    """
    found: list[tuple[int, bool]] = []
    refs = _sys_refs(tree)
    for stmt in _module_scope_statements(tree.body, refs):
        value = stmt.value if isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign, ast.AugAssign)) else None
        if not isinstance(value, ast.Call):
            continue
        call = value
        started = isinstance(call.func, ast.Attribute) and call.func.attr == "start"
        if started and isinstance(call.func.value, ast.Call):
            call = call.func.value
        if _is_patch_dict(call) and not started:
            continue  # an inactive patcher never touches `sys.modules`
        if _writes_sys_modules(call, refs):
            found.append((stmt.lineno, call.func.attr == "update"))
    return found


def module_scope_sys_modules_call_writes(tree: ast.Module) -> list[int]:
    """Line numbers of every module-scope call-shaped write, `update` included."""
    return [line for line, _ in _module_scope_call_writes(tree)]


def _tracked_python() -> list[Path]:
    """Enumerated through the canonical helper (#15926), not a direct git call."""
    root = repo_root()
    return [root / rel for rel in tracked_paths(root, "*.py")]


def _leaks(tree: ast.Module, source: str) -> bool:
    """A module-scope write nothing undoes. Judged per write, never per file.

    `setitem(sys.modules, ..)` and `patch.dict(..).start()` are strict: no text fallback, and a
    `StubSet` elsewhere in the file excuses nothing (a StubSet writes through its own methods, so a
    raw write beside one is still raw). The Assign and `sys.modules.update(..)` shapes keep the
    legacy `_RESTORES` text fallback, because `update` is also the restore idiom.
    """
    writes = _module_scope_call_writes(tree)
    if any(not is_update for _, is_update in writes):
        return True
    if not (writes or module_scope_sys_modules_writes(tree)):
        return False
    return not _RESTORES.search(source)


@functools.lru_cache(maxsize=1)
def _scan() -> tuple[set[str], int]:
    """(files writing at module scope with no restoration, files parsed).

    Memoised (#20814): 3 tests read the same sweep.
    """
    root = repo_root()
    offenders, parsed = set(), 0
    for path in _tracked_python():
        try:
            source = path.read_text(encoding="utf-8")
            tree = parse_cache.parse(source)
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        parsed += 1
        if _leaks(tree, source):
            offenders.add(path.relative_to(root).as_posix())
    return offenders, parsed


def test_the_detector_sees_a_write_inside_a_module_level_try() -> None:
    """Known positive, and the case a column-0 grep misses.

    Indented, and still executed at import -- which is the whole difference
    between indentation and scope.
    """
    src = "import sys\ntry:\n    sys.modules['x'] = object()\nexcept ImportError:\n    pass\n"
    assert module_scope_sys_modules_writes(parse_cache.parse(src)), "detector misses a write inside a module-level try"


_BAD_CALL_SHAPES = {
    "setitem": "import sys\nimport pytest\n_P = pytest.MonkeyPatch()\n_P.setitem(sys.modules, 'x', object())\n",
    "patch.dict": "import sys\nfrom unittest.mock import patch\npatch.dict(sys.modules, {'x': 1}).start()\n",
}
_UPDATE = "import sys\nsys.modules.update({'x': object()})\n"


def test_the_detector_sees_each_module_scope_call_shape() -> None:
    """Known bad, one control per strict shape: the Assign matcher alone hid two onboarding files (#18181)."""
    for shape, src in _BAD_CALL_SHAPES.items():
        tree = parse_cache.parse(src)
        assert module_scope_sys_modules_call_writes(tree), f"detector misses the {shape} shape"
        assert _leaks(tree, src), f"a bare {shape} write must count as a leak"
    assert module_scope_sys_modules_call_writes(parse_cache.parse(_UPDATE)), "detector misses the update shape"


def test_a_with_block_patch_dict_and_a_function_scope_call_are_not_flagged() -> None:
    """Contrast set: a `with` restores on exit, a `def` body never runs at import, an unstarted patcher writes nothing.

    The started control is `_BAD_CALL_SHAPES["patch.dict"]`: the same call with `.start()` IS flagged.
    """
    with_src = "import sys\nfrom unittest.mock import patch\nwith patch.dict(sys.modules, {'x': 1}):\n    pass\n"
    def_src = "import sys\ndef f():\n    sys.modules.update({'x': 1})\n"
    inactive_src = "import sys\nfrom unittest.mock import patch\npatch.dict(sys.modules, {'x': 1})\n"
    for src in (with_src, def_src, inactive_src):
        assert not module_scope_sys_modules_call_writes(parse_cache.parse(src))


_ENCLOSED_WRITE = (
    "import sys\nimport pytest\nfrom unittest.mock import patch\n_P = pytest.MonkeyPatch()\n"
    "with patch.dict(sys.modules):\n    _P.setitem(sys.modules, 'scratch', object())\n"
    "    sys.modules['other'] = object()\n"
)


def test_a_write_inside_an_enclosing_patch_dict_is_restored_and_not_flagged() -> None:
    """Negative control (#18181): the `with` restores `sys.modules` on exit; the same writes outside it still count."""
    tree = parse_cache.parse(_ENCLOSED_WRITE)
    assert not module_scope_sys_modules_call_writes(tree)
    assert not module_scope_sys_modules_writes(tree)
    outside = _ENCLOSED_WRITE.replace("with patch.dict(sys.modules):\n    ", "").replace("\n    ", "\n")
    assert module_scope_sys_modules_call_writes(parse_cache.parse(outside))
    assert module_scope_sys_modules_writes(parse_cache.parse(outside))


def test_update_is_judged_by_the_restore_fallback_not_flagged_as_a_write() -> None:
    """`sys.modules.update(..)` is the restore idiom (#18181): the fallback text contains it, so it never leaks."""
    assert not _leaks(parse_cache.parse(_UPDATE), _UPDATE)


def test_a_stubset_elsewhere_does_not_excuse_a_raw_write() -> None:
    """A file with a StubSet call AND a raw module-scope write is flagged: the exemption is per write."""
    for raw in (_BAD_CALL_SHAPES["setitem"], _BAD_CALL_SHAPES["patch.dict"], "import sys\nsys.modules['x'] = 1\n"):
        src = raw + "from testkit.module_stubs import StubSet\n_S = StubSet()\n"
        assert _leaks(parse_cache.parse(src), src), f"a StubSet call excused a raw write: {raw!r}"
    only_stubset = "from testkit.module_stubs import StubSet\n_S = StubSet()\n_S.install_package('x', 'p')\n"
    assert not _leaks(parse_cache.parse(only_stubset), only_stubset)


def test_an_incidental_pop_does_not_excuse_a_call_shaped_write() -> None:
    """`_RESTORES` is text. It still excuses the old Assign shape, but never a strict call-shaped write."""
    src = _BAD_CALL_SHAPES["setitem"] + "def unrelated():\n    sys.modules.pop('y', None)\n"
    assert _RESTORES.search(src) and _leaks(parse_cache.parse(src), src)


def test_the_detector_ignores_a_write_inside_a_function() -> None:
    """The contrast pair. A write inside `def` does not run at import, and a
    detector that cannot tell the two apart would report the whole test suite."""
    src = "import sys\ndef f():\n    sys.modules['x'] = object()\n"
    assert not module_scope_sys_modules_writes(
        parse_cache.parse(src)
    ), "detector reports a write that never runs at import"


def test_the_sweep_parsed_enough_files_to_mean_anything() -> None:
    _, parsed = _scan()
    assert parsed >= MIN_FILES_PARSED, (
        f"parsed {parsed} files, floor is {MIN_FILES_PARSED}. "
        "A sweep over an empty set reports the same clean result as a clean tree."
    )


def test_no_new_module_leaks_a_sys_modules_substitution() -> None:
    offenders, _ = _scan()
    new = sorted(offenders - GRANDFATHERED)
    assert not new, (
        "module-scope sys.modules write with no restoration in the file:\n  "
        + "\n  ".join(new)
        + "\n\nRestore it in teardown, or use monkeypatch.setitem so pytest undoes it. "
        "A substitution that outlives its module is inherited by every later import."
    )


def test_the_grandfathered_list_has_not_gone_stale() -> None:
    """The direction normally forgotten: an entry that gained a restoration must
    be removed, or the list silently permits the next module to lose one."""
    offenders, _ = _scan()
    stale = sorted(GRANDFATHERED - offenders)
    assert not stale, "GRANDFATHERED entries that now restore -- remove them, the list only shrinks:\n  " + "\n  ".join(
        stale
    )


def test_the_grandfathered_list_never_grows() -> None:
    """Adding a new offender to the list satisfies both tests above, so the base commit decides (#20243)."""
    grown = added_entries(GRANDFATHERED, base_table(repo_root(), (_THIS_FILE,), "GRANDFATHERED"))
    assert not grown, (
        "GRANDFATHERED gained entries against the base commit -- restore the substitution "
        "instead of exempting it:\n  " + "\n  ".join(grown)
    )


def test_the_growth_check_finds_an_added_entry() -> None:
    """Known positive: the check must see an addition before its silence means anything."""
    planted = "autobot-backend/planted_leak_test.py"
    assert added_entries(GRANDFATHERED | {planted}, GRANDFATHERED) == [planted]


def test_a_patch_dict_of_another_modules_attribute_is_not_a_sys_modules_restore() -> None:
    """Negative control (#18181): `patch.dict(foo.modules)` does not restore sys.modules."""
    src = (
        "import sys\nfrom unittest.mock import patch\n"
        "with patch.dict(foo.modules):\n    sys.modules['x'] = object()\n"
    )
    assert module_scope_sys_modules_writes(parse_cache.parse(src))
    aliased = src.replace("foo.modules", "_sys.modules")
    assert not module_scope_sys_modules_writes(parse_cache.parse(aliased))


def test_an_imported_sys_alias_write_is_flagged_and_an_unrelated_modules_attribute_is_not() -> None:
    """Contrast pair (#18181): `import sys as system` still reaches the real mapping; `foo.modules` does not."""
    aliased = "import sys as system\nsystem.modules['scratch'] = object()\n"
    bare = "from sys import modules as m\nm['scratch'] = object()\n"
    unrelated = "import sys\nfoo = object()\nfoo.modules['scratch'] = object()\n"
    assert module_scope_sys_modules_writes(parse_cache.parse(aliased))
    assert module_scope_sys_modules_writes(parse_cache.parse(bare))
    assert not module_scope_sys_modules_writes(parse_cache.parse(unrelated))
    call_alias = "import sys as system\nsystem.modules.update({'x': 1})\n"
    assert module_scope_sys_modules_call_writes(parse_cache.parse(call_alias))


def test_a_started_patch_dict_in_an_assignment_is_flagged_and_an_unstarted_one_is_not() -> None:
    """Control (#18181): `_saved = patch.dict(sys.modules, ..).start()` activates the patch like the bare call."""
    head = "import sys\nfrom unittest.mock import patch\n"
    for shape in ("_saved = {}.start()", "_saved: object = {}.start()", "_saved += {}.start()"):
        src = head + shape.format("patch.dict(sys.modules, {'x': 1})") + "\n"
        assert module_scope_sys_modules_call_writes(parse_cache.parse(src)), shape
        assert _leaks(parse_cache.parse(src), src), shape
    inactive = head + "_p = patch.dict(sys.modules, {'x': 1})\n"
    assert not module_scope_sys_modules_call_writes(parse_cache.parse(inactive))


# ---------------------------------------------------------------------------
# Attribute writes on a module taken from `sys.modules` (#13224)
# ---------------------------------------------------------------------------
# `mod = sys.modules["x"]; mod.attr = stub` rebinds an attribute on an object that may be the real module, and
# nothing puts it back. Seen only for names bound straight from `sys.modules` at module scope: a name returned
# by a helper, `setattr(..)` and `import_module` results are not followed. Whether the module is one the file
# created itself is not judged either, so a listed file is not proof of a defect.

#: Files that write such an attribute at module scope. Shrinks only.
ATTRIBUTE_WRITES_GRANDFATHERED = frozenset(
    {
        "autobot-backend/chat_workflow/graph_inject_warning_test.py",
        "autobot-backend/chat_workflow/graph_redis_unavailable_test.py",
        "autobot-backend/chat_workflow/tool_loop_detection_test.py",
        "autobot-backend/conftest.py",
        "autobot-backend/services/knowledge/test_analyzer_service.py",
        "autobot-backend/services/knowledge/test_contradiction_detector.py",
        "autobot-backend/services/knowledge/test_doc_indexer.py",
        "autobot-backend/services/knowledge/test_doc_indexer_dim_mismatch.py",
        "autobot-backend/services/knowledge/test_kb_synthesizer.py",
        "autobot-backend/tests/agents/test_librarian_assistant_extract.py",
        "autobot-backend/tests/agents/test_librarian_assistant_search.py",
        "autobot-backend/tests/integration/test_device_jwt_auth.py",
        "autobot-backend/tests/llm_interface_pkg/test_provider_metadata.py",
        "autobot-slm-backend/tests/api/test_node_update_availability_11964.py",
        "autobot-slm-backend/tests/test_api_request_counter.py",
        "autobot-slm-backend/tests/test_prometheus_registry_endpoint.py",
        "autobot-slm-backend/tests/test_rbac_middleware_cache.py",
        "autobot-slm-backend/tests/test_rbac_permission_denied_audit.py",
    }
)


def _is_from_sys_modules(value: ast.AST, refs) -> bool:
    """`sys.modules[..]`, `sys.modules.get/setdefault/pop(..)`, or either arm of an `or` / conditional."""
    if isinstance(value, ast.Subscript):
        return _is_sys_modules(value.value, refs)
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
        return value.func.attr in ("get", "setdefault", "pop") and _is_sys_modules(value.func.value, refs)
    if isinstance(value, ast.BoolOp):
        return any(_is_from_sys_modules(v, refs) for v in value.values)
    if isinstance(value, ast.IfExp):
        return _is_from_sys_modules(value.body, refs) or _is_from_sys_modules(value.orelse, refs)
    return False


def module_attribute_writes(tree: ast.Module) -> list[int]:
    """Line numbers of import-time `<module from sys.modules>.attr = ...` writes."""
    refs, bound, found = _sys_refs(tree), set(), []
    for stmt in _module_scope_statements(tree.body, refs, skip_restored=False):
        if not isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            continue
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        if isinstance(stmt, ast.Assign) and _is_from_sys_modules(stmt.value, refs):
            bound.update(t.id for t in targets if isinstance(t, ast.Name))
        for target in targets:
            if not isinstance(target, ast.Attribute):
                continue
            base = target.value
            if (isinstance(base, ast.Name) and base.id in bound) or _is_from_sys_modules(base, refs):
                found.append(stmt.lineno)
    return found


@functools.lru_cache(maxsize=1)
def _attribute_scan() -> tuple[set[str], int]:
    """(files with a module-attribute write, files parsed)."""
    root = repo_root()
    offenders, parsed = set(), 0
    for path in _tracked_python():
        try:
            tree = parse_cache.parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SyntaxError):
            continue
        parsed += 1
        if module_attribute_writes(tree):
            offenders.add(path.relative_to(root).as_posix())
    return offenders, parsed


def test_no_new_module_rebinds_an_attribute_of_an_imported_module() -> None:
    offenders, parsed = _attribute_scan()
    assert parsed >= MIN_FILES_PARSED, f"parsed {parsed} files, floor is {MIN_FILES_PARSED}"
    new = sorted(offenders - ATTRIBUTE_WRITES_GRANDFATHERED)
    assert not new, (
        "module-scope attribute write on a module taken from sys.modules:\n  "
        + "\n  ".join(new)
        + "\n\nImport the real module, or patch the attribute in a fixture (monkeypatch.setattr) so it is put back."
    )


def test_the_attribute_write_list_has_not_gone_stale_or_grown() -> None:
    offenders, _ = _attribute_scan()
    stale = sorted(ATTRIBUTE_WRITES_GRANDFATHERED - offenders)
    assert not stale, "entries that no longer write -- remove them:\n  " + "\n  ".join(stale)
    grown = keys_added_over_base(
        repo_root(), _THIS_FILE, "ATTRIBUTE_WRITES_GRANDFATHERED", ATTRIBUTE_WRITES_GRANDFATHERED
    )
    assert not grown, "the list gained entries against the base commit:\n  " + "\n  ".join(grown)


def test_the_attribute_write_detector_sees_each_shape_and_skips_the_others() -> None:
    head = "import sys\n"
    bad = (
        "m = sys.modules['redis']\nm.Redis = object\n",
        "sys.modules['redis.asyncio'].Redis = object\n",
        "m = sys.modules.get('x') or object()\nif m:\n    m.y = 1\n",
        "from unittest.mock import patch\nwith patch.dict(sys.modules):\n    sys.modules['x'].y = 1\n",
    )
    good = (
        "m = object()\nm.y = 1\n",
        "def f():\n    sys.modules['x'].y = 1\n",
        "sys.modules['x'] = object()\n",
    )
    for src in bad:
        assert module_attribute_writes(parse_cache.parse(head + src)), src
    for src in good:
        assert not module_attribute_writes(parse_cache.parse(head + src)), src
