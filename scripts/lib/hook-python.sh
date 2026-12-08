# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The ONE interpreter resolver for every git hook (#21163; witnesses #16510,
# #17945, #18029).
#
# A hook that runs a bare `python3` gets whichever interpreter is first on PATH
# (3.10 on Ubuntu 22.04), and `autobot_shared` refuses to import below the
# `.python-version` floor. Every hook wrapper and hook script that runs Python
# resolves it here instead; repo_tests/hook_interpreter_resolver_21163_test.py
# fails on any that does not.
#
# Sourced via:
#   source "<repo>/scripts/lib/hook-python.sh"
#
# Provides:
# - resolve_repo_python [--root DIR] [--require MODULE]...
#     prints the interpreter on stdout. Order:
#       1. $VIRTUAL_ENV, then the checkout's venv/ and .venv/ (and the main
#          checkout's, from a worktree)
#       2. python<.python-version> on PATH
#       3. python3 / python, but ONLY when it verifiably meets the floor
#     Every candidate must meet the floor and import each --require module.
#     With none, prints a message naming the required version to stderr and
#     returns 1 -- it never hands back an older interpreter to fail later.
#     --root defaults to the checkout this file lives in.
# - resolve_pinned_python --constraints FILE --pins "NAME..." --requirements "FILE..." [--root DIR]
#     resolve_repo_python, then require every NAME to be installed at its exact FILE pin (#22937). A
#     matching interpreter is used as-is. Otherwise a private venv holding the requirements under those
#     constraints is built once in ${XDG_CACHE_HOME:-$HOME/.cache}/autobot/hook-venvs/<hash of the pin
#     lines and requirement files>, atomically (temp dir + mv -T), and reused until they change.

if [ -n "${_AUTOBOT_HOOK_PYTHON_LOADED:-}" ]; then
    return 0
fi
_AUTOBOT_HOOK_PYTHON_LOADED=1

