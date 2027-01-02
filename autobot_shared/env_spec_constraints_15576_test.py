# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the environment registry declares as a constraint is one (#15576)."""

from __future__ import annotations

import dataclasses
import shutil
import subprocess  # nosec B404  # fixed argv, no shell string from input

import pytest

from autobot_shared.env_registry import REGISTRY, EnvVarSpec, env
from autobot_shared.paths import project_root
from autobot_shared.ssot_checked_values import PORT_RANGE
from autobot_shared.ssot_config import PortConfig
from autobot_shared.ssot_tls import TLSConfig

_NAME = "AUTOBOT_TEST_CONSTRAINT_15576"
#: A spec field is enforced, with a test here or in ``env_range_enforcement_20722_test.py``, or it only describes.
_ENFORCED = {"type", "range", "choices"}
_DESCRIBES = {"name", "default", "description", "component", "deprecated_since", "replaces"}


def test_a_new_spec_field_has_to_say_whether_it_is_enforced() -> None:
    assert {field.name for field in dataclasses.fields(EnvVarSpec)} == _ENFORCED | _DESCRIBES


def test_a_range_is_declared_only_where_it_is_checked() -> None:
    """The check compares numbers, so a range on a text entry would be decoration."""
    unchecked = sorted(name for name, spec in REGISTRY.items() if spec.range and spec.type not in (int, float))
    assert REGISTRY and unchecked == []


def test_a_value_outside_the_choices_is_refused(monkeypatch, caplog) -> None:
    monkeypatch.setitem(REGISTRY, _NAME, EnvVarSpec(_NAME, str, "a", "probe", "testing", choices=("a", "b")))
    monkeypatch.setenv(_NAME, "b")
    assert env(_NAME) == "b"
    monkeypatch.setenv(_NAME, "zzz")
    assert env(_NAME) == "a"
    assert _NAME in caplog.text and "zzz" not in caplog.text


def _registered_ports() -> dict[str, EnvVarSpec]:
    return {name: spec for name, spec in REGISTRY.items() if name.startswith("AUTOBOT_") and name.endswith("_PORT")}


def test_every_port_is_an_integer_with_the_range_of_a_port() -> None:
    ports = _registered_ports()
    assert {"AUTOBOT_BACKEND_PORT", "AUTOBOT_REDIS_PORT"} <= ports.keys()
    # 0 is the browser guard's "no external proxy"; nothing else has a port that can be none.
    wrong = {name for name, spec in ports.items() if spec.type is not int or spec.range not in (PORT_RANGE, (0, 65535))}
    assert wrong == set()
    assert {name for name, spec in ports.items() if spec.range[0] == 0} == {
        "AUTOBOT_BROWSER_GUARD_PUBLIC_PORT",
        "AUTOBOT_BROWSER_GUARD_INTERNAL_PORT",
    }


_PORT_FIELDS = [(PortConfig, name) for name, info in PortConfig.model_fields.items() if info.annotation is int]
_PORT_FIELDS += [(TLSConfig, name) for name in TLSConfig.model_fields if name.endswith("_port")]


def test_the_ports_of_the_tls_settings_are_among_them() -> None:
    assert {"backend_tls_port", "ssh_port"} <= {name for _model, name in _PORT_FIELDS}


@pytest.mark.parametrize(("model", "field"), _PORT_FIELDS)
def test_the_settings_refuse_what_no_port_can_be(monkeypatch, model, field) -> None:
    info = model.model_fields[field]
    for raw in ("70000", "0", "-1", "1.9", "abc"):
        monkeypatch.setenv(info.alias, raw)
        assert getattr(model(_env_file=None), field) == info.default, raw
    monkeypatch.setenv(info.alias, "4242")
    assert getattr(model(_env_file=None), field) == 4242


@pytest.mark.parametrize(("raw", "expected"), [("70000", "8001"), ("abc", "8001"), ("4242", "4242")])
def test_the_shell_refuses_them_too(raw, expected) -> None:
    root = project_root()
    lib = root / "autobot-infrastructure/shared/scripts/lib/ssot-config.sh"
    argv = [shutil.which("bash") or "bash", "-c", 'source "$1"; echo "$AUTOBOT_BACKEND_PORT"', "bash", str(lib)]
    env = {"PATH": "/usr/bin:/bin", "PROJECT_ROOT": str(root), "AUTOBOT_BACKEND_PORT": raw}
    done = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)  # nosec B603  # fixed argv
    assert done.stdout.strip() == expected
    assert ("AUTOBOT_BACKEND_PORT is not a port" in done.stderr) == (raw != expected)


@pytest.mark.parametrize("name", ["AUTOBOT_BROWSER_GUARD_PUBLIC_PORT", "AUTOBOT_BROWSER_GUARD_INTERNAL_PORT"])
@pytest.mark.parametrize(("raw", "expected"), [("0", "0"), ("65535", "65535"), ("65536", ""), ("-1", ""), ("abc", "")])
def test_the_shell_checks_the_browser_guard_ports_from_zero(name, raw, expected) -> None:
    root = project_root()
    lib = root / "autobot-infrastructure/shared/scripts/lib/ssot-config.sh"
    argv = [shutil.which("bash") or "bash", "-c", 'source "$1"; echo "${!2}"', "bash", str(lib), name]
    env = {"PATH": "/usr/bin:/bin", "PROJECT_ROOT": str(root), name: raw}
    done = subprocess.run(argv, env=env, capture_output=True, text=True, check=True)  # nosec B603  # fixed argv
    assert done.stdout.strip() == expected
    assert (f"{name} is not a port (0-65535)" in done.stderr) == (raw != expected)
