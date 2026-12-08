# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22871: one should-be-forbidden case per container CLI and per wrapper in the shared table."""

import pytest

from secure_command_executor import CommandRisk, _check_argument_aware_risk
from security.container_cli_check import container_cli_findings
from security.docker_unwrap import (
    _MAX_DEPTH,
    CONTAINER_CLIS,
    DOCKER_BINARIES,
    FORBIDDEN_CLIS,
    OPAQUE_WRAPPERS,
    SHELL_BINARIES,
    WRAPPERS,
)


def _forbidden(cmd: str) -> bool:
    result = _check_argument_aware_risk(cmd)
    return bool(result) and result[0] == CommandRisk.FORBIDDEN


# --- the table itself: every entry has a case below ---------------------------------------------


def test_table_entries_are_the_ones_the_owner_decided():
    assert DOCKER_BINARIES == {"docker", "podman", "docker-compose", "nerdctl"}
    assert FORBIDDEN_CLIS == {"ctr", "crictl"}
    assert CONTAINER_CLIS == DOCKER_BINARIES | FORBIDDEN_CLIS | {"kubectl"}
    assert {"sudo", "env", "exec", "command", "nice", "timeout", "nohup", "setsid", "doas", "chroot"} == WRAPPERS
    assert SHELL_BINARIES == {"sh", "bash", "dash", "zsh"}
    assert "xargs" in OPAQUE_WRAPPERS


# --- nerdctl: same grammar as docker ------------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "nerdctl run --privileged alpine",
        "nerdctl run --net=host alpine",
        "nerdctl run -v /:/host alpine",
        "nerdctl run --pid=host alpine",
        "nerdctl run alpine nsenter -t 1 -m sh",
        "nerdctl compose run --privileged app",
        "sudo nerdctl run --privileged alpine",
    ],
)
def test_nerdctl_escape_shapes_are_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize("cmd", ["nerdctl ps", "nerdctl run alpine echo hi", "nerdctl images"])
def test_nerdctl_harmless_is_not_flagged(cmd):
    assert not _forbidden(cmd)


# --- ctr, crictl, kubectl exec: forbidden outright ----------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "ctr containers list",
        "crictl ps",
        "/usr/bin/ctr run x y",
        "kubectl exec -it pod -- sh",
        "kubectl -n kube-system exec pod -- id",
        "kubectl --context prod exec pod -- id",
        "sudo ctr tasks exec x",
        "env FOO=1 crictl exec abc id",
        "timeout 30 kubectl exec pod -- id",
        "sh -c 'ctr containers list'",
        "bash -c 'id; crictl ps'",
    ],
)
def test_runtime_clis_and_kubectl_exec_are_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize("cmd", ["kubectl get pods", "kubectl logs pod", "kubectl describe node n1"])
def test_other_kubectl_verbs_are_not_flagged_here(cmd):
    assert not _forbidden(cmd)


# --- one case per wrapper: the wrapper hides nothing --------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "sudo -u root docker run --privileged alpine",
        "env A=1 docker run --privileged alpine",
        "exec docker run --privileged alpine",
        "command docker run --privileged alpine",
        "nice docker run --privileged alpine",
        "nice -n 5 docker run --privileged alpine",
        "nice -10 docker run --privileged alpine",
        "timeout 30 docker run --privileged alpine",
        "timeout -s KILL -k 5 30 docker run --privileged alpine",
        "timeout --foreground 30 docker run --privileged alpine",
        "nohup docker run --privileged alpine",
        "setsid docker run --privileged alpine",
        "setsid -f docker run --privileged alpine",
        "doas docker run --privileged alpine",
        "doas -u root docker run --privileged alpine",
        "chroot /newroot docker run --privileged alpine",
        "chroot --userspec=root:root /newroot docker run --privileged alpine",
        "nice -n 5 timeout 30 nohup setsid doas -u root nerdctl run --privileged alpine",
    ],
)
def test_each_wrapper_still_reveals_the_docker_escape(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "nice -n 5 ctr containers list",
        "timeout 30 crictl ps",
        "nohup ctr x",
        "setsid kubectl exec pod -- id",
        "doas crictl ps",
        "chroot /newroot ctr x",
    ],
)
def test_each_wrapper_still_reveals_a_forbidden_cli(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "timeout 30 ls",
        "nice -n 5 echo hi",
        "nice -10 echo hi",
        "nohup sleep 1",
        "setsid sleep 1",
        "doas -u root ls",
        "chroot /newroot ls",
        "timeout 30 docker ps",
        "nice -n 5 docker run alpine echo hi",
        "sh -c 'echo hi'",
        "bash -c 'ls -la'",
    ],
)
def test_harmless_wrapped_commands_are_not_newly_flagged(cmd):
    assert not _forbidden(cmd)


# --- sh|bash|dash|zsh -c ------------------------------------------------------------------------


@pytest.mark.parametrize("shell", sorted(SHELL_BINARIES))
def test_each_shell_c_string_is_rechecked(shell):
    assert _forbidden(f"{shell} -c 'docker run --privileged alpine'")


@pytest.mark.parametrize(
    "cmd",
    [
        "bash -lc 'docker run --privileged alpine'",
        "bash -o pipefail -c 'docker run --privileged alpine'",
        "sh -c 'id && docker run --privileged alpine'",
        "sh -c 'id; kubectl exec pod -- id'",
        "sh -c \"bash -c 'ctr containers list'\"",
        "timeout 5 sh -c 'nerdctl run -v /:/h alpine'",
        "sudo bash -c 'docker run --net=host alpine'",
    ],
)
def test_nested_and_wrapped_shell_strings_are_rechecked(cmd):
    assert _forbidden(cmd)


def test_unparseable_shell_string_mentioning_a_cli_is_denied():
    assert _forbidden("sh -c 'echo \"ctr x'")


def test_unparseable_shell_string_without_a_cli_is_not_flagged():
    assert not _forbidden("sh -c 'echo \"hello'")


def test_shell_nesting_beyond_the_depth_bound_is_denied():
    assert container_cli_findings("echo hi", depth=_MAX_DEPTH) == []
    assert container_cli_findings("echo hi", depth=_MAX_DEPTH + 1)


def test_shell_nesting_within_the_bound_is_rechecked():
    assert _forbidden('sh -c "sh -c \'sh -c \\"docker run --privileged x\\"\'"')


# --- xargs and other runners of an unknown inner command ----------------------------------------


@pytest.mark.parametrize("runner", sorted(OPAQUE_WRAPPERS))
@pytest.mark.parametrize("cli", sorted(CONTAINER_CLIS))
def test_each_opaque_runner_denies_each_container_cli(runner, cli):
    assert _forbidden(f"{runner} {cli} ps")


@pytest.mark.parametrize(
    "cmd",
    [
        "xargs -n1 docker rm",
        "xargs -I{} docker run --privileged {}",
        "xargs sh -c 'docker rm $0'",
        "timeout 5 xargs ctr x",
    ],
)
def test_xargs_before_a_container_cli_is_denied(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize("cmd", ["xargs ls", "xargs -n1 echo", "xargs -0 rm -f"])
def test_xargs_without_a_container_cli_is_not_flagged(cmd):
    assert not _forbidden(cmd)
