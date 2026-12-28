# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A denied command written another way gets the same verdict (#23920)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from autobot_shared.paths import project_root
from autobot_shared.ssot_config import PermissionMode, config
from secure_command_executor import CommandRisk, SecureCommandExecutor, _check_argument_aware_risk
from security.permission_ruleset import SOURCE_RULESET
from services.permission_matcher import MatchResult, PermissionMatcher


@pytest.fixture(scope="module")
def base() -> PermissionMatcher:
    return PermissionMatcher(rules_file=str(project_root() / SOURCE_RULESET), mode=PermissionMode.DEFAULT)


def _verdict(matcher: PermissionMatcher, command: str) -> MatchResult:
    return matcher.match("Bash", command)[0]


@pytest.mark.parametrize(
    "command",
    [
        "/sbin/reboot",
        "sudo reboot",
        "FOO=1 reboot",
        "env A=1 nohup reboot",
        "reboot now",
        "reboot 2>&1",
        "reboot>/dev/null",
        "echo $(reboot)",
        'echo "$(reboot)"',
        "echo `reboot`",
        "if true; then reboot; fi",
        "for x in a; do reboot; done",
        "case x in a) reboot;; esac",
        "bash -c 'reboot'",
        "eval reboot",
        r"find . -exec reboot \;",
        "r''eboot",
        "mkfs.ext4 /dev/sdz1",
        "rm -fr /",
        "rm -r -f /",
        "rm --recursive --force /",
        "rm -rf '/'",
        "rm / -Rf",
        "sudo /bin/rm -rf /etc",
        "rm -rf //usr/",
        "rm -rf /tmp/../etc",
        "rm -rf /tmp",
        "rm -rf /tmp/*",
        "rm -rf /tmp/x/../..",
        "rm -rf /tmp/{a,../etc}",
        "rm -rf build /etc",
        'rm -rf "$HOME"',
        "rm -rf ${HOME}/work",
        "rm -rf ~/x",
        "rm -rf ./.git",
        "rm -rf ..",
    ],
)
def test_another_spelling_is_still_denied(base: PermissionMatcher, command: str) -> None:
    assert _verdict(base, command) == MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git -C /srv/repo push",
        "git --git-dir=.git -c a.b=1 push origin",
        "curl",
        "/usr/bin/curl",
        "bash -c 'git push'",
        "sed -e s/a/b/ -i f",
    ],
)
def test_an_ask_rule_names_the_bare_and_the_prefixed_form(base: PermissionMatcher, command: str) -> None:
    assert _verdict(base, command) == MatchResult.ASK


@pytest.mark.parametrize(
    "command",
    [
        "echo reboot",
        "echo 'reboot now'",
        "echo '$(reboot)'",
        "ls # reboot",
        "grep -r 'rm -rf /' docs",
        "rm -rf /tmp/build",
        "rm -fr /var/tmp/cache/x",
        "rm -rf /tmp/build && ls",
        "rm -rf ./dist",
        "rm -rf dist node_modules",
        "git status",
        "X=$(grep reboot notes.txt)",
        "echo $((1 + 2))",
        "awk '{print $1}' f",
        'echo "$(date)" done',
    ],
)
def test_contrast_no_rule_names_it(base: PermissionMatcher, command: str) -> None:
    assert _verdict(base, command) == MatchResult.NO_RULE_MATCHED


@pytest.mark.parametrize(
    "command",
    [
        "echo 'open",
        "echo $(ls",
        "$CMD now",
        "sudo --nobody-knows-this ls",
        "rm -rf $TARGET",
        "rm -rf $(pwd)/x",
        "cat <<E\nbody",
    ],
)
def test_a_command_that_cannot_be_read_asks(base: PermissionMatcher, command: str) -> None:
    result, rule = base.match("Bash", command)

    assert result in (MatchResult.ASK, MatchResult.DENY)
    assert rule is not None


def test_an_unreadable_line_keeps_a_deny(base: PermissionMatcher) -> None:
    assert _verdict(base, "/sbin/reboot; rm -rf $TARGET") == MatchResult.DENY


def test_the_session_workspaces_are_scratch_too(tmp_path, base: PermissionMatcher) -> None:
    root = "/srv/autobot-workspaces"
    with patch.object(config.path, "workspaces_dir", root):
        assert _verdict(base, f"rm -rf {root}/company/session/dist") == MatchResult.NO_RULE_MATCHED
        assert _verdict(base, f"rm -rf {root}") == MatchResult.DENY
    assert _verdict(base, f"rm -rf {root}/company/session/dist") == MatchResult.DENY


def test_a_link_out_of_the_temporary_folder_is_followed(tmp_path, base: PermissionMatcher) -> None:
    link = tmp_path / "link"
    link.symlink_to("/etc")
    with patch("security.rule_patterns._TEMPORARY_ROOTS", (str(tmp_path),)):
        assert _verdict(base, f"rm -rf {link}/ssl") == MatchResult.DENY
        assert _verdict(base, f"rm -rf {link}/") == MatchResult.DENY
        assert _verdict(base, f"rm -rf {link}") == MatchResult.NO_RULE_MATCHED


