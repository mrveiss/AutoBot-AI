# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A command a deny rule matches is line 3 at the AI-line enforcement point (#17852)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock

import fakeredis.aioredis
import pytest

import agents.overseer.step_executor_agent as step_executor_module
from agents.overseer.types import AgentTask
from autobot_shared.ai_lines import SOURCE_COMMAND_RULE, AiLine
from autobot_shared.ssot_config import config
from security import rule_patterns
from services import ai_line_enforcement as enforcement
from services import command_line_risk, permission_matcher
from services.agent_terminal import decision_session
from services.agent_terminal.approval_rebuild_scope_21174_test import _raise, _worker
from services.agent_terminal.shared_session_state_20674_test import _service
from services.permission_matcher import MatchResult, PermissionMatcher

DENIED = "mv /etc /tmp/kept"


@pytest.fixture(autouse=True)
def rules_on(monkeypatch):
    monkeypatch.setattr(config.permission, "enabled", True)
    # Both outside the temporary folder, where the suite keeps its data: the move rule reads them.
    monkeypatch.setattr(config.path, "base_dir", "/apps/inst")
    monkeypatch.setattr(config.path, "data_dir", "/state/app")
    monkeypatch.setattr(config.path, "workspaces_dir", "")
    monkeypatch.setattr(permission_matcher, "_matcher_instance", PermissionMatcher())
    monkeypatch.setattr(enforcement, "_stored", AsyncMock(return_value=(AiLine.AUTONOMOUS, False)))
    monkeypatch.setattr(enforcement, "gated_categories", AsyncMock(return_value=[]))
    monkeypatch.setattr(enforcement, "audit_log", AsyncMock(return_value=True))


@pytest.mark.parametrize(
    "command",
    ["mv / /tmp/x", "mv /* /tmp", "mv /usr /tmp", "mv -f /etc /tmp", "mv /tmp/x /etc/passwd", "mv /home/user /tmp"]
    + ["mv /var/lib /tmp", "mv /tmp/../boot /tmp/y", "mv -t /usr/bin /tmp/x", "sudo mv /lib /tmp"],
)
def test_the_move_rule_names_a_move_of_the_root_or_a_system_directory(command: str) -> None:
    assert PermissionMatcher().match("Bash", command)[0] is MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    [
        "mv /tmp/a /tmp/b",
        "mv /tmp/* /home/user/keep/",
        "mv /home/user/a.txt /home/user/b.txt",
        "mv /opt/app/x /opt/app/y",
    ]
    + ["mv /var/www/site /var/www/old", "mv -t /tmp/dest /home/user/a /home/user/b", "mv /tmp/x /opt/app"]
    + ["mv /var/lib/app/a /var/lib/app/b", "mv /var/log/app/a.log /tmp/a.log", "mv /home/user/work/.cache /tmp/c"],
)
def test_the_move_rule_leaves_other_moves_between_absolute_paths(command: str) -> None:
    assert PermissionMatcher().match("Bash", command)[0] is not MatchResult.DENY


@pytest.mark.parametrize(
    "command",
    [
        "mv /root/a /tmp/a",  # root's home, out
        "mv /tmp/a /root/a",  # root's home, in
        "mv /home/user/.ssh /tmp/s",  # a home dot entry, out
        "mv /tmp/k /home/user/.ssh/authorized_keys",  # a home dot entry, in
        "mv /tmp/b ~/.bashrc",
        "mv ~/.ssh /tmp/s",
        "mv /apps/host/inst/.env /tmp/e",  # the installation's environment files
        "mv /tmp/e /apps/host/inst/.env.local",
        "mv /apps/host/inst/.git /tmp/g",  # its repository
        "mv /apps/host/inst/autobot-part/.env /tmp/e",  # a component's environment file and data
        "mv /apps/host/inst/autobot-part/data/x.db /tmp/x.db",
        "mv /apps/host/inst/data/x.db /tmp/x.db",  # its data directory
        "mv /tmp/x.db /apps/host/inst/data/x.db",
        "mv /apps/host/inst /tmp/inst",  # the installation folder itself
        "mv /apps/host/inst/* /tmp/all",
        "mv /apps/host /tmp/host",  # a folder that holds the installation
        "mv /opt/app /tmp/app",  # a folder directly under a service or state parent
        "mv /srv/site /tmp/site",
        "mv /var/lib/app /tmp/app",
        "mv /var/log/app /tmp/app",
    ],
)
def test_the_move_rule_names_moves_of_what_an_installation_and_a_host_keep(monkeypatch, command: str) -> None:
    monkeypatch.setattr(config.path, "base_dir", "/apps/host/inst")
    monkeypatch.setattr(config.path, "data_dir", "data")
    assert PermissionMatcher().match("Bash", command)[0] is MatchResult.DENY


