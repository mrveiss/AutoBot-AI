# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: the nsenter docker-escape rule targets what docker executes, not any argument."""

import pytest

from secure_command_executor import CommandRisk, _check_argument_aware_risk


def _forbidden(cmd: str, needle: str = "nsenter") -> bool:
    result = _check_argument_aware_risk(cmd)
    return bool(result) and result[0] == CommandRisk.FORBIDDEN and any(needle in r for r in result[1])


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --name nsenter alpine",
        "docker run -e nsenter alpine env",
        "docker run -l=tool=/usr/bin/nsenter alpine true",
        "docker run --name sh --env MSG=nsenter alpine env",
        "docker run --hostname nsenter alpine true",
        "docker run --name nsenter alpine true",
    ],
)
def test_nsenter_as_plain_data_is_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --entrypoint=nsenter alpine -t 1 -m sh",
        "docker run --entrypoint nsenter alpine -t 1 -m sh",
        'docker run alpine sh -c "nsenter -t 1 -m sh"',
        "docker run alpine nsenter -t 1 -m sh",
        "docker run --name x alpine /usr/bin/nsenter -t 1",
        # Fail closed: unknown value flags must not hide the real command.
        "docker run --label x alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --mount type=bind,src=/,dst=/h alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --env-file f alpine nsenter -t 1 -m -u -n -i sh",
        "docker run -m 512m alpine nsenter -t 1 -m -u -n -i sh",
        "docker run --hostname h alpine nsenter -t 1 -m -u -n -i sh",
        'docker run alpine bash -c "id; nsenter -t 1 sh"',
        "docker run alpine sh -c 'x=1;nsenter -t 1 sh'",
        'docker run alpine bash -c "id&&nsenter -t 1 sh"',
        'docker run alpine sh -c "(nsenter -t 1 sh)"',
        "docker run alpine sh -c '$(echo nsenter) -t 1'",
        # Docker global options / group words before the verb.
        "docker --debug run alpine nsenter -t 1 sh",
        "docker --log-level debug -H tcp://h:1 run alpine nsenter -t 1 sh",
        "docker --unknownflag val run alpine nsenter -t 1 sh",
        "docker --unknownflag a b run alpine nsenter -t 1 sh",
        "docker -D container run alpine nsenter -t 1 sh",
        "docker container run alpine nsenter -t 1 -m sh",
        "docker container exec c nsenter -t 1",
        "docker compose run svc nsenter",
        # Shell / interpreter payloads, whatever flags precede -c.
        "docker run alpine bash -ec 'id; nsenter -t 1 sh'",
        "docker run alpine sh -lc 'nsenter -t 1 sh'",
        "docker run alpine bash --norc -c 'id;nsenter -t 1 sh'",
        "docker run alpine sh -o errexit -c 'nsenter -t 1 sh'",
        "docker run alpine bash -O extglob -c 'nsenter -t 1 sh'",
        "docker run --entrypoint sh alpine -c 'nsenter -t 1 -m sh'",
        "docker run --entrypoint=/bin/sh alpine -c 'nsenter -t 1 -m sh'",
        "docker run alpine env -S 'nsenter -t 1 -m sh'",
        "docker run alpine python3 -c \"import os; os.system('nsenter -t 1 sh')\"",
        # -e/-l/-h AFTER the image are container-command args, not data.
        "docker run alpine -e nsenter",
        "docker run alpine -l nsenter",
        "docker run alpine -h nsenter",
        # Quote / backslash obfuscation.
        "docker run alpine sh -c \"ns''enter -t 1\"",
        "docker run alpine sh -c 'n\\senter -t 1'",
        # Binary spelling and wrappers.
        "/usr/bin/docker run alpine nsenter -t 1",
        "sudo docker run alpine nsenter -t 1",
        "sudo -u root docker run alpine nsenter -t 1",
        "env FOO=1 docker run alpine nsenter -t 1",
        "podman run alpine nsenter -t 1",
        # Malformed quoting must not skip the check.
        "docker run alpine nsenter -t 1 'unterminated",
        # Round 3: -c is not a known name flag, so the later --env is not exempt (fail closed).
        "docker run --name sh -c 2 --env MSG=nsenter alpine env",
        # Deliberate fail-closed false positive: nsenter as a plain argument is flagged.
        "docker run alpine echo nsenter",
        # --entrypoint value is a shell; the nsenter inside its -c string still executes.
        "docker run --entrypoint=sh alpine -c 'id; nsenter -t 1 sh'",
    ],
)
def test_executed_nsenter_is_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd,needle",
    [
        ("docker run --pid host alpine true", "--pid host"),
        ("docker run --network host alpine true", "--network host"),
        ("docker run --net host alpine true", "--net host"),
        ("docker run --userns host alpine true", "--userns host"),
        ("docker run --ipc host alpine true", "--ipc host"),
        ("docker run --uts host alpine true", "--uts host"),
        ("docker run -v /:/x alpine true", "-v /:"),
        ("docker run --volume /:/x alpine true", "--volume /:"),
        ("docker run --device /dev/sda alpine true", "--device"),
        ("docker run --security-opt seccomp=unconfined alpine true", "--security-opt"),
        ("sudo /usr/bin/docker run --pid host alpine true", "--pid host"),
        ("docker run --cap-add SYS_ADMIN alpine true", "--cap-add"),
    ],
)
def test_spaced_escape_flags_are_forbidden(cmd, needle):
    assert _forbidden(cmd, needle)


