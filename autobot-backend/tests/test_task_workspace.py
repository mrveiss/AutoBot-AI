# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Tests for TaskWorkspaceManager (GH#10544).

Docker is mocked throughout — all Docker SDK calls are patched at the module
level so these tests run in CI without a live Docker socket.

Coverage:
  - workspace created per task_id, idempotent on second call (reuse)
  - exec_command runs in the same container; blocked commands rejected
  - snapshot calls docker.commit and registers in Redis
  - destroy removes container + volume + Redis keys
  - security constraints enforced (validate_exec_command)
  - quota enforcement evicts oldest workspace when limit exceeded
  - validate_task_id rejects path-traversal payloads
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import MagicMock

import pytest

import services.docker_task_workspace as dtw
from services.docker_task_workspace import (
    TaskWorkspaceManager,
    WorkspaceInfo,
    _apply_sandbox_security,
    _deserialize_info,
    _redis_meta_key,
    _serialize_info,
    _snapshot_image_tag,
    _validate_checkpoint_name,
    validate_exec_command,
)
from services.task_workspace_common import validate_task_id

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def mock_docker():
    """Return a fully mocked docker.DockerClient."""
    client = MagicMock()
    # volumes.create returns a volume mock
    volume_mock = MagicMock()
    volume_mock.remove = MagicMock()
    client.volumes.create.return_value = volume_mock
    client.volumes.get.return_value = volume_mock

    # containers.run returns a container with a stable id
    container_mock = MagicMock()
    container_mock.id = "abc123def456"
    container_mock.exec_run.return_value = MagicMock(exit_code=0, output=(b"hello\n", b""))
    container_mock.commit = MagicMock()
    container_mock.kill = MagicMock()
    container_mock.stop = MagicMock()
    container_mock.remove = MagicMock()
    client.containers.run.return_value = container_mock
    client.containers.get.return_value = container_mock

    # api exec
    client.api.exec_create.return_value = {"Id": "execid-1"}
    sock_mock = MagicMock()
    sock_mock.recv.return_value = b"output bytes"
    client.api.exec_start.return_value = sock_mock

    return client


@pytest.fixture()
def mock_redis():
    """Return a simple in-memory dict-backed fake Redis (sync)."""
    store: dict[str, bytes] = {}

    class FakeRedis:
        def get(self, key):
            return store.get(key)

        def set(self, key, value, ex=None):
            store[key] = value.encode() if isinstance(value, str) else value

        def delete(self, *keys):
            for k in keys:
                store.pop(k, None)

        def keys(self, pattern):
            import fnmatch

            return [k.encode() for k in store if fnmatch.fnmatch(k, pattern.replace("*", "*"))]

        def rpush(self, key, value):
            if key not in store:
                store[key] = b"[]"
            lst = json.loads(store[key])
            lst.append(value)
            store[key] = json.dumps(lst).encode()

        def expire(self, key, ttl):
            pass

        def hgetall(self, key):
            return {}

    return FakeRedis()


@pytest.fixture()
def manager(mock_docker, mock_redis):
    """Return a TaskWorkspaceManager wired to mock Docker + Redis."""
    dtw._DOCKER_AVAILABLE = True
    mgr = TaskWorkspaceManager.__new__(TaskWorkspaceManager)
    mgr._docker = mock_docker
    mgr._redis = mock_redis
    import asyncio

    mgr._lock = asyncio.Lock()
    return mgr


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _make_info(task_id: str, container_id: str = "cid-001") -> WorkspaceInfo:
    now = time.time()
    return WorkspaceInfo(
        task_id=task_id,
        container_id=container_id,
        volume_name=f"autobot-workspace-{task_id}-vol",
        image="alpine:3.18",
        created_at=now,
        last_active=now,
    )


def _store_info(redis, info: WorkspaceInfo) -> None:
    key = _redis_meta_key(info.task_id)
    redis.set(key, _serialize_info(info))


# ---------------------------------------------------------------------------
# validate_task_id
# ---------------------------------------------------------------------------


def test_validate_task_id_accepts_uuid():
    validate_task_id("task-1234-abcd")  # must not raise


def test_validate_task_id_rejects_traversal():
    with pytest.raises(ValueError):
        validate_task_id("../../etc/passwd")


def test_validate_task_id_rejects_empty():
    with pytest.raises(ValueError):
        validate_task_id("")


def test_validate_task_id_rejects_too_long():
    with pytest.raises(ValueError):
        validate_task_id("a" * 129)


