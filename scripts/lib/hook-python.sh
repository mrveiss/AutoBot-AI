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
#     constraints is built once in ${XDG_CACHE_HOME:-$HOME/.cache}/autobot/hook-venvs/<key>, atomically
#     (temp dir + mv -T), and reused until the key changes. The key hashes the schema pin lines, the whole
#     -r/-c include closure of the requirement files (so a nested file or a constraints change rebuilds),
#     the base interpreter's major.minor and the machine type. Stale entries are pruned after a build.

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

# stderr report when no candidate qualifies: what was needed, every place searched, the fix (#18029 AC2).
# $1 major, $2 minor, $3 required modules (may be empty), $4... the candidates tried.
_hook_python_not_found() {
    local major="$1" minor="$2" modules="$3"
    shift 3
    local active="\$VIRTUAL_ENV is not set,"
    [ -z "${VIRTUAL_ENV:-}" ] || active="$VIRTUAL_ENV/bin/python"
    echo "ERROR: no Python ${major}.${minor}+ interpreter found${modules:+ with: $modules}." >&2
    echo "  .python-version requires ${major}.${minor}; autobot_shared refuses anything older at import." >&2
    echo "  Searched: $active $*" >&2
    # A venv only helps a --require caller: with no module asked for, the interpreter itself is what is missing,
    # and resolve_pinned_python (#22937) builds its own venv once one is there.
    if [ -n "$modules" ]; then
        echo "  Install python${major}.${minor}, or create the repo venv (venv/ or .venv/) and re-run." >&2
    else
        echo "  Fix: put python${major}.${minor} on PATH, or activate a virtualenv built on it (VIRTUAL_ENV)." >&2
    fi
    echo "  (A system python3 below ${major}.${minor} is deliberately not used.)" >&2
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
    local main_root candidate candidates
    main_root="$(cd "$root" && cd "$(dirname "$(env -u GIT_DIR git rev-parse --git-common-dir 2>/dev/null || echo .)")" 2>/dev/null && pwd)" || main_root="$root"
    candidates=("$root/venv/bin/python" "$root/.venv/bin/python")
    [ "$main_root" = "$root" ] || candidates+=("$main_root/venv/bin/python" "$main_root/.venv/bin/python")
    candidates+=("python${major}.${minor}" python3 python)
    for candidate in ${VIRTUAL_ENV:+"$VIRTUAL_ENV/bin/python"} "${candidates[@]}"; do
        if _hook_python_qualifies "$candidate" "$major" "$minor" ${modules[@]+"${modules[@]}"}; then
            _hook_python_announce "$candidate"
            printf '%s' "$candidate"
            return 0
        fi
    done
    _hook_python_not_found "$major" "$minor" "${modules[*]-}" "${candidates[@]}"
    return 1
}

