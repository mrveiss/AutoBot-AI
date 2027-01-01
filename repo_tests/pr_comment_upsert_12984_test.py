# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""One sticky-PR-comment upsert (#12984).

Two things are checked and they are different kinds of evidence:

* BEHAVIOUR of `.github/actions/upsert-pr-comment/upsert_pr_comment.py`, run for real against a
  fake GitHub comments API on a local socket: no marker, marker on page 1, marker on page 3 (the
  bug the unpaginated copy had), several stale markers, a user quoting the marker.
* ABSENCE of a second implementation: no workflow `script:`/`run:` block and no Python source
  outside the action lists comments or edits a comment by id. A detector over text, so the
  contrast pair below shows it fires on the old shape and stays quiet on the fire-and-forget
  `createComment` calls that are deliberately not upserts.

What this does NOT cover: that the workflows wire the action correctly at run time. Workflows
cannot run locally; `test_the_caller_uses_the_action` reads their YAML.
"""

from __future__ import annotations

import ast
import functools
import importlib.util
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import yaml
from repo_tests._paths import repo_root
from repo_tests._reach import declare

from tools.lint import _parse_cache as parse_cache
from tools.lint._scan_helpers import EmptyEnumeration, tracked_paths

_ACTION_DIR = ".github/actions/upsert-pr-comment"
_HELPER = f"{_ACTION_DIR}/upsert_pr_comment.py"
_REPO = "o/r"
_PR = 7
_MARK = "<!-- test-report -->"


def _load():
    spec = importlib.util.spec_from_file_location("upsert_pr_comment", repo_root() / _HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


helper = _load()


_LIST_PATH = f"/repos/{_REPO}/issues/{_PR}/comments"


def _send_json(handler: BaseHTTPRequestHandler, status: int, payload, link: str | None = None) -> None:
    raw = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    if link:
        handler.send_header("Link", link)
    handler.send_header("Content-Length", str(len(raw)))
    handler.end_headers()
    handler.wfile.write(raw)


def _inject_502(fake: "FakeGitHub", handler: BaseHTTPRequestHandler) -> bool:
    """Answer 502 while the fake has failures queued (#22800); True when it did."""
    if fake.failing_reads <= 0:
        return False
    fake.failing_reads -= 1
    _send_json(handler, 502, {"message": "Bad Gateway"})
    return True


class FakeGitHub:
    """A comments API: pages by `per_page`/`page`, `Link: rel="next"`, records writes."""

    def __init__(self, comments: list[dict], per_page_cap: int = 2) -> None:
        self.comments = comments
        self.cap = per_page_cap
        self.reads: list[str] = []
        self.writes: list[tuple[str, str, dict]] = []
        self.failing_reads = 0  # the next N GETs answer 502 (#22800)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                url = urlparse(self.path)
                query = parse_qs(url.query)
                page = int(query.get("page", ["1"])[0])
                size = min(int(query.get("per_page", ["30"])[0]), fake.cap)
                fake.reads.append(self.path)
                if _inject_502(fake, self):
                    return
                chunk = fake.comments[(page - 1) * size : page * size]
                more = page * size < len(fake.comments)
                # The next-page link names the one listing route, never echoes the request path into a header.
                link = f'<{fake.base}{_LIST_PATH}?per_page={size}&page={page + 1}>; rel="next"' if more else None
                _send_json(self, 200, chunk, link)

            def _body(self) -> dict:
                return json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8"))

            def do_POST(self) -> None:
                fake.writes.append(("POST", self.path, self._body()))
                _send_json(self, 201, {"id": 9000})

            def do_PATCH(self) -> None:
                fake.writes.append(("PATCH", self.path, self._body()))
                _send_json(self, 200, {"id": 1})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _comment(cid: int, body: str, user_type: str = "Bot") -> dict:
    return {"id": cid, "body": body, "user": {"type": user_type}, "created_at": f"2026-01-01T00:00:{cid:02d}Z"}


def _filler(count: int, start: int = 1) -> list[dict]:
    return [_comment(start + i, f"unrelated {i}") for i in range(count)]


@pytest.fixture
def api(request):
    comments = request.param
    fake = FakeGitHub(comments)
    yield fake
    fake.close()


def _run(fake: FakeGitHub, body: str = "report") -> tuple[str, int]:
    return helper.upsert(fake.base, _REPO, _PR, "tok", _MARK, body)


@pytest.mark.parametrize("api", [_filler(5)], indirect=True)
def test_no_marker_creates_one_comment(api) -> None:
    assert _run(api) == ("created", 9000)
    assert [w[0] for w in api.writes] == ["POST"]
    assert api.writes[0][1] == f"/repos/{_REPO}/issues/{_PR}/comments"
    assert api.writes[0][2]["body"] == f"{_MARK}\nreport"


@pytest.mark.parametrize("api", [[_comment(1, f"{_MARK}\nold")] + _filler(4, 2)], indirect=True)
def test_marker_on_page_one_updates_it(api) -> None:
    assert _run(api) == ("updated", 1)
    assert [(w[0], w[1]) for w in api.writes] == [("PATCH", f"/repos/{_REPO}/issues/comments/1")]


@pytest.mark.parametrize("api", [_filler(4) + [_comment(5, f"{_MARK}\nold")]], indirect=True)
def test_marker_on_page_three_is_found_not_duplicated(api) -> None:
    """The bug: a copy that read page 1 only appended a new comment here."""
    assert _run(api) == ("updated", 5)
    assert [w[0] for w in api.writes] == ["PATCH"]
    assert len(api.reads) == 3, f"expected 3 pages read, got {api.reads}"


@pytest.mark.parametrize(
    "api", [_filler(3) + [_comment(4, f"{_MARK}\na"), _comment(5, "x"), _comment(6, f"{_MARK}\nb")]], indirect=True
)
def test_several_stale_markers_update_the_newest_and_touch_nothing_else(api) -> None:
    assert _run(api) == ("updated", 6)
    assert [(w[0], w[1]) for w in api.writes] == [("PATCH", f"/repos/{_REPO}/issues/comments/6")]


@pytest.mark.parametrize("api", [[_comment(1, f"quoting {_MARK}", "User"), _comment(2, "x")]], indirect=True)
def test_a_person_quoting_the_marker_does_not_capture_the_slot(api) -> None:
    assert _run(api) == ("created", 9000)


@pytest.mark.parametrize("api", [[]], indirect=True)
def test_a_body_that_already_carries_the_marker_is_posted_verbatim(api) -> None:
    _run(api, f"{_MARK}\nbody")
    assert api.writes[0][2]["body"] == f"{_MARK}\nbody"


def test_an_empty_marker_is_refused() -> None:
    with pytest.raises(ValueError):
        helper.upsert("http://x", _REPO, _PR, "t", "  ", "b")


def test_a_non_http_api_url_is_refused() -> None:
    with pytest.raises(ValueError):
        helper.upsert("file:///etc", _REPO, _PR, "t", _MARK, "b")


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ('<https://a/x?page=2>; rel="next", <https://a/x?page=9>; rel="last"', "https://a/x?page=2"),
        ('<https://a/x?page=1>; rel="prev"', None),
        (None, None),
    ],
)
def test_next_page_url(header, expected) -> None:
    assert helper.next_page_url(header) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 30.0), ("", 30.0), ("12.5", 12.5), ("0", 30.0), ("-3", 30.0), ("nan", 30.0), ("inf", 30.0), ("abc", 30.0)],
)
def test_the_timeout_accepts_only_a_positive_finite_number(raw, expected, monkeypatch: pytest.MonkeyPatch) -> None:
    if raw is None:
        monkeypatch.delenv(helper.TIMEOUT_ENV, raising=False)
    else:
        monkeypatch.setenv(helper.TIMEOUT_ENV, raw)
    assert helper.read_timeout() == expected


