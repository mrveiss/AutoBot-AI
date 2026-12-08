# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Exception text never reaches a client-visible sink: a shrink-only ratchet (#17601 AC3).

**What is counted.** In every tracked non-test ``.py`` file under ``autobot-backend/``, each place where the text of
an ``except ... as NAME`` exception flows into an ``HTTPException`` detail, a ``JSONResponse``/``Response`` body, a
returned dict, or a ``send_json``/``send_text`` call inside the handler. The detector, its taint rules and its blind
spots are in ``repo_tests/exception_text_sinks.py``; the baseline is
``repo_tests/exception_text_to_client_baseline.txt``, a SET of site keys that only shrinks. A site not in it fails;
a baselined site that no longer exists fails with an instruction to delete the entry; and the set may not grow
against the base commit.

**The boundary, declared.** Not seen: a helper that receives the exception as a parameter (``_err(e)``,
``handle_ai_stack_error(error)``, ``safe_http_detail(e, ...)``); a pydantic model fed the text
(``ComponentHealth(detail=...)``); ``raise_catalog_error(additional_context=...)``; text that never touched the
bound name (``traceback.format_exc()``); a handler without ``as NAME``; ``autobot-slm-backend`` and other roots.
Test files (``*_test.py``, ``test_*.py``, ``conftest.py``, ``tests/``) are out of scope. Helper-parameter sites are
fixed at the helper, which this guard does not follow.

**Freeze, measured on origin/main (2026-12-08).** AST detector: **185** sites in **107** files out of 3183 files.
Second derivation (ad hoc text scan: ``except .. as NAME`` blocks by indentation, sink tokens, exception-text
patterns on the same or the next three lines): **207** matching lines in **108** files. The sets are not equal and
the gap was read, not averaged: the 6 files only the text scan flags are a model keyword
(``ComponentHealth(detail=...)``), a non-text attribute (``exc.level.value``) and helper-wrapped calls
(``forbidden(exc)``, ``_send_json(ws, ...)``), all outside the declared boundary; the 5 files only the AST sees:
``personality.py`` returns it through ``detail = str(exc)`` (read); the other four were not individually read.

