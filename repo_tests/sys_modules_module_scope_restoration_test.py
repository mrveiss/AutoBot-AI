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
from repo_tests._ratchet_base import added_entries, base_table  # noqa: E402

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
#: Six entries were added in #18181 because the DETECTOR widened (module-scope
#: `X.setitem(sys.modules, ..)`, `sys.modules.update(..)`, `patch.dict(sys.modules, ..)`), not because
#: the tree grew. They are unaudited: `sys.modules.update(..)` is both a write and a restore, so some
#: may already restore. The audit belongs to the class issue #18893.
GRANDFATHERED = frozenset(
    {
        "autobot-backend/chat_workflow/cot_events_test.py",
        "autobot-backend/chat_workflow/graph_inject_warning_test.py",
        "autobot-backend/chat_workflow/tool_loop_detection_test.py",
        "autobot-backend/code_intelligence/anti_pattern_detector_test.py",
        "autobot-backend/constants/network_constants.py",
        "autobot-backend/knowledge_sync_incremental_test.py",
        "autobot-backend/llc/tests/test_autobot_agent_adapter.py",
        "autobot-backend/onboarding/doctor_test.py",
        "autobot-backend/services/knowledge/test_contradiction_detector.py",
        "autobot-backend/services/knowledge/test_doc_indexer.py",
        "autobot-backend/services/knowledge/test_doc_indexer_dim_mismatch.py",
        "autobot-backend/services/npu_worker_embedding_failures_test.py",
        "autobot-backend/tests/agents/test_json_formatter_agent.py",
        "autobot-backend/tests/agents/test_memory_hooks.py",
        "autobot-backend/tests/llm_interface_pkg/test_provider_metadata.py",
        "autobot-backend/tests/test_system_health_registry.py",
        "autobot-backend/tests/test_tool_schema_correction.py",
        "autobot-slm-backend/api/code_source_test.py",
        "autobot-slm-backend/services/jwks_verifier_test.py",
        "autobot-slm-backend/services/node_ssh_password_20046_test.py",
        "autobot-slm-backend/services/reconciler_check_node_health_test.py",
        "autobot-slm-backend/services/self_model_store_test.py",
        "autobot-slm-backend/tests/api/conftest.py",
        "autobot-slm-backend/tests/services/test_auth_revocation_store_18663.py",
        "autobot-slm-backend/tests/services/test_deactivated_user_token_20443.py",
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


def _module_scope_statements(statements):
    """Every statement executed at import: descends `if`/`try`/`for`/`with`, stops at `def`/`class`."""
    for stmt in statements:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        yield stmt
        for field in ("body", "orelse", "finalbody"):
            yield from _module_scope_statements(getattr(stmt, field, []))
        for handler in getattr(stmt, "handlers", []):
            yield from _module_scope_statements(handler.body)


def _is_sys_modules(node: ast.AST) -> bool:
    """`<anything>.modules`, or the string "sys.modules" that `patch.dict` also accepts."""
    if isinstance(node, ast.Attribute):
        return node.attr == "modules"
    return isinstance(node, ast.Constant) and node.value == "sys.modules"


def _writes_sys_modules(call: ast.Call) -> bool:
    """`X.setitem(sys.modules, ..)`, `sys.modules.update(..)` or `patch.dict(sys.modules, ..)`."""
    func = call.func
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr == "update":
        return _is_sys_modules(func.value)
    first_is_modules = bool(call.args) and _is_sys_modules(call.args[0])
    if func.attr == "setitem":
        return first_is_modules
    patcher = func.value.attr if isinstance(func.value, ast.Attribute) else getattr(func.value, "id", "")
    return func.attr == "dict" and patcher == "patch" and first_is_modules


def module_scope_sys_modules_writes(tree: ast.Module) -> list[int]:
    """Line numbers of `sys.modules[...] = ...` reachable at import time."""
    found: list[int] = []
    for stmt in _module_scope_statements(tree.body):
        if isinstance(stmt, ast.Assign):
            found.extend(
                stmt.lineno
                for target in stmt.targets
                if isinstance(target, ast.Subscript) and _is_sys_modules(target.value)
            )
    return found


def module_scope_sys_modules_call_writes(tree: ast.Module) -> list[int]:
    """Line numbers of a module-scope CALL that writes `sys.modules` and is never undone by itself (#18181).

    The Assign matcher cannot see these: `pytest.MonkeyPatch().setitem(sys.modules, ..)` hid two
    onboarding files from this guard. Only a bare statement counts. A `with patch.dict(..)` restores
    on exit, still inside the import, so it never outlives the module. `patch.dict(..).start()` has
    no such exit and is flagged.
    """
    found: list[int] = []
    for stmt in _module_scope_statements(tree.body):
        if not (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)):
            continue
        call = stmt.value
        started = isinstance(call.func, ast.Attribute) and call.func.attr == "start"
        if started and isinstance(call.func.value, ast.Call):
            call = call.func.value
        if _writes_sys_modules(call):
            found.append(stmt.lineno)
    return found


def uses_stubset(tree: ast.Module) -> bool:
    """True when the file constructs a `StubSet`, read from the AST, never from its text.

    A comment or docstring that says "StubSet" must not pass. The StubSet owns its keys and gives
    them back through `detach()` / `restore()` (rule 5 in `testkit/module_stubs.py`), so a file
    that writes through it has its restoration in the one place the guard can trust.
    """
    return any(
        isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "StubSet")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "StubSet")
        )
        for node in ast.walk(tree)
    )


