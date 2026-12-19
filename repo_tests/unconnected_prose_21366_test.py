# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A path quoted in a message is not a call site (#21366): the contrast fixtures for `_unconnected_prose`.

`POST /api/knowledge_base/index/code` was "connected" by an operator hint that names it, while no product
code called it. `blank_mentions` is what the caller scan reads instead of the raw source, so every case
here goes through the gate's own caller scan, `_unconnected_routes.other_callers`, on a one-file tree.
"""

from __future__ import annotations

import functools

import pytest
from repo_tests._paths import repo_root
from repo_tests._unconnected_common import Tree
from repo_tests._unconnected_prose import blank_mentions
from repo_tests._unconnected_routes import Audit, other_callers

_PATH = "/api/knowledge_base/index/code"


@functools.lru_cache(maxsize=1)
def _audit() -> Audit:
    return Audit(repo_root())


def _callers(rel: str, source: str) -> set[str]:
    """The `/api/` paths the unconnected-route gate reads as called by *source*, the only file in the tree."""
    return set(other_callers(Tree.of_files({rel: source}), _audit()))


@pytest.mark.parametrize(
    ("label", "source"),
    [
        ("a message literal", f'HINT = "Index the source (POST {_PATH}) and retry."\n'),
        ("a markdown-quoted path in a message", f'HINT = "Run `{_PATH}` for this source first."\n'),
        ("a docstring", f'def f():\n    """Calls `{_PATH}` in the background."""\n'),
        ("the text part of an f-string", f"def f(n):\n    return f\"{{n}} nodes; POST '{_PATH}' to rebuild\"\n"),
        (
            "a constant only ever printed in a message",
            f'PATH = "{_PATH}"\nEMPTY = f"No graph: index the source (POST {{PATH}}) and retry."\n',
        ),
    ],
)
def test_a_path_in_a_message_is_not_a_caller_21366(label: str, source: str) -> None:
    assert _callers("autobot-backend/api/hint.py", source) == set(), label


@pytest.mark.parametrize(
    ("label", "source"),
    [
        ("a bare literal passed to a client", f'import requests\nrequests.post("{_PATH}")\n'),
        ("a path constant a client uses", f'PATH = "{_PATH}"\nclient.post(PATH)\n'),
        (
            "a constant used in a message AND by a client",
            f'PATH = "{_PATH}"\nclient.post(PATH)\nlog(f"POST {{PATH}} failed, retry")\n',
        ),
        ("a path behind a base", f'url = f"{{base}}{_PATH}"\n'),
        ("a curl command", f'run("curl -s -X POST http://localhost:8001{_PATH}")\n'),
        ("a path constant with no use at all", f'PATH = "{_PATH}"\n'),
        (
            "a client call inside an f-string interpolation",
            f'PATH = "{_PATH}"\nlog(f"Request returned {{client.post(PATH).status_code}}")\n',
        ),
        (
            "a client call consuming an f-string with prose in it",
            f'PATH = "{_PATH}"\nclient.get(f"{{PATH}}?q=hello world")\n',
        ),
        (
            "a client call consuming the f-string through a keyword",
            f'PATH = "{_PATH}"\nclient.request(method="POST", url=f"{{PATH}}?note=hello world")\n',
        ),
    ],
)
def test_a_real_call_is_still_a_caller_21366(label: str, source: str) -> None:
    assert _PATH in _callers("scripts/index_client.py", source), label


_JS_TEMPLATE = (
    'COMPONENT = """<script setup>\n'
    "const approve = async (id) => {\n"
    f"  await apiService.post(`{_PATH}/${{id}}/approve`, {{ approved: true }})\n"
    '}\n</script>"""\n'
)


def test_a_js_template_that_calls_a_route_is_still_a_caller_21366() -> None:
    """A Python string that serves JS is code: it has words and a path, and it is the only call site."""
    assert _callers("tools/gen_ui.py", _JS_TEMPLATE)
    assert blank_mentions("tools/gen_ui.py", _JS_TEMPLATE) == _JS_TEMPLATE


