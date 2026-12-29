# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
import logging
import os

import pytest

from autobot_shared.env_utils import (
    env_flag,
    env_float,
    env_float_clamped,
    env_int,
    env_int_clamped,
    env_unit_interval,
    parse_flag_or_default,
    truthy,
)

_VAR = "TEST_ENV_INT_CLAMPED_XYZ"
_FLOAT_VAR = "TEST_ENV_FLOAT_XYZ"
_INT_VAR = "TEST_ENV_INT_XYZ"


def _clean():
    os.environ.pop(_VAR, None)


# ---------------------------------------------------------------------------
# env_float tests
# ---------------------------------------------------------------------------


def test_env_float_default_when_missing():
    os.environ.pop(_FLOAT_VAR, None)
    assert env_float(_FLOAT_VAR, 3.14) == 3.14


def test_env_float_reads_valid_value():
    os.environ[_FLOAT_VAR] = "2.5"
    try:
        assert env_float(_FLOAT_VAR, 1.0) == 2.5
    finally:
        os.environ.pop(_FLOAT_VAR, None)


def test_env_float_reads_integer_string():
    os.environ[_FLOAT_VAR] = "10"
    try:
        assert env_float(_FLOAT_VAR, 1.0) == 10.0
    finally:
        os.environ.pop(_FLOAT_VAR, None)


def test_env_float_fallback_on_malformed(caplog):
    os.environ[_FLOAT_VAR] = "notafloat"
    try:
        import logging

        with caplog.at_level(logging.WARNING, logger="autobot_shared.env_utils"):
            result = env_float(_FLOAT_VAR, 7.0)
        assert result == 7.0
        assert "notafloat" in caplog.text
    finally:
        os.environ.pop(_FLOAT_VAR, None)


def test_env_float_negative_value():
    os.environ[_FLOAT_VAR] = "-1.5"
    try:
        assert env_float(_FLOAT_VAR, 0.0) == -1.5
    finally:
        os.environ.pop(_FLOAT_VAR, None)


# ---------------------------------------------------------------------------
# env_int tests
# ---------------------------------------------------------------------------


def test_env_int_default_when_missing():
    os.environ.pop(_INT_VAR, None)
    assert env_int(_INT_VAR, 42) == 42


def test_env_int_reads_valid_value():
    os.environ[_INT_VAR] = "99"
    try:
        assert env_int(_INT_VAR, 1) == 99
    finally:
        os.environ.pop(_INT_VAR, None)


def test_env_int_fallback_on_malformed(caplog):
    os.environ[_INT_VAR] = "bad"
    try:
        import logging

        with caplog.at_level(logging.WARNING, logger="autobot_shared.env_utils"):
            result = env_int(_INT_VAR, 5)
        assert result == 5
        assert "bad" in caplog.text
    finally:
        os.environ.pop(_INT_VAR, None)


def test_env_int_negative_value():
    os.environ[_INT_VAR] = "-7"
    try:
        assert env_int(_INT_VAR, 0) == -7
    finally:
        os.environ.pop(_INT_VAR, None)


def test_default_when_missing():
    _clean()
    assert env_int_clamped(_VAR, 5) == 5


def test_reads_env_var():
    os.environ[_VAR] = "10"
    try:
        assert env_int_clamped(_VAR, 5) == 10
    finally:
        _clean()


def test_clamps_min():
    os.environ[_VAR] = "0"
    try:
        assert env_int_clamped(_VAR, 5, min_v=1) == 1
    finally:
        _clean()


def test_clamps_max():
    os.environ[_VAR] = "100"
    try:
        assert env_int_clamped(_VAR, 5, max_v=10) == 10
    finally:
        _clean()


def test_invalid_falls_back_to_default():
    os.environ[_VAR] = "notanint"
    try:
        assert env_int_clamped(_VAR, 5) == 5
    finally:
        _clean()


def test_no_bounds():
    os.environ[_VAR] = "999"
    try:
        assert env_int_clamped(_VAR, 1) == 999
    finally:
        _clean()


def test_clamps_both_bounds():
    os.environ[_VAR] = "15"
    try:
        assert env_int_clamped(_VAR, 5, min_v=1, max_v=10) == 10
    finally:
        _clean()


def test_negative_value_allowed_without_bounds():
    os.environ[_VAR] = "-3"
    try:
        assert env_int_clamped(_VAR, 0) == -3
    finally:
        _clean()


# ---------------------------------------------------------------------------
# truthy / env_flag tests (#11220 — one canonical bool parser; "on" works)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "Yes", "on", "On", "  on  "])
def test_truthy_recognizes_all_forms(raw):
    assert truthy(raw) is True


