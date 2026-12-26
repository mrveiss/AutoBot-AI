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
# - resolve_openapi_typescript ROOT FRONTEND_DIR PYTHON
#     prints the absolute path of openapi-typescript. The one in ROOT/FRONTEND_DIR/node_modules is used as-is.
#     Without it, `npm ci --ignore-scripts` runs once from copies of the frontend's manifest, lockfile and
#     linked packages' manifests in ${XDG_CACHE_HOME:-$HOME/.cache}/autobot/hook-node/<hash of those files>,
#     built atomically (temp dir + mv -T). The checkout's own node_modules is never written.

# shellcheck source=hook-python.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/hook-python.sh"

# Prints the files (relative to the current dir) that decide what `npm ci` installs for frontend $1: its
# manifest, its lockfile and the manifest of each package the lockfile links from the tree. $2 is a Python.
_hook_node_inputs() {
    "$2" -I - "$1" <<'INPUTS'
import json
import os
import sys

frontend = sys.argv[1]
with open(os.path.join(frontend, "package-lock.json"), encoding="utf-8") as lock:
    packages = json.load(lock)["packages"]
print(os.path.join(frontend, "package.json"))
print(os.path.join(frontend, "package-lock.json"))
for entry in packages.values():
    if entry.get("link"):
        print(os.path.normpath(os.path.join(frontend, entry["resolved"], "package.json")))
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
    if (cd "$tmp/$dir" && npm ci --ignore-scripts --no-audit --no-fund >&2) &&
        [ -x "$tmp/$dir/node_modules/.bin/openapi-typescript" ]; then
        mv -T -- "$tmp" "$final" 2>/dev/null || [ -d "$final" ] || { _hook_venv_drop "$tmp"; return 1; }
        _hook_venv_drop "$tmp"
        return 0
    fi
    _hook_venv_drop "$tmp"
    return 1
}

resolve_openapi_typescript() {
    local root="$1" dir="$2" py="$3" tool="node_modules/.bin/openapi-typescript" list inputs=() key cache
    if [ -x "$root/$dir/$tool" ]; then printf '%s' "$root/$dir/$tool"; return 0; fi
    list="$(cd "$root" && _hook_node_inputs "$dir" "$py")" || return 1
    mapfile -t inputs <<< "$list"
    key="$(cd "$root" && cat -- "${inputs[@]}" | sha256sum | cut -c1-16)" || return 1
    cache="${XDG_CACHE_HOME:-$HOME/.cache}/autobot/hook-node/$key"
    if [ -x "$cache/$dir/$tool" ]; then
        touch -- "$cache" 2>/dev/null || true
    else
        (cd "$root" && _hook_node_build "$cache" "$dir" "${inputs[@]}") || return 1
        _hook_venv_prune "$cache" || true
    fi
    [ -x "$cache/$dir/$tool" ] && printf '%s' "$cache/$dir/$tool"
}