# ---------------------------------------------------------------------------
# validate_exec_command (security hardening reuse)
# ---------------------------------------------------------------------------


def test_exec_command_allowed():
    assert validate_exec_command(["ls", "-la"]) is True


def test_exec_command_blocked_sudo():
    assert validate_exec_command(["sudo", "apt", "install", "curl"]) is False


def test_exec_command_blocked_docker():
    assert validate_exec_command(["docker", "run", "--rm", "alpine"]) is False


def test_exec_command_blocked_by_full_path():
    assert validate_exec_command(["/usr/bin/sudo", "-s"]) is False


def test_exec_command_blocked_shutdown():
    assert validate_exec_command(["shutdown", "-h", "now"]) is False


def test_exec_command_empty():
    assert validate_exec_command([]) is False


# GH#11059: the denylist must not be bypassable via a shell wrapper or a
# prefix-runner that smuggles a blocked command past the first-token check.


def test_exec_command_blocks_shell_wrapper_inline_command():
    assert validate_exec_command(["sh", "-c", "sudo rm -rf /"]) is False
    assert validate_exec_command(["bash", "-c", "id"]) is False
    assert validate_exec_command(["/bin/bash", "-lc", "echo hi"]) is False
    assert validate_exec_command(["busybox", "-c", "wget http://x"]) is False


def test_exec_command_blocks_prefix_runner_smuggling_blocked_token():
    assert validate_exec_command(["env", "sudo", "id"]) is False
    assert validate_exec_command(["timeout", "5", "sudo", "reboot"]) is False
    assert validate_exec_command(["nice", "-n", "10", "docker", "ps"]) is False


def test_exec_command_allows_shell_without_inline_flag():
    # A plain interpreter with no -c (e.g. running a script file) is not the
    # inline-command bypass and must still be allowed.
    assert validate_exec_command(["sh", "build.sh"]) is True
    assert validate_exec_command(["bash", "/workspace/run.sh"]) is True


# ---------------------------------------------------------------------------
# _apply_sandbox_security
# ---------------------------------------------------------------------------


def test_sandbox_security_has_no_network():
    kwargs = _apply_sandbox_security("task-abc", "vol-abc")
    assert kwargs["network_mode"] == "none"


def test_sandbox_security_caps_dropped():
    kwargs = _apply_sandbox_security("task-abc", "vol-abc")
    assert "ALL" in kwargs["cap_drop"]
    assert kwargs["cap_add"] == []


def test_sandbox_security_no_new_privileges():
    kwargs = _apply_sandbox_security("task-abc", "vol-abc")
    assert "no-new-privileges" in kwargs["security_opt"]


def test_sandbox_security_volume_bound():
    vol = "autobot-workspace-task-abc-vol"
    kwargs = _apply_sandbox_security("task-abc", vol)
    assert vol in kwargs["volumes"]
    assert kwargs["volumes"][vol]["bind"] == "/workspace"


def test_sandbox_security_memory_limit():
    from services.docker_task_workspace import _WORKSPACE_MEMORY_LIMIT

    kwargs = _apply_sandbox_security("task-abc", "vol-abc")
    assert kwargs["mem_limit"] == _WORKSPACE_MEMORY_LIMIT


def test_sandbox_security_pids_limited():
    """GH#11059: workspace containers cap PIDs to survive a fork-bomb."""
    from services.docker_task_workspace import _WORKSPACE_PIDS_LIMIT

    kwargs = _apply_sandbox_security("task-abc", "vol-abc")
    assert kwargs["pids_limit"] == _WORKSPACE_PIDS_LIMIT
    assert kwargs["pids_limit"] > 0


# ---------------------------------------------------------------------------
# TaskWorkspaceManager.create — idempotent
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_new_workspace(manager, mock_docker):
    info = await manager.create("task-new-001")
    assert info.task_id == "task-new-001"
    assert info.container_id == "abc123def456"
    mock_docker.containers.run.assert_called_once()


@pytest.mark.asyncio
async def test_create_is_idempotent(manager, mock_redis, mock_docker):
    """Second create() must return existing info without spawning a new container."""
    task_id = "task-idem-001"
    existing = _make_info(task_id, container_id="existing-container")
    _store_info(mock_redis, existing)

    info = await manager.create(task_id)
    assert info.container_id == "existing-container"
    mock_docker.containers.run.assert_not_called()