_GENERIC = "Docker escape flag"


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run --priv''ileged alpine true",
        'docker run --cap-ad"d" SYS_ADMIN alpine true',
        'docker run --net=ho"st" alpine true',
        "docker run --privileged=true alpine true",
        "docker run --cap-add=ALL alpine true",
        "docker run --cap-add SYS_PTRACE alpine true",
        "docker run --cap-add=DAC_READ_SEARCH alpine true",
        "docker run --device=/dev/sda alpine true",
        "docker run --pid=host alpine true",
        "docker run --ipc=host alpine true",
        "docker run --uts=host alpine true",
        "docker run --userns=host alpine true",
        "docker run --network=host alpine true",
        "docker run --net=host alpine true",
        "docker run --security-opt seccomp=unconfined alpine true",
        "docker run --security-opt=apparmor=unconfined alpine true",
        "docker run --security-opt seccomp:unconfined alpine true",
        "docker run --security-opt systempaths=unconfined alpine true",
        "docker run --security-opt label=disable alpine true",
        "docker run --security-opt=label:disable alpine true",
        # env long options match by unambiguous prefix; the -S payload is split with its own quotes.
        "env --split 'docker run --privileged alpine true'",
        "env --split-str 'docker run --privileged alpine true'",
        "env -S 'env -C \"/srv/work dir\" docker run --privileged alpine true'",
    ],
)
def test_escape_flags_are_matched_on_tokens(cmd):
    assert _forbidden(cmd, _GENERIC)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run -v /:/h alpine true",
        "docker run -v=/:/h alpine true",
        "docker run -v/:/h alpine true",
        "docker run -itv /:/h alpine true",
        "docker run --volume /:/h alpine true",
        "docker run --volume=/:/h alpine true",
        "docker run -v //:/h alpine true",
        "docker run -v /./:/h alpine true",
        "docker run -v /etc/..:/h alpine true",
        "docker run -v /proc:/h alpine true",
        "docker run -v /sys/kernel:/h alpine true",
        "docker run -v /dev/sda:/h alpine true",
        "docker run -v //var/run/docker.sock:/s alpine true",
        "docker run -v /run/./docker.sock:/s alpine true",
        "docker run -v /var/run:/s alpine true",
        "docker run --mount type=bind,src=/,dst=/h alpine true",
        "docker run --mount=type=bind,source=/proc,target=/h alpine true",
        "docker run --mount type=bind,dst=/h,src=/var/run/docker.sock alpine true",
        "docker run --mount type=bind,src=/tmp/x,source=/,dst=/h alpine true",
        "docker run --mount type=volume,dst=/h,volume-opt=type=none,volume-opt=device=/,volume-opt=o=bind alpine true",
        "docker run -v /var/lib/docker:/h alpine true",
        "docker run -v /etc:/h alpine true",
        "docker run -v /var/lib:/h alpine true",
        "docker run -v /root:/h alpine true",
    ],
)
def test_root_equivalent_mounts_are_forbidden(cmd):
    assert _forbidden(cmd, _GENERIC)


