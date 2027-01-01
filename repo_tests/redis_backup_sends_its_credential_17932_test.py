# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The nightly Redis backup must send the client credential (#17932 review).

`roles/redis/templates/redis-stack.conf.j2` gives this role's own server a
`requirepass` directive whenever the role has a password, so an auth-enabled host is a
rendered configuration of this very role -- not a hypothetical. The backup script's
three `redis-cli` calls sent nothing: no password, no username, no environment
variable.

That is not a nit, because of how redis-cli answers a server error. Without `-e` it
PRINTS the error reply on stdout and exits 0, so `LASTSAVE` returned the literal string
`NOAUTH Authentication required.`; the wait loop then compared that string against
itself, and the run either spun to its five-minute timeout or archived a stale
`dump.rdb`. That is the same "logs a success line, produces no usable archive" failure
#17932 exists to end, arriving by a second route.

WHERE THE CREDENTIAL LIVES, AND WHY NOT IN THE SCRIPT. The script is deployed `0755`
and is re-rendered on the CODE-ONLY update path, where `redis_password` resolves from
`vault_redis_password` -- which no inventory in this repository defines. The
"DELIBERATELY EXCLUDED" ruling at the top of `roles/redis/tasks/code_only.yml` keeps
every artifact whose content depends on that variable off the update path for exactly
that reason: a code-only re-render emits it WITHOUT the credential and silently strips
authentication from the live data store. So the script carries only the credential
file's PATH, and `redis-backup.env.j2` -- `0600`, written on the provisioning path only
-- carries the value. `REDISCLI_AUTH` rather than `-a`, so it never reaches the process
list. Since #24401 the file is read, and redis-cli called, by `_shared/files/redis_dump.sh`.

Split from `redis_backup_template_renders_runnable_17932_test.py` at the 600-line
ceiling (#5060); both guards drive the same harness, `repo_tests/_redis_backup_harness`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from repo_tests._redis_backup_harness import (
    _RUNNABLE,
    DUMP_SCRIPT,
    FIXTURE_PASSWORD,
    FIXTURE_USERNAME,
    MIN_RENDERED_LINES,
    TEMPLATE,
    _archives,
    _command_lines,
    _env_file,
    _run,
    render,
    render_env,
)


@pytest.fixture(scope="module")
def script() -> str:
    """The rendered script with persistence on -- the live fleet's configuration."""
    rendered = render(persistence=True)
    assert len(rendered.splitlines()) >= MIN_RENDERED_LINES, "render produced a stub, not the backup script"
    return rendered


def test_no_credential_is_substituted_into_the_backup_script() -> None:
    """The script is 0755 AND re-rendered by the updater, so it must carry no secret.

    Two rulings meet here and both forbid it. `roles/redis/tasks/code_only.yml` keeps
    every artifact whose content depends on `redis_password` off the update path,
    because a code-only re-render emits it WITHOUT the credential and silently strips
    authentication from the live store. And `mode: '0755'` in that same file means any
    local user could read a substituted value.

    Asserted against the TEMPLATE's SUBSTITUTIONS, not against its text: a render with
    the variables absent would pass by accident, which is the state the defect produces,
    while a text search would fire on the explanatory comments that name the variable in
    prose -- the exact over-broad reading this file keeps catching elsewhere.
    """
    source = TEMPLATE.read_text(encoding="utf-8")
    substitutions = re.findall(r"\{\{(.*?)\}\}", source, flags=re.S)
    assert substitutions, f"{TEMPLATE.name} substitutes nothing -- the sweep read the wrong file"
    for expression in substitutions:
        assert "password" not in expression.lower(), (
            f"{TEMPLATE.name} substitutes a credential: {{{{{expression}}}}}. The script is "
            "world-readable (0755) and is re-rendered on the code-only update path, so the "
            "value belongs in redis-backup.env.j2, which this script reads at run time (#17932)"
        )


def test_the_credential_file_carries_the_role_password() -> None:
    """The contrast: something must actually render the credential, or nothing sends it."""
    with_auth = render_env(password=FIXTURE_PASSWORD, username=FIXTURE_USERNAME)
    assert f"REDISCLI_AUTH={FIXTURE_PASSWORD}" in with_auth
    assert f"REDIS_USERNAME={FIXTURE_USERNAME}" in with_auth
    nopass = render_env()
    assert "REDISCLI_AUTH=\n" in nopass, "a nopass host must get an EMPTY value, not a missing line"
    assert FIXTURE_PASSWORD not in nopass