# $XDG_CACHE_HOME when it is absolute (the XDG spec ignores a relative one), else $HOME/.cache.
_hook_cache_home() {
    case "${XDG_CACHE_HOME:-}" in
        (/*) printf '%s' "$XDG_CACHE_HOME" ;;
        (*) printf '%s' "$HOME/.cache" ;;
    esac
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

# Prints FILE and every file it pulls in with -r/-c (recursively, relative to the including file).
_hook_req_closure() {
    local file="$1" dir line inc
    file="$(cd "$(dirname "$file")" && pwd)/$(basename "$file")" || return 1
    [ -r "$file" ] || { echo "hook-python: cannot read requirement file $file" >&2; return 1; }
    case "|$_HOOK_SEEN|" in (*"|$file|"*) return 0 ;; esac
    _HOOK_SEEN="$_HOOK_SEEN|$file"
    printf '%s\n' "$file"
    dir="$(dirname "$file")"
    while IFS= read -r line || [ -n "$line" ]; do
        line="${line%%#*}"
        [[ "$line" =~ ^[[:space:]]*(-r|-c|--requirement|--constraint)[[:space:]=]*([^[:space:]]+) ]] || continue
        inc="${BASH_REMATCH[2]}"
        [[ "$inc" = /* ]] || inc="$dir/$inc"
        _hook_req_closure "$inc" || return 1
    done < "$file"
}

# Prints the cache key: a hash of the pin lines of $3... in constraints file $2, the contents of every file in
# the -r/-c closure of $REQS, the base interpreter's major.minor ($1) and the machine type. The pins alone
# would miss a nested requirement change and a changed interpreter; the closure covers the constraints files
# the requirements include, so any pin change rebuilds.
_hook_venv_key() {
    local base="$1" constraints="$2" name file
    shift 2
    local _HOOK_SEEN="" closure
    closure="$(for file in $constraints $REQS; do _hook_req_closure "$file" || exit 1; done)" || return 1
    {
        for name in "$@"; do grep -E "^${name//./\\.}==" -- "$constraints" || true; done
        # shellcheck disable=SC2046  # closure is a newline-separated list of paths without spaces
        [ -z "$closure" ] || cat -- $(printf '%s\n' "$closure" | LC_ALL=C sort -u)
        "$base" -c 'import sys; print("py%d.%d" % sys.version_info[:2])' 2>/dev/null || true
        uname -m
    } | LC_ALL=C sort | sha256sum | cut -c1-16
}

# After a successful build only: drop the hook's own stale cache entries. Other keys' venvs beyond the 3
# newest and older than 14 days go; leftover *.build.* dirs older than a day go; the current one stays.
_hook_venv_prune() {
    local keep="$1" parent dir n=0
    parent="$(dirname "$keep")"
    find "$parent" -maxdepth 1 -name '*.build.*' -mtime +1 -exec rm -rf -- {} + 2>/dev/null
    while IFS= read -r dir; do
        n=$((n + 1))
        [ "$n" -gt 3 ] || continue
        [ -z "$(find "$dir" -maxdepth 0 -mtime +14 2>/dev/null)" ] || rm -rf -- "$dir"
    done < <(ls -1dt "$parent"/* 2>/dev/null | grep -v -e '\.build\.' -e '\.lock$' | grep -vxF "$keep")
}

# The CPU torch index (the default wheel drags in ~1.6GB of CUDA) lives in ci-parity-pins.sh, which
# setup-ci-parity-env.sh sources too. HOOK_VENV_EXTRA_INDEX overrides it. Empty is an error, never "none".
_hook_torch_index() {
    local TORCH_CPU_INDEX=""
    # shellcheck source=ci-parity-pins.sh
    . "$_AUTOBOT_PYTHON_LIB_DIR/ci-parity-pins.sh"
    printf '%s' "${HOOK_VENV_EXTRA_INDEX:-$TORCH_CPU_INDEX}"
}

# Removes a build's temp dir (a no-op once it was renamed away) and clears the interrupt trap.
_hook_venv_drop() {
    rm -rf -- "$1"
    trap - INT TERM
}

# Builds the pinned venv in a temp dir next to FINAL, checks it carries the pins, then renames the dir to
# FINAL. Only bin/python is ever used (python -m ...): the venv's console scripts keep the temp path in their
# shebangs after the rename. A concurrent build is fine: the loser's mv -T fails on the existing dir and it
# drops its own copy. An interrupted build removes its temp dir.
_hook_venv_build() {
    local base="$1" final="$2" constraints="$3" tmp req=() file torch_index
    shift 3
    torch_index="$(_hook_torch_index)"
    [ -n "$torch_index" ] || { echo "hook-python: TORCH_CPU_INDEX is empty; refusing a CUDA torch" >&2; return 1; }
    for file in $REQS; do req+=(-r "$file"); done
    mkdir -p -- "$(dirname "$final")" && tmp="$(mktemp -d "$final.build.XXXXXX")" || return 1
    trap 'rm -rf -- "$tmp"; exit 130' INT TERM
    echo "[hook-python] building the pinned hook venv $final (once; reused until the pins change)" >&2
    if "$base" -m venv "$tmp" >&2 &&
        "$tmp/bin/python" -m pip install --quiet --prefer-binary --extra-index-url "$torch_index" \
            -c "$constraints" "${req[@]}" >&2 &&
        _hook_python_pins_match "$tmp/bin/python" "$constraints" "$@"; then
        mv -T -- "$tmp" "$final" 2>/dev/null || [ -x "$final/bin/python" ] || { _hook_venv_drop "$tmp"; return 1; }
        _hook_venv_drop "$tmp"
        return 0
    fi
    _hook_venv_drop "$tmp"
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
    # shellcheck disable=SC2086
    key="$(cd "$root" && _hook_venv_key "$py" "$constraints" $pins)" || return 1
    venv="$(_hook_cache_home)/autobot/hook-venvs/$key"
    if [ -x "$venv/bin/python" ]; then
        touch -- "$venv" 2>/dev/null || true
    else
        # shellcheck disable=SC2086
        (cd "$root" && _hook_venv_build "$py" "$venv" "$constraints" $pins) || return 1
        _hook_venv_prune "$venv" || true
    fi
    printf '%s' "$venv/bin/python"
}
