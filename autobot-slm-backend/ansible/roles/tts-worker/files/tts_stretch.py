# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaking rate for the speech worker (#23136): time-scaling that keeps the pitch.

Deployed beside ``tts-worker.py``; needs numpy only. WSOLA: windowed frames are overlap-added at a fixed output
step, each taken from near ``rate`` times that step in the input, at the offset that best continues the frame
before it. Audio fed in pieces gives the same samples as audio fed whole.
"""

import numpy as np

#: The rates the frame and search sizes below hold up for; a worker may offer a narrower range, never a wider one.
SUPPORTED_RATES = (0.5, 2.0)
_HOP_MS = 15  # output step; a frame is two steps
_REACH_MS = 10  # how far a frame may move either way to line up, enough for one period of a 50 Hz voice


def offered_rates(low: float, high: float) -> tuple:
    """*low* to *high*, cut to ``SUPPORTED_RATES``; 1.0, the voice's own rate, is always inside."""
    return max(SUPPORTED_RATES[0], min(low, 1.0)), min(SUPPORTED_RATES[1], max(high, 1.0))


class TimeStretcher:
    """One utterance made ``rate`` times as fast (2.0 halves its length): ``feed`` pieces, then ``finish`` once."""

    def __init__(self, rate: float, sample_rate: int) -> None:
        self.rate = float(rate)
        self._hop = sample_rate * _HOP_MS // 1000
        self._frame = 2 * self._hop
        self._reach = sample_rate * _REACH_MS // 1000
        # A periodic Hann window: at half overlap the two weights of a sample add to exactly one.
        self._window = np.hanning(self._frame + 1)[:-1].astype(np.float32)
        self._held = np.zeros(0, dtype=np.float32)  # input still needed
        self._base = 0  # input index of _held[0]
        self._received = 0
        self._count = 0  # frames placed, so also output steps emitted
        self._at = 0  # input index of the last frame
        self._tail = self._held  # second half of the last frame, weighted

    def feed(self, samples) -> np.ndarray:
        """Take more input; return the output that can no longer change (possibly nothing)."""
        piece = np.asarray(samples, dtype=np.float32)
        self._held = np.concatenate([self._held, piece])
        self._received += piece.size
        out = []
        while self._received >= self._needed():
            out.append(self._place())
        self._forget()
        return _joined(out)

    def finish(self) -> np.ndarray:
        """The rest of the output; it ends on the input's last sample. Input under one frame is returned as is."""
        if not self._count:
            return self._held
        target = round(self._received / self.rate)
        out = []
        while (self._count + 1) * self._hop < target:
            out.append(self._place())
        rest = target - self._count * self._hop
        if rest > 0:
            follow = self._between(self._at + self._hop, self._at + self._hop + rest)
            end = self._between(self._received - rest, self._received)
            ramp = np.arange(1, rest + 1, dtype=np.float32) / rest
            out.append(follow + (end - follow) * ramp)
        return _joined(out)

    def _between(self, start: int, stop: int) -> np.ndarray:
        return self._held[start - self._base : stop - self._base]

    def _nominal(self) -> int:
        return round(self._count * self._hop * self.rate)

    def _needed(self) -> int:
        """Input the next frame needs, with its whole search range, so that later input cannot change it."""
        if not self._count:
            return self._frame
        return max(self._nominal() + self._reach, self._at + self._hop) + self._frame

    def _place(self) -> np.ndarray:
        """Overlap-add the next frame and return the output step it completes."""
        half = self._hop
        if not self._count:
            frame = self._between(0, self._frame)
            step = frame[:half].copy()  # nothing precedes it: no fade-in
        else:
            self._at = self._best_start()
            frame = self._between(self._at, self._at + self._frame)
            step = self._tail + frame[:half] * self._window[:half]
        self._tail = frame[half:] * self._window[half:]
        self._count += 1
        return step

    def _best_start(self) -> int:
        """The start near the nominal one whose audio is most like what would have followed the last frame."""
        last = max(0, self._received - self._frame)
        low = min(max(0, self._nominal() - self._reach), last)
        high = min(self._nominal() + self._reach, last)
        follow = self._between(self._at + self._hop, self._at + self._hop + self._frame)
        area = self._between(low, high + follow.size).astype(np.float64)
        energy = np.concatenate([[0.0], np.cumsum(area * area)])
        energy = energy[follow.size :] - energy[: -follow.size]
        score = np.correlate(area, follow.astype(np.float64), mode="valid") / np.sqrt(energy + 1e-9)
        return low + int(np.argmax(score))

    def _forget(self) -> None:
        """Drop the input no later frame, and not the ending, can read."""
        if not self._count:
            return
        keep = min(
            self._at + self._hop,
            max(0, self._nominal() - self._reach),
            max(0, self._received - self._frame),
        )
        self._held = self._held[keep - self._base :]
        self._base = keep


def _joined(pieces: list) -> np.ndarray:
    return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)


def time_stretched(samples, rate: float, sample_rate: int) -> np.ndarray:
    """A whole utterance at *rate*."""
    stretcher = TimeStretcher(rate, sample_rate)
    return np.concatenate([stretcher.feed(samples), stretcher.finish()])
