# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Every ``AUTOBOT_*`` key a Python service's env template writes is a declared name (#22121).

The backend refuses unknown keys in ``.env`` after ``UNKNOWN_KEY_REFUSE_AFTER``, so a template that
writes one would stop the service it configures. The templates are read as text: every branch of a
conditional counts, and a key built by an expression this cannot expand fails instead of being skipped.
"""

from __future__ import annotations

import re

import pytest
from repo_tests._paths import repo_root

from autobot_shared.agent_model_tiers import AGENT_TIERS
from autobot_shared.env_unknown_keys import declared_env_names, is_agent_provider_override, is_retired_key
from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import blank_jinja_comments

_ROLES = "autobot-slm-backend/ansible/roles"
#: Template -> the fewest keys it is known to write; fewer read means the reader lost lines.
_TEMPLATES = {
    f"{_ROLES}/backend/templates/backend.env.j2": 100,
    f"{_ROLES}/ai-stack/templates/ai-stack.env.j2": 50,
}
#: Fewest agent classes with an ``AGENT_ID`` the scan of ``autobot-backend/agents`` must find.
_MIN_AGENT_IDS = 15

_LITERAL_LOOP = re.compile(r"\{%-?\s*for (\w+) in \[([^\]]*)\]\s*-?%\}(.*?)\{%-?\s*endfor\s*-?%\}", re.S)
_LEADING_TAGS = re.compile(r"^(?:\s*\{%.*?%\})*\s*")
_KEY = re.compile(r"AUTOBOT_[A-Z0-9_]+")


def _expand_loop(match: re.Match) -> str:
    """The loop body once per item of its literal list."""
    name, items, body = match.groups()
    variable = re.compile(r"\{\{\s*" + name + r"(\s*\|\s*upper)?\s*\}\}")
    values = re.findall(r"'([^']*)'", items)
    return "".join(variable.sub(lambda m: v.upper() if m.group(1) else v, body) for v in values)


def read_keys(template: str) -> tuple[set[str], list[str]]:
    """``(keys written, lines whose key could not be read)`` of one env template."""
    text = _LITERAL_LOOP.sub(_expand_loop, blank_jinja_comments(template))
    keys, unread = set(), []
    for line in text.splitlines():
        body = _LEADING_TAGS.sub("", line)
        if not body.startswith(("AUTOBOT_", "{{")):
            continue
        key = body.partition("=")[0].strip()
        if _KEY.fullmatch(key):
            keys.add(key)
        else:
            unread.append(line)
    return keys, unread


def problems(template: str, declared: set[str]) -> list[str]:
    keys, unread = read_keys(template)
    found = [f"cannot read the key of: {line}" for line in unread]
    for key in sorted(keys):
        if is_retired_key(key):
            found.append(f"{key} is retired; stop writing it")
        elif key not in declared and not is_agent_provider_override(key):
            found.append(f"{key} is declared by no settings model, registry entry or agent")
    return found


@pytest.mark.parametrize("path", sorted(_TEMPLATES))
def test_every_key_the_template_writes_is_declared(path: str) -> None:
    template = (repo_root() / path).read_text(encoding="utf-8")
    keys, _unread = read_keys(template)
    assert len(keys) >= _TEMPLATES[path], f"{path}: only {len(keys)} keys read"
    found = problems(template, declared_env_names())
    assert not found, f"{path}:\n" + "\n".join(found)


@pytest.mark.parametrize(
    "template",
    [
        "AUTOBOT_NOT_A_SETTING=1",
        "{% if x %}AUTOBOT_NOT_A_SETTING=1{% endif %}",
        "{% for a in ['chat', 'nobody'] %}\nAUTOBOT_{{ a | upper }}_MODEL=m\n{% endfor %}",
        "{% for a in agents %}\nAUTOBOT_{{ a | upper }}_MODEL=m\n{% endfor %}",
        "AUTOBOT_{{ name }}_HOST=h",
        "{{ prefix }}_HOST=h",
        "AUTOBOT_LLM_ENDPOINT=http://llm",
    ],
    ids=["unknown", "in-condition", "unknown-in-loop", "variable-loop", "expression", "prefix", "retired"],
)
def test_the_guard_fails_on_a_planted_line(template: str) -> None:
    assert problems(template, declared_env_names())


def test_a_literal_loop_is_expanded() -> None:
    keys, unread = read_keys("{% for a in ['chat', 'rag'] %}\nAUTOBOT_{{ a | upper }}_ENDPOINT=e\n{% endfor %}")
    assert keys == {"AUTOBOT_CHAT_ENDPOINT", "AUTOBOT_RAG_ENDPOINT"} and not unread


def _agent_ids() -> set[str]:
    """Every literal ``AGENT_ID`` a class in ``autobot-backend/agents`` assigns."""
    found = set()
    for path in (repo_root() / "autobot-backend" / "agents").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "AGENT_ID" not in text or is_test_filename(path.name, include_js=False, include_conftest=False):
            continue
        for node in (n for c in parse_cache.parse(text).body for n in getattr(c, "body", [])):
            targets = [getattr(t, "id", None) for t in getattr(node, "targets", [])]
            if "AGENT_ID" in targets and isinstance(getattr(node.value, "value", None), str):
                found.add(node.value.value)
    return found


def test_every_agent_that_reads_its_own_keys_has_a_tier() -> None:
    """The declared per-agent names come from ``AGENT_TIERS``; an agent missing there would be refused."""
    ids = _agent_ids()
    assert len(ids) >= _MIN_AGENT_IDS, f"only {len(ids)} agent ids found"
    assert ids <= set(AGENT_TIERS), sorted(ids - set(AGENT_TIERS))