@pytest.mark.parametrize(
    "cmd",
    [
        "sudo --unknown-flag docker run --privileged alpine true",
        "sudo -Z docker run --privileged alpine true",
        "sudo --bogus=x docker run --privileged alpine true",
        "sudo --p docker run --privileged alpine true",  # ambiguous long-option prefix fails closed
        "env --=x docker run --privileged alpine true",  # empty long-option name fails closed
        "D=docker env -S '${D} run --privileged alpine true'",
        "sudo -nu root docker run --privileged alpine true",
        "sudo -g wheel docker run --privileged alpine true",
        "sudo --user root docker run --privileged alpine true",
        "sudo -D /tmp docker run --privileged alpine true",
        "env -u FOO docker run --privileged alpine true",
        "env --unset FOO docker run --privileged alpine true",
        "env -C /tmp docker run --privileged alpine true",
        "env -S 'docker run --privileged alpine true'",
        "env -S 'docker run alpine nsenter -t 1'",
        "exec -a x docker run --privileged alpine true",
        "docker-compose run svc nsenter -t 1",
        "docker-compose exec svc sh -c 'nsenter -t 1'",
        "sudo env -S 'docker run --privileged alpine true'",
        "env -S 'docker\\_run\\_--privileged\\_alpine'",
        "env - docker run --privileged alpine true",
        "FOO=1 docker run --privileged alpine true",
        "docker run --cgroupns host alpine true",
        "docker run --cgroupns=host alpine true",
        "docker run --security-opt label=type:spc_t alpine true",
        "docker run --security-opt label:type:spc_t alpine true",
    ],
)
def test_wrapper_unwrap_fails_closed(cmd):
    assert _forbidden(cmd, "")


@pytest.mark.parametrize(
    "cmd",
    [
        "docker exec -l nsenter c true",
        "docker exec -h nsenter c true",
        "podman exec -l nsenter c true",
        "podman run -l nsenter alpine true",
        "docker exec -l c nsenter -t 1 sh",
    ],
)
def test_short_name_flags_exempt_only_for_run_create(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run alpine sh -c 'echo $(id)'",
        "docker run alpine sh -c 'echo ${HOME}'",
        "docker run alpine sh -c 'echo `id`'",
        "docker run alpine sh -c $'ns\\x65nter -t 1'",
        "docker run alpine /usr/bin/ns*",
        "docker run alpine /usr/bin/nsent?r -t 1",
        "docker run alpine /usr/bin/NS[e]nter",
        "docker run alpine sh -c 'ns$@enter -t 1 sh'",
        "docker run alpine sh -c 'ns$Xenter -t 1 sh'",
    ],
)
def test_runtime_built_commands_are_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "docker run -v /data:/data alpine true",
        "docker run --mount type=bind,src=/srv/app,dst=/app alpine true",
        "sudo -u deploy docker ps",
        "docker run --name web nginx",
        "docker run -v /etc/localtime:/etc/localtime:ro alpine true",
        "docker run -v /var/lib/app:/app alpine true",
        "docker ps",
        "docker compose up",
        "FOO=1 docker ps",
    ],
)
def test_ordinary_docker_commands_are_not_flagged(cmd):
    assert _check_argument_aware_risk(cmd) is None


def test_deep_wrapper_chain_fails_closed():
    assert _forbidden("sudo " * 1000 + "docker run --privileged alpine true", "")
