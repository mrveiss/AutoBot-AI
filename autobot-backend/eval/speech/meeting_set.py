# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The meeting test set, read from a folder on this host (#23654).

Nothing about the set is in the repository. The folder is named by ``AUTOBOT_SPEECH_TEST_SET_DIR`` and holds
``manifest.json`` beside the recordings and their references::

    {"training_meetings": ["..."],
     "recordings": [{"meeting": "...", "audio": "<file>", "reference": "<file>.json", "language": "lv",
                     "public": true, "restricted": false, "reuse_terms": "...", "voice_basis": "...",
                     "human_corrected": true}]}

A reference is ``{"turns": [{"speaker": "...", "start": 0.0, "end": 2.5, "text": "..."}]}``, corrected by a
person. ``language`` is optional: without it the transcriber detects the language, as for an upload.

``training_meetings`` is required, a list of meeting names that may be empty: a missing or misspelled key would
let a training meeting be scored. Turn times are finite seconds from 0.

Before a recording is used the manifest records the right to use it: that the meeting is public and not
restricted, its reuse terms, and the basis for processing the speakers' voices. A recording without that
record is skipped, as is one whose meeting is listed for training. A file that cannot be read fails the set.

Recordings are named by their position in the manifest only: no file, meeting or speaker name is logged.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from eval.speech.speaker_error import Turn
from eval.speech.word_error import scoring_words

MANIFEST = "manifest.json"


class SetUnreadable(RuntimeError):
    """The set or a part of it cannot be read; the message names no file."""


@dataclass(frozen=True)
class Recording:
    number: int
    audio: Path
    language: str | None
    turns: list[Turn]
    text: str


def _read_json(path: Path, what: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SetUnreadable(f"{what} could not be read ({type(exc).__name__})") from None
    if not isinstance(value, dict):
        raise SetUnreadable(f"{what} is not a JSON object")
    return value


def _inside(folder: Path, name: object, what: str) -> Path:
    """The file *name* in *folder*; refused when it is missing or leads outside."""
    if not isinstance(name, str) or not name:
        raise SetUnreadable(f"{what} is not named")
    path = (folder / name).resolve()
    if not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise SetUnreadable(f"{what} is missing or outside the set folder")
    return path


def _exclusion(entry: dict, training: set) -> str | None:
    """Why *entry* may not be used; None when it may."""
    if entry.get("public") is not True or entry.get("restricted") is not False:
        return "not recorded as a public, unrestricted meeting"
    if not all(str(entry.get(key) or "").strip() for key in ("reuse_terms", "voice_basis")):
        return "the right to use it is not recorded"
    if entry.get("human_corrected") is not True:
        return "its reference is not recorded as corrected by a person"
    if not isinstance(entry.get("meeting"), str) or not entry["meeting"]:
        return "its meeting is not named, so it cannot be kept apart from training audio"
    if entry["meeting"] in training:
        return "its meeting is also used for training"
    return None


def _turn_and_text(raw: dict) -> tuple[Turn, str]:
    turn = Turn(str(raw["speaker"]), float(raw["start"]), float(raw["end"]))
    if not (0 <= turn.start < turn.end < math.inf) or not isinstance(raw["text"], str):  # NaN fails it too
        raise ValueError("bad turn")
    return turn, raw["text"]


def _reference(path: Path, number: int) -> tuple[list[Turn], str]:
    """The reference turns, and their text in the order the turns start."""
    what = f"recording {number}: its reference"
    try:
        read = [_turn_and_text(raw) for raw in _read_json(path, what)["turns"]]
    except (KeyError, TypeError, ValueError, OverflowError):
        raise SetUnreadable(f"{what} has a missing or malformed turn") from None
    read.sort(key=lambda pair: (pair[0].start, pair[0].end))
    text = " ".join(words for _, words in read)
    if not scoring_words(text):
        raise SetUnreadable(f"{what} holds no words")
    return [turn for turn, _ in read], text


def _recording(folder: Path, entry: dict, number: int) -> Recording:
    audio = _inside(folder, entry.get("audio"), f"recording {number}: its audio")
    turns, text = _reference(_inside(folder, entry.get("reference"), f"recording {number}: its reference"), number)
    return Recording(number, audio, entry.get("language"), turns, text)


def _training(manifest: dict) -> set[str]:
    listed = manifest.get("training_meetings")
    if not isinstance(listed, list) or not all(isinstance(name, str) for name in listed):
        raise SetUnreadable("the manifest needs training_meetings, a list of meeting names (it may be empty)")
    return set(listed)


def load_set(folder: str) -> tuple[list[Recording], list[dict]]:
    """``(recordings to score, skipped)``; every file is read before anything is transcribed.

    Raises :class:`SetUnreadable` when the folder, the manifest or a usable recording cannot be read.
    """
    if not folder or not Path(folder).is_dir():
        raise SetUnreadable("no test set folder: set AUTOBOT_SPEECH_TEST_SET_DIR to it")
    manifest = _read_json(Path(folder) / MANIFEST, "the manifest")
    entries = manifest.get("recordings")
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise SetUnreadable("the manifest has no list of recordings")
    training = _training(manifest)
    recordings, skipped = [], []
    for number, entry in enumerate(entries, start=1):
        if why := _exclusion(entry, training):
            skipped.append({"recording": number, "reason": why})
        else:
            recordings.append(_recording(Path(folder), entry, number))
    return recordings, skipped
