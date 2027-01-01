# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""A sandbox run without its own timeout takes AUTOBOT_SANDBOX_TIMEOUT (#19342)."""

import pytest

import secure_sandbox_executor as sandbox
from api.sandbox import _asked_timeout
from api.schemas_workflows import SandboxExecuteRequest
from autobot_shared.ssot_config import TimeoutConfig


class _Container:
    """Records the limit the executor waits with."""

    waited_with: float | None = None

    def start(self) -> None:
        pass

    def wait(self, timeout):
        self.waited_with = timeout
        return {"StatusCode": 0}

    def logs(self, stdout, stderr, stream):
        return b""

    def stats(self, stream):
        return {}


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("AUTOBOT_SANDBOX_TIMEOUT", "42")
    monkeypatch.setattr(sandbox._ssot_config, "timeout", TimeoutConfig())


def test_the_executor_waits_the_configured_time(configured):
    executor = object.__new__(sandbox.SecureSandboxExecutor)
    executor.logger = sandbox.get_logger(__name__)
    container = _Container()

    executor._execute_container_with_timeout(container, sandbox.SandboxConfig())

    assert container.waited_with == 42


def test_a_request_without_a_timeout_takes_the_setting(configured):
    request = SandboxExecuteRequest(command="true")

    assert sandbox.SandboxConfig(**_asked_timeout(request)).timeout == 42


def test_a_request_with_a_timeout_keeps_it(configured):
    request = SandboxExecuteRequest(command="true", timeout=7)

    assert sandbox.SandboxConfig(**_asked_timeout(request)).timeout == 7