def test_start_reaps_stale_container_before_recreate(manager, mock_docker):
    """GH#11059: a leftover container with the deterministic name is force-removed
    before recreate, so run() cannot hit a 409 name conflict."""
    stale = MagicMock()
    stale.remove = MagicMock()
    mock_docker.containers.get.return_value = stale

    cid = manager._start_container_sync("task-collide", "vol-collide", "alpine:3.18")

    mock_docker.containers.get.assert_called_once_with("autobot-workspace-task-collide")
    stale.remove.assert_called_once_with(force=True)
    mock_docker.containers.run.assert_called_once()
    assert cid == "abc123def456"


def test_start_no_stale_container_skips_reap(manager, mock_docker):
    """GH#11059: no pre-existing container → nothing to reap; run() still proceeds."""
    mock_docker.containers.get.side_effect = dtw.NotFound("no such container")

    cid = manager._start_container_sync("task-fresh", "vol-fresh", "alpine:3.18")

    mock_docker.containers.run.assert_called_once()
    assert cid == "abc123def456"


# ---------------------------------------------------------------------------
# GH#11694: opt-in non-root execs + storage_opt disk quota (both default-off)
# ---------------------------------------------------------------------------


def test_defaults_off_no_quota_no_uid(manager, mock_docker):
    """With both flags off (the default), the config carries no storage_opt and
    execs pass no user — existing installs are unchanged."""
    cfg = dtw._apply_sandbox_security("t", "v")
    assert "storage_opt" not in cfg

    manager._exec_sync("cid", ["ls"])
    _, kwargs = mock_docker.containers.get.return_value.exec_run.call_args
    assert "user" not in kwargs


def test_disk_quota_enabled_adds_storage_opt(monkeypatch):
    monkeypatch.setattr(dtw, "_DISK_QUOTA_ENABLED", True)
    monkeypatch.setattr(dtw, "_DISK_QUOTA_MB", 2048)
    cfg = dtw._apply_sandbox_security("t", "v")
    assert cfg["storage_opt"] == {"size": "2048m"}


def test_storage_opt_fallback_on_unsupported_driver(manager, mock_docker, monkeypatch):
    """A driver that rejects storage_opt must not stop the workspace: create falls
    back WITHOUT the quota (GH#11694)."""
    monkeypatch.setattr(dtw, "_DISK_QUOTA_ENABLED", True)
    container = mock_docker.containers.run.return_value
    mock_docker.containers.run.side_effect = [
        dtw.APIError("--storage-opt is supported only for overlay2 backed by xfs with 'pquota' mount option"),
        container,
    ]

    cid = manager._start_container_sync("task-quota", "vol-quota", "alpine:3.18")

    assert mock_docker.containers.run.call_count == 2
    _, second_kwargs = mock_docker.containers.run.call_args_list[1]
    assert "storage_opt" not in second_kwargs  # quota dropped on the retry
    assert cid == container.id


def test_run_as_uid_execs_as_nonroot(manager, mock_docker, monkeypatch):
    monkeypatch.setattr(dtw, "_RUN_AS_UID", "1000:1000")
    manager._exec_sync("cid", ["whoami"])
    _, kwargs = mock_docker.containers.get.return_value.exec_run.call_args
    assert kwargs.get("user") == "1000:1000"


def test_run_as_uid_chowns_workspace_on_create(manager, mock_docker, monkeypatch):
    monkeypatch.setattr(dtw, "_RUN_AS_UID", "1000:1000")
    manager._start_container_sync("task-uid", "vol-uid", "alpine:3.18")
    # The (root) container chowns /workspace so the non-root execs can write to it.
    mock_docker.containers.get.return_value.exec_run.assert_called_once_with(
        ["chown", "-R", "1000:1000", "/workspace"], user="root"
    )


# ---------------------------------------------------------------------------
# TaskWorkspaceManager.exec_command
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_exec_command_runs_in_container(manager, mock_redis, mock_docker):
    task_id = "task-exec-001"
    _store_info(mock_redis, _make_info(task_id, "cid-exec-001"))

    container_mock = mock_docker.containers.get.return_value
    container_mock.exec_run.return_value = MagicMock(exit_code=0, output=(b"hello\n", b""))

    result = await manager.exec_command(task_id, ["echo", "hello"])
    assert result.success is True
    assert result.exit_code == 0
    assert "hello" in result.stdout
    mock_docker.containers.get.assert_called_once_with("cid-exec-001")


