# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Cases a second reading found the security, performance and Redis rules missing (#24524)."""

import textwrap

import pytest

from code_intelligence.performance_analysis import PerformanceAnalyzer
from code_intelligence.redis_optimizer import RedisOptimizer
from code_intelligence.security import SecurityAnalyzer

# The opening words of statements the SQL rule did not know; each is completed with a value from outside.
_STATEMENTS = (
    "truncate grant revoke set vacuum show replace merge upsert copy explain analyze reindex attach detach "
    "savepoint rollback release lock call refresh listen notify reset exec declare fetch prepare deallocate "
    "cluster checkpoint discard describe rename comment"
).split()

_SECURITY = [
    ("hardcoded_password", 'url = f"postgresql://admin:hunter2hunter2@{host}/db"\n'),  # pragma: allowlist secret
    *[("sql_injection", f'cursor.execute(f"{word.upper()} {{name}}")\n') for word in _STATEMENTS],
    ("path_traversal", 'gzip.open(f"/data/{name}")\n'),
    ("path_traversal", 'bz2.open(filename=f"/data/{name}")\n'),
    ("path_traversal", 'lzma.open("/data/" + name)\n'),
    ("path_traversal", 'codecs.open(f"/data/{name}")\n'),
    ("path_traversal", 'os.open("/data/" + name, 0)\n'),
    ("weak_encryption", "import Crypto.Cipher.DES\n"),
    ("debug_mode_enabled", "DEBUG = 1\n"),
    ("debug_mode_enabled", "DEBUG: bool = True\n"),
    ("insecure_random", "value = random.randint(0, 9)\nsession_token = value\n"),
]

_PERFORMANCE = [
    ("sync_in_async", "from time import sleep\nasync def f():\n    sleep(1)\n"),
    ("blocking_io_in_async", "import requests as rq\nasync def f(url):\n    rq.get(url)\n"),
    ("blocking_io_in_async", "async def f(cmd):\n    subprocess.check_call(cmd)\n"),
    ("excessive_string_concat", 'def f(items):\n    out: str = ""\n    for item in items:\n        out += item\n'),
]

_LOOPS = [
    "def f(self, keys):\n    for key in keys:\n        self.redis_analytics.get(key)\n",
    "def f(keys):\n    client = get_redis()\n    for key in keys:\n        client.get(key)\n",
]


def _file(tmp_path, code):
    target = tmp_path / "sample.py"
    target.write_text(textwrap.dedent(code), encoding="utf-8")
    return str(target)


@pytest.mark.parametrize("rule,code", _SECURITY)
def test_security_case_is_reported_once(tmp_path, rule, code):
    findings = SecurityAnalyzer().analyze_file(_file(tmp_path, code))
    assert [finding.vulnerability_type.value for finding in findings].count(rule) == 1


def test_a_position_picked_at_random_does_not_make_the_element_random(tmp_path):
    findings = SecurityAnalyzer().analyze_file(_file(tmp_path, "i = random.randint(0, 3)\nsession_key = keys[i]\n"))
    assert findings == []


@pytest.mark.parametrize("rule,code", _PERFORMANCE)
def test_performance_case_is_reported_once(tmp_path, rule, code):
    findings = PerformanceAnalyzer().analyze_file(_file(tmp_path, code))
    assert [finding.issue_type.value for finding in findings].count(rule) == 1


@pytest.mark.parametrize("code", _LOOPS)
def test_a_client_known_by_its_name_or_getter_is_a_client(tmp_path, code):
    findings = RedisOptimizer().analyze_file(_file(tmp_path, code))
    assert [finding.optimization_type.value for finding in findings].count("loop_operations") == 1