@pytest.mark.parametrize(
    "command", ["mv /apps/host/inst/notes.txt /tmp/n", "mv /tmp/n /apps/host/inst/docs/n.txt", "mv ~/a.txt ~/b.txt"]
)
def test_ordinary_files_of_the_installation_move(monkeypatch, command: str) -> None:
    monkeypatch.setattr(config.path, "base_dir", "/apps/host/inst")
    monkeypatch.setattr(config.path, "data_dir", "data")
    assert PermissionMatcher().match("Bash", command)[0] is not MatchResult.DENY


@pytest.mark.parametrize(
    "command, denied",
    [
        ("mv /state/app/workspaces/co/s1/a /state/app/workspaces/co/s1/b", False),  # inside a session workspace
        ("mv /tmp/x /state/app/workspaces/co/s1/x", False),
        ("mv /apps/inst/autobot-backend/.env.example /tmp/e", False),  # a template holds no secret
        ("mv /apps/inst/docs/data/a /tmp/a", False),
        ("mv /state/app/workspaces /tmp/w", True),  # all the workspaces
        ("mv /state/app/workspaces/* /tmp/w", True),
        ("mv /state/app/work* /tmp/w", True),
        ("mv /state/app/*/x /tmp/x", True),  # a glob is not a workspace spelled out
        ("mv /tmp/x /state/app/*/x", True),
        ("mv /state/app/workspaces/{..,}/keys /tmp/k", True),  # may lead back out
        ("mv /state/app/workspaces/co/s1/*.csv /tmp/", False),
        ("mv /state/app/keys /tmp/k", True),  # the data directory outside the installation
        ("mv /apps/inst/autobot-backend/data/x /tmp/x", True),  # a component's own data
        ("mv /apps/inst/autobot-backend/da* /tmp", True),
        ("mv /apps/inst/autobot-other /tmp/o", True),  # another component
        ("mv /apps/inst/autobot-other/.env /tmp/e", True),
        ("mv /apps/inst/.git /tmp/g", True),
        ("mv /apps/*/.env /tmp/e", True),
    ],
)
def test_the_move_rule_where_the_base_is_one_component(monkeypatch, command: str, denied: bool) -> None:
    monkeypatch.setattr(config.path, "base_dir", "/apps/inst/autobot-backend")
    monkeypatch.setattr(config.path, "data_dir", "/state/app")
    monkeypatch.setattr(config.path, "workspaces_dir", "/state/app/workspaces")
    assert (PermissionMatcher().match("Bash", command)[0] is MatchResult.DENY) is denied


@pytest.mark.parametrize(
    "command, denied",
    [
        ("mv /apps/inst/auto* /tmp", True),  # a glob that may stand for a component
        ("mv /apps/inst/a*-other/data/x /tmp", True),
        ("mv /apps/inst/{autobot-other,x} /tmp", True),  # a part that is not spelled out
        ("mv /apps/inst/$X /tmp", True),
        ("mv /apps/{inst,x}/.env /tmp", True),
        ("mv /tmp/x $D", True),
        ("mv /apps/inst/*.md /tmp", False),
        ("mv /apps/inst/docs/a.txt /apps/inst/docs/b.txt", False),
        ("mv /home/user/{a,b}.txt /tmp/", False),
        ("mv x y", False),  # no absolute source
    ],
)
def test_a_part_that_is_not_spelled_out_counts_as_named(monkeypatch, command: str, denied: bool) -> None:
    monkeypatch.setattr(config.path, "base_dir", "/apps/inst")
    monkeypatch.setattr(config.path, "data_dir", "data")
    assert (PermissionMatcher().match("Bash", command)[0] is MatchResult.DENY) is denied


def test_a_link_in_a_workspace_is_followed(monkeypatch, tmp_path) -> None:
    session = tmp_path / "data" / "workspaces" / "s1"
    session.mkdir(parents=True)
    (session / "link").symlink_to(tmp_path / "data")
    monkeypatch.setattr(rule_patterns, "_TEMPORARY_ROOTS", ())  # tmp_path itself lies in one
    monkeypatch.setattr(config.path, "base_dir", str(tmp_path / "inst"))
    monkeypatch.setattr(config.path, "data_dir", str(tmp_path / "data"))
    monkeypatch.setattr(config.path, "workspaces_dir", str(tmp_path / "data" / "workspaces"))
    matcher = PermissionMatcher()

    def denied(command: str) -> bool:
        return matcher.match("Bash", command)[0] is MatchResult.DENY

    assert denied(f"mv {session}/link/x.db /srv/a/x")
    assert denied(f"mv {session}/x {session}/link")
    assert denied(f"ln -s /srv/a {session}/l && mv {session}/l/x /srv/a/y")
    assert not denied(f"mv {session}/a.txt {session}/b.txt")