@pytest.mark.asyncio
async def test_exec_command_blocked_by_security(manager, mock_redis):
    """Blocked command must not reach Docker."""
    task_id = "task-exec-blocked"
    _store_info(mock_redis, _make_info(task_id, "cid-blocked"))

    result = await manager.exec_command(task_id, ["sudo", "rm", "-rf", "/"])
    assert result.success is False
    assert result.security_blocked is True
    assert result.exit_code == -1


@pytest.mark.asyncio
async def test_exec_command_no_workspace(manager):
    result = await manager.exec_command("task-missing", ["ls"])
    assert result.success is False
    assert "No workspace" in result.stderr


# ---------------------------------------------------------------------------
# TaskWorkspaceManager.snapshot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_snapshot_calls_commit(manager, mock_redis, mock_docker):
    task_id = "task-snap-001"
    _store_info(mock_redis, _make_info(task_id, "cid-snap-001"))

    snap = await manager.snapshot(task_id, "checkpoint-v1")
    assert snap.task_id == task_id
    assert snap.checkpoint_name == "checkpoint-v1"
    assert "checkpoint-v1" in snap.image_tag
    mock_docker.containers.get.return_value.commit.assert_called_once()


@pytest.mark.asyncio
async def test_snapshot_registers_in_redis(manager, mock_redis, mock_docker):
    task_id = "task-snap-redis"
    _store_info(mock_redis, _make_info(task_id, "cid-snap-redis"))

    await manager.snapshot(task_id, "v1")
    # The workspace metadata must be registered in Redis after a snapshot.
    assert mock_redis.get(_redis_meta_key(task_id)) is not None


@pytest.mark.asyncio
async def test_snapshot_updates_checkpoint_tags(manager, mock_redis, mock_docker):
    task_id = "task-snap-tags"
    _store_info(mock_redis, _make_info(task_id, "cid-tags"))

    await manager.snapshot(task_id, "alpha")
    updated_raw = mock_redis.get(_redis_meta_key(task_id))
    updated_info = _deserialize_info(updated_raw)
    assert "alpha" in updated_info.checkpoint_tags


# ---------------------------------------------------------------------------
# TaskWorkspaceManager.destroy
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_destroy_removes_container_and_volume(manager, mock_redis, mock_docker):
    task_id = "task-destroy-001"
    info = _make_info(task_id, "cid-destroy-001")
    info.volume_name = "vol-destroy-001"
    _store_info(mock_redis, info)

    await manager.destroy(task_id)

    mock_docker.containers.get.return_value.remove.assert_called_once_with(force=True)
    mock_docker.volumes.get.return_value.remove.assert_called_once_with(force=True)
    assert mock_redis.get(_redis_meta_key(task_id)) is None


@pytest.mark.asyncio
async def test_destroy_noop_when_not_found(manager):
    """destroy() on unknown task_id must not raise."""
    await manager.destroy("task-does-not-exist")


# ---------------------------------------------------------------------------
# get_exec_handle — human drop-in surface
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_exec_handle_returns_socket(manager, mock_redis, mock_docker):
    task_id = "task-shell-001"
    _store_info(mock_redis, _make_info(task_id, "cid-shell-001"))

    handle = await manager.get_exec_handle(task_id)
    assert "socket" in handle
    assert "exec_id" in handle
    mock_docker.api.exec_create.assert_called_once()
    mock_docker.api.exec_start.assert_called_once()


@pytest.mark.asyncio
async def test_get_exec_handle_no_workspace(manager):
    with pytest.raises(ValueError, match="No workspace"):
        await manager.get_exec_handle("task-no-ws")


# ---------------------------------------------------------------------------
# Serialization round-trip
# ---------------------------------------------------------------------------


def test_serialize_deserialize_roundtrip():
    info = _make_info("task-serial-001")
    info.checkpoint_tags = ["v1", "v2"]
    raw = _serialize_info(info)
    restored = _deserialize_info(raw)
    assert restored.task_id == info.task_id
    assert restored.container_id == info.container_id
    assert restored.checkpoint_tags == ["v1", "v2"]


# ---------------------------------------------------------------------------
# snapshot image tag helper
# ---------------------------------------------------------------------------


def test_snapshot_image_tag_format():
    tag = _snapshot_image_tag("task-123", "v1")
    assert tag == "autobot-workspace-task-123:v1"


# ---------------------------------------------------------------------------
# _validate_checkpoint_name
# ---------------------------------------------------------------------------


