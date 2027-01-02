# Copyright 2025-2027 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Each performance rule reports its real case and none of the false ones (#24524)."""

import textwrap

import pytest

from code_intelligence.performance_analysis import PerformanceAnalyzer

_REAL = [
    (
        "nested_loop_complexity",
        """
        def f(items):
            for a in items:
                for b in items:
                    print(a, b)
        """,
    ),
    (
        "sequential_awaits",
        """
        async def f():
            a = await one()
            b = await two()
            c = await three()
        """,
    ),
    (
        "blocking_io_in_async",
        """
        async def f(path):
            with open(path) as handle:
                return handle.read()
        """,
    ),
    (
        "repeated_computation",
        """
        def f(path):
            a = parse_config(path)
            b = parse_config(path)
            c = parse_config(path)
        """,
    ),
    (
        "memory_leak_risk",
        """
        def f(path):
            handle = open(path)
            return handle.read()
        """,
    ),
    (
        "n_plus_one_query",
        """
        def f(ids, cursor):
            for each in ids:
                cursor.execute("SELECT 1 WHERE id = ?", (each,))
        """,
    ),
    (
        "excessive_string_concat",
        """
        def f(items):
            out = ""
            for item in items:
                out += item.name + ", "
        """,
    ),
    (
        "unbatched_api_calls",
        """
        def f(urls):
            for url in urls:
                requests.get(url)
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(x):
            for i in range(len(x)):
                for j in range(i + 1, len(x)):
                    compare(x[i], x[j])
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(x):
            for i, a in enumerate(x):
                for b in x[i + 1 :]:
                    compare(a, b)
        """,
    ),
    (
        "memory_leak_risk",
        """
        def track(path):
            conn = sqlite3.connect(path)
            conn.execute("SELECT 1")
            conn.close()
        """,
    ),
    (
        "memory_leak_risk",
        """
        async def resolve(path, content):
            await asyncio.to_thread(lambda: open(path, "w", encoding="utf-8").write(content))
        """,
    ),
    (
        "n_plus_one_query",
        """
        async def store(self, chunks):
            for chunk in chunks:
                await self.collection.add(ids=[chunk.id], documents=[chunk.text])
        """,
    ),
    (
        "n_plus_one_query",
        """
        def f(client, rows):
            store = client.get_or_create_collection("notes")
            for row in rows:
                store.add(row)
        """,
    ),
]

