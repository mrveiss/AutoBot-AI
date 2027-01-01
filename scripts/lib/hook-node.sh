# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The Node tool a git hook needs, without a manual install step (#22937); the counterpart of
# resolve_pinned_python in hook-python.sh.
#
# Sourced via:
#   source "<repo>/scripts/lib/hook-node.sh"
#
# Provides:
# - resolve_openapi_typescript ROOT FRONTEND_DIR PYTHON [--no-install]
#     prints the absolute path of openapi-typescript. The one in ROOT/FRONTEND_DIR/node_modules is used when its
#     version is the lockfile's. Otherwise `npm ci --ignore-scripts` runs from copies of the frontend's manifest,
#     lockfile and linked packages' manifests in <cache>/autobot/hook-node/<hash of those files>, built
#     atomically (temp dir + mv -T) and reused; <cache> is an absolute $XDG_CACHE_HOME, else $HOME/.cache.
#     A flock on <entry>.lock makes one resolver per key build at a time; without a flock command they are
#     not serialised (the build stays atomic, but a broken entry may be moved while another replaces it).
#     That first run installs the frontend's whole dependency tree, so it needs network access to the npm
#     registry and takes as long as a fresh `npm ci`. The checkout's own node_modules is never written.
#     With --no-install (CI, #22926) only the checkout's own, matching tool is accepted; nothing is installed.

# shellcheck source=hook-python.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/hook-python.sh"

# 0 when frontend directory $1 has the openapi-typescript version its lockfile names installed. $2 is a Python.
_hook_node_version_matches() {
    "$2" -I - "$1" 2>/dev/null <<'VERSIONS'
import json
import os
import sys


def load(*parts):
    with open(os.path.join(sys.argv[1], *parts), encoding="utf-8") as handle:
        return json.load(handle)


locked = load("package-lock.json")["packages"]["node_modules/openapi-typescript"]["version"]
sys.exit(load("node_modules", "openapi-typescript", "package.json")["version"] != locked)
VERSIONS
}

# Prints the files (relative to the current dir) that decide what `npm ci` installs for frontend $1: its
# manifest, its lockfile and the manifest of each package the lockfile links from the tree. $2 is a Python.
_hook_node_inputs() {
    "$2" -I - "$1" <<'INPUTS'
import json
import os
import sys

frontend = sys.argv[1]
root = os.path.realpath(os.curdir)
with open(os.path.join(frontend, "package-lock.json"), encoding="utf-8") as lock:
    packages = json.load(lock)["packages"]
print(os.path.join(frontend, "package.json"))
print(os.path.join(frontend, "package-lock.json"))
for entry in packages.values():
    if entry.get("link"):
        linked = os.path.normpath(os.path.join(frontend, entry["resolved"], "package.json"))
        inside = os.path.commonpath([root, os.path.realpath(linked)]) == root  # a symlink may lead out
        if os.path.isabs(linked) or linked.split(os.sep)[0] == ".." or not inside:
            sys.exit(f"hook-node: {frontend}'s lockfile links a package outside the repository: {linked}")
        print(linked)
INPUTS
}

# Installs frontend $2 into a temp dir next to FINAL ($1) from the input files $3..., then renames it to FINAL.
_hook_node_build() {
    local final="$1" dir="$2" tmp file
    shift 2
    mkdir -p -- "$(dirname "$final")" && tmp="$(mktemp -d "$final.build.XXXXXX")" || return 1
    trap 'rm -rf -- "$tmp"; exit 130' INT TERM
    echo "[hook-node] installing $dir's lockfile into $final (once; reused until it changes)" >&2
    for file in "$@"; do
        mkdir -p -- "$tmp/$(dirname "$file")" && cp -- "$file" "$tmp/$file" || { _hook_venv_drop "$tmp"; return 1; }
    done
    if (cd "$tmp/$dir" && npm ci --ignore-scripts --no-audit --no-fund >&2 9>&-) &&
        [ -x "$tmp/$dir/node_modules/.bin/openapi-typescript" ]; then
        mv -T -- "$tmp" "$final" 2>/dev/null || [ -x "$final/$dir/node_modules/.bin/openapi-typescript" ] ||
            { _hook_venv_drop "$tmp"; return 1; }
        _hook_venv_drop "$tmp"
        return 0
    fi
    _hook_venv_drop "$tmp"
    return 1
}

# Builds the entry CACHE ($1) for frontend $2 from the input files $3..., one resolver per key at a time. The lock
# file sits beside the entry and only this subshell holds it, so it is released however the subshell ends.
_hook_node_publish() (
    cache="$1" dir="$2" tool="node_modules/.bin/openapi-typescript"
    shift 2
    mkdir -p -- "$(dirname "$cache")" || exit 1
    if command -v flock >/dev/null 2>&1; then
        { exec 9>"$cache.lock" && flock 9; } || { echo "hook-node: cannot lock $cache.lock" >&2; exit 1; }
    else
        echo "hook-node: no flock command; concurrent commits are not serialised" >&2
    fi
    [ -x "$cache/$dir/$tool" ] && exit 0  # published while this one waited
    # An entry without the tool can never be published over: move it aside (pruned like a dead build).
    if [ -e "$cache" ] && ! mv -T -- "$cache" "$cache.build.broken.$$"; then
        echo "hook-node: cannot move the broken cache entry $cache aside" >&2
        exit 1
    fi
    _hook_node_build "$cache" "$dir" "$@"
)

resolve_openapi_typescript() {
    local root="$1" dir="$2" py="$3" no_install="${4:-}" tool="node_modules/.bin/openapi-typescript" list inputs=() key cache
    if [ -x "$root/$dir/$tool" ] && _hook_node_version_matches "$root/$dir" "$py"; then
        printf '%s' "$root/$dir/$tool"
        return 0
    fi
    if [ "$no_install" = --no-install ]; then
        echo "hook-node: $dir/$tool is missing or not the lockfile's version; --no-install installs nothing" >&2
        return 1
    fi
    list="$(cd "$root" && _hook_node_inputs "$dir" "$py")" || return 1
    mapfile -t inputs <<< "$list"
    key="$(cd "$root" && cat -- "${inputs[@]}" | sha256sum | cut -c1-16)" || return 1
    cache="$(_hook_cache_home)/autobot/hook-node/$key"
    if [ -x "$cache/$dir/$tool" ]; then
        touch -- "$cache" 2>/dev/null || true
    else
        (cd "$root" && _hook_node_publish "$cache" "$dir" "${inputs[@]}") || {
            echo "hook-node: could not install openapi-typescript into $cache" >&2
            return 1
        }
        _hook_venv_prune "$cache" || true
    fi
    printf '%s' "$cache/$dir/$tool"
}