def _redis_cli_call_lines(script: str) -> list[str]:
    """Executable lines invoking `redis-cli`, read as LOGICAL lines, not physical ones.

    `_command_lines` splits on newlines, so a call continued across lines --
    `redis-cli\\` then its arguments -- would produce no line containing `redis-cli `.
    Backslash-newline is joined first, which is what the shell itself does.
    """
    joined = re.sub(r"\\\r?\n[ \t]*", " ", script)
    return [line for line in _command_lines(joined) if "redis-cli " in line]


def test_every_call_to_redis_goes_through_the_shared_script(script: str) -> None:
    """The script calls no redis-cli of its own, so no call can skip the credential (#17932, #24401)."""
    assert _redis_cli_call_lines(script) == []
    joined = re.sub(r"\\\r?\n[ \t]*", " ", script)
    (call,) = [line for line in _command_lines(joined) if line.startswith('sh "$REDIS_DUMP_SCRIPT"')]
    assert '--env-file="$REDIS_BACKUP_ENV_FILE"' in call


def test_the_credential_is_never_put_on_a_command_line(script: str) -> None:
    """`-a`/`--pass` would publish the password to every local user via the process list."""
    joined = re.sub(r"\\\r?\n[ \t]*", " ", script + DUMP_SCRIPT.read_text(encoding="utf-8"))
    calls = [line for line in _command_lines(joined) if "redis-cli " in line or line.startswith("set -- ")]
    assert calls, "no redis-cli call was found -- the sweep read nothing"
    for line in calls:
        for flag in (" -a ", " --pass ", " --askpass"):
            assert flag not in line, (
                f"{flag.strip()!r} puts the credential on the process list, where any local user "
                f"can read it; use REDISCLI_AUTH from the environment: {line}"
            )


@_RUNNABLE
def test_an_auth_enabled_host_sends_the_credential(tmp_path: Path) -> None:
    """The end-to-end property: with a credential file present, every call authenticates."""
    env_file = _env_file(tmp_path, password=FIXTURE_PASSWORD, username=FIXTURE_USERNAME)
    rc, log, backup_dir = _run(tmp_path, aof="appendonlydir", env_file=env_file)
    assert rc == 0, f"the backup exited {rc}:\n{log}"
    assert len(_archives(backup_dir)) == 1, log

    argv = (tmp_path / "bin" / "argv.log").read_text(encoding="utf-8").splitlines()
    auth = (tmp_path / "bin" / "auth.log").read_text(encoding="utf-8").splitlines()
    assert argv, "no call was recorded"
    assert all(f"--user {FIXTURE_USERNAME}" in line for line in argv), f"a call sent no username: {argv}"
    assert all(line == FIXTURE_PASSWORD for line in auth), f"a call ran without REDISCLI_AUTH: {auth}"
    assert not any(FIXTURE_PASSWORD in line for line in argv), f"the credential reached the argv: {argv}"


@_RUNNABLE
def test_a_nopass_host_sends_no_empty_auth(tmp_path: Path) -> None:
    """The contrast. A blank-but-SET REDISCLI_AUTH makes redis-cli send an empty AUTH,
    which a nopass server rejects -- so "always export it" would break the majority case.
    """
    env_file = _env_file(tmp_path, password="", username="")
    rc, log, _ = _run(tmp_path, aof="appendonlydir", env_file=env_file)
    assert rc == 0, log
    auth = (tmp_path / "bin" / "auth.log").read_text(encoding="utf-8").splitlines()
    assert auth and all(line == "<unset>" for line in auth), f"REDISCLI_AUTH was exported blank: {auth}"
    argv = (tmp_path / "bin" / "argv.log").read_text(encoding="utf-8").splitlines()
    assert not any("--user" in line for line in argv), f"an empty username was sent as --user: {argv}"


@_RUNNABLE
def test_a_refused_login_ends_at_once_with_no_archive(tmp_path: Path) -> None:
    """The reported defect (#17932): an unauthenticated run must fail loudly, not archive an older dump."""
    rc, log, backup_dir = _run(tmp_path, aof="appendonlydir", snapshot="noauth")

    assert rc != 0, f"an unauthenticated backup exited 0:\n{log}"
    assert _archives(backup_dir) == [], "an archive was produced from an unauthenticated run"
    assert list(backup_dir.iterdir()) == [], "a file of the failed run stayed"
    assert "NOAUTH" in log, f"the log does not name the reply it refused:\n{log}"
    assert "FAILED" in log.splitlines()[-1], f"the final log line does not report the failure:\n{log}"
    assert "Redis Stack backup complete" not in log, "an unauthenticated run logged the completion line"


@pytest.mark.parametrize("command", ["redis-cli PING\n", "redis-cli\\\n    PING\n"], ids=["plain", "continued"])
def test_the_call_detector_sees_a_continued_call(command: str) -> None:
    """The contrast: the guard above is worth nothing if the detector does not see a call."""
    assert _redis_cli_call_lines(command)
