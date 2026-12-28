# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The names a package outside this repository may rely on, and the record of their shape (#24017).

:data:`PUBLIC` is the one list; a class of ours that a public field, parameter or return names is public with
it (:data:`PROMISED` narrows one). ``public_surface.json`` records each name's shape for one SDK version
(``BASE_CONTRACT_VERSION``). :func:`check` compares the two: a shape that lost or changed a line needs a new
major version, an added one a new minor, and a removed name must have been listed in :data:`DEPRECATED` when the
record was last written. ``python -m autobot_shared.plugin_sdk.public_surface`` writes the record, and refuses
while the version does not say what changed. The promise is worded in ``docs/developer/PLUGIN_SDK.md``.
"""

from __future__ import annotations

import importlib
import json
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from .base import BASE_CONTRACT_VERSION
from .surface_shapes import Shape

PUBLIC: Mapping[str, tuple[str, ...]] = {
    "autobot_shared.plugin_sdk.base": (
        "BASE_CONTRACT_VERSION",
        "BasePlugin",
        "PackageLevel",
        "PackageOwns",
        "PluginManifest",
        "PluginStatus",
        "ProvidedPoint",
        "RequiredEnvVar",
    ),
    "autobot_shared.plugin_sdk.hooks": ("HOOK_CAPABILITIES", "HOOK_REGISTRY", "Hook", "HookRegistry"),
    "autobot_shared.plugin_sdk.capabilities": ("CapabilityError", "PluginCapability"),
    "autobot_shared.plugin_sdk.credential_binding": ("CredentialSlot", "CredentialUnavailableError"),
    "autobot_shared.plugin_sdk.lifecycle": ("report_cleanup_failure",),
    "autobot_shared.plugin_sdk.point_catalog": ("CONTRACTS",),
    "autobot_shared.plugin_sdk.package_check": ("check_package", "enabled_package"),
    "autobot_shared.plugin_sdk.route_contract": ("PackageRequest", "PackageRoute"),
    "autobot_shared.plugin_sdk.route_registry": ("RouteRegistry",),
    "autobot_shared.file_types_contract": ("FileType",),
    "autobot_shared.tool_sdk.base": ("BaseTool", "ToolMetadata", "ToolPermission", "ToolResult"),
    "autobot_shared.tool_sdk.registry": ("ToolSDKRegistry", "get_tool_registry"),
    "autobot_shared.logging_manager": ("get_logger",),
    "autobot_shared.http_client": ("get_http_client",),
}
#: ``{"module:name": what to use instead}`` for names that go away in the next major version.
DEPRECATED: Mapping[str, str] = {}
#: A class a public one hands out, of which only these methods are promised.
PROMISED: Mapping[str, tuple[str, ...]] = {
    "autobot_shared.plugin_sdk.route_registry:RouteRegistry": ("register",),
    "autobot_shared.http_client_manager:HTTPClientManager": ("tracked_request",),
}

RECORD = Path(__file__).with_name("public_surface.json")
#: Ends a line that a package must act on: adding one breaks existing packages.
_MUST = (" (required)", " (abstract)")

Shapes = dict[str, list[str]]


def public_names() -> Iterator[tuple[str, Any]]:
    """``("module:name", object)`` for every public name; a name that is gone is left out."""
    for module_name, names in PUBLIC.items():
        module = importlib.import_module(module_name)
        for name in names:
            if hasattr(module, name):
                yield f"{module_name}:{name}", getattr(module, name)


def current_shapes() -> Shapes:
    """Every public name's lines, and those of each class of ours that a line names."""
    public = dict(public_names())
    listed = {id(value) for value in public.values()}
    shapes: Shapes = {}
    queue: list[type] = []
    for name, value in public.items():
        shape = Shape()
        shapes[name] = sorted(_shape(shape, name, value))
        queue += shape.named
    while queue:
        cls = queue.pop()
        name = f"{cls.__module__}:{cls.__qualname__}"
        if id(cls) in listed or name in shapes:
            continue
        shape = Shape()
        shapes[name] = sorted(_followed(shape, name, cls))
        queue += shape.named
    return shapes


