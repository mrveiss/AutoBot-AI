# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""How the speech measurements end: one JSON report of numbers, and an exit code."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from autobot_shared.logging_manager import get_logger
from voice_processing.providers import AUTO_LANGUAGE

logger = get_logger(__name__)

STATUS_COMPLETE = "complete"
STATUS_INCOMPLETE = "incomplete"
STATUS_FAILED = "failed"
#: 0: everything was scored. 1: something was skipped. 2: there is no measurement.
EXIT_CODES = {STATUS_COMPLETE: 0, STATUS_INCOMPLETE: 1, STATUS_FAILED: 2}


def add_revisions(models: dict[str, str], notes: set[str], choices: list) -> None:
    """Add the speech model choices of one transcription to *models* and *notes*."""
    for choice in choices:
        models[choice.model_id] = choice.revision
        if choice.note:
            notes.add(choice.note)


def add_recogniser_option(parser: argparse.ArgumentParser) -> None:
    """``--recogniser LANG=ENGINE``: name the recogniser a language is meant to be measured with."""
    parser.add_argument(
        "--recogniser",
        action="append",
        default=[],
        type=_named_recogniser,
        metavar="LANG=ENGINE",
        help="the recogniser expected for a language; repeatable (default: the first local one of its chain)",
    )


def _named_recogniser(text: str) -> tuple[str, str]:
    language, _, engine = text.partition("=")
    if not (language and engine):
        raise argparse.ArgumentTypeError("expected LANG=ENGINE")
    return language, engine


def expected_engine(registry, language: str, named: dict[str, str]) -> str | None:
    """The recogniser meant for *language*: the one named for it, else the first local one of its chain. BLOCKING."""
    if language in named:
        return named[language]
    chain = [*registry.get_all_providers(language), *registry.get_all_providers(AUTO_LANGUAGE)]
    return next((provider.provider_name for provider in chain if not provider.is_external), None)


def recogniser_problems(where: str, engines: list[str], notes, expected: str | None) -> list[str]:
    """Why what transcribed *where* is not what was to be measured; empty when it is."""
    problems = []
    if len(engines) > 1:
        problems.append(f"{where}: more than one recogniser ran ({'; '.join(engines)})")
    elif engines != [expected]:
        heard = engines[0] if engines else "no recogniser"
        problems.append(f"{where}: {heard} transcribed, not the expected {expected}")
    if notes:
        problems.append(f"{where}: another speech model stepped in ({', '.join(sorted(notes))})")
    return problems


def emit(report: dict, json_path: str | None) -> int:
    """Write *report* once to stdout, and to *json_path* when given; the exit code of its status.

    Written, not logged, so the log level neither hides nor repeats it. A report that cannot be saved is no
    measurement.
    """
    text = json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    sys.stdout.write(text)
    sys.stdout.flush()
    if report["status"] == STATUS_FAILED:
        logger.error("FAILED: %s", report["reason"])
    if json_path:
        try:
            Path(json_path).write_text(text, encoding="utf-8")
        except OSError as exc:
            logger.error("FAILED: the report could not be written to the --json file (%s)", type(exc).__name__)
            return EXIT_CODES[STATUS_FAILED]
    return EXIT_CODES[report["status"]]
