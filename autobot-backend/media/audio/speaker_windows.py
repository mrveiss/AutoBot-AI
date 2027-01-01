# Copyright 2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Separate a recording window by window and give one person one label across the windows (#23944).

Used when a recording does not fit in memory as a whole. Pure arithmetic over turns and voice embeddings; the
pipeline is run in ``diarization_service``. Each window is separated on its own, so the library never compares
more stretches than one window holds. Each speaker of each window then has one embedding, and those few are
clustered here. Two speakers of one window are two people, as the library found them. A window answers only for
its own part of the recording: neighbouring windows overlap, and the cut lies in the middle of the overlap. The
overlap is heard twice, so who speaks when in it says which labels of two neighbouring windows are one speaker.
"""

import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional, Sequence

import numpy as np

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: Two pieces of one speaker this close on both sides of a cut are one turn: the windows' frames do not line up.
_JOIN_SECONDS = 0.05
#: Two labels of neighbouring windows are one speaker when the time they share in the overlap is this share of each
#: one's time there. It is the same audio heard twice, so one speaker's turns should largely coincide; frame edges
#: and overlapping speech take some. Not measured on recordings.
_SAME_SPEAKER_SHARE = 0.7
#: Less shared time than this is a sliver at a window's edge, not evidence.
_SAME_SPEAKER_SECONDS = 2.0
#: Over the speaker limit, two speakers of one window are joined before two others only when they are this much
#: nearer to each other (and the others are too far apart to be one person): one voice that a run split in two.
_SPLIT_VOICE_RATIO = 0.5

Turn = tuple[str, float, float]


@dataclass(frozen=True)
class Window:
    first: int  # frame the window starts at
    frames: int
    start: float  # seconds
    end: float
    keep_from: float  # the part of the recording this window answers for
    keep_to: float


@dataclass
class Heard:
    """One speaker of one window."""

    window: int
    label: str
    seconds: float
    embedding: Optional[np.ndarray]  # unit length; None when the separation gave no usable one


@dataclass
class WindowOutput:
    """One window's turns, in the recording's time and cut to the window's part, and its speakers."""

    turns: list[Turn]
    exclusive: Optional[list[Turn]]
    heard: list[Heard]
    uncut: list[Turn] = field(default_factory=list)  # all the window's turns, in the recording's time


@dataclass
class Combined:
    turns: list[Turn]
    exclusive: Optional[list[Turn]]
    speakers: int
    unplaced: int  # window speakers that had no embedding to be recognised by


def plan_windows(total: int, rate: int, window_seconds: float, overlap_seconds: float) -> list[Window]:
    """Windows of one length covering *total* frames; a single one when the recording fits in it."""
    size = int(window_seconds * rate)
    if total <= size:
        return [Window(0, total, 0.0, total / rate, 0.0, math.inf)]
    step = size - int(overlap_seconds * rate)
    starts = [*range(0, total - size, step), total - size]  # the last one ends with the recording, at full length
    cuts = [(after + before + size) / 2 / rate for before, after in zip(starts, starts[1:])]
    edges = [0.0, *cuts, math.inf]
    return [
        Window(first, size, first / rate, (first + size) / rate, edges[i], edges[i + 1])
        for i, first in enumerate(starts)
    ]


def _moved(turns: Sequence[Turn], window: Window) -> list[Turn]:
    return [(label, start + window.start, end + window.start) for label, start, end in turns]


def _kept(turns: Sequence[Turn], window: Window) -> list[Turn]:
    moved = _moved(turns, window)
    clipped = ((label, max(start, window.keep_from), min(end, window.keep_to)) for label, start, end in moved)
    return [(label, start, end) for label, start, end in clipped if end > start]


def _unit(vector: np.ndarray) -> Optional[np.ndarray]:
    vector = np.asarray(vector, dtype=np.float64)
    norm = np.linalg.norm(vector)
    return vector / norm if np.isfinite(norm) and norm > 0 else None


def read_window(
    index: int,
    window: Window,
    turns: Sequence[Turn],
    exclusive: Optional[Sequence[Turn]],
    labels: Sequence[str],
    embeddings: np.ndarray,
) -> WindowOutput:
    """What window *index* contributes. *embeddings* holds one row per entry of *labels*.

    A speaker heard only outside the window's part is left out: the neighbouring window answers for that time.
    """
    kept = _kept(turns, window)
    kept_exclusive = None if exclusive is None else _kept(exclusive, window)
    present = {label for label, _, _ in [*kept, *(kept_exclusive or [])]}
    heard = [
        Heard(index, label, sum(e - s for name, s, e in kept if name == label), _unit(row))
        for label, row in zip(labels, embeddings)
        if label in present
    ]
    return WindowOutput(kept, kept_exclusive, heard, _moved(turns, window))


def _spans(turns: Sequence[Turn], start: float, end: float) -> dict[str, list[tuple[float, float]]]:
    spans: dict[str, list[tuple[float, float]]] = {}
    for label, first, last in turns:
        if min(last, end) > max(first, start):
            spans.setdefault(label, []).append((max(first, start), min(last, end)))
    return spans


