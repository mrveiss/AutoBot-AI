# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Suggest who a speaker is from the name said just before they start (#23672).

Text only. A name counts when it is said at the end of one speaker's turn and another speaker takes
over; a name that is merely mentioned, with the same speaker carrying on, counts for nothing. How names
are compared (inflected endings, letters folded, how close is close enough) is data per language in
``name_rules.json``. Nothing here changes a name: the user confirms each suggestion.
"""

import difflib
import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from autobot_shared.env_registry import env

_RULES_FILE = Path(__file__).with_name("name_rules.json")
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?", re.UNICODE)


@lru_cache(maxsize=1)
def _all_rules() -> dict:
    return json.loads(_RULES_FILE.read_text(encoding="utf-8"))


def rules_for(language: str | None) -> dict:
    rules = _all_rules()
    return rules.get((language or "").split("-")[0].lower(), rules["default"])


def word_stem(word: str, rules: dict) -> str:
    """*word* lowercased, its longest listed ending removed, then letters folded."""
    lowered = word.lower()
    for ending in sorted(rules["endings"], key=len, reverse=True):
        if lowered.endswith(ending) and len(lowered) - len(ending) >= rules["min_stem"]:
            lowered = lowered[: -len(ending)]
            break
    return lowered.translate(str.maketrans(rules["fold"]))


def _same(heard: str, listed: str, rules: dict) -> bool:
    ratio = difflib.SequenceMatcher(None, word_stem(heard, rules), word_stem(listed, rules)).ratio()
    return ratio >= rules["min_similarity"]


def names_said(text: str, people: list[dict], rules: dict) -> list[dict]:
    """The listed people named in *text*: the most name parts wins, and an ambiguous part names nobody."""
    words = _WORD.findall(text)
    hits = {}
    for person in people:
        parts = _WORD.findall(person["name"])
        count = sum(any(_same(word, part, rules) for word in words) for part in parts)
        if count:
            hits[person["id"]] = count
    if not hits:
        return []
    best = max(hits.values())
    matched = [p for p in people if hits.get(p["id"]) == best]
    return matched if len(matched) == 1 else []


def _turns(segments: list[dict]) -> list[list[dict]]:
    turns: list[list[dict]] = []
    for segment in segments:
        if turns and turns[-1][-1]["speaker_id"] == segment["speaker_id"]:
            turns[-1].append(segment)
        else:
            turns.append([segment])
    return turns


def _tail(turn: list[dict]) -> str:
    words = " ".join(s["text"] for s in turn).split()
    return " ".join(words[-env("AUTOBOT_TRANSCRIBER_NAME_TAIL_WORDS") :])


def _tail_segments(turn: list[dict]):
    """The segments the tail words of *turn* come from, the last one first."""
    left = env("AUTOBOT_TRANSCRIBER_NAME_TAIL_WORDS")
    for segment in reversed(turn):
        if left <= 0:
            return
        yield segment
        left -= len(segment["text"].split())


def _holding(turn: list[dict], person: dict, rules: dict) -> dict:
    """The segment to show for *person*: the latest in the tail that says a part of the name."""
    return next((s for s in _tail_segments(turn) if names_said(s["text"], [person], rules)), turn[-1])


def collect_evidence(segments: list[dict], people: list[dict], language: str | None) -> dict:
    """``{speaker_id: {person_id: [the turn pairs]}}`` over the whole recording."""
    rules = rules_for(language)
    evidence: dict = defaultdict(lambda: defaultdict(list))
    turns = _turns(segments)
    for before, after in zip(turns, turns[1:]):
        for person in names_said(_tail(before), people, rules):
            said, starts = _holding(before, person, rules), after[0]
            evidence[starts["speaker_id"]][person["id"]].append(
                {
                    "segment_id": said["id"],
                    "start_time": said["start_time"],
                    "text": said["text"],
                    "next_segment_id": starts["id"],
                    "next_start_time": starts["start_time"],
                }
            )
    return evidence


def _share(evidence: dict, speaker_id: int, person_id: int) -> float:
    """This pairing's part of all evidence about either the speaker or the name."""
    mine = len(evidence[speaker_id][person_id])
    about_speaker = sum(len(t) for t in evidence[speaker_id].values())
    elsewhere = sum(len(p.get(person_id, [])) for s, p in evidence.items() if s != speaker_id)
    return mine / (about_speaker + elsewhere)


def _taken_elsewhere(speakers: list[dict], people: list[dict]) -> dict:
    """``{person_id: {speaker_id}}`` for people already linked to, or written as the name of, a speaker."""
    by_name = {p["name"]: p["id"] for p in people}
    taken: dict = defaultdict(set)
    for speaker in speakers:
        for person_id in (speaker.get("project_speaker_id"), by_name.get(speaker["display_name"])):
            if person_id:
                taken[person_id].add(speaker["id"])
    return taken


def suggest(segments: list[dict], people: list[dict], speakers: list[dict], language: str | None) -> list[dict]:
    """One suggestion at most per speaker the user has not named, with the turns behind it.

    A person already linked to another speaker of the recording is not offered again.
    """
    candidates = [p for p in people if not p["is_placeholder"]]
    evidence = collect_evidence(segments, candidates, language)
    unnamed = {s["id"] for s in speakers if s["display_name"] == s["label"]}
    names = {p["id"]: p["name"] for p in candidates}
    taken = _taken_elsewhere(speakers, candidates)
    found = []
    for speaker_id in sorted(set(evidence) & unnamed):
        ranked = sorted(evidence[speaker_id], key=lambda p: len(evidence[speaker_id][p]), reverse=True)
        tied = len(ranked) > 1 and len(evidence[speaker_id][ranked[0]]) == len(evidence[speaker_id][ranked[1]])
        confidence = _share(evidence, speaker_id, ranked[0])
        if (
            tied
            or taken.get(ranked[0], set()) - {speaker_id}
            or confidence < env("AUTOBOT_TRANSCRIBER_NAME_MIN_CONFIDENCE")
        ):
            continue
        found.append(
            {
                "speaker_id": speaker_id,
                "project_speaker_id": ranked[0],
                "name": names[ranked[0]],
                "confidence": round(confidence, 2),
                "turns": evidence[speaker_id][ranked[0]],
            }
        )
    for item in found:
        item["shared_with"] = [
            other["speaker_id"]
            for other in found
            if other is not item and other["project_speaker_id"] == item["project_speaker_id"]
        ]
    return found