def test_a_client_call_literal_with_a_space_is_still_a_caller_21366() -> None:
    source = f'client.get("{_PATH}?q=a b")\n'
    assert _PATH in _callers("scripts/index_client.py", source)
    assert blank_mentions("scripts/index_client.py", source) == source


@pytest.mark.parametrize(
    "source",
    [
        f'logger.warning("run POST {_PATH} first")\n',
        f'raise HTTPException(status_code=409, detail="run POST {_PATH} first")\n',
        f'BODY = {{"message": ("Poll " f"{_PATH}/{{task}} for progress.")}}\n',
    ],
)
def test_logged_raised_and_message_texts_are_not_callers_21366(source: str) -> None:
    assert _callers("autobot-backend/api/hint.py", source) == set()


def test_only_python_is_read_for_prose_21366() -> None:
    """A path in a shell `curl`, a YAML task or a template is a call by shape; those suffixes are unchanged."""
    shell = f'echo "run POST {_PATH} first"\n'
    assert blank_mentions("scripts/probe.sh", shell) == shell
    broken = f'HINT = "POST {_PATH} now"\n(\n'
    assert blank_mentions("scripts/broken.py", broken) == broken  # does not parse: left for the other readers


def test_blanking_keeps_every_line_and_column_where_it_was_21366() -> None:
    source = f'A = "x"\nHINT = "POST {_PATH} now"\nB = "{_PATH}"\n'
    blanked = blank_mentions("a.py", source)
    assert [len(line) for line in blanked.split("\n")] == [len(line) for line in source.split("\n")]
    assert 'B = "' + _PATH in blanked and _PATH not in blanked.split("\n")[1]


def test_the_real_code_graph_hint_is_not_a_caller_of_the_index_route_21366() -> None:
    """code_graph_queries.py quotes the route once, as a constant it only prints in the empty-graph hint."""
    rel = "autobot-backend/api/codebase_analytics/code_graph_queries.py"
    source = (repo_root() / rel).read_text(encoding="utf-8")
    assert _PATH in source, "the hint moved; pick the file that now quotes the route"
    assert _callers(rel, source) == set()


_J2 = "autobot-slm-backend/ansible/roles/tts-worker/templates/tts-worker.py.j2"
_VOICE = "/api/voice/clone-voice"


def test_a_py_j2_docstring_mention_is_blanked_21366() -> None:
    source = f'"""Worker: every ``{_VOICE}`` call 404\'d before."""\nPORT = {{{{ tts_port }}}}\n'
    assert _VOICE not in blank_mentions(_J2, source)


def test_a_py_j2_real_call_survives_21366() -> None:
    source = f'import requests\nrequests.post(f"{{base}}{_VOICE}")\n'
    assert blank_mentions(_J2, source) == source


def test_a_py_j2_with_a_jinja_block_is_neutralised_then_blanked_21366() -> None:
    source = (
        f'"""Calls ``{_VOICE}`` when enabled."""\n'
        "{% if tts_gpu %}\nDEVICE = 'cuda'\n{% else %}\nDEVICE = 'cpu'\n{% endif %}\n"
        "PORT = {{ tts_port }}\n"
    )
    blanked = blank_mentions(_J2, source)
    assert _VOICE not in blanked
    assert blanked.endswith(source[source.index("\n{% if") :])  # everything after the docstring is untouched


def test_an_unparseable_py_j2_is_returned_unchanged_21366() -> None:
    source = f'"""Calls ``{_VOICE}``."""\n{{% for x in xs %}}\n(\n'
    assert blank_mentions(_J2, source) == source


def test_the_real_tts_worker_docstring_mention_is_blanked_21366() -> None:
    source = (repo_root() / _J2).read_text(encoding="utf-8")
    assert _VOICE in source, "the mention moved; pick the template that now quotes the route"
    assert _VOICE not in blank_mentions(_J2, source)