def match_overlap(before: Sequence[Turn], after: Sequence[Turn], start: float, end: float) -> list[tuple[str, str]]:
    """``(label before, label after)`` of the speakers two windows clearly share between *start* and *end*.

    One to one: a label with two candidates, as when two people talk at once throughout, is left to the voices.
    """
    earlier, later = _spans(before, start, end), _spans(after, start, end)
    pairs = []
    for one, mine in earlier.items():
        for other, theirs in later.items():
            shared = sum(max(0.0, min(e, f) - max(s, t)) for s, e in mine for t, f in theirs)
            longer = max(sum(e - s for s, e in mine), sum(f - t for t, f in theirs))
            if shared >= max(_SAME_SPEAKER_SECONDS, _SAME_SPEAKER_SHARE * longer):
                pairs.append((one, other))
    ones, others = Counter(one for one, _ in pairs), Counter(other for _, other in pairs)
    return [(one, other) for one, other in pairs if ones[one] == 1 and others[other] == 1]


def _continuations(
    windows: Sequence[Window], outputs: Sequence[WindowOutput], heard: Sequence[Heard]
) -> list[tuple[int, int]]:
    """Pairs of entries of *heard* that an overlap shows to be one speaker, in window order."""
    at = {(h.window, h.label): i for i, h in enumerate(heard)}
    links = []
    for index in range(1, len(outputs)):
        before, after = outputs[index - 1].uncut, outputs[index].uncut
        for one, other in match_overlap(before, after, windows[index].start, windows[index - 1].end):
            pair = at.get((index - 1, one)), at.get((index, other))
            if None not in pair:
                links.append(pair)
    return links


def _closest(distances: np.ndarray, blocked: np.ndarray) -> Optional[tuple[int, int]]:
    allowed = np.where(blocked, np.inf, distances)
    first, second = np.unravel_index(np.argmin(allowed), allowed.shape)
    return (int(first), int(second)) if np.isfinite(allowed[first, second]) else None


class _Clusters:
    """Average-voice clusters of window speakers, each voice weighted by how long it was heard."""

    def __init__(self, heard: Sequence[Heard]) -> None:
        self.sums = np.array([h.embedding * max(h.seconds, 1e-3) for h in heard])
        self.members = [[i] for i in range(len(heard))]
        windows = np.array([h.window for h in heard])
        self.together = windows[:, None] == windows[None, :]  # both heard in one window
        units = self.sums / np.linalg.norm(self.sums, axis=1, keepdims=True)
        self.distances = 1.0 - units @ units.T  # cosine distance
        np.fill_diagonal(self.distances, np.inf)
        self.alive = np.ones(len(heard), dtype=bool)

    def count(self) -> int:
        return int(self.alive.sum())

    def merge(self, kept: int, gone: int) -> None:
        self.sums[kept] += self.sums[gone]
        self.members[kept] += self.members[gone]
        self.together[kept] |= self.together[gone]
        self.together[:, kept] = self.together[kept]
        self.alive[gone] = False
        self.distances[gone, :] = self.distances[:, gone] = np.inf
        norms = np.linalg.norm(self.sums, axis=1)
        row = 1.0 - (self.sums @ self.sums[kept]) / np.maximum(norms * norms[kept], 1e-12)
        row[~self.alive] = np.inf
        row[kept] = np.inf
        self.distances[kept, :] = self.distances[:, kept] = row


def _next_pair(clusters: _Clusters, distance: float, maximum: Optional[int]) -> Optional[tuple[int, int]]:
    """The two clusters to join next; None when no more should be."""
    allowed = _closest(clusters.distances, clusters.together)
    if maximum is None or clusters.count() <= maximum:
        return allowed if allowed is not None and clusters.distances[allowed] <= distance else None
    closest = _closest(clusters.distances, np.zeros_like(clusters.together))
    if allowed is not None:
        apart = clusters.distances[allowed]
        if apart <= distance or clusters.distances[closest] >= _SPLIT_VOICE_RATIO * apart:
            return allowed
    logger.warning("The speaker limit of %d joins two speakers heard in one window", maximum)
    return closest


def _cluster(
    heard: Sequence[Heard], distance: float, minimum: int, maximum: Optional[int], must: Sequence[tuple[int, int]]
) -> list[list[int]]:
    """Members of each cluster. *must* is joined first; the speaker limits of the whole recording go before
    *distance*."""
    if not heard:
        return []
    clusters = _Clusters(heard)
    for kept, gone in must:
        clusters.merge(kept, gone)
    while clusters.count() > max(minimum, 1):
        pair = _next_pair(clusters, distance, maximum)
        if pair is None:
            break
        clusters.merge(*pair)
    return [members for members, alive in zip(clusters.members, clusters.alive) if alive]


