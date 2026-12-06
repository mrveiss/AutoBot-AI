#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Build and pack the MCP documentation-lookup tool into dxt/context7.dxt.
#
# Prerequisites (not installed by this script): `bun` and the `dxt` CLI on PATH.
#
# `dxt pack` needs manifest.json and .dxtignore at the package root, so both are
# moved out of dxt/ for the duration of the pack. The EXIT trap moves them back on
# every exit path (success, failed step, signal), so a failure never leaves them
# outside dxt/ (#22765).

set -euo pipefail

TOOL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STAGED_FILES=(manifest.json .dxtignore)
MOVED=()

log() { echo "pack-dxt: $*" >&2; }

require_tool() {
    command -v "$1" >/dev/null 2>&1 || {
        log "ERROR: required tool '$1' not found on PATH"
        exit 1
    }
}

stage_files() {
    local f
    for f in "${STAGED_FILES[@]}"; do
        MOVED+=("$f")
        mv "dxt/$f" "$f"
    done
}

restore_files() {
    local f
    # `${arr[@]+...}`: an empty array is "unbound" under `set -u` on Bash 4.3 and earlier.
    for f in "${MOVED[@]+"${MOVED[@]}"}"; do
        if [[ -e "$f" ]]; then
            mv "$f" "dxt/$f"
        fi
    done
    MOVED=()
}

on_exit() {
    local rc=$?
    restore_files
    if [[ $rc -ne 0 ]]; then
        log "FAILED (exit $rc); manifest.json and .dxtignore restored to dxt/"
        log "node_modules may hold production deps only; run 'bun install' to restore dev deps"
    fi
    exit "$rc"
}

main() {
    require_tool bun
    require_tool dxt
    cd "$TOOL_DIR"
    trap on_exit EXIT
    bun install
    bun run build
    rm -r node_modules
    bun install --production
    stage_files
    dxt validate manifest.json
    dxt pack . dxt/context7.dxt
    restore_files
    bun install
    log "packed dxt/context7.dxt"
}

main "$@"
