# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Which files a declared glob reads, for the filter-coverage guard (#15900, #22763).

`*.yml` and `docs/*.md` are recognised by their shape. `requirements*.txt` and `requirements*/*.txt`
begin with a literal and then a wildcard, a shape that `note-*` in prose or a file name a test makes
up have as well. So a glob of that kind counts as a read only when it names a tracked file, and the
real files decide whether the filter covers it, not a made-up path. Without a slash it must also end in
a dotted suffix: a regex such as `.*` and test data such as `rel*` name tracked files by accident.

A pattern whose first segment BEGINS with a wildcard (`*/tasks/*.yml`) is not judged: it is walked from
a subdirectory the string does not name, so what it reads cannot be told from the string.
"""

from __future__ import annotations

import re
from functools import lru_cache

from repo_tests._paths import repo_root
from repo_tests._python_filter_match import _double_star_regex, _is_covered

from tools.lint._scan_helpers import tracked_paths

#: A literal start, then a `*` or `?` within the FIRST segment: `requirements*.txt`, `autobot-*/x.yml`.
_LITERAL_PREFIX_GLOB = re.compile(r"[A-Za-z0-9_.-]+[*?]")
#: The end of one without a slash: `requirements*.txt`, not `rel*`, `.*?` or `vite.config.*`.
_DOTTED_SUFFIX = re.compile(r"[*?][^/]*[.][A-Za-z0-9]+$")


@lru_cache(maxsize=None)
def _tracked() -> tuple[str, ...]:
    return tuple(tracked_paths(repo_root(), "*"))


@lru_cache(maxsize=None)
def prefix_glob_files(glob: str) -> tuple[str, ...]:
    """The tracked files a literal-prefix *glob* names; none for a glob of any other shape.

    One without a slash is matched in every directory, because the directory it is walked from is not
    part of the string. One with a slash is matched from the repository root.
    """
    if not _LITERAL_PREFIX_GLOB.match(glob) or not ("/" in glob or _DOTTED_SUFFIX.search(glob)):
        return ()
    names = _double_star_regex(glob if "/" in glob else f"**/{glob}")
    return tuple(path for path in _tracked() if names.fullmatch(path))


def glob_probe_path(glob: str) -> str:
    """A concrete path the *glob* would match, for the filter's own matcher."""
    # A leading `**/` matches zero directories; a mid-path one must probe a real subdirectory, or
    # `docs/**/*.md` probes `docs/x.md` and is wrongly "covered" by a top-level `docs/*.md` (#17930).
    head, sep, rest = glob.partition("**/")
    probe = head + sep.replace("**/", "" if not head else "sub/") + rest
    return probe.replace("**", "x").replace("*", "x")


def reads_uncovered(glob: str, patterns: list[str]) -> bool:
    """Whether a file *glob* reads can change without *patterns* running the suite."""
    files = prefix_glob_files(glob) or (glob_probe_path(glob),)
    return any(not _is_covered(path, patterns) for path in files)