_FALSE = [
    (
        "nested_loop_complexity",
        """
        def f(files):
            for file in files:
                for line in file.lines:
                    for match in find(line):
                        print(match)
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(items):
            for item in items:
                def g(others):
                    for other in others:
                        print(other)
        """,
    ),
    (
        "sequential_awaits",
        """
        async def f():
            a = await one()
            b = await two(a)
            c = await three(b)
        """,
    ),
    (
        "sequential_awaits",
        """
        async def f(db):
            await db.add_one()
            await db.add_two()
            await db.commit()
        """,
    ),
    (
        "blocking_io_in_async",
        """
        async def f(rows):
            return rows[0].get("name")
        """,
    ),
    (
        "blocking_io_in_async",
        """
        async def f(client, url):
            async with client.post(url) as reply:
                return reply
        """,
    ),
    (
        "repeated_computation",
        """
        async def f(a, b, c):
            await asyncio.to_thread(a)
            await asyncio.to_thread(a)
            await asyncio.to_thread(a)
        """,
    ),
    (
        "repeated_computation",
        """
        def f(request):
            a = request.get("a")
            b = request.get("a")
            c = request.get("a")
        """,
    ),
    (
        "memory_leak_risk",
        """
        def f(path, browser):
            '''Call open(path) first.'''
            fail_open("open(x)")
            os.open(path, 0)
            browser.open(path)
        """,
    ),
    (
        "n_plus_one_query",
        """
        def f(items, client, session):
            pipe = client.pipeline()
            for item in items:
                pipe.hset(item, "a", "b")
                session.add(item)
        """,
    ),
    (
        "n_plus_one_query",
        """
        def f(cursor):
            for row in cursor.fetchall():
                print(row)
        """,
    ),
    (
        "excessive_string_concat",
        """
        def f(items):
            for item in items:
                label = item.name + ":"
                label += "x"
                print(label, item.path + "/a")
        """,
    ),
    (
        "unbatched_api_calls",
        """
        def f(urls):
            for url in urls:
                urllib.parse.quote(url)
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(rows):
            for row in rows:
                for j in range(len(row)):
                    print(row[j])
        """,
    ),
    (
        "memory_leak_risk",
        """
        def track(path):
            conn = sqlite3.connect(path)
            try:
                conn.execute("SELECT 1")
            finally:
                conn.close()
        """,
    ),
    (
        "blocking_io_in_async",
        """
        async def f(dest, make):
            with dest.open("wb") as out, Path(dest).open() as other, make().open() as third:
                pass
        """,
    ),
    (
        "sequential_awaits",
        """
        async def f(self):
            await self.start_queue()
            await self.start_workers()
            await self.start_monitor()
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(x, n):
            for i in range(0, len(x), n):
                for v in x[i : i + n]:
                    print(v)
        """,
    ),
    (
        "nested_loop_complexity",
        """
        def f(x, n):
            for i in range(0, len(x), n):
                for j in range(i, min(i + n, len(x))):
                    print(x[j])
        """,
    ),
    (
        "n_plus_one_query",
        """
        def f(rows):
            collection = set()
            for row in rows:
                collection.add(row)
        """,
    ),
    (
        "list_for_lookup",
        """
        def f(kind):
            if kind in {"a", "b"}:
                return [k for k in ["a", "b"]]
        """,
    ),
]


def _scan(tmp_path, code):
    target = tmp_path / "sample.py"
    target.write_text(textwrap.dedent(code), encoding="utf-8")
    return PerformanceAnalyzer().analyze_file(str(target))


def _kinds(findings):
    return [finding.issue_type.value for finding in findings]


@pytest.mark.parametrize("rule,code", _REAL)
def test_real_case_is_reported_once(tmp_path, rule, code):
    assert _kinds(_scan(tmp_path, code)).count(rule) == 1


@pytest.mark.parametrize("rule,code", _FALSE)
def test_false_case_is_not_reported(tmp_path, rule, code):
    findings = _scan(tmp_path, code)
    assert findings.files_not_analysed == 0
    assert rule not in _kinds(findings)


def test_a_call_in_two_loops_is_reported_once_at_the_inner_loop(tmp_path):
    code = """
    def f(groups, cursor):
        for group in groups:
            for each in group:
                cursor.execute("SELECT 1")
    """
    assert _kinds(_scan(tmp_path, code)).count("n_plus_one_query") == 1


@pytest.mark.parametrize(
    "comment,reported,suppressed",
    [("# noqa", 0, 1), ("# noqa: ASYNC230", 0, 1), ("# noqa: E501", 1, 0), ("# nosec", 1, 0)],
)
def test_a_matching_suppression_comment_is_respected_and_counted(tmp_path, comment, reported, suppressed):
    findings = _scan(tmp_path, f"async def f(p):\n    with open(p) as handle:  {comment}\n        pass\n")
    assert _kinds(findings).count("blocking_io_in_async") == reported
    assert findings.suppressed_findings == suppressed


def test_the_summary_states_the_suppressed_count(tmp_path):
    (tmp_path / "a.py").write_text("async def f(p):\n    open(p).close()  # noqa\n", encoding="utf-8")
    analyzer = PerformanceAnalyzer(project_root=str(tmp_path))
    analyzer.analyze_directory()
    assert analyzer.get_summary()["suppressed_findings"] == 1


@pytest.mark.parametrize("code", ["def broken(:\n", "x = " + "1 + " * 5000 + "1\n"])
def test_a_file_no_rule_can_read_is_counted(tmp_path, code):
    assert _scan(tmp_path, code).files_not_analysed == 1