# ---- one client, with bounded retry of a transient 5xx (#22800) --------------------------------


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []
    monkeypatch.setattr(helper.GitHubApi, "sleep", staticmethod(waits.append))
    return waits


@pytest.fixture
def flaky():
    fake = FakeGitHub([_comment(1, f"{_MARK}\nold")] + _filler(2, 2))
    yield fake
    fake.close()


def test_a_502_on_the_comment_list_is_retried_not_fatal(flaky, slept) -> None:
    flaky.failing_reads = 1
    assert _run(flaky) == ("updated", 1)
    assert len(slept) == 1 and [w[0] for w in flaky.writes] == ["PATCH"]


def test_a_persistent_502_raises_the_scripts_own_error_after_the_bounded_attempts(flaky, slept) -> None:
    flaky.failing_reads = 1000
    with pytest.raises(helper.UpsertApiError, match="HTTP 502"):
        _run(flaky)
    retries = sys.modules[helper.GitHubApi.__module__].TRANSIENT_RETRIES
    assert len(slept) == retries and len(flaky.reads) == retries + 1
    assert flaky.writes == []


def test_the_upsert_goes_through_the_one_github_client(flaky, monkeypatch: pytest.MonkeyPatch) -> None:
    import github_api

    assert helper.GitHubApi is github_api.GitHubApi
    seen: list[tuple[str, str]] = []
    real = github_api.GitHubApi.request

    def spy(self, method, path, payload=None):  # noqa: ANN001
        seen.append((method, path))
        return real(self, method, path, payload)

    monkeypatch.setattr(github_api.GitHubApi, "request", spy)
    assert _run(flaky) == ("updated", 1)
    assert [m for m, _ in seen] == ["GET", "GET", "PATCH"] and seen[-1][1].endswith("/issues/comments/1")


