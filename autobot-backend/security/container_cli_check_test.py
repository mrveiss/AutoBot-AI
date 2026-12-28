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
    assert {
        "sudo", "env", "exec", "command", "nice", "timeout", "nohup", "setsid", "doas", "chroot",
        "ionice", "stdbuf", "flock", "busybox",
        # Added for #23920; a longer table only makes this check stricter.
        "builtin", "pkexec", "runuser", "strace", "systemd-run", "unshare",
    } == WRAPPERS  # fmt: skip
    assert SHELL_BINARIES == {"sh", "bash", "dash", "zsh", "ksh", "ash", "mksh", "fish", "csh", "tcsh"}
    assert OPAQUE_WRAPPERS == {"xargs", "parallel", "watch", "eval"}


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


# --- review findings: -c option parsing, trailing args, both paths, quoting, more shells -----------


@pytest.mark.parametrize(
    "cmd",
    [
        "sh -c -- 'docker run --privileged x'",
        "bash -c -e 'docker run --privileged x'",
        "bash --rcfile /dev/null -c 'docker run --privileged x'",
        "bash --init-file f -c 'docker run --privileged x'",
        "bash -c -o pipefail 'docker run --privileged x'",
        "bash -co pipefail 'docker run --privileged x'",
    ],
)
def test_shell_c_string_is_found_past_options_and_value_options(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "sh -c '\"$@\"' _ docker run --privileged x",
        "sh -c '$0 run --privileged x' docker",
        "sh -c 'exec \"$@\"' x ctr containers list",
    ],
)
def test_shell_c_trailing_args_naming_a_cli_are_denied(cmd):
    assert _forbidden(cmd)


def test_shell_c_trailing_args_without_a_cli_are_not_flagged():
    assert not _forbidden("sh -c 'echo $0' hello")


def test_docker_path_fail_closed_does_not_hide_a_later_shell_c_cli():
    assert _forbidden("sudo -B sh -c 'docker ps; ctr x'")


def test_unparseable_payload_with_a_quoted_cli_name_is_denied():
    assert _forbidden('sh -c \'echo "d""ocker x\'')


@pytest.mark.parametrize("shell", ["ksh", "ash", "mksh", "fish", "csh", "tcsh"])
def test_each_added_shell_c_string_is_rechecked(shell):
    assert _forbidden(f"{shell} -c 'docker run --privileged alpine'")


@pytest.mark.parametrize(
    "cmd",
    [
        "busybox sh -c 'docker run --privileged x'",
        "busybox docker run --privileged x",
        "ionice docker run --privileged x",
        "ionice -c3 docker run --privileged x",
        "ionice -c 2 -n 7 docker run --privileged x",
        "ionice -t docker run --privileged x",
        "stdbuf -oL docker run --privileged x",
        "stdbuf -i0 -o L -e0 docker run --privileged x",
        "stdbuf --output=L docker run --privileged x",
        "flock /tmp/l docker run --privileged x",
        "flock -w 5 -n /tmp/l docker run --privileged x",
        "flock --timeout=5 /tmp/l ctr x",
        "flock /tmp/l -c 'docker run --privileged x'",
        "flock -c 'docker run --privileged x' /tmp/l",
    ],
)
def test_unwrapped_wrappers_reveal_the_escape(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    ["ionice -c3 ls", "stdbuf -oL echo hi", "flock /tmp/l ls", "ksh -c 'echo hi'", "busybox ls", "fish -c 'echo hi'"],
)
def test_new_wrappers_and_shells_with_harmless_commands_are_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo docker | xargs -I{} {} run --privileged x",
        "echo docker | xargs -I X X run --privileged x",
        "echo docker | xargs {} run --privileged x",
        "echo docker | xargs -i {} run --privileged x",
    ],
)
def test_xargs_with_a_placeholder_command_word_is_denied(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo docker; xargs -I{} {} run --privileged x",
        "echo docker && xargs -I{} {} run --privileged x",
        "echo docker\nxargs -I{} {} run --privileged x",
    ],
)
def test_xargs_placeholder_after_a_separator_is_denied(cmd):
    assert _forbidden(cmd)


def test_docker_named_as_data_in_a_pipe_is_allowed():
    assert not _forbidden("echo docker | grep x")