def _followed(shape: Shape, name: str, cls: type) -> list[str]:
    """A class reached through a public one: all of it, or only the methods :data:`PROMISED` lists."""
    if name not in PROMISED:
        return shape.of_class(cls)
    members = [shape.member(method, vars(cls)[method]) for method in PROMISED[name] if method in vars(cls)]
    return [f"class({', '.join(base.__name__ for base in cls.__bases__)})", *members]


def _shape(shape: Shape, name: str, value: Any) -> list[str]:
    """What a package can depend on in *value*, one fact per line."""
    if name.endswith(":CONTRACTS"):
        return [f"point {c.point} {c.version} {c.unfilled.value} many={c.many}" for c in value.values()]
    if name.endswith(":HOOK_REGISTRY"):
        return [f"hook {hook}({sorted(found.params.items())})" for hook, found in value.items()]
    if name.endswith(":HOOK_CAPABILITIES"):
        return [f"hook {hook} needs {needed and needed.value}" for hook, needed in value.items()]
    if isinstance(value, type):
        return _followed(shape, name, value)
    if callable(value):
        return [f"def {shape.signature(value)}"]
    return [f"value of type {type(value).__name__}"]


def changes(old: Shapes, new: Shapes) -> tuple[list[str], list[str]]:
    """``(breaking, additions)`` from *old* to *new*."""
    broken = [f"{name} was removed" for name in old if name not in new]
    added = [f"{name} is new" for name in new if name not in old]
    for name in sorted(set(old) & set(new)):
        broken += [f"{name}: '{line}' was removed or changed" for line in sorted(set(old[name]) - set(new[name]))]
        for line in sorted(set(new[name]) - set(old[name])):
            (broken if line.endswith(_MUST) else added).append(f"{name}: '{line}' was added")
    return broken, added


def _numbers(version: str) -> tuple[int, int]:
    major, minor = version.split(".")
    return int(major), int(minor)


def version_problems(shapes: Shapes, version: str, record: Mapping[str, Any]) -> list[str]:
    """What changed since *record* that *version* does not say; empty when the version allows it."""
    broken, added = changes(record["names"], shapes)
    (major, minor), (old_major, old_minor) = _numbers(version), _numbers(record["version"])
    problems = []
    if major <= old_major:
        problems += [f"{what}: needs a new major SDK version" for what in broken]
    if (major, minor) <= (old_major, old_minor):
        problems += [f"{what}: needs a new minor SDK version" for what in added]
    gone = [name for name in record["names"] if name not in shapes and name not in record["deprecated"]]
    return problems + [f"{name} was removed without having been deprecated" for name in gone]


def read_surface_record() -> dict[str, Any]:
    return dict(json.loads(RECORD.read_text(encoding="utf-8")))


def check(shapes: Shapes | None = None, version: str = BASE_CONTRACT_VERSION) -> list[str]:
    """Why the public surface and its record do not agree; empty when they do."""
    shapes = current_shapes() if shapes is None else shapes
    record = read_surface_record()
    problems = version_problems(shapes, version, record)
    written = (record["version"], record["names"], record["deprecated"])
    if not problems and written != (version, shapes, dict(DEPRECATED)):
        problems = ["the record is out of date: run python -m autobot_shared.plugin_sdk.public_surface"]
    return problems


def main() -> int:
    shapes = current_shapes()
    if RECORD.exists() and (problems := version_problems(shapes, BASE_CONTRACT_VERSION, read_surface_record())):
        sys.stderr.write("\n".join(problems) + "\n")
        return 1
    record = {"version": BASE_CONTRACT_VERSION, "deprecated": dict(DEPRECATED), "names": shapes}
    RECORD.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sys.stdout.write(f"recorded {len(shapes)} names for SDK {BASE_CONTRACT_VERSION}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
