# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""#23426: a ``lazy_singleton`` / ``lazy_optional_singleton`` is built with a marked ``.peek`` the probe registry accepts.

``_attach`` handed the slot's BOUND METHOD to ``_mark_peek``, which tags its argument with ``setattr``.  A bound
method takes no attributes, so every ``lazy_singleton(...)`` call raised ``AttributeError`` at import and the
app could not be built.  Each test below fails on that shape: creating the getter at all raised.
"""

import inspect

import pytest

from api.system_health import _require_peek, probe_singleton
from autobot_shared.singleton_factory import is_peek, lazy_optional_singleton, lazy_singleton, peek_last_error


@pytest.mark.parametrize("make", [lazy_singleton, lazy_optional_singleton])
def test_the_getter_builds_and_exposes_a_marked_plain_function_peek(make):
    get = make(lambda: object())
    assert is_peek(get.peek)
    assert not inspect.ismethod(get.peek), "a bound method cannot carry the peek marker"
    assert peek_last_error(get.peek) is None


@pytest.mark.parametrize("make", [lazy_singleton, lazy_optional_singleton])
def test_the_probe_registry_accepts_the_peek_and_reads_without_building(make):
    built = []
    get = make(lambda: built.append(1) or object())
    _require_peek("probe-under-test", get.peek)
    probe_singleton("probe-under-test", get.peek)
    assert get.peek() is None and built == []
    instance = get()
    assert get.peek() is instance and built == [1]


def test_the_registry_still_refuses_the_building_getter():
    get = lazy_singleton(lambda: object())
    with pytest.raises(TypeError):
        _require_peek("probe-under-test", get)


def test_a_failed_build_is_reported_by_class_name_through_the_peek():
    def boom():
        raise ValueError("secret detail")

    get = lazy_singleton(boom)
    with pytest.raises(ValueError):
        get()
    assert peek_last_error(get.peek) == "ValueError"
