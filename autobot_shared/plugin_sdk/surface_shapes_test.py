# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A harmless rewrite of a type reads the same; a changed default, value or followed type does not (#24017)."""

import ast
import inspect
import textwrap
import typing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import pytest

from autobot_shared.plugin_sdk import public_surface
from autobot_shared.plugin_sdk.surface_shapes import Shape, type_text

_SDK = "autobot_shared.plugin_sdk"


@pytest.mark.parametrize(
    ("one", "other"),
    [
        (Optional[int], int | None),
        (Union[str, int], int | str),
        (List[str], list[str]),
        (Dict[str, Any], dict[str, Any]),
        (typing.Callable[[str], str], __import__("collections.abc").abc.Callable[[str], str]),
    ],
)
def test_two_spellings_of_one_type_read_the_same(one, other) -> None:
    assert type_text(one) == type_text(other)


def test_a_string_annotation_reads_as_the_type_it_names() -> None:
    def written_as_text(path: "Optional[Path]", names: "List[str]") -> "None":
        pass

    def written_as_types(path: Path | None, names: list[str]) -> None:
        pass

    assert Shape().signature(written_as_text) == Shape().signature(written_as_types)
    assert Shape().signature(written_as_types) == "(path: None | Path, names: list[str]) -> None"


def test_a_field_default_and_a_class_value_are_part_of_the_line() -> None:
    @dataclass
    class Example:
        extends: str = "base"
        tags: list = field(default_factory=list)

        limit = 3

    lines = Shape().of_class(Example)

    assert "field extends: str = 'base'" in lines
    assert "field tags: list = factory list" in lines
    assert "attribute limit = 3" in lines


@pytest.mark.parametrize(
    ("name", "line"),
    [
        (f"{_SDK}.base:PluginManifest", "field extends: str = 'base'"),
        (f"{_SDK}.base:PluginManifest", "field trust_tier: TrustTier = TrustTier.COMMUNITY"),
        (
            "autobot_shared.tool_sdk.base:ToolMetadata",
            "field permission: ToolPermission = ToolPermission.AUTHENTICATED",
        ),
        ("autobot_shared.file_types_contract:FileType", "field upload_extensions: tuple[str, ...] = []"),
        (f"{_SDK}.base:BasePlugin", "attribute manifest: PluginManifest"),
        (f"{_SDK}.base:BasePlugin", "attribute config: dict"),
        (f"{_SDK}.base:BasePlugin", "attribute status: PluginStatus"),
        (f"{_SDK}.base:BasePlugin", "attribute credential_resolver: Callable[[str], str] | None"),
        ("autobot_shared.tool_sdk.base:BaseTool", "attribute metadata: ToolMetadata"),
        ("autobot_shared.tool_sdk.base:BaseTool", "attribute input_schema: dict[str, Any]"),
        (f"{_SDK}.capabilities:PluginCapability", "member LLM_CALL = 'llm:call'"),
        (f"{_SDK}.capabilities:TrustTier", "member COMMUNITY = 'community'"),
        ("autobot_shared.tool_sdk.base:ToolPermission", "member ADMIN = 'admin'"),
        ("autobot_shared.tool_sdk.base:ToolPermission", "method allows(self, required: ToolPermission) -> bool"),
    ],
)
def test_the_record_holds_the_line_and_losing_it_is_a_breaking_change(name, line) -> None:
    shapes = public_surface.current_shapes()
    assert line in shapes[name]
    shapes[name] = [found for found in shapes[name] if found != line]

    assert any("major" in problem and line in problem for problem in public_surface.check(shapes))


def test_only_the_promised_method_of_the_http_client_is_public() -> None:
    lines = public_surface.current_shapes()["autobot_shared.http_client_manager:HTTPClientManager"]

    assert [line.split("(")[0] for line in lines] == ["class", "method tracked_request"]


def _assigned_in_init(cls: type) -> set[str]:
    init = vars(cls).get("__init__")
    if init is None:
        return set()
    tree = ast.parse(textwrap.dedent(inspect.getsource(init)))
    return {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and not node.attr.startswith("_")
    }


def test_every_public_attribute_set_in_init_is_declared_on_its_class() -> None:
    for name, cls in public_surface.public_names():
        if isinstance(cls, type) and not hasattr(cls, "__dataclass_fields__"):
            assert _assigned_in_init(cls) <= set(inspect.get_annotations(cls)), name
