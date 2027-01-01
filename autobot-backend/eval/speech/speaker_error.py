# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Speaker-separation error rate (#23654).

The measure is the diarization error rate, with no forgiveness collar and overlapped speech counted::

    (missed + false alarm + confusion) / reference speaker time

The timeline is cut wherever any turn starts or ends. In a stretch of *d* seconds where the reference has the
speakers R and the transcriber has the speakers H:

* reference speaker time is ``d * |R|`` -- two people talking at once are two seconds of speech per second;
* missed is ``d * max(0, |R| - |H|)``;
* false alarm is ``d * max(0, |H| - |R|)``;
* confusion is ``d * (min(|R|, |H|) - correct)``, where *correct* counts the speakers of H mapped to one in R.

Labels are not compared by name. Each found speaker is mapped to at most one reference speaker and the other
way round, by the mapping that shares the most time over the whole recording. So the two may have different
numbers of speakers: a speaker left without a partner is never correct.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Turn:
    """One speaker talking from *start* to *end*, in seconds."""

    speaker: str
    start: float
    end: float


@dataclass(frozen=True)
class SpeakerErrors:
    """Seconds of each kind of error; those of several recordings add up to a pooled rate."""

    missed: float = 0.0
    false_alarm: float = 0.0
    confusion: float = 0.0
    reference_seconds: float = 0.0

    @property
    def rate(self) -> float:
        if self.reference_seconds <= 0:
            raise ValueError("No reference speech: there is no speaker error rate")
        return (self.missed + self.false_alarm + self.confusion) / self.reference_seconds

    def __add__(self, other: "SpeakerErrors") -> "SpeakerErrors":
        return SpeakerErrors(
            self.missed + other.missed,
            self.false_alarm + other.false_alarm,
            self.confusion + other.confusion,
            self.reference_seconds + other.reference_seconds,
        )


def _stretches(reference: list[Turn], found: list[Turn]) -> list[tuple[float, set[str], set[str]]]:
    """``(seconds, reference speakers, found speakers)`` between each two neighbouring turn edges."""
    edges = sorted({edge for turn in [*reference, *found] for edge in (turn.start, turn.end)})
    stretches = []
    for start, end in zip(edges, edges[1:]):
        middle = (start + end) / 2
        wanted = {t.speaker for t in reference if t.start <= middle < t.end}
        heard = {t.speaker for t in found if t.start <= middle < t.end}
        stretches.append((end - start, wanted, heard))
    return stretches


def _mapping(stretches: list[tuple[float, set[str], set[str]]]) -> dict[str, str]:
    """Found speaker to reference speaker, one to one, sharing the most time in total."""
    from scipy.optimize import linear_sum_assignment

    shared: dict[tuple[str, str], float] = defaultdict(float)
    for seconds, wanted, heard in stretches:
        for found in heard:
            for speaker in wanted:
                shared[(found, speaker)] += seconds
    if not shared:
        return {}
    founds = sorted({found for found, _ in shared})
    speakers = sorted({speaker for _, speaker in shared})
    table = np.array([[shared.get((f, s), 0.0) for s in speakers] for f in founds])
    rows, columns = linear_sum_assignment(table, maximize=True)
    return {founds[r]: speakers[c] for r, c in zip(rows, columns) if table[r, c] > 0}


def score_speakers(reference: list[Turn], found: list[Turn]) -> SpeakerErrors:
    """The speaker errors of the *found* turns against the *reference* turns."""
    stretches = _stretches(reference, found)
    mapping = _mapping(stretches)
    total = SpeakerErrors()
    for seconds, wanted, heard in stretches:
        correct = len({mapping[s] for s in heard if s in mapping} & wanted)
        total += SpeakerErrors(
            missed=seconds * max(0, len(wanted) - len(heard)),
            false_alarm=seconds * max(0, len(heard) - len(wanted)),
            confusion=seconds * (min(len(wanted), len(heard)) - correct),
            reference_seconds=seconds * len(wanted),
        )
    return total