@pytest.mark.parametrize("raw", [None, "", "0", "false", "no", "off", "onn", "enabled"])
def test_truthy_rejects_others(raw):
    assert truthy(raw) is False


def test_env_flag_default_when_absent(monkeypatch):
    monkeypatch.delenv("AUTOBOT_TEST_FLAG_XYZ", raising=False)
    assert env_flag("AUTOBOT_TEST_FLAG_XYZ") is False
    assert env_flag("AUTOBOT_TEST_FLAG_XYZ", default=True) is True


@pytest.mark.parametrize(
    "raw, expected",
    [("on", True), ("On", True), ("1", True), ("yes", True), ("false", False), ("off", False), ("", False)],
)
def test_env_flag_reads_value(monkeypatch, raw, expected):
    monkeypatch.setenv("AUTOBOT_TEST_FLAG_XYZ", raw)
    assert env_flag("AUTOBOT_TEST_FLAG_XYZ") is expected


class TestClampingIsAnnounced:
    """A silent correction is indistinguishable from a value that was honoured.

    A malformed value already warned; a well-formed but out-of-range one did
    not, so a misconfigured `0` or `-1` was accepted in silence and whoever set
    it never learned it had no effect (#15778 review).
    """

    def test_a_clamped_value_warns(self, monkeypatch, caplog):
        monkeypatch.setenv("AUTOBOT_TEST_CLAMP_WARN", "0")

        with caplog.at_level(logging.WARNING):
            value = env_int_clamped("AUTOBOT_TEST_CLAMP_WARN", 10, min_v=1)

        assert value == 1
        assert any("outside" in record.message for record in caplog.records)

    def test_a_value_inside_the_range_is_silent(self, monkeypatch, caplog):
        """The contrast: warning on every read would train the reader to ignore it."""
        monkeypatch.setenv("AUTOBOT_TEST_CLAMP_WARN", "5")

        with caplog.at_level(logging.WARNING):
            value = env_int_clamped("AUTOBOT_TEST_CLAMP_WARN", 10, min_v=1)

        assert value == 5
        assert not [r for r in caplog.records if "outside" in r.message]

    def test_the_float_reader_announces_too(self, monkeypatch, caplog):
        monkeypatch.setenv("AUTOBOT_TEST_CLAMP_WARN_F", "99.0")

        with caplog.at_level(logging.WARNING):
            value = env_float_clamped("AUTOBOT_TEST_CLAMP_WARN_F", 1.0, max_v=10.0)

        assert value == 10.0
        assert any("outside" in record.message for record in caplog.records)