def test_the_action_module_holds_no_http_transport_of_its_own() -> None:
    tree = parse_cache.parse((repo_root() / _HELPER).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & {"urllib", "requests", "http", "httpx"}, "a second GitHub client (#22800)"


def test_issue_client_comments_reports_a_502_through_its_own_error_path(flaky, slept) -> None:
    sys.path.insert(0, str(repo_root() / "pipeline-scripts"))
    import issue_api

    flaky.failing_reads = 1000
    client = issue_api.IssueClient(helper.GitHubApi("tok", _REPO, flaky.base))
    with pytest.raises(issue_api.IssueApiError, match="HTTP 502"):
        client.comments(_PR)


# ---- the guard: no second implementation ---------------------------------------------------

_OLD_API = re.compile(r"\b(updateComment|listComments|update_comment|list_comments)\b|issues/comments/|--edit-last")


def _workflow_blocks(text: str) -> list[str]:
    """Every `run:` and `with.script:` string in a workflow or composite action."""
    blocks: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("run", "script") and isinstance(value, str):
                    blocks.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(yaml.safe_load(text) or {})
    return blocks


def _workflow_has_inline_upsert(text: str) -> bool:
    return any(_OLD_API.search(block) for block in _workflow_blocks(text))


def _python_has_inline_upsert(source: str) -> bool:
    """A string constant or called name that edits or lists comments. Comments and docstrings of
    other shapes are not constants this matcher can be fooled by: it reads the syntax tree."""
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "issues/comments/" in node.value:
            if not (node.value.endswith("\n") or len(node.value) > 200):
                return True
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("update_comment", "list_comments", "edit_comment"):
                return True
    return False


_OLD_UNPAGINATED = """\
- uses: actions/github-script@v9
  with:
    script: |
      const { data: comments } = await github.rest.issues.listComments({owner, repo, issue_number});
      if (comments.find(c => c.body.includes('x'))) await github.rest.issues.updateComment({});
"""
_FIRE_AND_FORGET = """\
- uses: actions/github-script@v9
  with:
    script: |
      await github.rest.issues.createComment({owner, repo, issue_number, body: 'thanks'});
"""
_USES_THE_ACTION = """\
- uses: ./.github/actions/upsert-pr-comment
  with:
    marker: '<!-- m -->'
    body-file: /tmp/x.md
"""


@pytest.mark.parametrize(
    ("label", "text", "expected"),
    [
        ("the old unpaginated upsert", _OLD_UNPAGINATED, True),
        ("a fire-and-forget createComment", _FIRE_AND_FORGET, False),
        ("a caller of the action", _USES_THE_ACTION, False),
        ("a gh --edit-last", "- run: gh pr comment 1 --edit-last --body hi\n", True),
        ("the word in a YAML comment only", "# updateComment lives elsewhere\n- run: echo hi\n", False),
    ],
)
def test_the_workflow_matcher_tells_an_upsert_from_a_plain_comment(label, text, expected) -> None:
    assert _workflow_has_inline_upsert(text) is expected, label


@pytest.mark.parametrize(
    ("label", "source", "expected"),
    [
        ("a PATCH url", 'url = f"/repos/{r}/issues/comments/{cid}"\n', True),
        ("a helper call", "client.update_comment(cid, body)\n", True),
        ("posting a new comment", 'url = f"/repos/{r}/issues/{n}/comments"\n', False),
        ("a name in a comment", "# update_comment is elsewhere\nx = 1\n", False),
    ],
)
def test_the_python_matcher_tells_an_upsert_from_a_plain_post(label, source, expected) -> None:
    assert _python_has_inline_upsert(source) is expected, label


_GUARDED_ROOTS = (".github/workflows", "scripts", "tools", "pipeline-scripts", "autobot_shared")


def _population(root: Path) -> list[str]:
    try:
        tracked = tracked_paths(root, *_GUARDED_ROOTS)
    except EmptyEnumeration:
        return []
    return [r for r in tracked if r.endswith((".yml", ".yaml", ".py")) and not r.endswith("_test.py")]


REACH = declare(
    "pr-comment-upsert-sweep",
    discover=_population,
    what="workflow YAML and non-test python",
    roots=_GUARDED_ROOTS,
    growth=300,
)


@functools.lru_cache(maxsize=1)
def _offenders() -> tuple[str, ...]:
    found = []
    for rel in REACH.examined(repo_root()):
        text = (repo_root() / rel).read_text(encoding="utf-8")
        if rel == _HELPER:
            continue
        if rel.endswith(".py"):
            if _python_has_inline_upsert(text):
                found.append(rel)
        elif _workflow_has_inline_upsert(text):
            found.append(rel)
    return tuple(found)


def test_no_second_upsert_implementation_exists() -> None:
    assert _offenders() == (), (
        f"#12984: {list(_offenders())} implement their own find-and-update PR comment. Use "
        f"./{_ACTION_DIR} (marker + body-file); it reads every page of comments."
    )


@pytest.mark.parametrize("rel", [".github/workflows/ssot-coverage.yml"])
def test_the_caller_uses_the_action(rel: str) -> None:
    """READ, not run: the step exists, is advisory (continue-on-error), and names a marker."""
    text = (repo_root() / rel).read_text(encoding="utf-8")
    steps = [
        s
        for job in yaml.safe_load(text)["jobs"].values()
        for s in job.get("steps", [])
        if s.get("uses") == f"./{_ACTION_DIR}"
    ]
    assert len(steps) == 1, f"{rel}: {len(steps)} steps use the action"
    assert steps[0].get("continue-on-error") is True
    assert steps[0]["with"]["marker"].startswith("<!--")


# ---- a comment that cannot be posted never decides a job (#13825) ------------------------------

_POSTS_A_COMMENT = re.compile(r"\bcreateComment\(")
_AWAITED_POST = re.compile(r"\bawait\s+github\.rest\.issues\.createComment\(")
# The number the comment goes to is a pull request's; `issue_number: open.number` is an issue's.
_ON_A_PULL_REQUEST = re.compile(r"issue_number:[^\n]*(PR_NUMBER|\bpr\.|pull_request|context\.issue)")


def _fragile_pr_comment_steps(text: str) -> list[str]:
    """Names of `github-script` steps whose pull-request comment can fail the job."""
    document = yaml.safe_load(text) or {}
    found = []
    for job in document.get("jobs", {}).values():
        for step in job.get("steps", []):
            script = (step.get("with") or {}).get("script", "")
            if not _ON_A_PULL_REQUEST.search(script):
                continue
            awaited = len(_AWAITED_POST.findall(script)) == len(_POSTS_A_COMMENT.findall(script))
            guarded = step.get("continue-on-error") is True or "catch" in script
            if not (awaited and guarded):
                found.append(step.get("name", "?"))
    return found


def _commenting_step(call: str, extra: str = "") -> str:
    return (
        "jobs:\n  j:\n    steps:\n      - name: post\n"
        f"{extra}"
        "        with:\n          script: |\n"
        f"            {call}{{issue_number: Number(process.env.PR_NUMBER)}});\n"
    )


@pytest.mark.parametrize(
    ("label", "text", "expected"),
    [
        ("bare", _commenting_step("await github.rest.issues.createComment("), ["post"]),
        (
            "not awaited",
            _commenting_step("github.rest.issues.createComment(", "        continue-on-error: true\n"),
            ["post"],
        ),
        (
            "awaited and advisory",
            _commenting_step("await github.rest.issues.createComment(", "        continue-on-error: true\n"),
            [],
        ),
    ],
)
def test_the_matcher_finds_a_comment_that_can_fail_the_job(label, text, expected) -> None:
    assert _fragile_pr_comment_steps(text) == expected, label


def test_no_pull_request_comment_step_can_fail_its_job() -> None:
    root = repo_root()
    found = {
        rel: steps
        for rel in REACH.examined(root)
        if rel.startswith(".github/workflows/")
        if (steps := _fragile_pr_comment_steps((root / rel).read_text(encoding="utf-8")))
    }
    assert found == {}, f"#13825: a fork PR's token cannot comment, and these steps would redden: {found}"
