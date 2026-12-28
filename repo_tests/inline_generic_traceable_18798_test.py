# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""`api.get<T>` counts only when `T` is not traceable to the generated contract (#18798).

Both directions are pinned: typing a call from the contract lowers the count, and an inline or
locally declared shape is still counted, so the detector cannot degrade into "count nothing".
"""

from __future__ import annotations

import pytest
from repo_tests._inline_generic_detect import INLINE_GENERIC_RE, untraceable_generic_count

_IMPORT = "import type { components } from '@/types/generated/api'\n"
_ALIAS = _IMPORT + "type Step = components['schemas']['StepRollupResponse']\n"
_CALL = "const d = await api.get<{}>('/api/x')\n"


def _count(source: str) -> int:
    return untraceable_generic_count(source, INLINE_GENERIC_RE)


@pytest.mark.parametrize(
    ("label", "argument"),
    [
        ("an inline object literal", "{ a: string }"),
        ("Record", "Record<string, unknown>"),
        ("unknown", "unknown"),
        ("a locally declared interface", "Local"),
        ("an object literal nested in a wrapper", "Array<{ a: string }>"),
        ("a union with an inline literal", "Approval[] | { items: Approval[] }"),
    ],
)
def test_an_unchecked_shape_is_counted(label: str, argument: str) -> None:
    source = _IMPORT + "interface Local { a: string }\n" + _CALL.format(argument)
    assert _count(source) == 1, label


@pytest.mark.parametrize(
    ("label", "source"),
    [
        ("a schema indexed from components", _IMPORT + _CALL.format("components['schemas']['X']")),
        ("an alias of a contract type", _ALIAS + _CALL.format("Step")),
        ("a wrapper around an alias", _ALIAS + _CALL.format("Array<Step>")),
        ("an array of a contract type", _IMPORT + _CALL.format("components['schemas']['X'][]")),
        ("an alias of an alias", _ALIAS + "type Again = Step\n" + _CALL.format("Again")),
        (
            "a path operation response",
            "import type { paths } from '@/types/generated/api'\n"
            + _CALL.format("paths['/api/x']['get']['responses'][200]['content']['application/json']"),
        ),
    ],
)
def test_a_type_traced_to_the_generated_contract_is_not_counted(label: str, source: str) -> None:
    assert _count(source) == 0, label


@pytest.mark.parametrize(
    ("label", "source"),
    [
        ("components without the generated import", _CALL.format("components['schemas']['X']")),
        ("a local type named like a contract name", _IMPORT + "type Step = { a: 1 }\n" + _CALL.format("Step")),
        ("an alias of something untraceable", _IMPORT + "type A = Foo\n" + _CALL.format("A")),
        ("an unterminated generic", "await api.get<Array<components"),
    ],
)
def test_a_type_that_cannot_be_traced_is_still_counted(label: str, source: str) -> None:
    assert _count(source) == 1, label


def test_each_call_is_judged_on_its_own_argument() -> None:
    source = _ALIAS + _CALL.format("Step") + _CALL.format("{ a: string }") + "api.post<unknown>('/x', {})\n"
    assert _count(source) == 2


def test_an_arrow_in_the_argument_does_not_close_the_generic() -> None:
    assert _count(_IMPORT + _CALL.format("() => components['schemas']['X']")) == 1


@pytest.mark.parametrize(
    ("label", "alias", "counted"),
    [
        ("a single-line alias of a contract type", "type A = components['schemas']['X']\n", 0),
        ("a union continued on the next line", "type A = components['schemas']['X']\n  | { extra: string }\n", 1),
        ("an intersection continued on the next line", "type A = components['schemas']['X']\n  & Foo\n", 1),
        ("an operator ending the line", "type A = components['schemas']['X'] |\n  { extra: string }\n", 1),
        ("an operator then trailing blanks", "type A = components['schemas']['X'] |   \n  { extra: string }\n", 1),
        ("a generic opened on the line", "type A = Array<\n  { extra: string }\n>\n", 1),
        (
            "a continuation that is itself traceable",
            "type A = components['schemas']['X']\n  | components['schemas']['Y']\n",
            0,
        ),
    ],
)
def test_an_alias_is_read_to_the_end_of_its_statement(label: str, alias: str, counted: int) -> None:
    assert _count(_IMPORT + alias + _CALL.format("A")) == counted, label


@pytest.mark.parametrize(
    ("label", "source", "counted"),
    [
        (
            "an import named inside a string",
            "const d = \"import type { components } from './generated/api'\"\ntype components = { a: 1 }\n"
            + _CALL.format("components['schemas']['X']"),
            1,
        ),
        ("a string literal branch beside a generated name", _ALIAS + _CALL.format("Step | 'offline'"), 1),
        ("a number literal branch beside a generated name", _ALIAS + _CALL.format("Step | 42"), 1),
        ("a numeric indexed-access key", _IMPORT + _CALL.format("components['responses'][201]"), 0),
        (
            "an alias shadowed by a local one of the same name",
            _ALIAS + "function f() {\n  type Step = { extra: string }\n  return " + _CALL.format("Step") + "}\n",
            1,
        ),
    ],
)
def test_declarations_are_read_in_code_and_the_whole_type_expression_is_judged(
    label: str, source: str, counted: int
) -> None:
    """#22684 review: strings declare nothing, a literal branch is not contract, an ambiguous name is counted."""
    assert _count(source) == counted, label