@pytest.mark.parametrize("data_dir", [".", "/"])
def test_a_data_folder_that_holds_the_installation_covers_nothing(monkeypatch, data_dir: str) -> None:
    monkeypatch.setattr(config.path, "base_dir", "/home/user/inst")
    monkeypatch.setattr(config.path, "data_dir", data_dir)
    assert PermissionMatcher().match("Bash", "mv /home/user/inst/notes.txt /tmp/n")[0] is not MatchResult.DENY


async def _resolve(command: str):
    return await enforcement.resolve_action_line("execute_command", {"command": command}, uuid.uuid4())


@pytest.mark.asyncio
async def test_a_stored_line_and_a_persons_yes_leave_the_refusal() -> None:
    params = {"command": DENIED}
    verdict = await enforcement.enforce_line(
        tool_name="execute_command",
        params=params,
        company_id=uuid.uuid4(),
        requested_by="session",
        surface="agent_terminal",
        approved_fingerprints=frozenset({enforcement.shown_call_fingerprint("execute_command", params)}),
    )
    assert verdict.outcome is enforcement.Outcome.REFUSE
    assert verdict.resolution.source == SOURCE_COMMAND_RULE
    assert "Move the root or a system directory" in verdict.message
    assert DENIED not in verdict.message and "mv /* *" not in verdict.message


@pytest.mark.asyncio
async def test_a_learned_rule_leaves_the_refusal(monkeypatch) -> None:
    manager = MagicMock(check_auto_approve_rules=AsyncMock(return_value=True))
    monkeypatch.setattr(command_line_risk, "shared_approval_manager", lambda: manager)
    monkeypatch.setattr(enforcement, "_stored", AsyncMock(return_value=(None, False)))
    resolution = await enforcement.resolve_action_line(
        "execute_command", {"command": DENIED}, uuid.uuid4(), user_id=uuid.uuid4()
    )
    assert resolution.line is AiLine.NEVER and resolution.source == SOURCE_COMMAND_RULE


@pytest.mark.asyncio
async def test_rules_that_cannot_be_read_refuse(monkeypatch, tmp_path) -> None:
    unreadable = PermissionMatcher(rules_file=str(tmp_path / "missing.yaml"))
    monkeypatch.setattr(permission_matcher, "_matcher_instance", unreadable)
    resolution = await _resolve("ls /tmp")
    assert resolution.line is AiLine.NEVER and "cannot be read" in resolution.reason


@pytest.mark.asyncio
async def test_with_the_permission_system_off_the_line_is_unchanged(monkeypatch) -> None:
    monkeypatch.setattr(config.permission, "enabled", False)
    assert (await _resolve(DENIED)).source != SOURCE_COMMAND_RULE


@pytest.mark.asyncio
async def test_approve_command_passes_the_decision_to_the_rule_check() -> None:
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    worker = _worker(redis, [])
    await _raise(worker, "sess-rules", "cmd-rules", DENIED)
    service = _service(worker)
    result = await service.approve_command("sess-rules", True)
    assert command_line_risk.rule_refusal(DENIED) in result["error"]
    service._execute_approved_command.assert_not_called()
    assert await service.approve_command("sess-rules", False) == {"status": "denied"}


class _Terminal:
    """A step's terminal that records what is typed into it and takes none of it."""

    def __init__(self) -> None:
        self.typed: list[str] = []

    def transcript_position(self) -> int:
        return 0

    def write_input(self, text: str) -> bool:
        self.typed.append(text)
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize("rules, written", [(True, 0), (False, 1)])
async def test_an_overseer_step_a_rule_refuses_is_not_typed(monkeypatch, rules: bool, written: int) -> None:
    monkeypatch.setattr(config.permission, "enabled", rules)
    monkeypatch.setattr(step_executor_module, "conversation_workspace", AsyncMock(return_value="/tmp/workspace"))
    executor = step_executor_module.StepExecutorAgent("conv", explanation_service=MagicMock())
    terminal = _Terminal()
    monkeypatch.setattr(executor, "_live_pty", lambda _workspace: terminal)
    task = AgentTask(task_id="t", step_number=1, total_steps=1, description="step", command=DENIED)
    assert [item async for item in executor.execute_step(task)]
    assert len(terminal.typed) == written


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_a_held_command_a_rule_refuses_can_be_denied_but_not_approved(monkeypatch, approved: bool) -> None:
    session = MagicMock(get_pending_command=MagicMock(return_value=DENIED))
    manager = MagicMock(claim_decision=AsyncMock(return_value=True))
    monkeypatch.setattr(decision_session, "session_for_decision", AsyncMock(return_value=session))
    claimed, refusal = await decision_session.claim_for_decision(manager, "session", approved)
    if approved:
        assert claimed is None and command_line_risk.rule_refusal(DENIED) in refusal["error"]
        manager.claim_decision.assert_not_awaited()
    else:
        assert claimed is session and refusal is None
