# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Playback on the host's own device (#23678)."""

import importlib.util
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, patch

import pytest

from media.audio import playback
from media.audio.playback import play_audio


def test_a_second_playback_waits_for_the_first_to_finish():
    """The shared stream stops the running audio on a new ``play``, so ``play`` must never come before ``wait``."""
    calls: list[str] = []
    first_waits, second_called = threading.Event(), threading.Event()

    def wait() -> None:
        first_waits.set()
        second_called.wait(0.3)  # time for the other call to interrupt, when nothing stops it
        calls.append("finished")

    device = MagicMock()
    device.play.side_effect = lambda *_: (calls.append("play"), len(calls) > 1 and second_called.set())
    device.wait.side_effect = wait
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}), ThreadPoolExecutor(2) as pool:
        first = pool.submit(play_audio, b"a")
        assert first_waits.wait(5)
        second = pool.submit(play_audio, b"b")
        assert first.result(5) and second.result(5)
    assert calls == ["play", "finished", "play", "finished"]


def test_a_playback_that_cannot_get_the_device_reports_busy_and_plays_nothing(monkeypatch):
    monkeypatch.setattr(playback, "_PLAYBACK_WAIT_SECONDS", 0.01)
    device = MagicMock()
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}), playback._playing:
        assert play_audio(b"a") is None
    device.play.assert_not_called()


def test_a_failed_playback_frees_the_device():
    device = MagicMock()
    device.play.side_effect = RuntimeError("no device")
    reader = MagicMock(**{"read.return_value": ([0.0], 16000)})
    with patch.dict(sys.modules, {"sounddevice": device, "soundfile": reader}):
        assert play_audio(b"a") is False
    assert not playback._playing.locked()


@pytest.mark.parametrize("raw", ["inf", "nan", "-1", "0"])
def test_a_wait_setting_that_is_not_a_positive_finite_number_means_the_default(monkeypatch, raw):
    monkeypatch.setenv("AUTOBOT_PLAYBACK_WAIT_SECONDS", raw)
    spec = importlib.util.spec_from_file_location("playback_read_again", playback.__file__)
    read_again = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(read_again)
    assert read_again._PLAYBACK_WAIT_SECONDS == 60.0
