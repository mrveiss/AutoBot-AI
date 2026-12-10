# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The SLM frontend publish contract, stated once (#15724).

The contract exists in **three** implementations and cannot be reduced to one:
a shell script on a freshly bootstrapped node cannot invoke an Ansible task, an
Ansible role should not shell out to a script that may not be on the node yet,
and the backend's self-sync path runs in-process with no shell at all. The
duplication is structural.

#15724 describes two. The third -- ``services/slm_frontend_build.py`` -- was
found while writing this: it satisfies the same contract in Python, spelling
the atomic flip as ``os.replace`` over a staged symlink rather than ``mv -T``.
That is precisely the "third implementation in a third language" the issue asks
to be caught, and it already existed.

What was *not* structural is that each side carried its own assertion list.
`slm_frontend_atomic_publish_15610_test.py` and `slm_frontend_shell_publish_test.py`
each restated the same five properties in their own words, both passed, and
nothing compared them. If the idiom changes -- as #15610 replaced the
two-directory-rename shape -- one guard is updated with it and the other keeps
asserting the old contract and keeps passing. The property nobody checked was
*the agreement itself*.

So the contract lives here, once, and the guards read it.

**Every clause is a positive assertion**: a pattern that must be PRESENT in each
implementation. That is deliberate. A negative clause -- "must not contain
`mv <dir> <dir>`" -- passes when the sweep reads the wrong file, when a path
moves, or when the file is empty. A positive clause fails in all three cases.
Every check found to be structurally incapable of failing has been a negative
one.