**Folded guard.** ``autobot-backend/api/server_error_detail_test.py`` (a regex over 9 files, #17601) is removed:
this ratchet reads those 9 files too (``test_the_files_the_old_guard_covered_stay_clean``) and its pattern is a
known positive here. Its by-design exception, two ``marketplace_sources.py`` parse messages, is baselined with a
comment.

**Open PRs.** #22932 and #22956 fix helper-parameter sites (``_build_error_message(error)``,
``handle_ai_stack_error(error)``) and a dict key assigned in a loop outside the handler; this detector cannot see
those, so there is nothing of theirs to delete from the baseline when they land."""

from __future__ import annotations

from pathlib import Path

from repo_tests._paths import repo_root
from repo_tests._ratchet_base import added_entries, base_text
from repo_tests._reach import declare
from repo_tests.exception_text_sinks import find_sites

from autobot_shared.testfile_names import is_test_filename
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ROOT = "autobot-backend"
_BASELINE_REL = "repo_tests/exception_text_to_client_baseline.txt"
#: The files the folded guard (``api/server_error_detail_test.py``) read.
_FOLDED_FILES = tuple(
    f"autobot-backend/api/{name}.py"
    for name in (
        "knowledge_chroma",
        "chat",
        "analytics",
        "diagnostics",
        "mcp_registry",
        "knowledge_site_map",
        "onboarding",
        "skills_hub",
        "marketplace_sources",
    )
)
_BY_DESIGN_FILE = "autobot-backend/api/marketplace_sources.py"


def parse_baseline(text: str) -> frozenset[str]:
    """The site keys in a baseline file; ``#`` lines and blanks are comments."""
    return frozenset(ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#"))


def _is_test_path(rel: str) -> bool:
    return is_test_filename(rel, include_js=False) or "/tests/" in rel


def _population(root: Path) -> list[str]:
    try:
        return [p for p in tracked_paths(root, _ROOT) if p.endswith(".py") and not _is_test_path(p)]
    except EmptyEnumeration:
        return []


#: Non-test backend ``.py`` files this scan reads (3183 measured); mid-window floor, so a moved folder is not a clean 0.
REACH = declare(
    "exception-text-to-client-scan",
    discover=_population,
    growth=200,
    floor=3083,
    what="non-test backend python files",
    roots=(_ROOT,),
)


def measure(root: Path) -> frozenset[str]:
    """Every site key on this tree."""
    found: set[str] = set()
    for rel in _population(root):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if "except" not in text:
            continue
        try:
            found.update(find_sites(rel, text))
        except SyntaxError:
            continue
    return frozenset(found)


def violations(now: frozenset[str], baseline: frozenset[str]) -> list[str]:
    """What is wrong with the measured sites against *baseline*; empty when they are the same set."""
    problems = [
        f"{key}: exception text reaches a client-visible sink and is not in the baseline (#17601). "
        "Send the client a fixed message and log the exception."
        for key in sorted(now - baseline)
    ]
    problems += [
        f"{key}: no longer a site, so delete this line from {_BASELINE_REL}: the baseline only shrinks (#17601)."
        for key in sorted(baseline - now)
    ]
    return problems


def _keys(source: str) -> list[str]:
    return find_sites("x.py", source)


class TestTheDetectorWorksBeforeItsOutputIsRead:
    def test_it_finds_exception_text_in_an_http_exception_detail(self) -> None:
        text = (
            "def h():\n    try:\n        run()\n    except Exception as e:\n"
            '        raise HTTPException(status_code=500, detail=f"failed: {e}")\n'
        )
        assert len(_keys(text)) == 1 and "::h::HTTPException::" in _keys(text)[0]

    def test_it_finds_the_folded_guards_own_pattern(self) -> None:
        text = (
            "def h():\n    try:\n        run()\n    except Exception as exc:\n"
            '        raise HTTPException(500, f"x: {str(exc)}")\n'
        )
        assert len(_keys(text)) == 1

    def test_it_finds_text_carried_through_an_intermediate_name(self) -> None:
        text = (
            "def h():\n    try:\n        run()\n    except ValueError as e:\n        msg = str(e).strip()\n"
            '        note = "bad: " + msg\n        raise HTTPException(400, detail=note)\n'
        )
        assert len(_keys(text)) == 1

    def test_it_finds_a_returned_dict_and_a_dict_built_first(self) -> None:
        direct = 'def h():\n    try:\n        run()\n    except Exception as e:\n        return {"error": str(e)}\n'
        built = (
            "def h():\n    try:\n        run()\n    except Exception as e:\n"
            '        out = {"ok": False, "error": e.args[0]}\n        return out\n'
        )
        assert len(_keys(direct)) == 1 and "return-dict" in _keys(direct)[0]
        assert len(_keys(built)) == 1

    def test_it_finds_a_response_body_and_a_websocket_frame(self) -> None:
        text = (
            "async def h(websocket):\n    try:\n        run()\n    except Exception as e:\n"
            '        await websocket.send_json({"type": "error", "message": str(e)})\n'
            '        return JSONResponse({"detail": repr(e)}, status_code=500)\n'
        )
        kinds = sorted(k.split("::")[2] for k in _keys(text))
        assert kinds == ["JSONResponse", "ws-send"]

    def test_two_identical_sites_in_one_function_get_distinct_keys(self) -> None:
        one = "try:\n    run()\nexcept Exception as e:\n    raise HTTPException(500, detail=str(e))\n"
        text = "def h():\n" + "".join("    " + ln + "\n" for ln in (one + one).splitlines())
        keys = _keys(text)
        assert len(keys) == 2 and len(set(keys)) == 2

    def test_a_fixed_message_with_the_exception_only_logged_is_clean(self) -> None:
        text = (
            "def h():\n    try:\n        run()\n    except Exception as e:\n"
            '        logger.error("run failed: %s", e)\n        raise HTTPException(500, "Operation failed") from e\n'
        )
        assert _keys(text) == []

    def test_the_class_name_and_a_sanitising_helper_are_not_text(self) -> None:
        text = (
            "def h():\n    try:\n        run()\n    except Exception as e:\n"
            '        return {"kind": type(e).__name__, "detail": safe_http_detail(e, "failed")}\n'
        )
        assert _keys(text) == []

    def test_a_site_is_reported_in_its_own_handler_not_an_unrelated_one(self) -> None:
        text = "def h(e):\n    try:\n        run()\n    except Exception:\n" '        return {"error": str(e)}\n'
        assert _keys(text) == []


def test_the_baseline_check_fails_on_a_planted_site_and_on_a_stale_entry() -> None:
    assert violations(frozenset({"a", "b"}), frozenset({"a"}))  # a new site
    assert violations(frozenset({"a"}), frozenset({"a", "b"}))  # a fixed site still baselined: delete it
    assert violations(frozenset({"b"}), frozenset({"a"}))  # one fixed, one added elsewhere: both reported
    assert not violations(frozenset({"a"}), frozenset({"a"}))
    assert "delete" in violations(frozenset(), frozenset({"a"}))[0]


def test_the_baseline_file_is_sorted_unique_and_keys_are_well_formed() -> None:
    lines = [
        ln.strip()
        for ln in (repo_root() / _BASELINE_REL).read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert lines == sorted(set(lines)), "keep the baseline sorted, one key per line"
    assert all(len(k.split("::")) == 4 and k.startswith(f"{_ROOT}/") for k in (k.split("#")[0] for k in lines))


def test_exception_text_does_not_reach_a_client() -> None:
    root = repo_root()
    assert (root / _ROOT).is_dir(), f"{_ROOT} has moved; this guard reads it by path"
    baseline = parse_baseline((root / _BASELINE_REL).read_text(encoding="utf-8"))
    assert not violations(measure(root), baseline)


def test_the_files_the_old_guard_covered_stay_clean() -> None:
    """The nine files ``api/server_error_detail_test.py`` read: in scope, with only the by-design sites."""
    root = repo_root()
    population = set(_population(root))
    assert set(_FOLDED_FILES) <= population, "a folded file left the scan"
    baseline = parse_baseline((root / _BASELINE_REL).read_text(encoding="utf-8"))
    in_folded = {k for k in measure(root) if k.split("::")[0] in _FOLDED_FILES}
    assert {k.split("::")[0] for k in in_folded} <= {_BY_DESIGN_FILE}, sorted(in_folded)
    assert len(in_folded) <= 2, sorted(in_folded)  # the two marketplace parse messages
    assert {k for k in baseline if k.split("::")[0] in _FOLDED_FILES} == in_folded


def test_the_baseline_was_not_raised_against_the_base() -> None:
    root = repo_root()
    base = base_text(root, _BASELINE_REL)
    if base is None:
        return  # the ratchet is new at this base; nothing to compare against yet
    grown = added_entries(parse_baseline((root / _BASELINE_REL).read_text(encoding="utf-8")), parse_baseline(base))
    assert not grown, f"the baseline gained entries against the base (#17601); it only shrinks: {grown}"
