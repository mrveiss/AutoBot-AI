# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the autobot_app DB credential source (#12883).

The .env regen in PLAY 2 was unreachable until #12871 was fixed. The first time
it ran it rendered a value PostgreSQL rejects, because it read the app DB
password from /etc/autobot/autobot-db-credentials.env — a file observed a month
stale on a live host. The value that actually authenticates lives in
/etc/autobot/db-credentials.env, which PLAY 1 already treats as canonical.

Two properties have to hold, and the second is the subtle one:

  1. the canonical store is read first, legacy only as a fallback;
  2. the LAST occurrence of the key wins. db-credentials.env is appended to
     rather than rewritten, so the key can appear twice with the current value
     last. `set -a; . file` resolves that to the last assignment, so a `head -1`
     here would silently pick the stale copy and reintroduce the outage.

The extraction snippet is executed rather than pattern-matched, so the behaviour
is pinned even if the shell is rewritten. It lives in the reader that the updater,
the backend role and the ai-stack role share (#21336).
"""

import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
jinja2 = pytest.importorskip("jinja2")

_ANSIBLE = Path(__file__).resolve().parents[1] / "ansible"
_PLAYBOOK = _ANSIBLE / "playbooks" / "update-all-nodes.yml"
_READER = _ANSIBLE / "_shared" / "tasks" / "read_postgres_app_credentials.yml"


def _run_reader(directory: Path) -> str:
    """What the shared reader's own shell command prints for the credentials files in ``directory``."""
    task = yaml.safe_load(_READER.read_text(encoding="utf-8"))[0]
    env = jinja2.Environment()
    path = env.from_string(task["vars"]["_credentials_path"]).render(postgresql_credentials_dir=str(directory))
    script = env.from_string(task["ansible.builtin.shell"]["cmd"]).render(_credentials_path=path)
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True, timeout=30).stdout


def test_the_updater_reads_the_password_with_the_shared_reader() -> None:
    plays = yaml.safe_load(_PLAYBOOK.read_text(encoding="utf-8"))
    tasks = [t for play in plays for t in play.get("tasks") or [] if "autobot_app DB password" in t.get("name", "")]
    assert [t["ansible.builtin.include_tasks"]["file"].rsplit("/", 1)[1] for t in tasks] == [_READER.name]
    render = next(
        t for play in plays for t in play.get("tasks") or [] if "backend_postgres_password" in (t.get("vars") or {})
    )
    assert "_postgres_app_password_read" in render["vars"]["backend_postgres_password"]


def test_the_canonical_store_wins_and_its_last_occurrence_counts(tmp_path) -> None:
    """A first match, or the legacy file first, is the #12883 outage."""
    (tmp_path / "db-credentials.env").write_text(
        "AUTOBOT_DB_USER=autobot_app\n"
        "AUTOBOT_DB_PASSWORD=stale-first-copy\n"
        "AUTOBOT_DB_USER=autobot_app\n"
        "AUTOBOT_DB_PASSWORD=current-last-copy\n",
        encoding="utf-8",
    )
    (tmp_path / "autobot-db-credentials.env").write_text("AUTOBOT_DB_PASSWORD=legacy\n", encoding="utf-8")
    assert _run_reader(tmp_path) == "current-last-copy"


@pytest.mark.parametrize("canonical", [None, "SLM_DB_PASSWORD=the-slms-own\n"])
def test_falls_back_to_legacy_when_the_canonical_store_has_no_password(tmp_path, canonical) -> None:
    """Hosts provisioned before the canonical store still resolve a value."""
    if canonical:
        (tmp_path / "db-credentials.env").write_text(canonical, encoding="utf-8")
    (tmp_path / "autobot-db-credentials.env").write_text("AUTOBOT_DB_PASSWORD=legacy-value\n", encoding="utf-8")
    assert _run_reader(tmp_path) == "legacy-value"


def test_the_password_is_found_after_the_legacy_file_is_retired(tmp_path) -> None:
    """#21336: the updater renames the legacy file, and a reader that knew only that name then found nothing."""
    (tmp_path / "db-credentials.env").write_text("AUTOBOT_DB_PASSWORD=current\n", encoding="utf-8")
    (tmp_path / "autobot-db-credentials.env.superseded-12907").write_text("AUTOBOT_DB_PASSWORD=x\n", encoding="utf-8")
    assert _run_reader(tmp_path) == "current"
    assert _run_reader(tmp_path / "nothing-here") == ""