_AUTOBOT_PYTHON_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Prints "<major> <minor>" from <root>/.python-version; returns 1 when unreadable.
_hook_python_floor() {
    local text="" major minor
    [ -r "$1/.python-version" ] && IFS= read -r text < "$1/.python-version"
    [[ "$text" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || return 1
    IFS=. read -r major minor _ <<< "$text"
    printf '%s %s' "$major" "$minor"
}

# 0 when "$1" is executable, meets the floor ($2 $3) and imports every module in $4...
_hook_python_qualifies() {
    local candidate="$1" major="$2" minor="$3" module
    shift 3
    { command -v "$candidate" >/dev/null 2>&1 || [ -x "$candidate" ]; } || return 1
    "$candidate" -c "import sys; sys.exit(sys.version_info[:2] < ($major, $minor))" 2>/dev/null || return 1
    for module in "$@"; do
        "$candidate" -c "import $module" 2>/dev/null || return 1
    done
}

# One stderr line naming the interpreter a hook will use and its version (#18029 AC3).
_hook_python_announce() {
    local path version
    path="$(command -v "$1" 2>/dev/null || printf '%s' "$1")"
    version="$("$1" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])' 2>/dev/null)"
    echo "[hook-python] using $path (Python $version)" >&2
}

resolve_repo_python() {
    local root="$_AUTOBOT_PYTHON_LIB_DIR/../.." modules=() floor major minor
    while [ $# -gt 0 ]; do
        case "$1" in
            (--root) root="$2"; shift 2 ;;
            (--require) modules+=("$2"); shift 2 ;;
            (*) echo "resolve_repo_python: unknown argument '$1'" >&2; return 2 ;;
        esac
    done
    root="$(cd "$root" 2>/dev/null && pwd)" || { echo "resolve_repo_python: cannot enter the repo root" >&2; return 1; }
    if ! floor="$(_hook_python_floor "$root")"; then
        echo "resolve_repo_python: cannot read the required Python version from $root/.python-version" >&2
        return 1
    fi
    read -r major minor <<< "$floor"
    # A worktree has no venv of its own; it lives in the main checkout, the
    # parent of the common git dir.
    local main_root candidate
    main_root="$(cd "$root" && cd "$(dirname "$(env -u GIT_DIR git rev-parse --git-common-dir 2>/dev/null || echo .)")" 2>/dev/null && pwd)" || main_root="$root"
    for candidate in ${VIRTUAL_ENV:+"$VIRTUAL_ENV/bin/python"} \
                     "$root/venv/bin/python" "$root/.venv/bin/python" \
                     "$main_root/venv/bin/python" "$main_root/.venv/bin/python" \
                     "python${major}.${minor}" python3 python; do
        if _hook_python_qualifies "$candidate" "$major" "$minor" ${modules[@]+"${modules[@]}"}; then
            _hook_python_announce "$candidate"
            printf '%s' "$candidate"
            return 0
        fi
    done
    echo "ERROR: no Python ${major}.${minor}+ interpreter found${modules[@]+ with: ${modules[*]}}." >&2
    echo "  .python-version requires ${major}.${minor}; autobot_shared refuses anything older at import." >&2
    echo "  Install python${major}.${minor}, or create the repo venv (venv/ or .venv/) and re-run." >&2
    echo "  (A system python3 below ${major}.${minor} is deliberately not used.)" >&2
    return 1
}

# 0 when "$1" has every package in $3... installed at its exact "name==version" pin in constraints file $2.
_hook_python_pins_match() {
    local py="$1" constraints="$2"
    shift 2
    "$py" -I - "$constraints" "$@" 2>/dev/null <<'PINS'
import re
import sys
from importlib.metadata import PackageNotFoundError, version

with open(sys.argv[1], encoding="utf-8") as constraints:
    pins = dict(re.findall(r"(?m)^([A-Za-z0-9_.-]+)==([^\s#]+)", constraints.read()))
for name in sys.argv[2:]:
    try:
        ok = version(name) == pins.get(name)
    except PackageNotFoundError:
        ok = False
    if not ok:
        sys.exit(1)
PINS
}

# Prints the cache key: a hash of the pin lines of $2... in constraints file $1 and the files in $REQS.
_hook_venv_key() {
    local constraints="$1" name
    shift
    {
        for name in "$@"; do grep -E "^${name//./\\.}==" -- "$constraints" || true; done
        # shellcheck disable=SC2086  # REQS is a space-separated file list
        [ -z "${REQS:-}" ] || cat -- $REQS
    } | sort | sha256sum | cut -c1-16
}

# Builds the pinned venv in a temp dir, checks it carries the pins, then renames it into place.
# A concurrent build is fine: the loser's mv -T fails on the existing dir and drops its own copy.
_hook_venv_build() {
    local base="$1" final="$2" constraints="$3" tmp index=() req=() file
    shift 3
    # The CPU torch index, read from its one declaration in setup-ci-parity-env.sh: the default wheel drags
    # in ~1.6GB of CUDA. HOOK_VENV_EXTRA_INDEX overrides it (empty: none).
    local torch_index
    torch_index="${HOOK_VENV_EXTRA_INDEX-$(sed -n 's/^TORCH_CPU_INDEX="\(.*\)"$/\1/p' \
        "$_AUTOBOT_PYTHON_LIB_DIR/../setup-ci-parity-env.sh" 2>/dev/null)}"
    [ -z "$torch_index" ] || index=(--extra-index-url "$torch_index")
    for file in $REQS; do req+=(-r "$file"); done
    mkdir -p -- "$(dirname "$final")" && tmp="$(mktemp -d "$final.build.XXXXXX")" || return 1
    echo "[hook-python] building the pinned hook venv $final (once; reused until the pins change)" >&2
    if "$base" -m venv "$tmp/venv" >&2 &&
        "$tmp/venv/bin/python" -m pip install --quiet --prefer-binary \
            ${index[@]+"${index[@]}"} -c "$constraints" "${req[@]}" >&2 &&
        _hook_python_pins_match "$tmp/venv/bin/python" "$constraints" "$@"; then
        mv -T -- "$tmp/venv" "$final" 2>/dev/null || [ -d "$final" ] || { rm -rf -- "$tmp"; return 1; }
        rm -rf -- "$tmp"
        return 0
    fi
    rm -rf -- "$tmp"
    echo "[hook-python] could not build a venv matching the pins in $constraints" >&2
    return 1
}

resolve_pinned_python() {
    local root="$_AUTOBOT_PYTHON_LIB_DIR/../.." constraints="" pins="" REQS="" py venv key
    while [ $# -gt 0 ]; do
        case "$1" in
            (--root) root="$2"; shift 2 ;;
            (--constraints) constraints="$2"; shift 2 ;;
            (--pins) pins="$2"; shift 2 ;;
            (--requirements) REQS="$2"; shift 2 ;;
            (*) echo "resolve_pinned_python: unknown argument '$1'" >&2; return 2 ;;
        esac
    done
    root="$(cd "$root" && pwd)" || return 1
    py="$(resolve_repo_python --root "$root")" || return 1
    # shellcheck disable=SC2086  # PINS is a space-separated name list
    if (cd "$root" && _hook_python_pins_match "$py" "$constraints" $pins); then printf '%s' "$py"; return 0; fi
    key="$(cd "$root" && _hook_venv_key "$constraints" $pins)"
    venv="${XDG_CACHE_HOME:-$HOME/.cache}/autobot/hook-venvs/$key"
    if [ ! -x "$venv/bin/python" ]; then
        # shellcheck disable=SC2086
        (cd "$root" && _hook_venv_build "$py" "$venv" "$constraints" $pins) || return 1
    fi
    printf '%s' "$venv/bin/python"
}
