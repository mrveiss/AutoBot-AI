# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The python-suite evidence reads the junit shapes pytest really writes (#21359, #22910).

Restored from ``preboard_guard_lane_junit_21359_test.py`` (the lane #22910 folded into the stack run), against
``pipeline-scripts/suite_junit.py`` (the parser) and ``suite_evidence.py`` (the verdict and workflow commands).

The fixtures are not invented. Each is the element tree that ``_pytest/junitxml.py`` of pytest 9.2.0
(``junit_family=xunit1``, as the shards pass it) builds for that outcome: ``record_testreport`` for the
``testcase`` attributes, ``append_skipped`` for a call-time skip and an expected failure,
``append_collect_skipped`` for a skipped module, ``append_failure`` for a strict unexpected pass,
``append_collect_error`` for a module that does not import. The point they pin is the one an invented
``message=<reason>`` fixture hid: a COLLECTION skip carries the reason only in the element text, as the
``str()`` of a tuple.

Cases that changed with the code, deliberately:

* the stub reason of the two real-chromadb modules is now on ``SKIP_ALLOWLIST`` (``covered-by-dedicated-step``:
  a ci.yml step runs the file and fails on a skip), so it is asserted as allowed, not unreviewed; the
  missing-library reason stays unreviewed;
* the lane's ``overall=green/red`` and ``behind_base`` are gone: the verdict is ``status`` and the workflow
  commands are the notice or the capped errors of ``suite_evidence.workflow_commands``.
"""

from __future__ import annotations

import json

import pytest
import suite_evidence
import suite_junit
from repo_tests import _suite_evidence_support as support
from repo_tests._suite_evidence_support import RUNNER_DIR, passing, shard_artifact

_M = "repo_tests/m_test.py"
_CHROMA_A = "repo_tests/backup_embeddings_on_real_chroma_19647_test.py"
_CHROMA_B = "repo_tests/chromadb_missing_key_serving_where_18820_test.py"
_IMPORT_REASON = "could not import 'chromadb': No module named 'chromadb'"
_STUB_REASON = "chromadb is stubbed, not the real library"


def _module_name(file: str) -> str:
    return file[:-3].replace("/", ".")


def _collector(file: str, child: str, *, family: str = "xunit1") -> str:
    """A skipped or broken MODULE: ``classname=""``, ``name`` the dotted module, no ``line``."""
    file_attr = f' file="{file}"' if family == "xunit1" else ""
    return f'<testcase classname="" name="{_module_name(file)}"{file_attr} time="0.000">{child}</testcase>'


def _importorskip_text(file: str) -> str:
    """``str((path, lineno, "Skipped: ..."))``: repr picks double quotes because the reason holds single ones."""
    return f"('{RUNNER_DIR}/{file}', 25, \"Skipped: {_IMPORT_REASON}\")"


def _module_skip_text(file: str, reason: str) -> str:
    return f"('{RUNNER_DIR}/{file}', 27, 'Skipped: {reason}')"


def _collection_skip(file: str, text: str, *, family: str = "xunit1") -> str:
    return _collector(file, f'<skipped message="collection skipped">{text}</skipped>', family=family)


def _document(*cases: str) -> str:
    """The whole file, as ``pytest_sessionfinish`` writes it."""
    suite = (
        '<testsuite name="pytest" errors="0" failures="0" skipped="0" tests="0" time="1.000" '
        'timestamp="2026-01-01T00:00:00+00:00" hostname="runner">'
    )
    head = '<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests">'
    return f"{head}{suite}{''.join(cases)}</testsuite></testsuites>"


def _parse(tmp_path, *cases: str) -> dict:
    path = tmp_path / "junit.xml"
    path.write_text(_document(*cases), encoding="utf-8")
    return suite_junit.parse_junit(path)


def _skip(nodeid: str, reason: str) -> dict[str, str]:
    return {"nodeid": nodeid, "reason": reason}


# ------------------------------------------------------------------ skips, in every shape pytest writes


def test_a_module_skipped_by_importorskip_keeps_its_reason_from_the_element_text(tmp_path) -> None:
    parsed = _parse(tmp_path, _collection_skip(_CHROMA_A, _importorskip_text(_CHROMA_A)))
    assert parsed["skipped"] == [_skip(_CHROMA_A, _IMPORT_REASON)] and parsed["executed"] == 0
    assert not suite_evidence.is_allowed_skip(_CHROMA_A, _IMPORT_REASON)


def test_a_module_skipped_by_pytest_skip_at_module_level_keeps_its_reason(tmp_path) -> None:
    text = _module_skip_text(_CHROMA_B, _STUB_REASON)
    parsed = _parse(tmp_path, _collection_skip(_CHROMA_B, text))
    assert parsed["skipped"] == [_skip(_CHROMA_B, _STUB_REASON)]
    # Changed with the code: the stub reason is reviewed now (a dedicated ci.yml step fails on its skip).
    assert suite_evidence.is_allowed_skip(_CHROMA_B, _STUB_REASON)


def test_a_multi_line_collection_reason_is_cut_at_its_first_line(tmp_path) -> None:
    text = f"('{RUNNER_DIR}/{_M}', 3, 'Skipped: first line\\nsecond line')"
    assert _parse(tmp_path, _collection_skip(_M, text))["skipped"] == [_skip(_M, "first line")]


def test_a_collection_skip_with_unreadable_text_keeps_the_marker_reason_and_is_unreviewed(tmp_path) -> None:
    parsed = _parse(tmp_path, _collection_skip(_CHROMA_A, "nothing readable here"))
    assert parsed["skipped"] == [_skip(_CHROMA_A, "collection skipped")]
    assert not suite_evidence.is_allowed_skip(_CHROMA_A, "collection skipped")


def test_a_call_time_skip_takes_its_reason_from_the_message_attribute(tmp_path) -> None:
    child = f'<skipped type="pytest.skip" message="ansible-playbook is not installed">{RUNNER_DIR}/{_M}:14: x</skipped>'
    parsed = _parse(tmp_path, support.case(_M, "test_a[x-1]", child=child))
    assert parsed["skipped"] == [_skip(f"{_M}::test_a[x-1]", "ansible-playbook is not installed")]


def test_a_skipif_in_a_test_class_is_a_node_id_with_the_class(tmp_path) -> None:
    reason = "python3.10 not installed"
    child = f'<skipped type="pytest.skip" message="{reason}">{RUNNER_DIR}/{_M}:12: {reason}</skipped>'
    case = (
        f'<testcase classname="{_module_name(_M)}.TestFloor" name="test_a" file="{_M}" line="12" time="0.001">'
        f"{child}</testcase>"
    )
    assert _parse(tmp_path, case)["skipped"] == [_skip(f"{_M}::TestFloor::test_a", reason)]


def test_a_skip_whose_reason_is_literally_the_collection_marker_is_a_call_time_skip(tmp_path) -> None:
    reason = "collection skipped"
    child = f'<skipped type="pytest.skip" message="{reason}">{RUNNER_DIR}/{_M}:14: {reason}</skipped>'
    parsed = _parse(tmp_path, support.case(_M, "test_a", child=child))
    assert parsed["skipped"] == [_skip(f"{_M}::test_a", "collection skipped")]


def test_xunit2_has_no_file_attribute_so_the_dotted_module_names_the_file(tmp_path) -> None:
    case = _collection_skip(_CHROMA_A, _importorskip_text(_CHROMA_A), family="xunit2")
    parsed = _parse(tmp_path, case)
    assert parsed["skipped"] == [_skip(_module_name(_CHROMA_A), _IMPORT_REASON)]
    assert not suite_evidence.is_allowed_skip(_module_name(_CHROMA_A), _IMPORT_REASON)


# ------------------------------------------------------------------ what RAN, in every shape pytest writes


def test_an_expected_failure_ran_and_is_not_a_skip(tmp_path) -> None:
    child = '<skipped type="pytest.xfail" message="known defect"/>'
    parsed = _parse(tmp_path, support.case(_M, "test_x", child=child))
    assert parsed["skipped"] == [] and parsed["executed"] == 1 and parsed["ran"] == {_M}


def test_a_strict_unexpected_pass_is_a_failure(tmp_path) -> None:
    child = '<failure message="[XPASS(strict)] known defect">[XPASS(strict)] known defect</failure>'
    parsed = _parse(tmp_path, support.case(_M, "test_x", child=child))
    expected = {"nodeid": f"{_M}::test_x", "kind": "failure", "message": "[XPASS(strict)] known defect"}
    assert parsed["failed"] == [expected]


def test_a_module_that_does_not_import_is_an_error_on_the_file(tmp_path) -> None:
    child = '<error message="collection failure">ImportError: no module named x</error>'
    parsed = _parse(tmp_path, _collector(_M, child))
    assert parsed["failed"] == [{"nodeid": _M, "kind": "error", "message": "collection failure"}]


# ------------------------------------------------------------------ the verdict on those shapes


def _real_shard(*cases: str, **meta):
    return shard_artifact(1, 1, [*passing(_M, 3), *cases], **meta)


def test_a_real_chromadb_module_that_cannot_import_the_library_is_red(tmp_path) -> None:
    cases = (
        _collection_skip(_CHROMA_A, _importorskip_text(_CHROMA_A)),
        _collection_skip(_CHROMA_B, _module_skip_text(_CHROMA_B, _STUB_REASON)),
    )
    result = support.evidence_verdict(tmp_path, [_real_shard(*cases, required_files=[_M, _CHROMA_A, _CHROMA_B])])
    assert result["status"] == "failure"
    assert result["skip_classes"] == {"covered-by-dedicated-step": 1, "equivalent-to-suite": 0, "unreviewed": 1}
    assert [s["allowed"] for s in result["skipped_tests"]] == [False, True]


def test_a_module_skipped_for_an_unreviewed_reason_is_red(tmp_path) -> None:
    text = _module_skip_text(_CHROMA_A, "somebody added a new reason")
    result = support.evidence_verdict(tmp_path, [_real_shard(_collection_skip(_CHROMA_A, text))])
    assert result["status"] == "failure" and result["skip_classes"]["unreviewed"] == 1


def test_a_module_that_fails_to_import_is_red(tmp_path) -> None:
    child = '<error message="collection failure">ImportError</error>'
    result = support.evidence_verdict(tmp_path, [_real_shard(_collector(_M, child))])
    assert result["status"] == "failure"
    assert f"failed: {_M} (error): collection failure" in result["problems"]


# ------------------------------------------------------------------ the workflow commands


def _result(tmp_path, *cases: str, **meta) -> dict:
    return support.evidence_verdict(tmp_path, [_real_shard(*cases, **meta)])


def _red(result: dict, problems: list[str]) -> dict:
    return {**result, "status": "failure", "problems": problems}


def test_a_green_run_is_a_single_notice_with_status_and_executed(tmp_path) -> None:
    result = _result(tmp_path)
    assert suite_evidence.workflow_commands(result) == ["::notice::python-suite evidence success: executed=3"]


def test_a_run_with_allowlisted_skips_is_still_a_notice(tmp_path) -> None:
    case = support.skipped(
        _CHROMA_A, "test_a", _STUB_REASON
    )  # #22975: a skip still on the allowlist (the promtool one was retired)
    lines = suite_evidence.workflow_commands(_result(tmp_path, case, required_files=[_M]))
    assert len(lines) == 1 and lines[0].startswith("::notice::python-suite evidence success")


def test_a_red_run_is_an_error_per_problem_with_percent_and_newlines_escaped(tmp_path) -> None:
    result = _red(_result(tmp_path), ["first\nsecond 100%", "cr\rend"])
    assert suite_evidence.workflow_commands(result) == ["::error::first%0Asecond 100%25", "::error::cr%0Dend"]


def test_the_error_lines_are_capped_below_the_annotation_limit(tmp_path) -> None:
    result = _red(_result(tmp_path), [f"p{i}" for i in range(30)])
    lines = suite_evidence.workflow_commands(result)
    assert len(lines) == suite_evidence.MAX_ERROR_LINES == 9
    assert lines[-1] == "::error::p8"


def test_check_prints_the_summary_then_the_commands_and_exits_by_status(tmp_path, capsys) -> None:
    folder = support.write_shards(tmp_path / "s", [_real_shard()])
    assert suite_evidence.main(["check", "--shards", str(folder)]) == 0
    out = capsys.readouterr().out
    assert "## python-suite evidence: success" in out
    assert "\n::notice::python-suite evidence success: executed=3\n" in out


def test_check_exits_non_zero_and_prints_errors_for_a_red_run(tmp_path, capsys) -> None:
    child = '<error message="collection failure">ImportError</error>'
    folder = support.write_shards(tmp_path / "s", [_real_shard(_collector(_M, child))])
    assert suite_evidence.main(["check", "--shards", str(folder)]) == 1
    assert f"::error::failed: {_M} (error): collection failure" in capsys.readouterr().out


# ------------------------------------------------------------------ a shard reported twice


def test_a_duplicate_shard_number_is_a_problem_naming_the_shard(tmp_path) -> None:
    first, second = shard_artifact(1, 2, passing(_M, 3)), shard_artifact(1, 2, passing(_M, 3))
    second["meta"]["required_files"] = []
    folder = support.write_shards(tmp_path, [first])
    other = folder / "python-suite-evidence-1b"
    other.mkdir()
    (other / "shard-meta.json").write_text(json.dumps(second["meta"]), encoding="utf-8")
    (other / "junit.xml").write_text(second["junit"], encoding="utf-8")
    result = suite_evidence.evaluate_suite_evidence(folder, 2)
    assert result["status"] == "failure"
    assert "shard 1 reported more than once" in result["problems"]


def test_shard_problems_names_every_duplicated_shard() -> None:
    metas = [{"shard": n, "splits": 3} for n in (1, 1, 2, 3, 3)]
    assert suite_evidence.shard_problems(metas, 3) == [
        "shard 1 reported more than once",
        "shard 3 reported more than once",
    ]
    assert suite_evidence.shard_problems(metas[1:4], 3) == []


@pytest.mark.parametrize("numbers", [[1], [1, 2]])
def test_distinct_shards_report_no_duplicate(numbers) -> None:
    metas = [{"shard": n, "splits": len(numbers)} for n in numbers]
    assert suite_evidence.shard_problems(metas, 0) == []
