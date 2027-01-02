#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Fail when a shell `${AUTOBOT_*_PORT:-N}` fallback disagrees with the SSOT (#14198).

Every one of these scripts sources `lib/ssot-config.sh`, which assigns the SSOT
value with `:=` before the fallback is ever evaluated. So the literal is dead —
right up until the library fails to load. Every source line is
``source ... 2>/dev/null || true`` (deliberately, so a missing library cannot
abort a status script), which is exactly what makes the fallback reachable.

`AUTOBOT_BROWSER_SERVICE_PORT:-3000` sat in 19 sites that way. 3000 is
**Grafana's** port; the browser service is 9001 (`ssot_config.py`: "Issue #4052:
9001; 3000 is Grafana"). A library that failed to load would have pointed every
one of those health checks at the wrong service.

Scope, deliberately narrow: this does **not** ban fallbacks. 164 of them exist
and 145 agree with the SSOT, where the literal is harmless redundancy. Banning
the shape would mean churning every one of those sites to fix one real defect.
What is banned is a fallback that **disagrees** — the invariant, not the shape.

Hosts are stricter (#19316): a literal ``${AUTOBOT_*_HOST:-...}`` fallback is a finding whatever it says. The
library's one default is an address of this machine, and every script that needs it stops when the library does
not load, so a literal is a second copy that nothing reads. A script that writes a file which runs without the
library writes the resolved address into it (#19331).

The library's own ``: "${AUTOBOT_*_HOST:=...}"`` and ``..._PORT:=...`` lines restate the SSOT because a shell cannot
import it. Each must equal its SSOT default (#19331): that is what makes the library a copy and not a second home.

A variable with no SSOT entry is reported once as unverifiable rather than
failed: those families are tracked in #14173, and failing on them here would
block on someone else's decision.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# tools/lint/ is not a package; this file lives there, so its siblings import bare.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _check_harness import repo_root_or_exit  # noqa: E402
from _comment_syntax import code_lines  # noqa: E402
from _scan_helpers import EmptyEnumeration, GitEnumerationFailed, tracked_shell_scripts  # noqa: E402

_FALLBACK = re.compile(r"\$\{(AUTOBOT_[A-Z0-9_]*PORT):-([0-9]+)\}")
_HOST_FALLBACK = re.compile(r"\$\{(AUTOBOT_[A-Z0-9_]*HOST):-([^}$]+)\}")
_SSOT_FIELD = re.compile(r'Field\(\s*default=(\d+|_pg\.[A-Z0-9_]+)[^)]*alias="(AUTOBOT_[A-Z0-9_]*PORT)"')

_SSOT_HOST_FIELD = re.compile(r'Field\(\s*default="([^"]*)"[^)]*alias="(AUTOBOT_[A-Z0-9_]*HOST)"')
#: One default of the library. A value built from another variable is derived, not restated, and does not match.
_LIBRARY_DEFAULT = re.compile(r"\$\{(AUTOBOT_[A-Z0-9_]*(?:HOST|PORT)):=([^}$]*)\}")

_SSOT_PATH = Path("autobot_shared/ssot_config.py")
#: The two TLS listener ports have their fields here; ssot_config imports the class.
_TLS_PATH = Path("autobot_shared/ssot_tls.py")
_LIBRARY = "autobot-infrastructure/shared/scripts/lib/ssot-config.sh"
#: #19320: Postgres defaults have one home, which ssot_config imports as ``_pg``; a ``_pg.NAME``
#: default resolves to that module's literal ``NAME = <int>``.
_PG_IDENTITY_PATH = Path("autobot_shared/postgres_identity.py")

# Files whose *point* is to exercise a diverging literal. The shell library's
# own self-test asserts that sourcing it overrides `${AUTOBOT_BROWSER_SERVICE_PORT:-3000}`
# with 9001, and that a MISSING library leaves 3000 standing — the second
# assertion is the reason #14198 exists, so removing the literal would delete
# the evidence. Same mechanism the sibling checkers use for their own sources.
_ALLOWLIST = frozenset(
    {
        "autobot-infrastructure/shared/tests/test_ssot_config_lib.sh",
        "tools/lint/check_port_fallbacks_match_ssot_test.py",
    }
)


# Not project_root: the harness resolves the git toplevel with a scrubbed git environment (#15176), and dies when it
# cannot -- the SSOT guard below refuses to report clean without the file.
_repo_root = repo_root_or_exit


def _resolve(root: Path, default: str) -> str:
    """A literal default as is; ``_pg.NAME`` as postgres_identity's ``NAME = <int>``, or die (#19320)."""
    if not default.startswith("_pg."):
        return default
    name = default.removeprefix("_pg.")
    found = re.search(rf"^{name} = (\d+)$", (root / _PG_IDENTITY_PATH).read_text(encoding="utf-8"), re.M)
    if found is None:
        sys.exit(f"FATAL: {default} has no literal `{name} = <int>` in {_PG_IDENTITY_PATH}")
    return found.group(1)


def _ssot_ports(root: Path) -> dict[str, str]:
    """Map every AUTOBOT_*_PORT alias to its SSOT default, or die."""
    path = root / _SSOT_PATH
    if not path.is_file():
        sys.exit(f"FATAL: {_SSOT_PATH} not found — refusing to report clean without the SSOT")
    parsed = {m.group(2): _resolve(root, m.group(1)) for m in _SSOT_FIELD.finditer(path.read_text(encoding="utf-8"))}
    if not parsed:
        sys.exit(f"FATAL: no AUTOBOT_*_PORT fields parsed from {_SSOT_PATH} — the pattern has drifted")
    # `default=0` is a "not configured" sentinel, not a port. `AUTOBOT_POSTGRES_PORT`
    # uses it; `AUTOBOT_SMTP_PORT` did too until #13264 restored its real
    # pre-#7437 default of 587, so it is now compared like any other port.
    # Comparing a shell fallback against 0
    # would fail a perfectly correct `${AUTOBOT_POSTGRES_PORT:-5432}` — a guard
    # that blocks correct code is worse than the gap it closes, so a sentinel
    # default makes the variable unverifiable rather than wrong.
    comparable = {var: value for var, value in parsed.items() if value != "0"}
    # Review finding on this PR: the fatal check above runs on `parsed`, BEFORE
    # this filter. A mass edit that turned every real port field into
    # `default=0` — a bad find/replace, a merge conflict, over-applying the
    # sentinel convention — would leave `parsed` non-empty (so the check passes)
    # and `comparable` empty. Every fallback then reads as "no SSOT entry", and
    # the guard prints a clean verdict over a tree it never compared. Reproduced:
    # a `:-3000` browser fallback was reported clean with exit 0. The invariant
    # has to be asserted on the map that is actually used.
    if not comparable:
        sys.exit(
            f"FATAL: every AUTOBOT_*_PORT field in {_SSOT_PATH} has the sentinel default=0 "
            f"({len(parsed)} parsed) — nothing left to compare against, refusing to report clean"
        )
    return comparable


def _library_ssot(root: Path) -> dict[str, str]:
    """Every host and port default that the library restates: the ports, the hosts, and the TLS ports of TLSConfig."""
    tls = root / _TLS_PATH
    ports = _SSOT_FIELD.finditer(tls.read_text(encoding="utf-8")) if tls.is_file() else ()
    hosts = _SSOT_HOST_FIELD.finditer((root / _SSOT_PATH).read_text(encoding="utf-8"))
    return _ssot_ports(root) | {match.group(2): match.group(1) for match in (*ports, *hosts)}


def _library_defaults(text: str, ssot: dict[str, str]) -> list[str]:
    """The library's defaults that differ from *ssot*. One that *ssot* does not know is wrong too."""
    wrong = []
    for line in code_lines(text, name=_LIBRARY, strip_trailing=True, join_continuations=True):
        for var, written in _LIBRARY_DEFAULT.findall(line.text):
            literal = written.strip(" \"'")  # quotes inside the braces are the shell's, not the value's
            if literal != ssot.get(var):
                wrong.append(
                    f"{_LIBRARY}:{line.lineno}: {var} defaults to {literal}, SSOT says {ssot.get(var, 'nothing')}"
                )
    return wrong


def _shell_files(root: Path) -> list[str]:
    """Tracked shell scripts, or die rather than scan nothing."""
    try:
        return tracked_shell_scripts(root)
    except EmptyEnumeration:
        sys.exit("FATAL: git ls-files listed no shell scripts — refusing to report clean on an empty scope")
    except GitEnumerationFailed as exc:
        sys.exit(f"FATAL: git ls-files failed: {exc}")


def _host_fallbacks(name: str, text: str) -> list[str]:
    """Every literal host fallback in *text*."""
    return [
        f"{name}:{lineno}: {match.group(1)} falls back to {match.group(2)}, use ${{{match.group(1)}}}"
        for lineno, line in enumerate(text.splitlines(), start=1)
        for match in _HOST_FALLBACK.finditer(line)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filenames", nargs="*", help="ignored; the whole tracked tree is always checked")
    parser.parse_args(argv)

    root = _repo_root()
    ssot = _ssot_ports(root)

    violations: list[str] = []
    unverifiable: set[str] = set()
    for name in _shell_files(root):
        if name in _ALLOWLIST:
            continue
        path = root / name
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        violations += _host_fallbacks(name, text)
        if name == _LIBRARY:
            violations += _library_defaults(text, _library_ssot(root))
        for lineno, line in enumerate(text.splitlines(), start=1):
            for match in _FALLBACK.finditer(line):
                var, literal = match.group(1), match.group(2)
                expected = ssot.get(var)
                if expected is None:
                    unverifiable.add(var)
                elif literal != expected:
                    violations.append(f"{name}:{lineno}: {var} falls back to {literal}, SSOT says {expected}")

    if unverifiable:
        print(  # noqa: print
            "check-port-fallbacks: no SSOT entry for "
            + ", ".join(sorted(unverifiable))
            + " — unverifiable, tracked in #14173"
        )

    if not violations:
        print(
            "check-port-fallbacks: every AUTOBOT_*_PORT fallback agrees with the SSOT, and no host has one"
        )  # noqa: print
        return 0

    print(f"check-port-fallbacks: {len(violations)} fallback(s) disagree with or repeat the SSOT\n")  # noqa: print
    for violation in violations:
        print(f"  FAIL  {violation}")  # noqa: print
    print(  # noqa: print
        "\nThese literals are dead while lib/ssot-config.sh loads, because it assigns\n"
        "the SSOT value with `:=` first. A script that ignores a failed load makes them\n"
        "live — pointing at the wrong service rather than failing visibly.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