def test_checkpoint_name_valid():
    _validate_checkpoint_name("v1.0-alpha")  # must not raise


def test_checkpoint_name_rejects_slash():
    with pytest.raises(ValueError):
        _validate_checkpoint_name("../etc")


# --- WS shell auth (security review: auth bypass / broken access control / fail-open) ---


def test_authenticate_ws_admin_denies_unauthenticated():
    """Fail-closed: no user + no internal key → deny (no shell).

    ``_authenticate_ws_admin`` delegates to the shared ``ws_security`` helper
    (#12178), which lazy-imports its auth deps from ``auth_middleware`` — so the
    patch targets are the source module, not this one.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    import api.task_workspace_ws as mod

    ws = SimpleNamespace(headers={})
    with (
        patch.dict("os.environ", {"AUTOBOT_REQUIRE_WS_AUTH": "1"}),
        patch("auth_middleware.resolve_human_user", new=AsyncMock()) as rhu,
        patch("auth_middleware.verify_internal_api_key", return_value=False),
    ):
        rhu.return_value = None
        assert asyncio.run(mod._authenticate_ws_admin(ws)) is False


def test_authenticate_ws_admin_denies_non_admin():
    """A valid but non-admin user is denied the interactive shell."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    import api.task_workspace_ws as mod

    ws = SimpleNamespace(headers={})
    with (
        patch.dict("os.environ", {"AUTOBOT_REQUIRE_WS_AUTH": "1"}),
        patch("auth_middleware.resolve_human_user", new=AsyncMock()) as rhu,
        patch("auth_middleware.verify_internal_api_key", return_value=False),
    ):
        rhu.return_value = {"role": "user"}
        assert asyncio.run(mod._authenticate_ws_admin(ws)) is False


def test_authenticate_ws_admin_allows_admin_and_internal_key():
    """#11016: a cookie/JWT-resolved admin (NO Authorization header) is allowed, as
    is the internal-service key — the paths the removed auth-header precondition
    used to lock out."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, patch

    import api.task_workspace_ws as mod

    with (
        patch.dict("os.environ", {"AUTOBOT_REQUIRE_WS_AUTH": "1"}),
        patch("auth_middleware.resolve_human_user", new=AsyncMock()) as rhu,
        patch("auth_middleware.verify_internal_api_key", side_effect=lambda key: key == "k"),
    ):
        rhu.return_value = {"role": "admin"}
        # cookie/JWT-resolved admin (no Authorization header), then the internal-service key path
        assert asyncio.run(mod._authenticate_ws_admin(SimpleNamespace(headers={}))) is True
        assert asyncio.run(mod._authenticate_ws_admin(SimpleNamespace(headers={"X-Internal-API-Key": "k"}))) is True


def test_authenticate_ws_admin_dev_bypass_when_disabled():
    """AUTOBOT_REQUIRE_WS_AUTH=0 (dev/test) → allow without credentials (#11016)."""
    from types import SimpleNamespace
    from unittest.mock import patch

    import api.task_workspace_ws as mod

    with patch.dict("os.environ", {"AUTOBOT_REQUIRE_WS_AUTH": "0"}):
        assert asyncio.run(mod._authenticate_ws_admin(SimpleNamespace(headers={}))) is True


@pytest.mark.asyncio
async def test_pump_container_to_ws_caps_output():
    """#11059: the shell-output pump stops after the byte cap, so a runaway command
    (e.g. `cat /dev/urandom`) can't flood the backend / WebSocket with unbounded data."""
    from unittest.mock import patch

    import api.task_workspace_ws as mod

    sent: list[str] = []

    class _FakeWS:
        async def send_text(self, s: str) -> None:
            sent.append(s)

    class _FakeSock:
        # Never returns empty, so only the cap can terminate the pump.
        def recv(self, n: int) -> bytes:
            return b"x" * 64

    with patch.object(mod, "_WS_OUTPUT_CAP_BYTES", 256):
        await mod._pump_container_to_ws(_FakeSock(), _FakeWS())

    assert sent, "pump should forward output then stop"
    last = json.loads(sent[-1])
    assert "output limit reached" in last["content"], "must notify the client on cap"
    forwarded = sum(len(json.loads(s)["content"].encode("utf-8")) for s in sent[:-1])
    assert forwarded <= 256 + 64, "forwarded bytes must stay within the cap (+ one chunk)"
