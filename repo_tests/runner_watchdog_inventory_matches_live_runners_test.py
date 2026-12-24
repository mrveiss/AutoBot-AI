# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""`scripts/runner-watchdog.sh` reports divergence from the live runner list (#23075).

The inventory listed two retired runners while ten were live, and nothing compared the two.
The script already fetches the live list, so the comparison lives there. `curl` is stubbed with
a fixed API response; the real inventory file is the one compared.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import yaml
from repo_tests._paths import repo_root

_SCRIPT = repo_root() / "scripts" / "runner-watchdog.sh"
_INVENTORY = repo_root() / "scripts" / "runner-watchdog-inventory.yaml"


def _inventory_names() -> list[str]:
    return [r["name"] for r in yaml.safe_load(_INVENTORY.read_text(encoding="utf-8"))["runners"]]


_PAGE = 100  # the script's per_page; a stubbed API serves the runner list in pages of this size


def _run(tmp_path: Path, live: list[str], inventory: Path = _INVENTORY) -> subprocess.CompletedProcess[str]:
    rows = [{"name": n, "status": "online", "busy": False} for n in live]
    for number, start in enumerate(range(0, max(len(rows), 1), _PAGE), start=1):
        (tmp_path / f"api{number}.json").write_text(json.dumps({"runners": rows[start : start + _PAGE]}), "utf-8")
    if len(rows) % _PAGE == 0:  # a full last page is followed by an empty one
        (tmp_path / f"api{len(rows) // _PAGE + 1}.json").write_text('{"runners": []}', encoding="utf-8")
    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    curl = stubs / "curl"
    curl.write_text(
        f'#!/usr/bin/env bash\nurl="${{@: -1}}"\ncat "{tmp_path}/api${{url##*page=}}.json"\n', encoding="utf-8"
    )
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    env = {
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "RUNNER_NAME": live[0],
        "SERVICE_NAME": "unit.service",
        "GH_TOKEN": "x",  # noqa: S105 - placeholder for the stubbed curl
        "RUNNER_INVENTORY": str(inventory),
    }
    return subprocess.run(  # noqa: S603 - fixed script path, stubbed environment
        ["bash", str(_SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False
    )


def test_the_inventory_lists_runner_names_only() -> None:
    text = _INVENTORY.read_text(encoding="utf-8")
    assert "Little-Slave" not in text, "the retired runners are still listed (#23075)"
    assert len(_inventory_names()) >= 10


def test_a_matching_live_list_is_clean(tmp_path: Path) -> None:
    result = _run(tmp_path, _inventory_names())
    assert result.returncode == 0, result.stderr
    assert "DIVERGENCE" not in result.stderr


def test_a_live_runner_missing_from_the_inventory_is_reported(tmp_path: Path) -> None:
    result = _run(tmp_path, [*_inventory_names(), "brand-new-runner"])
    assert result.returncode != 0
    assert "missing from the inventory: brand-new-runner" in result.stderr


def test_an_inventory_runner_that_is_not_live_is_reported(tmp_path: Path) -> None:
    names = _inventory_names()
    result = _run(tmp_path, names[:-1])
    assert result.returncode != 0
    assert f"not registered: {names[-1]}" in result.stderr


def test_a_quoted_name_and_a_name_after_another_key_read_the_same_as_plain_yaml(tmp_path: Path) -> None:
    """The same value written three ways is one runner: quoted, after `service`, and with a trailing comment."""
    mixed = tmp_path / "mixed.yaml"
    mixed.write_text(
        'runners:\n  - name: "pool-1"\n    service: a.service\n  - service: b.service\n    name: pool-2\n'
        "  - name: 'pool-3'  # a comment\n",
        encoding="utf-8",
    )
    live = ["pool-1", "pool-2", "pool-3"]
    assert _run(tmp_path, live, inventory=mixed).returncode == 0
    contrast = _run(tmp_path, [*live, "pool-4"], inventory=mixed)
    assert contrast.returncode != 0 and "missing from the inventory: pool-4" in contrast.stderr


def test_an_unreadable_inventory_fails_rather_than_passing(tmp_path: Path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("runners: []\n", encoding="utf-8")
    result = _run(tmp_path, _inventory_names(), inventory=empty)
    assert result.returncode != 0
    assert "no runner names read" in result.stderr


def test_a_runner_on_a_later_page_is_not_reported_as_unregistered(tmp_path: Path) -> None:
    """CodeRabbit on #23538: more runners than one page holds must all be compared."""
    names = [f"runner-{i:03d}" for i in range(_PAGE + 1)]
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text("runners:\n" + "".join(f"  - name: {n}\n" for n in names), encoding="utf-8")
    result = _run(tmp_path, names, inventory)
    assert result.returncode == 0, result.stderr
    assert "DIVERGENCE" not in result.stderr
    absent = _run(tmp_path, names[:-1], inventory)  # contrast: a runner truly missing is still reported
    assert "not registered: runner-100" in absent.stderr