def _chains(count: int, links: Sequence[tuple[int, int]]) -> list[list[int]]:
    """The entries joined by *links*, which run forward in window order; an unlinked entry is a chain of one."""
    first = list(range(count))
    for before, after in links:
        first[after] = first[before]
    chains: dict[int, list[int]] = {}
    for index in range(count):
        chains.setdefault(first[index], []).append(index)
    return list(chains.values())


def _place(index: int, heard: Sequence[Heard], assigned: dict[int, int], maximum: Optional[int]) -> int:
    """The person for a window speaker without an embedding: a new one, or at the limit the most heard one."""
    people = set(assigned.values())
    if maximum is None or len(people) < maximum:
        return max(people, default=-1) + 1
    taken = {assigned[i] for i in assigned if heard[i].window == heard[index].window}
    total = {person: sum(heard[i].seconds for i in assigned if assigned[i] == person) for person in people}
    return max(people - taken or people, key=total.__getitem__)


def link_speakers(
    heard: Sequence[Heard],
    *,
    distance: float,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
    links: Sequence[tuple[int, int]] = (),
) -> list[int]:
    """The person of each entry of *heard*. No speaker is dropped.

    *links* are pairs the overlaps show to be one speaker; they go before the voices. A *minimum* above the number
    of speakers there are to tell apart cannot be met, and does not stop the voices from being matched.
    """
    chains = _chains(len(heard), links)
    floor = minimum if minimum and minimum <= len(chains) else 0
    known = [i for i, h in enumerate(heard) if h.embedding is not None]
    at = {index: position for position, index in enumerate(known)}
    voiced = [[at[i] for i in chain if i in at] for chain in chains]
    must = [(positions[0], other) for positions in voiced if positions for other in positions[1:]]
    floor = max(0, floor - sum(not c for c in voiced))  # a chain without a voice is placed as its own person
    groups = _cluster([heard[i] for i in known], distance, floor, maximum, must)
    person_of = {known[member]: person for person, members in enumerate(groups) for member in members}
    assigned: dict[int, int] = {}
    for chain in sorted(chains, key=lambda c: not any(i in person_of for i in c)):  # those with a voice first
        person = next((person_of[i] for i in chain if i in person_of), None)
        if person is None:
            logger.warning("A speaker of window %d has no voice embedding", heard[chain[0]].window + 1)
            person = _place(chain[0], heard, assigned, maximum)
        assigned.update(dict.fromkeys(chain, person))
    return [assigned[i] for i in range(len(heard))]


def _stitch(turns: Sequence[Turn], cuts: Sequence[float]) -> list[Turn]:
    """Join each speaker's pieces that overlap, touch, or meet at a cut; no other turns are joined."""
    joined: list[Turn] = []
    last: dict[str, int] = {}
    for label, start, end in sorted(turns, key=lambda t: (t[1], t[2], t[0])):
        at = last.get(label)
        if at is not None:
            _, begun, ended = joined[at]
            across = any(ended >= cut - _JOIN_SECONDS and start <= cut + _JOIN_SECONDS for cut in cuts)
            if start <= ended or (across and start - ended <= _JOIN_SECONDS):
                joined[at] = (label, begun, max(ended, end))
                continue
        last[label] = len(joined)
        joined.append((label, start, end))
    return joined


def _named(outputs: Sequence[WindowOutput], persons: dict[tuple[int, str], int]) -> dict[int, str]:
    """``SPEAKER_00`` onwards, in the order the people are first heard."""
    first: dict[int, float] = {}
    for index, output in enumerate(outputs):
        for label, start, _ in [*output.turns, *(output.exclusive or [])]:
            person = persons[index, label]
            first[person] = min(start, first.get(person, start))
    return {person: f"SPEAKER_{n:02d}" for n, person in enumerate(sorted(first, key=first.__getitem__))}


def combine(
    windows: Sequence[Window],
    outputs: Sequence[WindowOutput],
    *,
    distance: float,
    minimum: Optional[int] = None,
    maximum: Optional[int] = None,
) -> Combined:
    """The whole recording's turns from its windows, with one label for each person."""
    heard = [h for output in outputs for h in output.heard]
    links = _continuations(windows, outputs, heard)
    linked = link_speakers(heard, distance=distance, minimum=minimum, maximum=maximum, links=links)
    persons = {(h.window, h.label): person for h, person in zip(heard, linked)}
    names = _named(outputs, persons)
    cuts = [window.keep_from for window in windows[1:]]

    def whole(lists: Sequence[list[Turn]]) -> list[Turn]:
        renamed = [(names[persons[i, label]], s, e) for i, turns in enumerate(lists) for label, s, e in turns]
        return _stitch(renamed, cuts)

    exclusive = None
    if all(output.exclusive is not None for output in outputs):
        exclusive = whole([output.exclusive for output in outputs])
    if minimum and len(names) < minimum:
        logger.warning("%d speakers were asked for at least; %d were found", minimum, len(names))
    unplaced = sum(h.embedding is None for h in heard)
    return Combined(whole([output.turns for output in outputs]), exclusive, len(names), unplaced)