@pytest.mark.parametrize(
    "cmd",
    [
        "(docker run --privileged x)",
        "{ docker run --privileged x; }",
        "( docker run --privileged x )",
        "(sudo docker run --privileged x)",
    ],
)
def test_a_bare_subshell_or_group_is_denied(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize("cmd", ["(ls -la)", "{ echo hi; }"])
def test_a_harmless_subshell_or_group_is_not_flagged(cmd):
    assert not _forbidden(cmd)


def test_any_replace_string_denies_the_runner_by_design():
    """The blunt rule (#22871 owner decision) parses no runner options, so any replace string denies, even a
    harmless ``echo {}``: telling a placeholder argument from a placeholder command word is the parsing that
    every missed option spelling bypassed."""
    assert _forbidden("xargs -I{} echo {}")
    assert not _forbidden("xargs -n1 echo")


@pytest.mark.parametrize(
    "command",
    [
        "fish -C 'docker run --privileged x' -c 'echo hi'",
        "fish --init-command 'ctr task exec x sh'",
        "fish --init-command='docker run -v /:/host x' -c true",
    ],
)
def test_fish_init_command_code_is_rechecked(command):
    """fish runs -C/--init-command values as code before -c: each is re-checked like a -c string."""
    assert container_cli_findings(command)


def test_fish_init_command_without_a_cli_is_not_flagged():
    assert container_cli_findings("fish -C 'set x 1' -c 'echo hi'") == []


# --- #22871 re-review: separator-aware scans, flock -c, fish --command, option bundles, opaque runners ------


@pytest.mark.parametrize(
    "cmd",
    [
        "sh -c 'eval \"$1\"' _ 'true;docker run --privileged x'",
        "xargs sh -c 'x&&docker run --privileged x'",
        "watch 'a&&docker run --privileged x'",
    ],
)
def test_cli_behind_a_shell_separator_in_a_failclosed_scan_is_denied(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "flock -c 'true;docker run --privileged x' /tmp/l",
        "flock --command='true;docker run --privileged x' /tmp/l",
        "flock /tmp/l -c 'true;docker run --privileged x'",
    ],
)
def test_flock_command_string_is_rechecked_before_or_after_the_file(cmd):
    assert _forbidden(cmd)


def test_fish_command_long_option_is_a_c_string():
    assert _forbidden("fish --command='ls;docker run --privileged x'")
    assert _forbidden("fish --command 'ls;docker run --privileged x'")


def test_option_bundle_takes_one_value_per_o_in_order():
    assert _forbidden("bash -oc pipefail 'ls;docker run --privileged x'")
    assert _forbidden("bash -ocO pipefail extglob 'ls;docker run --privileged x'")


@pytest.mark.parametrize(
    "cmd",
    [
        "watch sh -c 'ls;docker run --privileged x'",
        "eval docker run --privileged x",
        "xargs bash -c 'ls;docker run -v /:/h x'",
    ],
)
def test_opaque_runner_rechecks_the_shell_string_behind_it(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "flock /tmp/l -c 'echo hi'",
        "fish --command='echo hi'",
        "bash -oc pipefail 'ls'",
        "watch 'date'",
        "timeout 30 ls",
        "nice make",
        "bash -c 'ls -la'",
        "sh -c 'echo $0' foo",
        "git commit -m 'fix; docker notes'",
    ],
)
def test_harmless_controls_are_not_flagged(cmd):
    assert not _forbidden(cmd)


# --- #22871 final round: one blunt fail-closed rule for what cannot be known ---------------------
# The executor splits a pipeline into segments, so the runner segment (after the ``|``) is asserted.


@pytest.mark.parametrize(
    "segment",
    [
        "xargs env",
        "xargs sudo",
        "xargs nice",
        "xargs sh -c '\"$@\"' _",
        "xargs -I{} sh -c '{}'",
        "xargs",
        "parallel",
        "parallel {} :::: f",
        "parallel '{}'",
        "parallel {.} :::: f",
        # Option spellings that defeated per-runner option parsing: no option is parsed now.
        "parallel -j 4 {} :::: f",
        "parallel -j 4 sudo {} :::: f",
        "xargs -l sh -c '\"$@\"' _",
        "xargs --arg-file f sh -c '\"$@\"' _",
        "xargs -0I% % run --privileged x",
        "xargs --replace=X X run --privileged x",
        "xargs -J % % run --privileged x",
        # parallel without a command in first place runs its input lines as commands.
        "parallel :::: cmds.txt",
        "parallel -a cmds.txt",
        "parallel -j4 ::: a b",
        "parallel ::: 'docker run --privileged x'",
        "xargs --rep=% % run --privileged x",
        "xargs --r=% % run --privileged x",
        "parallel '' ::: x",
    ],
)
def test_opaque_runner_with_an_unknowable_command_word_is_denied(segment):
    assert container_cli_findings(segment)
    assert _forbidden(segment)


@pytest.mark.parametrize("cmd", ["fish -d 3 -c 'docker run --privileged x'", "mksh -T tty -c 'docker ps'"])
def test_shell_c_behind_an_unknown_option_value_is_denied(cmd):
    assert _forbidden(cmd)


