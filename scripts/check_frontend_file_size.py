#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pre-commit hook: reject frontend files exceeding MAX_LINES lines (#17885).

`.ts` and `.vue` had **no length measurement of any kind** — not per file, not
per function. Python has had a size gate since #5060 and shell since #17353,
each with two checked-in ceiling records, a ratchet test and a parity test
between the records (#17872). The frontend had none of it, so a frontend file
did not pass a size rule: nothing asked. `SecretsManager.vue` stood at 2947
lines, 4.9x the limit an equivalent `.py` file would have been refused at, and
no instrument in the tree had an opinion about it.

THE CEILINGS WERE MEASURED, NOT CHOSEN. The first walk found 184 of 1779
in-scope tracked files over MAX_LINES; each is grandfathered at the size it
was measured at, in ``scripts/frontend_file_size_known_large.py``. MAX_LINES
itself is inherited from the two existing gates rather than picked for this
one — a third value would have made "600" mean three things.

The ratchet semantics (above its ceiling fails, below its ceiling passes, at or below
MAX_LINES means delete the entry, an unreadable file is a violation and never a skip) are
implemented once in ``tools/lint/_file_size_guard.py`` and documented there; this hook only
supplies the frontend configuration.

GENERATED OUTPUT IS EXCLUDED BY PREFIX, NOT BY SPECIAL CASE. The two
``src/types/generated/`` trees hold OpenAPI-derived clients — 178894 and 26584
lines — which no human edits and no split would help. They are named in
``EXCLUDED_PREFIXES`` below and mirrored in this hook's ``exclude:`` in
``.pre-commit-config.yaml``; the ratchet test parses that YAML independently
and asserts the two agree, so the exclusion is a recorded decision rather than
an ``if`` buried in the walk.

FUNCTION LENGTH IS DELIBERATELY NOT HERE. `function-length-check` stays
Python-only, and the reason is recorded at that hook in
`.pre-commit-config.yaml` rather than inferred from this gate's silence.

Splitting the grandfathered files is not this hook's job. It only stops them
growing while that happens.
"""

from __future__ import annotations

import logging
import pathlib
import sys

# Plain stdlib logging, deliberately (#1082). This runs as a bare script on
# every commit, and `autobot_shared.logging_manager` would drag config loading
# into that path — the same trade `check_python_file_size.py` takes.
logger = logging.getLogger(__name__)

# scripts/ is not a package; put the repo root on the path so the canonical
# git-env scrub is importable when this runs as a bare hook.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from tools.lint._file_size_guard import FileSizeGuard, git_tracked, load_known_large  # noqa: E402

MAX_LINES = 600

#: Repo-relative path of this hook, quoted in every message that asks for an edit.
SELF_REL = "scripts/check_frontend_file_size.py"

#: Repo-relative path prefixes this gate does not cover, mirrored from its own
#: `exclude:` in `.pre-commit-config.yaml`. The tree walk runs independently of
#: pre-commit, so without this it would flag files pre-commit was never
#: configured to gate. ``test_excluded_prefixes_mirror_the_pre_commit_config``
#: parses the YAML independently to catch exactly that drift.
#:
#: The two ``types/generated/`` trees are OpenAPI-derived clients, regenerated
#: from the backend schema and never hand-edited. Excluding them is the only
#: judgement in this file, and it is recorded here rather than applied as a
#: special case inside the walk.
EXCLUDED_PREFIXES = (
    ".worktrees/",
    "autobot-frontend/src/types/generated/",
    "autobot-slm-frontend/src/types/generated/",
)

#: Suffixes this gate measures. `.vue` is in because a single-file component is
#: where frontend length actually accumulates — 152 of the 184 oversized files
#: are `.vue`, so a `.ts`-only gate would have reported on a sixth of the
#: problem and called it coverage.
TRACKED_GLOBS = ("*.ts", "*.vue")

#: Floor for the tree walk: a walk that silently stopped reaching the tree
#: would report on almost nothing and call that a clean run. 1779 in-scope
#: tracked files at the time of writing; this is the "did not look" tripwire,
#: not a target (MEASUREMENT_DISCIPLINE.md).
MIN_TRACKED_FRONTEND_FILES = 1500


#: Grandfathered files: over MAX_LINES when this gate landed, mapped to the
#: line count measured for each. THIS MAPPING ONLY SHRINKS. Never add an entry
#: to make a new file pass — split the file. The only copy
#: (#19544): the ratchet test checks it against the base commit's.
KNOWN_LARGE: dict[str, int] = load_known_large(__file__, "frontend_file_size_known_large.py")
#: The file ``--repin-ceilings`` rewrites (#19673).
KNOWN_LARGE_FILE = pathlib.Path(__file__).resolve().with_name("frontend_file_size_known_large.py")


#: In-scope, git-tracked ``*.ts``/``*.vue`` paths under *root*, relative to it.
def tracked_frontend_files(root: pathlib.Path) -> list[str]:
    """In-scope tracked paths under *root*; EXCLUDED_PREFIXES is read at call time, not bound at import."""
    return git_tracked(root, TRACKED_GLOBS, EXCLUDED_PREFIXES)


GUARD = FileSizeGuard(
    globals(),
    floor_name="MIN_TRACKED_FRONTEND_FILES",
    tracked_name="tracked_frontend_files",
    summary="frontend-file-size ceilings: %d file(s) scanned, %d grandfathered, all live and at size.",
)
GUARD.export()
check_paths = GUARD.check_paths


def main(argv: list[str] | None = None) -> int:
    """Entry point for the hook path, ``--audit-ceilings`` and ``--repin-ceilings``."""
    return GUARD.run(argv, "Reject oversized .ts/.vue files (#17885).", "walk every tracked .ts/.vue file")


if __name__ == "__main__":
    sys.exit(main())
