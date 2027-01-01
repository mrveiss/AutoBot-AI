# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each security rule reports its real case and none of the false ones (#24524)."""

import textwrap
from pathlib import Path

import pytest

from code_intelligence.performance_analysis import PerformanceAnalyzer
from code_intelligence.security import SecurityAnalyzer

_REAL = [
    ("missing_input_validation", '@router.get("/x")\ndef f(name):\n    return name\n'),
    ("missing_input_validation", '@router.get("/x")\ndef f(*, name):\n    return name\n'),
    ("hardcoded_password", 'password = "hunter2hunter2"\n'),  # pragma: allowlist secret
    ("hardcoded_password", 'url = "postgresql://app:hunter2hunter2@db/x"\n'),  # pragma: allowlist secret
    ("weak_hash_algorithm", "digest = hashlib.md5(data).hexdigest()\n"),
    ("insecure_random", "session_token = random.randint(0, 9)\n"),
    ("sql_injection", 'cursor.execute(f"SELECT * FROM t WHERE id = {user_id}")\n'),
    ("sql_injection", 'cursor.execute("SELECT * FROM t WHERE id = %s" % user_id)\n'),
    ("path_traversal", 'open(f"/data/{name}")\n'),
    ("path_traversal", 'open("/data/" + name)\n'),
    ("debug_mode_enabled", "DEBUG = True\n"),
]

_FALSE = [
    ("missing_input_validation", '@router.get("/x")\ndef f():\n    return 1\n'),
    ("missing_input_validation", '@router.get("/x")\ndef f(user=Depends(current_user)):\n    return user\n'),
    ("hardcoded_password", '# password = "hunter2hunter2"\n'),  # pragma: allowlist secret
    ("hardcoded_password", '"""Use password="hunter2hunter2"."""\n'),  # pragma: allowlist secret
    ("hardcoded_password", 'password = input("password: ")\n'),
    ("hardcoded_password", 'class Kind(Enum):\n    PASSWORD = "credential"\n'),  # pragma: allowlist secret
    ("hardcoded_password", 'url = f"redis://user:{secret}@{host}"\n'),
    ("hardcoded_password", 'fields = {"password": "string"}\n'),  # pragma: allowlist secret
    ("weak_hash_algorithm", "digest = hashlib.md5(data, usedforsecurity=False).hexdigest()\n"),
    ("insecure_random", "delay = base + random.random()\n"),
    ("sql_injection", 'cursor.execute("SELECT * FROM t WHERE id = %s", (user_id,))\n'),
    ("sql_injection", 'COLUMNS = "a, b"\ncursor.execute(f"SELECT {COLUMNS} FROM t")\n'),
    ("sql_injection", 'marks = ",".join("?" * len(ids))\ncursor.execute(f"SELECT 1 FROM t WHERE id IN ({marks})")\n'),
    ("sql_injection", 'cursor.execute("SELECT a " "FROM t")\n'),
    ("path_traversal", 'open(path, "r+b")\n'),
    ("path_traversal", 'warn_fail_open(f"no {name}")\n'),
    ("path_traversal", 'webbrowser.open(f"http://{host}")\n'),
    ("path_traversal", "os.open(lock_dir + name, 0)\n"),
    ("debug_mode_enabled", 'class Level(Enum):\n    DEBUG = "debug"\n'),
]


def _scan(tmp_path, code):
    target = tmp_path / "sample.py"
    target.write_text(textwrap.dedent(code), encoding="utf-8")
    return SecurityAnalyzer().analyze_file(str(target))


def _kinds(findings):
    return [finding.vulnerability_type.value for finding in findings]


@pytest.mark.parametrize("rule,code", _REAL)
def test_real_case_is_reported_once(tmp_path, rule, code):
    assert _kinds(_scan(tmp_path, code)).count(rule) == 1


@pytest.mark.parametrize("rule,code", _FALSE)
def test_false_case_is_not_reported(tmp_path, rule, code):
    assert rule not in _kinds(_scan(tmp_path, code))


@pytest.mark.parametrize(
    "comment,reported,suppressed",
    [
        ("# nosec", 0, 1),
        ("# nosec B311 - jitter", 0, 1),
        ("# noqa: S311", 0, 1),
        ("# nosec B105", 1, 0),
        ("# noqa: E501", 1, 0),
    ],
)
def test_a_matching_suppression_comment_is_respected_and_counted(tmp_path, comment, reported, suppressed):
    findings = _scan(tmp_path, f"token = random.random()  {comment}\n")
    assert _kinds(findings).count("insecure_random") == reported
    assert findings.suppressed_findings == suppressed


def test_the_summary_states_the_suppressed_count(tmp_path):
    (tmp_path / "a.py").write_text("DEBUG = True  # nosec\n", encoding="utf-8")
    analyzer = SecurityAnalyzer(project_root=str(tmp_path))
    analyzer.analyze_directory()
    assert analyzer.get_summary()["suppressed_findings"] == 1


@pytest.mark.parametrize("table", ["security/patterns.py", "security/constants.py", "performance_analysis/patterns.py"])
def test_the_analyzers_do_not_report_their_own_pattern_tables(table):
    path = str(Path(__file__).parent / table)
    assert SecurityAnalyzer().analyze_file(path) == []
    assert PerformanceAnalyzer().analyze_file(path) == []
