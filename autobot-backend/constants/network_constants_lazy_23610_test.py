# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Importing the backend network constants costs no config lookup and no Redis request (#23610).

#12773 made ``autobot_shared/network_constants`` lazy; the backend shim copied its values back at
module level. Each case runs in a fresh interpreter, because a module imported earlier would hide
what the import does. ``autobot_shared.redis_client`` is replaced by a counting stand-in that never
connects.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from repo_tests._paths import repo_root

_ROOT = repo_root()

_PROBE = """
import json, sys, types
sys.path[:0] = [{root!r} + "/autobot-backend", {root!r}]
lookups, clients = [], []
redis_client = types.ModuleType("autobot_shared.redis_client")
redis_client.get_redis_client = lambda *a, **k: clients.append("sync")
redis_client.get_async_redis_client = lambda *a, **k: clients.append("async")
sys.modules["autobot_shared.redis_client"] = redis_client
from config.registry import ConfigRegistry
real_get = ConfigRegistry.get
def counting_get(key, *args, **kwargs):
    lookups.append(key)
    return real_get(key, *args, **kwargs)
ConfigRegistry.get = counting_get
assert {target!r} not in sys.modules, "the probe itself imported the module under test"
import {target}
{body}
print("PROBE", json.dumps({{"lookups": lookups, "clients": clients}}))
"""


def _probe(target: str, body: str = "") -> dict:
    source = _PROBE.format(root=str(_ROOT), target=target, body=body)
    done = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True, timeout=180, cwd=_ROOT)
    assert done.returncode == 0, done.stderr[-1500:]
    line = next(line for line in done.stdout.splitlines() if line.startswith("PROBE "))
    return json.loads(line.removeprefix("PROBE "))


@pytest.mark.parametrize("target", ["constants.network_constants", "constants", "config.manager"])
def test_import_looks_up_nothing_and_requests_no_redis_client(target: str) -> None:
    assert _probe(target) == {"lookups": [], "clients": []}


@pytest.mark.parametrize("target", ["constants.network_constants", "constants"])
def test_contrast_the_probe_sees_a_value_being_read(target: str) -> None:
    seen = _probe(target, f"{target}.REDIS_HOST")
    assert seen["lookups"] == ["vm.redis"]
    assert seen["clients"], seen


_SAME_OBJECTS = """
import constants.network_constants as shim
shared = sys.modules["autobot_shared.network_constants"]
for name in shim.__all__ + ["_emit_deprecation_warning", "_get_config_value"]:
    assert getattr(shim, name) == getattr(shared, name), name
    assert name in dir(shim), name
assert shim.NetworkConstants is shared.NetworkConstants
assert shim.get_network_config is shared.get_network_config
assert "BACKEND_URL" not in vars(shim), "a forwarded value was copied into the shim"
for name in constants.__all__:
    getattr(constants, name)
    assert name in dir(constants), name
for name in set(shim.__all__) & set(constants.__all__):
    assert getattr(constants, name) == getattr(shared, name), name
starred = {}
exec("from constants.network_constants import *", starred)
assert set(shim.__all__) <= set(starred)
exec("from constants import *", starred)
assert set(constants.__all__) <= set(starred)
"""


def test_every_exported_name_resolves_to_the_shared_modules_object() -> None:
    _probe("constants", _SAME_OBJECTS)


_SERVICE_FALLBACKS = """
from config.service_config import _fallback_host, _fallback_port
from constants.network_constants import NetworkConstants
from config.service_config import _HOST_SERVICE_ATTRS, _PORT_SERVICE_ATTRS
assert len(_HOST_SERVICE_ATTRS) == 8 and len(_PORT_SERVICE_ATTRS) == 9
for service, attr in _HOST_SERVICE_ATTRS.items():
    assert _fallback_host(service) == getattr(NetworkConstants, attr), service
for service, attr in _PORT_SERVICE_ATTRS.items():
    assert _fallback_port(service) == getattr(NetworkConstants, attr), service
assert (_fallback_host("openai"), _fallback_port("openai")) == ("api.openai.com", 443)
assert (_fallback_host("unknown"), _fallback_port("unknown")) == ("localhost", 8000)
"""


def test_the_service_fallback_maps_still_answer() -> None:
    _probe("config.manager", _SERVICE_FALLBACKS)


# The real redis_client: its import makes the first logger, which asks for ``config_manager``.
_FIRST_BUILD = """
import sys, threading
sys.path[:0] = [{root!r} + "/autobot-backend", {root!r}]
import config
from config.manager import ConfigManager, get_config_manager
assert "autobot_shared.redis_client" not in sys.modules, "loaded too early to show the re-entry"
{during}
manager = get_config_manager()
assert isinstance(manager, ConfigManager) and manager is config.config_manager
assert "autobot_shared.redis_client" in sys.modules, "the build no longer loads the client, so nothing re-entered"
print("BUILT")
"""

_ANOTHER_THREAD = """
real_init, got = ConfigManager.__init__, []
def ask():
    from autobot_shared.logging_manager import get_logger
    got.append(get_logger("another.thread"))
    got.append(config.get_config_manager is get_config_manager and config.ConfigManager is ConfigManager)
def init(self, *args, **kwargs):
    thread = threading.Thread(target=ask, daemon=True)
    thread.start()
    thread.join(60)
    assert not thread.is_alive(), "it waits for the build while it holds the logging lock the build needs"
    assert got[1:] == [True], got
    real_init(self, *args, **kwargs)
ConfigManager.__init__ = init
"""


@pytest.mark.parametrize("during", ["", _ANOTHER_THREAD], ids=["alone", "another-thread-makes-a-logger"])
def test_the_first_direct_build_does_not_hang(during: str) -> None:
    source = _FIRST_BUILD.format(root=str(_ROOT), during=during)
    done = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True, timeout=180, cwd=_ROOT)
    assert done.returncode == 0, done.stderr[-1500:]
    assert "BUILT" in done.stdout
