# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#24296: values made of several parts, judged in both directions. Every value here is made up."""

import json

import pytest

from autobot_shared.key_material import is_key_material, value_holds_key

_HEADER = "-----BEGIN " + "PRIVATE KEY-----"
_FOOTER = "-----END " + "PRIVATE KEY-----"
_BODY = "QUJD" * 16
_SECRET = "x" * 43
_NESTED = {"kty": "RSA", "extra": {"use": "sig"}, "d": _SECRET}
_BRACED = {"kty": "EC", "note": "}", "d": _SECRET}
_SPLIT = {"kty": "RSA", "child": {"d": _SECRET}}
_APART = [{"kty": "RSA"}, {"d": _SECRET}]


@pytest.mark.parametrize(
    "value",
    [
        _NESTED,
        {"a": [{"b": _NESTED}]},
        _BRACED,
        json.dumps(_NESTED),
        {"field": json.dumps(_BRACED)},
        {"field": json.dumps({"inner": json.dumps(_NESTED)})},
        [_HEADER, _BODY, _FOOTER],
        {"lines": ["a note", _HEADER, "Proc-Type: 4,ENCRYPTED", "", _BODY, _FOOTER]},
        [7, _HEADER, _BODY],
        ["{", '"kty": "oct",', f'"k": "{_SECRET}"', "}"],
    ],
)
def test_a_key_is_found(value) -> None:
    assert value_holds_key(value)


@pytest.mark.parametrize(
    "value",
    [
        _SPLIT,
        _APART,
        json.dumps(_SPLIT),
        json.dumps(_APART),
        [_HEADER, "internationalization"],
        [_HEADER, "Note: a key file starts with this line"],
        [_HEADER, "an ordinary sentence that follows the line above"],
        [_HEADER, 7, _BODY],
        [_HEADER, {"page": 2}, _BODY],
        ['"kty": "RSA"', f'"d": "{_SECRET}"'],
    ],
)
def test_an_ordinary_value_is_not_taken_for_a_key(value) -> None:
    assert not value_holds_key(value)


def test_a_text_is_judged_object_by_object() -> None:
    assert is_key_material(json.dumps(_NESTED).encode())
    assert is_key_material(f"# notes\n{json.dumps(_BRACED)}\n".encode())
    assert not is_key_material(json.dumps(_SPLIT).encode())


@pytest.mark.parametrize(
    "before", ['a 5" note ', 'it says " ', 'x = "a, b ', "{ ", '{ " '], ids=["one", "two", "three", "four", "five"]
)
def test_an_object_among_other_text_on_a_line(before) -> None:
    for found, value in ((True, _NESTED), (True, _BRACED), (False, _SPLIT), (False, _APART)):
        assert is_key_material(f"{before}{json.dumps(value)}\n".encode()) is found


@pytest.mark.parametrize(
    "value",
    [
        [_HEADER, "QUJD" * 4, "QUJD" * 4, _FOOTER],
        ["# a note", "{", '"kty": "oct",', f'"k": "{_SECRET}"', "}"],
        ["// a note", "  {", '"kty": "EC",', f'"d": "{_SECRET}"', "  }"],
    ],
)
def test_a_key_kept_line_by_line(value) -> None:
    assert value_holds_key(value)


@pytest.mark.parametrize("found, inner", [(True, _NESTED), (False, _SPLIT)])
def test_a_value_of_any_depth_is_judged(found, inner) -> None:
    value = inner
    for _ in range(5000):
        value = {"next": [value]}

    assert value_holds_key(value) is found


_MEMBERS = ['"kty": "oct",', f'"k": "{_SECRET}"']


@pytest.mark.parametrize(
    "found, value",
    [
        (True, ["key = {", *_MEMBERS, "}"]),
        (True, [7, "{", *_MEMBERS, "}"]),
        (True, ["- entry: {", *_MEMBERS, "}", None]),
        (False, ["{", _MEMBERS[0], "}", "{", _MEMBERS[1], "}"]),
        (False, [7, "{", _MEMBERS[0], 7, _MEMBERS[1], "}"]),
    ],
)
def test_several_parts_judged_as_one_text(found, value) -> None:
    assert value_holds_key(value) is found


@pytest.mark.parametrize(
    "words",
    [
        ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"],
        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
        ["internationalization", "characterization"],
        ["PrivateKey", "PublicKey", "Certificate", "KeyStore", "TrustStore"],
    ],
)
def test_several_parts_that_make_no_key(words) -> None:
    assert not value_holds_key([_HEADER, *words])
    assert value_holds_key([_HEADER, _BODY])


@pytest.mark.parametrize("around", ["{", "key = {", "}"])
def test_a_brace_among_the_parts_makes_no_key_of_a_word(around) -> None:
    assert not value_holds_key([_HEADER, "internationalization", around])
    assert value_holds_key([_HEADER, _BODY, around])
