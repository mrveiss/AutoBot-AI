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

# One statement per word the SQL rule reads only at the start of the text, each with a value from outside.
_STATEMENTS = (
    "TRUNCATE {name}",
    "GRANT ALL ON {name} TO app",
    "REVOKE ALL ON {name} FROM app",
    "SET search_path TO {name}",
    "VACUUM {name}",
    "SHOW TABLES LIKE '{name}'",
    "REPLACE INTO {name} VALUES (1)",
    "MERGE INTO {name} USING staged ON true",
    "UPSERT INTO {name} VALUES (1)",
    "COPY {name} TO STDOUT",
    "EXPLAIN ANALYZE {name}",
    "ANALYZE VERBOSE {name}",
    "REINDEX TABLE {name}",
    "ATTACH DATABASE '{name}' AS extra",
    "DETACH DATABASE {name}",
    "SAVEPOINT {name}",
    "ROLLBACK TO SAVEPOINT {name}",
    "RELEASE SAVEPOINT {name}",
    "LOCK TABLE {name}",
    "CALL {name}()",
    "REFRESH MATERIALIZED VIEW {name}",
    "LISTEN {name}",
    "NOTIFY {name}",
    "RESET search_path /* {name} */",
    "EXEC sp_rename {name}",
    "DECLARE {name} CURSOR FOR rows",
    "FETCH NEXT IN {name}",
    "PREPARE {name} AS SELECT 1",
    "DEALLOCATE {name}",
    "CLUSTER {name} USING idx",
    "CHECKPOINT; {name}",
    "DISCARD ALL; {name}",
    "DESCRIBE TABLE {name}",
    "RENAME TABLE {name} TO old",
    "COMMENT ON TABLE {name} IS 'x'",
    "UNLISTEN {name}",
)

_SECURITY = [
    ("hardcoded_password", 'url = f"postgresql://admin:hunter2hunter2@{host}/db"\n'),  # pragma: allowlist secret
    *[("sql_injection", f'cursor.execute(f"{statement}")\n') for statement in _STATEMENTS],
    ("path_traversal", 'gzip.open(f"/data/{name}")\n'),
    ("path_traversal", 'bz2.open(filename=f"/data/{name}")\n'),
    ("path_traversal", 'lzma.open("/data/" + name)\n'),
    ("path_traversal", 'codecs.open(f"/data/{name}")\n'),
    ("path_traversal", 'os.open("/data/" + name, 0)\n'),
    ("weak_encryption", "import Crypto.Cipher.DES\n"),
    ("debug_mode_enabled", "DEBUG = 1\n"),
    ("debug_mode_enabled", "DEBUG: bool = True\n"),
    ("insecure_random", "value = random.randint(0, 9)\nsession_token = value\n"),
    ("insecure_random", 'seed = random.randint(0, 999999)\napi_key = f"ak_{seed}"\n'),
    ("insecure_random", "raw = random.randint(0, 999999)\ntoken = hashlib.sha256(str(raw).encode()).hexdigest()\n"),
]

# Text, and names handed to other calls, that are not what the rules look for.
_NOT_SECURITY = [
    ("sql_injection", 'tool.execute(f"Set volume to {level}")\n'),
    ("sql_injection", 'ssh.execute(f"systemctl show {unit}")\n'),
    ("insecure_random", "server = random.choice(servers)\nsession = connect(server)\n"),
    ("insecure_random", 'shard = random.randint(0, 3)\ncache_key = f"q:{shard}"\n'),
    ("debug_mode_enabled", "class LogLevel(IntEnum):\n    DEBUG = 1\n"),
]

_PERFORMANCE = [
    ("sync_in_async", "from time import sleep\nasync def f():\n    sleep(1)\n"),
    ("blocking_io_in_async", "import requests as rq\nasync def f(url):\n    rq.get(url)\n"),
    ("blocking_io_in_async", "async def f(cmd):\n    subprocess.check_call(cmd)\n"),
    ("blocking_io_in_async", "from io import open\nasync def f(path):\n    open(path)\n"),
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


@pytest.mark.parametrize("rule,code", _NOT_SECURITY)
def test_security_false_case_is_not_reported(tmp_path, rule, code):
    findings = SecurityAnalyzer().analyze_file(_file(tmp_path, code))
    assert findings.files_not_analysed == 0
    assert rule not in [finding.vulnerability_type.value for finding in findings]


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