The stakes are why this is worth the machinery: vite empties its output
directory before writing, so a publisher that drifts back to building into the
served directory takes the site down, and a failed build behind an ungated
publish leaves it down (#15430, #15462, #15557, #15610).
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple

from repo_tests._paths import repo_root

REPO_ROOT = repo_root()


@dataclass(frozen=True)
class Clause:
    """One property of the publish contract, and how each language spells it."""

    name: str
    why: str
    #: implementation id -> regex that must match that implementation's source
    patterns: Dict[str, str]


#: The known implementations. Adding a third in a third language is caught by
#: `test_no_unlisted_publisher_exists` rather than silently accommodated: a new
#: publisher that nobody adds here is a fourth copy of the contract with no
#: guard at all, which is the state #15557 was filed for.
IMPLEMENTATIONS: Dict[str, Path] = {
    "ansible": REPO_ROOT / "autobot-slm-backend/ansible/roles/_shared/tasks/build_publish_slm_frontend.yml",
    "shell": REPO_ROOT / "autobot-infrastructure/autobot-slm-frontend/templates/build-publish-slm-frontend.sh",
    "python": REPO_ROOT / "autobot-slm-backend/services/slm_frontend_build.py",
}

#: Below this the discovery sweep collapsed rather than the tree being clean.
#: Bound to implementations *discovered*, never to clauses violated -- a floor
#: that tracked findings would relax itself as the code improved (#15762).
MIN_IMPLEMENTATIONS = 3

_SED_ESCAPE = re.escape(r"sed 's/[][\.*^$+?(){}|]/\\&/g'")

#: Every safety condition on removing the legacy dist/ (#15648), one clause each, so deleting any single
#: one from any mirror fails by name. The Python mirror also has behavioural tests; the shell and Ansible
#: mirrors have only these. `test_each_legacy_dist_clause_detects_its_removal` plants the removal.
LEGACY_DIST_CLAUSES: Tuple[Clause, ...] = (
    Clause(
        name="legacy dist: current and previous are both symlinks",
        why="a real current/previous directory is a layout this helper has not migrated; dist may be live.",
        patterns={
            "ansible": r"\[ -L current \] && \[ -L previous \]",
            "shell": r"\[\[ -L current && -L previous",
            "python": r"current\.is_symlink\(\) or not previous\.is_symlink\(\):\s*\n\s*return False",
        },
    ),
    Clause(
        name="legacy dist: dist is a real directory, not a symlink",
        why="rm -rf on a symlinked dist would act on whatever it points at.",
        patterns={
            "ansible": r"&& \[ -d dist \] && \[ ! -L dist \]",
            "shell": r"&& -d dist && ! -L dist \]\]",
            "python": r"legacy\.is_dir\(\) or legacy\.is_symlink\(\):\s*\n\s*return False",
        },
    ),
    Clause(
        name="legacy dist: neither current nor previous resolves to or inside dist",
        why="a link resolving into dist/ means dist/ is still served or still the rollback target.",
        patterns={
            "ansible": r'for link in current previous; do\s*\n\s*case "\$\(realpath "\$link"\)/" in '
            r'"\$\{real_dist\}/"\*\) exit 0 ;; esac',
            "shell": r'case "\$\{real_current\}/" in "\$\{real_dist\}/"\*\) return 1 ;; esac\s*\n\s*'
            r'case "\$\{real_previous\}/" in "\$\{real_dist\}/"\*\) return 1 ;; esac',
            "python": r"for link in \(current, previous\):\s*\n\s*target = link\.resolve\(\)\s*\n\s*"
            r"if target == real_legacy or real_legacy in target\.parents:\s*\n\s*return False",
        },
    ),
    Clause(
        name="legacy dist: current serves a non-empty index.html",
        why="removing dist/ while current does not serve a working bundle leaves nothing to fall back on.",
        patterns={
            "ansible": r"\[ -f current/index\.html \] && \[ -s current/index\.html \] \|\| exit 0",
            "shell": r"\[\[ -f current/index\.html && -s current/index\.html \]\] \|\| return 1",
            "python": r'if not _is_nonempty_file\(current / "index\.html"\):\s*\n\s*return False',
        },
    ),
    Clause(
        name="legacy dist: the unit directory must exist",
        why="a mistyped unit dir reads as 'no unit names dist', which would let the removal through.",
        patterns={
            "ansible": r'\[ -d "\$\{unit_dir\}" \] \|\| exit 0',
            "shell": r'\[\[ -d "\$\{unit_dir\}" \]\] \|\| return 1',
            "python": r"if not _UNIT_DIR\.is_dir\(\):\s*\n\s*return True",
        },
    ),
    Clause(
        name="legacy dist: the unit grep refuses unless it found nothing",
        why="grep exit 2 (unreadable unit) must refuse like exit 0 (a match); only exit 1 proves absence.",
        patterns={
            "ansible": r'\|\| grep_rc=\$\?\s*\n\s*\[ "\$\{grep_rc\}" -eq 1 \] \|\| exit 0\s*\n\s*'
            r"done[^\n]*\n\s*nginx_dump",
            "shell": r'-- "\$\{unit\}" \|\| grep_rc=\$\?\s*\n\s*' r'\[\[ "\$\{grep_rc\}" -eq 1 \]\] \|\| return 1',
            "python": r'errors="replace"\)\s*\n\s*except OSError:\s*\n\s*return True\s*\n\s*'
            r"if any\(needle in text for needle in needles\):\s*\n\s*return True",
        },
    ),
    Clause(
        name="legacy dist: an unlistable unit directory refuses the removal",
        why="a directory that can be stat'ed but not listed reads as 'no unit names dist' with glob or compgen.",
        patterns={
            "ansible": r"-name '\*\.service'\)\" \|\| exit 0\s*\n\s*drop_ins=",
            "shell": r'files="\$\(list_unit_files\)" \|\| return 1',
            "python": r"units = _installed_unit_files\(_UNIT_DIR\)\s*\n\s*except OSError:\s*\n\s*return True",
        },
    ),
    Clause(
        name="legacy dist: unit drop-ins are read like the units",
        why="a *.service.d/*.conf drop-in can override a probe with one that still names dist/index.html.",
        patterns={
            "ansible": r"-path '\*\.service\.d/\*' -name '\*\.conf'",
            "shell": r"-path '\*\.service\.d/\*' -name '\*\.conf'",
            "python": r'name\.endswith\("\.service\.d"\)',
        },
    ),
    Clause(
        name="legacy dist: nginx is reloaded before dist/ is removed",
        why="the config check reads the disc, not the running workers; a skipped reload handler leaves them on dist/.",
        patterns={
            "ansible": r"sudo -n nginx -s reload > /dev/null 2>&1 \|\| exit 0[\s\S]*rm -rf -- dist\b",
            "shell": r"legacy_dist_is_removable && sudo -n nginx -s reload > /dev/null 2>&1; then"
            r"[\s\S]*rm -rf -- dist\b",
            "python": r"if not _nginx_reload\(\):[\s\S]*?shutil\.rmtree\(root / _LEGACY_DIR\)",
        },
    ),
    Clause(
        name="legacy dist: the nginx reference match ends at a name boundary",
        why="without the boundary dist-<id> and dist.previous would match and block the removal forever.",
        patterns={
            "ansible": r"\(\$\{pattern\}\)\(\[\^A-Za-z0-9_\.-\]\|\\\$\)",
            "shell": r"\(\$\{pattern\}\)\(\[\^A-Za-z0-9_\.-\]\|\\\$\)",
            "python": r"\(\?!\[A-Za-z0-9_\.\\\\-\]\)",
        },
    ),
    Clause(
        name="legacy dist: the root path is regex-escaped into the nginx pattern",
        why="an unescaped root path makes '.' and '+' wildcards, so the match drifts from the real path.",
        patterns={
            "ansible": _SED_ESCAPE,
            "shell": _SED_ESCAPE,
            "python": r're\.escape\(f"\{p\}/\{_LEGACY_DIR\}"\)',
        },
    ),
    Clause(
        name="legacy dist: an unreadable nginx configuration refuses the removal",
        why="a configuration that cannot be read cannot be proven free of dist/, so the removal is refused.",
        patterns={
            "ansible": r'nginx_dump="\$\(sudo -n nginx -T',
            "shell": r'dump="\$\(sudo -n nginx -T',
            "python": r"if dump is None:\s*\n\s*return True",
        },
    ),
    Clause(
        name="legacy dist: only a zero exit counts as a readable nginx configuration",
        why="a failed `nginx -T` can print partial output; reading it as the configuration reads as 'no reference'.",
        patterns={
            "ansible": r'-T 2> /dev/null\)" \|\| exit 0',
            "shell": r'-T 2> /dev/null\)" \|\| return 0',
            "python": r"proc\.returncode == 0 else None",
        },
    ),
    Clause(
        name="legacy dist: the nginx match covers the root as given and as resolved",
        why="nginx may be rooted at the symlinked spelling or the real one; matching one lets the other be deleted.",
        patterns={
            "ansible": r'for p in "\$\(pwd\)" "\$\(pwd -P\)"; do',
            "shell": r'for p in "\$\(pwd\)" "\$\(pwd -P\)"; do',
            "python": r"prefixes = \{str\(root\), str\(root\.resolve\(\)\)\}",
        },
    ),
    Clause(
        name="legacy dist: the unit match covers the root as given and as resolved",
        why="a unit may name the symlinked spelling or the real one; matching one lets the other be deleted.",
        patterns={
            "ansible": r'-e "\$\(pwd\)/dist/index\.html" -e "\$\(pwd -P\)/dist/index\.html"',
            "shell": r'-e "\$\(pwd\)/dist/index\.html" -e "\$\(pwd -P\)/dist/index\.html"',
            "python": r'needles = \{str\(root / _LEGACY_DIR / "index\.html"\), '
            r'str\(root\.resolve\(\) / _LEGACY_DIR / "index\.html"\)\}',
        },
    ),
    Clause(
        name="legacy dist: a failed removal only warns",
        why="the publish has already flipped; failing here would report a good publish as failed.",
        patterns={
            "ansible": r'if rm -rf -- dist; then\s*\n\s*echo "REMOVED dist"\s*\n\s*else\s*\n\s*'
            r'echo "WARNING: could not remove legacy dist"\s*\n\s*fi\s*\n'
            r"(?:\s*(?:become|become_user|register|changed_when):[^\n]*\n)+\s*failed_when: false",
            "shell": r'if rm -rf -- dist; then\s*\n\s*echo "Removed legacy dist \(#15648\)"\s*\n\s*else\s*\n\s*'
            r'echo "WARNING: could not remove legacy dist" >&2',
            "python": r"except OSError as exc:\s*\n\s*logger\.warning\("
            r'"SLM self-sync: could not remove legacy %s: %s", _LEGACY_DIR, exc\)',
        },
    ),
)


def _declared_lock_name() -> str:
    """The lock file name, read from the one constant that declares it (#22819), never restated here."""
    source = (REPO_ROOT / "autobot-slm-backend/services/deploy_artifacts.py").read_text(encoding="utf-8")
    match = re.search(r'^SLM_FRONTEND_PUBLISH_LOCK = "([^"]+)"$', source, re.M)
    assert match, "services/deploy_artifacts.py no longer declares SLM_FRONTEND_PUBLISH_LOCK"
    return re.escape(match.group(1))


_LOCK = _declared_lock_name()

#: The per-root publish lock (#22819): every mirror takes the same exclusive lock for the whole build ->
#: flip -> prune -> legacy-removal run, so two publishes of one root never interleave. One clause per
#: property, so deleting any one from any mirror fails by name; `test_each_publish_lock_clause_detects_its_removal`
#: plants the removal.
PUBLISH_LOCK_CLAUSES: Tuple[Clause, ...] = (
    Clause(
        name="publish lock: the lock file is the one declared name",
        why="mirrors that lock different files exclude nothing; the name is SLM_FRONTEND_PUBLISH_LOCK.",
        patterns={
            "ansible": rf'lock="{_LOCK}"',
            "shell": rf'lock_file="{_LOCK}"',
            "python": r"from services\.deploy_artifacts import SLM_FRONTEND_PUBLISH_LOCK as _PUBLISH_LOCK",
        },
    ),
    Clause(
        name="publish lock: taken exclusively with a bounded wait",
        why="an unbounded wait hangs behind a stuck publish; no wait at all lets two publishes interleave.",
        patterns={
            "ansible": r'if flock -w "\$2" 9; then',
            "shell": r'if ! flock -w "\$\{lock_wait\}" 9; then',
            "python": r"fcntl\.flock\(fd, fcntl\.LOCK_EX \| fcntl\.LOCK_NB\)[\s\S]*?"
            r"deadline = time\.monotonic\(\) \+ _LOCK_WAIT_SECONDS[\s\S]*?"
            r"await asyncio\.sleep\(min\(_LOCK_POLL_SECONDS, remaining\)\)\s*\n\s*"
            r"if time\.monotonic\(\) >= deadline:",
        },
    ),
    Clause(
        name="publish lock: a wait timeout fails loudly and leaves current untouched",
        why="proceeding without the lock is the interleaving this clause exists to stop.",
        patterns={
            # The diagnostic AND the terminating exit: a contender that prints and carries on would build and
            # flip without the lock.
            "ansible": r'FATAL: could not take the publish lock \$\{lock\} within \$\{wait\}s"[^\n]*\n'
            r"[^\n]*>&2\s*\n\s*exit 1\b",
            "shell": r'FATAL: could not take the publish lock \$\{lock_file\} within \$\{lock_wait\}s"[^\n]*\n'
            r"[^\n]*>&2\s*\n\s*exit 1\b",
            "python": r"raise PublishLockTimeout\(msg\)",
        },
    ),
    Clause(
        name="publish lock: held from before the first write to the end of the legacy removal",
        why="a lock released early (per task, or before the prune and removal) leaves the interleaving window open.",
        patterns={
            "ansible": r'if flock -w "\$2" 9; then[\s\S]*rm -rf -- dist\b[\s\S]*\n  always:\n',
            "shell": r'if ! flock -w "\$\{lock_wait\}" 9; then[\s\S]*rm -rf -- dist\b',
            "python": r"async with _publish_lock\(root\):[\s\S]*async with _publish_lock\(Path\(frontend_dir\)\):",
        },
    ),
    Clause(
        name="publish lock: the legacy removal runs inside the locked body",
        why="a removal outside the lock races another publish's flip, the interleaving the lock exists to stop.",
        patterns={
            "ansible": r"block:[\s\S]*rm -rf -- dist\b[\s\S]*\n  always:\n",
            "shell": r'flock -w "\$\{lock_wait\}" 9[\s\S]*rm -rf -- dist\b',
            "python": r"async def _publish_build\b(?:(?!\n(?:async )?def )[\s\S])*?_remove_legacy_dist\(root\)[\s\S]*?"
            r"async with _publish_lock\(root\):\s*\n\s*return await _build_and_publish_locked\([\s\S]*?"
            r"async def _build_and_publish_locked[\s\S]*?return await _publish_build\([\s\S]*?"
            r"async with _publish_lock\(Path\(frontend_dir\)\):\s*\n\s*"
            r"if not await _install_build_publish_locked\([\s\S]*?"
            r"async def _install_build_publish_locked[\s\S]*?return await _publish_build\(",
        },
    ),
    Clause(
        name="publish lock: released on every exit, success or failure",
        why="a lock that survives a failed publish blocks every later publish until the hold expires.",
        patterns={
            "ansible": r'always:[\s\S]*rm -rf -- "\$state_dir"',
            "shell": r'exec 9< "\$\{lock_file\}"(?![\s\S]*(?:flock -u|exec 9[<>]&-))',
            "python": r"finally:\s*\n\s*os\.close\(fd\)",
        },
    ),
    Clause(
        name="publish lock: the descriptor is not inherited by the build",
        why="a build child that outlives the publisher and inherits the descriptor keeps the lock held.",
        patterns={
            "ansible": r"setsid bash -c '\s*\n\s*exec 9< \"\$1\"",
            "shell": r"--emptyOutDir 9>&- \|\| build_rc=\$\?",
            "python": r"os\.O_RDONLY \| os\.O_CREAT \| os\.O_CLOEXEC",
        },
    ),
)

CLAUSES: Tuple[Clause, ...] = (
    Clause(
        name="builds with build:slm",
        why="build:slm pins VITE_API_URL=/slm; a plain `vite build` serves the SLM UI with the wrong API base.",
        patterns={
            # #15603 shares this task with the user-frontend publish, which
            # passes slm_frontend_publish_build_script: "build" at its own
            # include_tasks call sites (roles/frontend/tasks/main.yml and
            # friends) -- the SLM-frontend call sites (provision-fleet-roles.yml,
            # slm_manager/tasks/main.yml, update-all-nodes.yml's first include)
            # leave it unset, so build:slm is what actually runs there. Matches
            # the exact default idiom, not just the literal command, so this
            # clause still breaks if the default is ever changed away from it.
            "ansible": r"npm run \{\{ slm_frontend_publish_build_script \| default\('build:slm'\) \}\}",
            # #15889: the script is the same override the ansible half takes (default build:slm), so
            # the user frontend's post-sync publishes through this helper instead of an unstaged build.
            "shell": r'build_script="\$\{SLM_FRONTEND_BUILD_SCRIPT:-build:slm\}"',
            "python": r'_SLM_BUILD_SCRIPT = "build:slm"',
        },
    ),
    Clause(
        name="builds into a fresh directory",
        why=(
            "vite empties its output directory before writing. Building into the served directory "
            "takes the site down for the length of the build, and leaves it down if the build fails."
        ),
        patterns={
            "ansible": r"--outDir dist-\{\{ _slm_frontend_build_id\.stdout \}\} --emptyOutDir",
            "shell": r'--outDir "\$\{build_dir\}" --emptyOutDir',
            "python": r'"--outDir",\s*\n\s*f"\{_BUILD_PREFIX\}\{build_id\}",\s*\n\s*"--emptyOutDir"',
        },
    ),
    Clause(
        name="refuses to publish without a non-empty index.html",
        why=(
            "nginx serves /slm/ with try_files ... /slm/index.html and autoindex off, so a missing "
            "or zero-byte index.html answers 403 for every path under /slm/ (#15430, #15462)."
        ),
        patterns={
            "ansible": r"index\.html",
            "shell": r'\[\[ ! -f "\$\{build_dir\}/index\.html" \|\| ! -s "\$\{build_dir\}/index\.html" \]\]',
            "python": r"built_index\.is_file\(\) or built_index\.stat\(\)\.st_size == 0",
        },
    ),
    Clause(
        name="flips the served pointer atomically",
        why=(
            "`ln -sfn <target> current` unlinks the old symlink before creating the new one, so a "
            "request landing in that window 404s. Staging through .current.next and `mv -T` makes "
            "the swap a single rename(2) (#15610)."
        ),
        patterns={
            "ansible": r"ln -sfn .+\.current\.next",
            "shell": r"ln -sfn .+\.current\.next",
            "python": r'staged = root / f"\.\{link_name\}\.next"',
        },
    ),
    Clause(
        name="completes the flip with mv -T",
        why="`mv` without -T on an existing symlink-to-directory moves *into* it rather than replacing it.",
        patterns={
            "ansible": r"mv -T \.current\.next current",
            "shell": r"mv -T \.current\.next current",
            # Python has no `mv`; `os.replace` IS rename(2), which is what the
            # clause is actually about. Matching the shell spelling here would
            # have exempted this implementation from the clause entirely.
            "python": r"os\.replace\(staged, root / link_name\)",
        },
    ),
    Clause(
        name="retires the legacy dist/ once nothing serves or probes it",
        why=(
            "the prune matches dist-* only, so the pre-#15610 dist/ outlived every publish (#15648). "
            "Removing it is only safe while current and previous resolve elsewhere and no installed "
            "unit still names <dir>/dist/index.html."
        ),
        patterns={
            "ansible": r"rm -rf -- dist\b",
            "shell": r"rm -rf -- dist\b",
            "python": r"shutil\.rmtree\(root / _LEGACY_DIR\)",
        },
    ),
    Clause(
        name="refuses to retire dist/ while an installed unit names it",
        why="a unit that still runs `test -f <dir>/dist/index.html` fails at its next start once dist/ is gone.",
        patterns={
            "ansible": r"grep -qsF -e .*/dist/index\.html",
            "shell": r"grep -qsF -e .*/dist/index\.html",
            "python": r"not _unit_names_legacy_dist\(root\)",
        },
    ),
    Clause(
        name="refuses to retire dist/ while the enabled nginx configuration references it",
        why=(
            "a run that published but failed before the site config was re-rendered leaves nginx rooted at "
            "<dir>/dist, and the next publish would delete the directory it serves. The configuration is read "
            "with `nginx -T` (no site path hardcoded), `dist-<id>` must not match, and an unreadable "
            "configuration counts as a reference (#15648)."
        ),
        patterns={
            "ansible": r"sudo -n nginx -T .*\|\| exit 0",
            "shell": r"dump=\"\$\(sudo -n nginx -T .*\|\| return 0",
            "python": r"not _nginx_serves_legacy_dist\(root\)",
        },
    ),
    *LEGACY_DIST_CLAUSES,
    *PUBLISH_LOCK_CLAUSES,
)
