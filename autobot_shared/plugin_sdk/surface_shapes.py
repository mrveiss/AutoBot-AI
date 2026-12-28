# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What a package can depend on in one public name, one fact per line (#24017).

Types are written from the evaluated annotation, never from its source text, so ``Optional[X]`` and
``X | None``, a string annotation and the type itself, or a Python version that moved a class all read the
same. Defaults and simple class attribute values are part of a line: changing one changes the line.
The classes of ours that a line names are yielded too, and :mod:`public_surface` records them as well.
"""

from __future__ import annotations

import dataclasses
import inspect
import sys
import types
import typing
from collections.abc import Callable, Iterator, Mapping
from enum import Enum
from typing import Any

from pydantic import BaseModel

_OURS = "autobot_shared"
_SIMPLE = (str, int, float, bool, bytes, type(None), tuple, list, dict, set, frozenset, Enum)


def evaluated(annotation: Any, namespace: Mapping[str, Any]) -> Any:
    """*annotation* as the type it names; a string that cannot be resolved stays a string."""

    def holder() -> None:
        pass

    holder.__annotations__ = {"it": annotation}
    try:
        return typing.get_type_hints(holder, globalns=dict(namespace))["it"]
    except Exception:  # noqa: BLE001 -- a name only the type checker has; its text is what there is
        return annotation


def type_text(annotation: Any) -> str:
    if annotation is None or annotation is type(None):
        return "None"
    if annotation is Ellipsis:
        return "..."
    if isinstance(annotation, str):
        return annotation
    if isinstance(annotation, typing.ForwardRef):
        return annotation.__forward_arg__
    if isinstance(annotation, list):  # the parameters of a Callable
        return f"[{', '.join(type_text(item) for item in annotation)}]"
    origin, args = typing.get_origin(annotation), typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        return " | ".join(sorted({type_text(item) for item in args}))
    if origin is typing.Literal:
        return f"Literal[{', '.join(sorted(map(default_text, args)))}]"
    if origin is typing.Annotated:
        return type_text(args[0])
    if origin is not None:
        name = getattr(origin, "__qualname__", None) or str(origin)
        return f"{name}[{', '.join(type_text(item) for item in args)}]" if args else name
    return getattr(annotation, "__qualname__", None) or getattr(annotation, "__name__", None) or repr(annotation)


def default_text(value: Any) -> str:
    """A default or attribute value without addresses or set order."""
    if isinstance(value, Enum):
        return f"{type(value).__qualname__}.{value.name}"
    if isinstance(value, (set, frozenset)):
        return "{" + ", ".join(sorted(map(default_text, value))) + "}"
    if isinstance(value, (tuple, list)):
        return "[" + ", ".join(map(default_text, value)) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(sorted(f"{default_text(k)}: {default_text(v)}" for k, v in value.items())) + "}"
    if isinstance(value, _SIMPLE):
        return repr(value)
    return getattr(value, "__qualname__", None) or f"<{type(value).__qualname__}>"


def ours_in(annotation: Any) -> Iterator[type]:
    """The classes of this package that *annotation* names."""
    if isinstance(annotation, type) and annotation.__module__.startswith(_OURS):
        yield annotation
    nested = annotation if isinstance(annotation, list) else typing.get_args(annotation)
    for item in nested:
        yield from ours_in(item)


class _Text(str):
    """A string ``inspect.Signature`` writes as it is."""

    def __repr__(self) -> str:
        return str(self)


class Shape:
    """The lines of one name, and the classes of ours those lines name."""

    def __init__(self) -> None:
        self.named: list[type] = []

    def typed(self, annotation: Any, namespace: Mapping[str, Any]) -> str:
        resolved = evaluated(annotation, namespace)
        self.named.extend(ours_in(resolved))
        return type_text(resolved)

    def signature(self, function: Callable[..., Any]) -> str:
        namespace = getattr(inspect.unwrap(function), "__globals__", {})
        found = inspect.signature(function)
        empty = inspect.Parameter.empty

        def rewritten(part: inspect.Parameter) -> inspect.Parameter:
            kind = empty if part.annotation is empty else _Text(self.typed(part.annotation, namespace))
            default = empty if part.default is empty else _Text(default_text(part.default))
            return part.replace(annotation=kind, default=default)

        answer = found.return_annotation
        if answer is not inspect.Signature.empty:
            answer = _Text(self.typed(answer, namespace))
        written = found.replace(parameters=[rewritten(p) for p in found.parameters.values()], return_annotation=answer)
        return str(written) + (" async" if inspect.iscoroutinefunction(function) else "")

    def of_class(self, cls: type) -> list[str]:
        lines = [f"class({', '.join(base.__name__ for base in cls.__bases__)})"]
        if issubclass(cls, Enum):
            members = [f"member {member.name} = {member.value!r}" for member in cls]
            return lines + members + list(self._members(cls, set(cls.__members__)))
        fields = dict(self._fields(cls))
        annotated = dict(self._annotated(cls, set(fields)))
        lines += [*fields.values(), *annotated.values()]
        return lines + list(self._members(cls, set(fields) | set(annotated)))

    def _fields(self, cls: type) -> Iterator[tuple[str, str]]:
        """``(name, line)`` of a pydantic model's or dataclass's fields."""
        if issubclass(cls, BaseModel):
            for name, field in cls.model_fields.items():
                default = None if field.is_required() else _default(field.default, field.default_factory)
                yield name, _field_line(name, self.typed(field.annotation, {}), default)
        elif dataclasses.is_dataclass(cls):
            for f in dataclasses.fields(cls):
                missing = f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
                default = None if missing else _default(f.default, f.default_factory)
                yield f.name, _field_line(f.name, self.typed(f.type, _namespace_of(cls, f.name)), default)

    def _annotated(self, cls: type, fields: set[str]) -> Iterator[tuple[str, str]]:
        """``(name, line)`` of the public attributes a class declares by annotation."""
        found: dict[str, str] = {}
        for klass in reversed(_our_mro(cls)):
            for name, annotation in inspect.get_annotations(klass).items():
                if name.startswith("_") or name in fields or name == "model_config":
                    continue
                line = f"attribute {name}: {self.typed(annotation, vars(sys.modules[klass.__module__]))}"
                value = vars(klass).get(name)
                found[name] = f"{line} = {default_text(value)}" if name in vars(klass) else line
        yield from found.items()

    def _members(self, cls: type, described: set[str]) -> Iterator[str]:
        """The methods and attributes *cls* and its bases in this package offer; validators are not offered."""
        skipped = set(described)
        if issubclass(cls, BaseModel):
            decorators = cls.__pydantic_decorators__
            skipped |= {*decorators.field_validators, *decorators.model_validators, "model_config"}
        if dataclasses.is_dataclass(cls):
            skipped.add("__init__")
        members = {name: raw for klass in reversed(_our_mro(cls)) for name, raw in vars(klass).items()}
        for name, raw in members.items():
            if name not in skipped and (name == "__init__" or not name.startswith("_")):
                yield self.member(name, raw)

    def member(self, name: str, raw: Any) -> str:
        if isinstance(raw, property):
            answer = getattr(raw.fget, "__annotations__", {}).get("return")
            namespace = getattr(raw.fget, "__globals__", {})
            return f"property {name}" + ("" if answer is None else f" -> {self.typed(answer, namespace)}")
        function = raw.__func__ if isinstance(raw, (classmethod, staticmethod)) else raw
        if not inspect.isfunction(function):
            value = default_text(raw) if isinstance(raw, _SIMPLE) else type(raw).__name__
            return f"attribute {name} = {value}"
        kind = "method" if function is raw else type(raw).__name__
        abstract = " (abstract)" if getattr(function, "__isabstractmethod__", False) else ""
        return f"{kind} {name}{self.signature(function)}{abstract}"


def _our_mro(cls: type) -> list[type]:
    return [klass for klass in cls.__mro__ if klass.__module__.startswith(_OURS)]


def _namespace_of(cls: type, name: str) -> Mapping[str, Any]:
    """The module globals of the class in *cls*'s bases that annotates *name*."""
    owner = next((k for k in cls.__mro__ if name in inspect.get_annotations(k)), cls)
    return vars(sys.modules[owner.__module__])


def _default(value: Any, factory: Any) -> str:
    return f"factory {default_text(factory)}" if callable(factory) else default_text(value)


def _field_line(name: str, kind: str, default: str | None) -> str:
    return f"field {name}: {kind} (required)" if default is None else f"field {name}: {kind} = {default}"