class TestEnvFloatClampedPositiveFinite:
    """``positive_finite`` rejects what clamping cannot: NaN, inf, 0, negatives (#12979)."""

    @pytest.mark.parametrize("bad", ["0", "-1", "-0.5", "nan", "inf", "-inf"])
    def test_rejected_value_falls_back_with_a_warning(self, monkeypatch, caplog, bad):
        monkeypatch.setenv("AUTOBOT_TEST_PF", bad)

        with caplog.at_level(logging.WARNING):
            value = env_float_clamped("AUTOBOT_TEST_PF", 30.0, positive_finite=True)

        assert value == 30.0
        assert any("positive finite" in record.message for record in caplog.records)

    def test_valid_value_passes_and_flag_is_opt_in(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_TEST_PF", "7.5")
        assert env_float_clamped("AUTOBOT_TEST_PF", 30.0, positive_finite=True) == 7.5
        monkeypatch.setenv("AUTOBOT_TEST_PF", "0")
        assert env_float_clamped("AUTOBOT_TEST_PF", 30.0) == 0.0


# ---------------------------------------------------------------------------
# #17855 row 2: pins for the behaviour local copies used to lack
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", ["", "   "])
def test_blank_flag_keeps_a_default_false_flag_off(monkeypatch, raw):
    """essential_story's local _env_bool flipped a default-False flag ON for a blank export."""
    monkeypatch.setenv(_VAR, raw)
    assert env_flag(_VAR, False) is False
    assert env_flag(_VAR, True) is True


def test_off_reads_as_false_not_true(monkeypatch):
    """The local copy tested membership in a falsy set, so ``off`` read as True."""
    monkeypatch.setenv(_VAR, "off")
    assert env_flag(_VAR, True) is False


def test_env_float_reject_nan_is_opt_in(monkeypatch):
    monkeypatch.setenv(_FLOAT_VAR, "nan")
    assert env_float(_FLOAT_VAR, 0.5, reject_nan=True) == 0.5
    assert env_float(_FLOAT_VAR, 0.5) != env_float(_FLOAT_VAR, 0.5)  # NaN passes through by default


# ---------------------------------------------------------------------------
# #17855: a typo must not decide a flag. Pinned per flag class.
# ---------------------------------------------------------------------------

_TYPOS = ["ture", "enabled", "disabled", "2", "y", "tru"]


@pytest.mark.parametrize("raw", _TYPOS)
def test_protection_flag_defaulting_on_stays_on_for_a_typo(monkeypatch, raw):
    """Class: safe value True, default True (user scoping, flood guards, ...)."""
    monkeypatch.setenv(_VAR, raw)
    assert env_flag(_VAR, True) is True


@pytest.mark.parametrize("raw", _TYPOS)
def test_opt_in_flag_defaulting_off_stays_off_for_a_typo(monkeypatch, raw):
    """Class: feature or hardening that is opt-in; a typo does not enable it."""
    monkeypatch.setenv(_VAR, raw)
    assert env_flag(_VAR, False) is False


@pytest.mark.parametrize("raw", _TYPOS)
def test_permission_widening_flag_reads_a_typo_as_false(monkeypatch, raw):
    """Class: default True but the SAFE value is False (auto-approve): on_invalid="false"."""
    monkeypatch.setenv(_VAR, raw)
    assert env_flag(_VAR, True, on_invalid="false") is False


def test_raise_mode_refuses_a_typo_and_still_reads_real_values(monkeypatch):
    monkeypatch.setenv(_VAR, "ture")
    with pytest.raises(ValueError):
        env_flag(_VAR, True, on_invalid="raise")
    monkeypatch.setenv(_VAR, "off")
    assert env_flag(_VAR, True, on_invalid="raise") is False


def test_an_unknown_on_invalid_mode_is_refused(monkeypatch):
    with pytest.raises(ValueError):
        env_flag(_VAR, True, on_invalid="shrug")


def test_a_typo_is_announced(monkeypatch, caplog):
    monkeypatch.setenv(_VAR, "ture")
    with caplog.at_level(logging.WARNING):
        env_flag(_VAR, True)
    assert "Invalid" in caplog.text


def test_env_registered_enforces_the_registered_range(monkeypatch):
    from autobot_shared.env_utils import env_registered

    name = "AUTOBOT_EVAL_LIVE_TIMEOUT_S"  # registered: default 300.0, range (10.0, 3600.0)
    monkeypatch.delenv(name, raising=False)
    assert env_registered(name, positive_finite=True) == 300.0
    for raw, expected in (("5", 10.0), ("99999", 3600.0), ("120", 120.0), ("nan", 300.0), ("0", 300.0), ("x", 300.0)):
        monkeypatch.setenv(name, raw)
        assert env_registered(name, positive_finite=True) == expected, raw
    monkeypatch.setenv("AUTOBOT_EVAL_SUBSTANTIVE_MIN_WORDS", "100000")
    assert env_registered("AUTOBOT_EVAL_SUBSTANTIVE_MIN_WORDS") == 500


# ---------------------------------------------------------------------------
# env_unit_interval tests (#19889)
# ---------------------------------------------------------------------------

_UNIT_VAR = "TEST_ENV_UNIT_INTERVAL_XYZ"


@pytest.mark.parametrize("raw", ["nan", "inf", "-0.1", "1.5", "30"])
def test_env_unit_interval_invalid_falls_back_and_warns_naming_the_variable(monkeypatch, caplog, raw):
    monkeypatch.setenv(_UNIT_VAR, raw)
    with caplog.at_level(logging.WARNING):
        assert env_unit_interval(_UNIT_VAR, 0.3) == 0.3
    assert _UNIT_VAR in caplog.text


@pytest.mark.parametrize("raw,expected", [("0", 0.0), ("1", 1.0), ("0.45", 0.45)])
def test_env_unit_interval_accepts_the_closed_interval(monkeypatch, raw, expected):
    monkeypatch.setenv(_UNIT_VAR, raw)
    assert env_unit_interval(_UNIT_VAR, 0.3) == expected


def test_env_unit_interval_absent_is_the_default(monkeypatch):
    monkeypatch.delenv(_UNIT_VAR, raising=False)
    assert env_unit_interval(_UNIT_VAR, 0.3) == 0.3


@pytest.mark.parametrize(
    ("raw", "default", "expected"),
    [(None, True, True), ("", True, True), ("  ", False, False), ("on", False, True), ("off", True, False)],
)
def test_parse_flag_or_default_reads_a_value_already_loaded(raw, default, expected) -> None:
    assert parse_flag_or_default("X", raw, default) is expected