def _tracked_python() -> list[Path]:
    """Enumerated through the canonical helper (#15926), not a direct git call."""
    root = repo_root()
    return [root / rel for rel in tracked_paths(root, "*.py")]


def _leaks(tree: ast.Module, source: str) -> bool:
    """A module-scope write nothing undoes. A StubSet owns its keys; the call shapes get no text fallback.

    `_RESTORES` is a text match, so an incidental `sys.modules.pop` satisfies it. That legacy
    fallback is kept for the Assign shape only; a call-shaped write is accepted solely through StubSet.
    """
    assigns = module_scope_sys_modules_writes(tree)
    calls = module_scope_sys_modules_call_writes(tree)
    if not (assigns or calls) or uses_stubset(tree):
        return False
    return bool(calls) or not _RESTORES.search(source)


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
    "update": "import sys\nsys.modules.update({'x': object()})\n",
    "patch.dict": "import sys\nfrom unittest.mock import patch\npatch.dict(sys.modules, {'x': 1}).start()\n",
}


def test_the_detector_sees_each_module_scope_call_shape() -> None:
    """Known bad, one control per shape: the Assign matcher alone hid two onboarding files (#18181)."""
    for shape, src in _BAD_CALL_SHAPES.items():
        tree = parse_cache.parse(src)
        assert module_scope_sys_modules_call_writes(tree), f"detector misses the {shape} shape"
        assert _leaks(tree, src), f"a bare {shape} write must count as a leak"


def test_a_with_block_patch_dict_and_a_function_scope_call_are_not_flagged() -> None:
    """Contrast pair: a `with` restores on exit, inside the import, and a `def` body never runs at import."""
    with_src = "import sys\nfrom unittest.mock import patch\nwith patch.dict(sys.modules, {'x': 1}):\n    pass\n"
    def_src = "import sys\ndef f():\n    sys.modules.update({'x': 1})\n"
    for src in (with_src, def_src):
        assert not module_scope_sys_modules_call_writes(parse_cache.parse(src))


def test_a_stubset_is_accepted_and_the_word_alone_is_not() -> None:
    """Good control: a write beside a real `StubSet()` passes. A comment or an import of the name does not."""
    good = "from testkit.module_stubs import StubSet\n_S = StubSet()\n_S.install_package('x', 'p')\n"
    assert not _leaks(parse_cache.parse(good), good)
    paired = _BAD_CALL_SHAPES["update"] + "_S = StubSet()\n"
    assert not _leaks(parse_cache.parse(paired), paired)
    text_only = _BAD_CALL_SHAPES["update"] + "# uses StubSet\nfrom testkit.module_stubs import StubSet\n"
    assert _leaks(parse_cache.parse(text_only), text_only)


def test_an_incidental_pop_does_not_excuse_a_call_shaped_write() -> None:
    """`_RESTORES` is text. It still excuses the old Assign shape, but never a call-shaped write."""
    src = _BAD_CALL_SHAPES["update"] + "def unrelated():\n    sys.modules.pop('y', None)\n"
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