@pytest.mark.parametrize(
    "command",
    [
        "re\\\nboot",
        "sudo \\\nreboot",
        "rm -rf \\\n/etc",
        "ls # don't\necho $(reboot)",
        "cat <<'E'\ndon't\nE\necho $(reboot)",
        "cat <<E\n$(reboot)\nE",
        "rm -rf ./*",
        "cd / && rm -rf ./*",
        "rm -rf /tmp/a/../b",
        "ln -s / /tmp/x && rm -rf /tmp/x/etc",
        "rm -rf /tmp/*/etc",
        "f () { reboot; }; f",
        "X+=1 reboot",
        "a[0]=1 reboot",
        "builtin eval reboot",
        "$((reboot) )",
        "pkexec reboot",
        "runuser -u bob reboot",
        "runuser -l bob -c 'reboot'",
        "systemd-run --scope reboot",
        "unshare -r reboot",
        "strace -f reboot",
        "watch -n 5 reboot",
        "parallel reboot ::: a",
        "su -c 'reboot' root",
        "trap 'reboot' EXIT",
        "$HOME/bin/reboot",
    ],
)
def test_a_reviewed_bypass_is_denied(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    [
        "# $(reboot)",
        "ls # `reboot`",
        "cat <<'E'\n$(reboot)\nE",
        "command -v reboot",
        "command -V reboot",
        "rm -rf ./dist",
        "rm -rf ./build/*",
        "rm -rf /tmp/build/*",
        "echo $((1+2))",
        "trap - INT",
    ],
)
def test_contrast_a_reviewed_false_refusal_is_gone(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.NO_RULE_MATCHED


@pytest.mark.parametrize("command", ["rm -rf /tmp/a\0b", "watch -d reboot", "parallel ::: reboot", "su -c"])
def test_a_reviewed_unreadable_form_asks_or_is_refused(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] in (MatchResult.ASK, MatchResult.DENY)


def test_sudo_list_hits_no_rule_for_the_named_command(base: PermissionMatcher) -> None:
    result, rule = base.match("Bash", "sudo -l reboot")

    assert result != MatchResult.DENY
    assert rule is None or rule.pattern != "reboot"


@pytest.mark.asyncio
async def test_a_matcher_that_fails_asks_instead_of_skipping_the_rules(monkeypatch) -> None:
    executor = SecureCommandExecutor(use_docker_sandbox=False)
    broken = SimpleNamespace(match=lambda tool, command: 1 / 0)
    monkeypatch.setattr(executor, "_get_permission_matcher", lambda: broken)

    action, _info = await executor.check_permission_rules("ls")

    assert action == "ask"


@pytest.mark.parametrize(
    "command",
    [
        "(reboot) 2>&1",
        "(reboot) >/dev/null",
        "(sleep 1; reboot) 2>&1",
        "! (reboot) 2>&1",
        "(cd /tmp && reboot) >x",
        "(halt) 2>&1",
        "(sudo su) 2>&1",
        "(cat ~/.bash_history) 2>&1",
        "case $a in x) reboot;; esac",
        "rm -rf ./*",
        "rm -rf ./.*",
        "rm -rf ./{a,b}",
    ],
)
def test_a_redirected_subshell_or_everything_here_is_denied(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    ["(ls) 2>&1", "case $a in x) ls;; esac", "case $a in x) >out;; esac", "rm -rf ./*.log", "rm -rf ./build*"],
)
def test_contrast_a_label_or_some_of_the_files_is_not_denied(base: PermissionMatcher, command: str) -> None:
    assert base.match("Bash", command)[0] == MatchResult.NO_RULE_MATCHED


@pytest.mark.parametrize(
    "wrapper",
    [
        "builtin command",
        "pkexec --user root",
        "runuser -u svc --",
        "strace -f -o out",
        "systemd-run --scope -p A=b",
        "unshare --map-root-user",
    ],
)
def test_a_wrapper_added_to_the_table_reveals_the_container_command(wrapper: str) -> None:
    risk = _check_argument_aware_risk(f"{wrapper} docker run --privileged alpine")
    assert risk and risk[0] == CommandRisk.FORBIDDEN
    assert not _check_argument_aware_risk(f"{wrapper} docker ps")


@pytest.mark.parametrize(
    "command",
    [
        "mv {0}/session/link/../state.db /tmp/x",
        "mv /tmp/x {0}/session/link/../state.db",
        "mv -t {0}/session/link/.. /tmp/x",
    ],
)
def test_a_link_is_followed_before_the_parent_part_of_a_move(tmp_path, monkeypatch, base, command: str) -> None:
    (tmp_path / "inst" / "data" / "sub").mkdir(parents=True)
    (tmp_path / "session").mkdir()
    (tmp_path / "session" / "link").symlink_to(tmp_path / "inst" / "data" / "sub")
    monkeypatch.setattr(config.path, "base_dir", str(tmp_path / "inst"))
    monkeypatch.setattr(config.path, "data_dir", "data")

    assert _verdict(base, command.format(tmp_path)) is MatchResult.DENY
    assert _verdict(base, f"mv {tmp_path}/session/a/../b /tmp/x") is not MatchResult.DENY