def test_unterminated_heredoc_in_a_c_string_is_denied():
    assert container_cli_findings("sh -c 'cat <<EOF\nls'")


@pytest.mark.parametrize("cmd", ["xargs grep foo", "xargs rm -f", "parallel gzip ::: a b", "watch date"])
def test_opaque_runner_with_a_known_command_word_is_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize("cmd", ["bash script.sh", "fish -d 3 script.fish"])
def test_shell_running_a_script_file_is_not_flagged(cmd):
    assert not _forbidden(cmd)


# --- #22929: find -exec operands and a shell fed by a pipeline ---------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        r"find . -exec docker run --privileged alpine \;",
        r"find / -name x -execdir docker run --net=host alpine {} \;",
        r"find . -ok docker run -v /:/host alpine \;",
        "find . -exec docker run --privileged alpine +",
        r"find . -exec ctr run x \;",
        r"find . -exec kubectl exec pod -- sh \;",
        r"find . -exec sh -c 'docker run --privileged alpine' \;",  # the operand is itself re-checked
        r"sudo find . -exec docker run --privileged alpine \;",  # behind a wrapper
        "find . -exec docker run --privileged alpine",  # never terminated: judged anyway
        r"find . -type f -exec echo ok \; -exec docker run --privileged alpine \;",  # a later -exec
    ],
)
def test_find_exec_reaches_the_container_escape_check(cmd):
    """Before #22929 ``find`` was no wrapper, so none of these reached ``container_cli_findings``."""
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "find . -name docker",
        "find . -name 'docker*' -type f",
        r"find . -exec echo docker \;",
        r"find . -exec ls -l {} \;",
        r"find . -exec docker ps \;",
        r"find . -exec grep -l podman {} +",
    ],
)
def test_find_without_an_escaping_exec_is_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        'echo "docker run --privileged alpine" | sh',
        'echo "docker run --privileged alpine" | bash',
        "printf 'docker run -v /:/h a' | dash",
        "echo docker run --privileged alpine | zsh",
        'echo "docker run --privileged alpine" | sudo sh',
        'echo "docker run --privileged alpine" | sh -s',
        'echo "docker run --privileged alpine" | bash -',
        'echo "docker run --privileged alpine" | bash > /tmp/out',  # an output redirect is not a script operand
        'echo "docker run --privileged alpine" | bash 2> /tmp/err',
        'echo "docker run --privileged alpine" | sh 2>&1',
        'echo "docker run --privileged alpine" | bash &>/tmp/out',
        'echo "docker run --privileged alpine" | bash >| /tmp/out',  # the target is the next word
        'echo "docker run --privileged alpine" | bash >& /tmp/out',
        'echo "docker run --privileged alpine" | bash 2>& 1',
        'echo "docker run --privileged alpine" | bash 3< /tmp/f',  # fd 3, not stdin
        'echo "docker run --privileged alpine" | bash {fd}>out',  # a named fd is a redirect
        'echo "docker run --privileged alpine" | tee /tmp/x | sh',  # the CLI is two stages upstream
        "echo kubectl exec pod | sh",
        "cat x | sh -c 'echo docker run --privileged a | sh'",  # inside a -c string
    ],
)
def test_a_shell_fed_by_a_pipeline_with_a_container_cli_upstream_is_forbidden(cmd):
    assert _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "echo hello | sh",
        "cat install.sh | bash",
        "cat docker-notes.txt | sh",  # ``docker-notes.txt`` is not the word docker
        "echo docker | grep d",  # no shell downstream
        'echo "docker run alpine" | bash script.sh',  # the shell reads a file, not stdin
        'echo "docker run alpine" | bash < /tmp/prog',  # ``< file`` replaces stdin
        'echo "docker run alpine" | bash script.sh > /tmp/out',
        "docker ps | sh -c 'wc -l'",  # a -c string is judged on its own
        "echo docker; echo hi | sh",  # the CLI is in an earlier pipeline, not feeding this shell
    ],
)
def test_a_shell_fed_by_a_pipeline_without_a_container_cli_upstream_is_not_flagged(cmd):
    assert not _forbidden(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        'echo "docker run --privileged alpine" | sh',
        r"find . -exec docker run --privileged alpine \;",
    ],
)
def test_the_executor_denies_both_shapes_end_to_end(cmd):
    """The executor judges a chained line segment by segment: the whole-line check must still see the pipe."""
    from secure_command_executor import SecureCommandExecutor

    risk, reasons = SecureCommandExecutor().assess_command_risk(cmd)
    assert risk == CommandRisk.FORBIDDEN, reasons
